# -*- coding: utf-8 -*- #
# Copyright 2026 Google LLC. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Utilities for configuring unified source builds in `gcloud run deploy`."""

from collections.abc import Mapping
import copy
import json
import os
import re
from typing import Any

from googlecloudsdk.api_lib.run import container_resource
from googlecloudsdk.api_lib.run import k8s_object
from googlecloudsdk.api_lib.run import revision
from googlecloudsdk.api_lib.run import service as service_lib
from googlecloudsdk.calliope import exceptions as c_exceptions
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.run import artifact_registry
from googlecloudsdk.command_lib.run import config_changes
from googlecloudsdk.command_lib.run import stages
from googlecloudsdk.command_lib.run import validators
from googlecloudsdk.command_lib.util.args import map_util
from googlecloudsdk.core import log
from googlecloudsdk.generated_clients.apis.run.v2 import run_v2_messages

_GPU_BUILD_MACHINE_TYPE = 'E2_HIGHCPU_8'

# `--base-image` value for automatic runtime detection. It only ever appears in
# the `base-images` annotation, never in the build config.
_AUTOMATIC_BASE_IMAGE = 'automatic'

# Universal builder base images as RCS builds them
# (`<host>/<project>/<stack>/run/universal`, optional tag or digest). A
# universal base image is not a runtime pin.
_UNIVERSAL_BASE_IMAGE_RE = re.compile(r'/run/universal([:@][^/]*)?$')

_BuildConfiguration = run_v2_messages.GoogleCloudRunV2BuildConfiguration
_BuildpacksBuild = (
    run_v2_messages.GoogleCloudRunV2BuildConfigurationBuildpacksBuild
)
_DockerBuild = run_v2_messages.GoogleCloudRunV2BuildConfigurationDockerBuild
_EnvVar = run_v2_messages.GoogleCloudRunV2EnvVar
_WorkerConfiguration = run_v2_messages.GoogleCloudRunV2WorkerConfiguration
_CloudBuildWorkerConfiguration = (
    run_v2_messages.GoogleCloudRunV2CloudBuildWorkerConfiguration
)


def GetUnifiedBuildChanges(
    service: service_lib.Service | None,
    container_args: parser_extensions.Namespace,
    skip_activation_prompt: bool = False,
    service_ref: Any = None,
) -> list[config_changes.ConfigChanger]:
  """Configures a source container for unified build and returns its changes.
  """
  container_name = container_args.local_context.name or None
  container_key = container_name or ''
  changes = []

  # 1. Load the previous build config. Legacy service-level build-* annotations
  # are rolled forward (ingress build container only) and then removed.
  roll_forward_legacy = _ShouldRollForwardLegacyAnnotations(
      service, container_args
  )
  if roll_forward_legacy:
    build_config = _GetLegacyBuildConfig(service.annotations)
    changes.extend(
        config_changes.DeleteAnnotationChange(key)
        for key in service_lib.RUN_FUNCTIONS_BUILD_ANNOTATIONS
        if key in service.annotations
    )
  else:
    build_config = _GetExistingBuildConfig(service, container_name)

  # 2. Reject base image flags or a sticky base image on a Dockerfile build.
  _CheckDockerfileBaseImage(
      container_args, service, container_key, build_config
  )

  # 3. Configure source bucket.
  source_uri = (
      service.source_location
      if roll_forward_legacy
      else _GetSourceUriFromSourcesAnnotation(service, container_key)
  )
  match = re.search(r'gs://([^/]+)/.*', source_uri or '')
  # Like legacy build, source is None if pattern doesn't match.
  container_args.local_context.source_bucket = (
      match.group(1) if match else None
  )

  # 4. Resolve Artifact Registry image repository.
  build_config.imageRepositoryUri = _GetImageRepository(
      container_args,
      build_config,
      service_ref,
      skip_activation_prompt,
  )
  container_args.image = ''

  # 5. Set the build type: Docker, buildpacks with a build base image, or
  # none (picked by server).
  _SetBuildType(container_args, build_config)

  # 6. Enroll in ABIU through `base-images`.
  changes.append(
      _GetBaseImagesAnnotationChange(
          service,
          container_args,
          container_key,
          build_config,
          roll_forward_legacy=roll_forward_legacy,
      )
  )

  # 7. Apply the remaining build flags (service account, env vars, worker).
  # `--function` also clears a previously set container command.
  _SetBuildFlags(container_args, service, build_config)
  if not build_config.dockerBuild and getattr(container_args, 'function', None):
    changes.append(
        config_changes.ContainerCommandChange([], container_name=container_name)
    )

  # 8. Emit the build config.
  changes.append(
      config_changes.ContainerBuildConfigChange(
          container_name=container_name, build_config=build_config
      )
  )
  return changes


def _CheckDockerfileBaseImage(
    container_args: parser_extensions.Namespace,
    service: service_lib.Service | None,
    container_key: str,
    build_config: _BuildConfiguration,
) -> None:
  """Checks base image flags and sticky state against a Dockerfile build.

  Like the legacy build: neither a base image nor automatic updates apply to a
  Dockerfile, and a pinned base image must be cleared explicitly. A sticky
  `automatic` is dropped with a warning.

  Args:
    container_args: The parsed arguments for the container.
    service: The existing Cloud Run service, or None if creating a new service.
    container_key: The annotation key for the container ('' for unnamed).
    build_config: The container's previous build configuration, before flags.

  Raises:
    InvalidArgumentException: If `--base-image` or `--automatic-updates` is set.
    RequiredArgumentException: If a sticky base image must be cleared.
  """
  if not _HasDockerfile(container_args):
    return
  if getattr(container_args, 'base_image', None):
    raise c_exceptions.InvalidArgumentException(
        '--base-image',
        'Base image is not supported for services built from Dockerfile.',
    )
  if getattr(container_args, 'automatic_updates', None):
    raise c_exceptions.InvalidArgumentException(
        '--automatic-updates',
        'Automatic base image updates are not supported for services built'
        ' from Dockerfile.',
    )
  if (
      not getattr(container_args, 'clear_base_image', False)
      and build_config.buildpacksBuild
      and build_config.buildpacksBuild.buildBaseImageUri
  ):
    raise c_exceptions.RequiredArgumentException(
        '--clear-base-image',
        'Base image is not supported for services built from Dockerfile. To'
        ' continue the deployment, please use --clear-base-image to clear'
        ' the base image.',
    )
  if _IsAutomaticBaseImage(_GetBaseImagesEntry(service, container_key)):
    log.warning(
        'Dockerfile detected: automatic runtime detection and automatic'
        ' base image updates do not apply to services built from'
        ' Dockerfile.'
    )


def _GetImageRepository(
    container_args: parser_extensions.Namespace,
    build_config: _BuildConfiguration,
    service_ref: Any,
    skip_activation_prompt: bool,
) -> str | None:
  """Returns the target Artifact Registry image repository URI."""
  container_name = container_args.local_context.name
  image_path = (
      f'{service_ref.servicesId}/{container_name}'
      if container_name
      else service_ref.servicesId
  )
  # 1. Explicit --image flag overrides any previous repository.
  image = _ApplyFlag(container_args, 'image', None)
  if image:
    repository = artifact_registry.ValidateAndGetArRepository(
        image, skip_activation_prompt, enable_by_default=True
    )
    validators.ValidateServiceNameFromImage(image, service_ref.servicesId)
    return f'{repository}/{image_path}'

  # 2. Reuse existing imageRepositoryUri (from build-config or legacy
  # roll-forward). Otherwise leave it unset so the default repository is
  # provisioned server-side.
  return build_config.imageRepositoryUri


def _SetBuildType(
    container_args: parser_extensions.Namespace,
    build_config: _BuildConfiguration,
) -> None:
  """Sets the build type of `build_config`: Docker, buildpacks, or none.

  A source with a Dockerfile is a Docker build. Otherwise, a pinned base image
  (from `--base-image` or the previous build) is a buildpacks build; without
  one the build type is left unset so the server picks the builder.
  `automatic` is not a pin.

  Args:
    container_args: The parsed arguments for the container.
    build_config: The build configuration to update in place.
  """
  if _HasDockerfile(container_args):
    build_config.dockerBuild = _DockerBuild()
    build_config.buildpacksBuild = None
    return
  build_config.dockerBuild = None
  buildpacks = build_config.buildpacksBuild or _BuildpacksBuild()
  base_image = _ApplyFlag(
      container_args, 'base_image', buildpacks.buildBaseImageUri
  )
  if base_image and not _IsAutomaticBaseImage(base_image):
    buildpacks.buildBaseImageUri = base_image
    # Field is deprecated.
    buildpacks.environmentVariables = None
    build_config.buildpacksBuild = buildpacks
  else:
    build_config.buildpacksBuild = None


def _HasDockerfile(container_args: parser_extensions.Namespace) -> bool:
  """Returns whether the container's source directory has a Dockerfile."""
  return os.path.exists(os.path.join(container_args.source, 'Dockerfile'))


def _SetBuildFlags(
    container_args: parser_extensions.Namespace,
    service: service_lib.Service | None,
    build_config: _BuildConfiguration,
) -> None:
  """Sets the service account, env vars and worker of `build_config` from flags."""
  build_config.serviceAccount = _ApplyFlag(
      container_args, 'build_service_account', build_config.serviceAccount
  )
  build_config.environmentVariables = _ApplyBuildEnvVars(
      container_args, build_config.environmentVariables
  )
  build_config.workerConfiguration = _ApplyWorkerConfiguration(
      container_args, service, build_config.workerConfiguration
  )


def _GetBuildMachineType(
    container_args: parser_extensions.Namespace,
    service: service_lib.Service | None,
) -> str | None:
  """Returns the default pool build machine type from GPU flags and annotations."""
  gpu_type = getattr(container_args, 'gpu_type', None)
  gpu_count = getattr(container_args, 'gpu', None)
  if gpu_count == '0':
    return None
  if gpu_type is not None or gpu_count is not None:
    return _GPU_BUILD_MACHINE_TYPE
  if service and service.template.node_selector.get(
      k8s_object.GPU_TYPE_NODE_SELECTOR
  ):
    return _GPU_BUILD_MACHINE_TYPE
  return None


def _ApplyFlag(
    container_args: parser_extensions.Namespace, dest: str, current: Any
) -> Any:
  """Returns the value of a build setting after applying its flags."""
  if container_args.IsKnownAndSpecified('clear_' + dest):
    return None
  if container_args.IsKnownAndSpecified(dest):
    return getattr(container_args, dest)
  return current


def _ApplyBuildEnvVars(
    container_args: parser_extensions.Namespace,
    current: list[_EnvVar] | None,
) -> list[_EnvVar]:
  """Returns the build env vars after applying build-env-vars and --function."""
  env_vars = dict(
      map_util.ApplyMapFlags(
          {env_var.name: env_var.value for env_var in current or []},
          **map_util.GetMapFlagsFromArgs('build-env-vars', container_args),
      )
  )
  function = getattr(container_args, 'function', None)
  if function:
    env_vars['GOOGLE_FUNCTION_TARGET'] = function
  return [
      _EnvVar(name=name, value=value) for name, value in env_vars.items()
  ]


def _ApplyWorkerConfiguration(
    container_args: parser_extensions.Namespace,
    service: service_lib.Service | None,
    current: _WorkerConfiguration | None,
) -> _WorkerConfiguration | None:
  """Returns the worker configuration after applying worker pool and GPU flags."""
  current_pool = (
      current.cloudBuildWorkerConfiguration.workerPool
      if current and current.cloudBuildWorkerConfiguration
      else None
  )
  worker_pool = _ApplyFlag(container_args, 'build_worker_pool', current_pool)
  if worker_pool:
    return _WorkerConfiguration(
        cloudBuildWorkerConfiguration=_CloudBuildWorkerConfiguration(
            workerPool=worker_pool
        )
    )
  machine_type = _GetBuildMachineType(container_args, service)
  if machine_type:
    return _WorkerConfiguration(
        cloudBuildWorkerConfiguration=_CloudBuildWorkerConfiguration(
            machineType=machine_type
        )
    )
  return None


def _ShouldRollForwardLegacyAnnotations(
    service: service_lib.Service | None,
    container_args: parser_extensions.Namespace,
) -> bool:
  """Returns whether the container is an ingress build rolling forward legacy annotations."""
  if not service:
    return False
  is_ingress = (container_args.local_context.name or '') == (
      service.template.container.name or ''
  )
  has_existing_build_config = _HasExistingBuildConfig(service, '')
  is_source_build = validators.IsSourceBuild(container_args)
  has_legacy_annotations = any(
      k in service.annotations
      for k in service_lib.RUN_FUNCTIONS_BUILD_ANNOTATIONS
  )
  return (
      is_ingress
      and not has_existing_build_config
      and is_source_build
      and has_legacy_annotations
  )


def _GetLegacyBuildConfig(
    annotations: Mapping[str, str],
) -> _BuildConfiguration:
  """Creates an initial BuildConfiguration from legacy `build-*` annotations."""
  env_vars = json.loads(
      annotations.get(service_lib.RUN_FUNCTIONS_BUILD_ENV_VARS_ANNOTATION, '{}')
  )
  function_target = annotations.get(
      service_lib.RUN_FUNCTIONS_BUILD_FUNCTION_TARGET_ANNOTATION
  )
  if function_target:
    env_vars['GOOGLE_FUNCTION_TARGET'] = function_target
  # The universal builder is not a pin.
  base_image = annotations.get(service_lib.RUN_FUNCTIONS_BUILD_BASE_IMAGE)
  if _IsUniversalBaseImage(base_image):
    base_image = None

  return _BuildConfiguration(
      imageRepositoryUri=annotations.get(
          service_lib.RUN_FUNCTIONS_BUILD_IMAGE_URI_ANNOTATION
      ),
      serviceAccount=annotations.get(
          service_lib.RUN_FUNCTIONS_BUILD_SERVICE_ACCOUNT_ANNOTATION
      ),
      buildpacksBuild=_BuildpacksBuild(buildBaseImageUri=base_image),
      environmentVariables=[
          _EnvVar(name=name, value=value) for name, value in env_vars.items()
      ],
      workerConfiguration=_WorkerConfiguration(
          cloudBuildWorkerConfiguration=_CloudBuildWorkerConfiguration(
              workerPool=annotations.get(
                  service_lib.RUN_FUNCTIONS_BUILD_WORKER_POOL_ANNOTATION
              )
          )
      ),
  )


def _IsAutomaticBaseImage(base_image: str | None) -> bool:
  """Returns whether `base_image` asks for automatic runtime detection."""
  return bool(base_image) and base_image.lower() == _AUTOMATIC_BASE_IMAGE


def _IsUniversalBaseImage(base_image: str | None) -> bool:
  """Returns whether `base_image` is the universal builder."""
  return bool(
      base_image and _UNIVERSAL_BASE_IMAGE_RE.search(base_image.lower())
  )


def _GetBaseImagesEntry(
    service: service_lib.Service | None, container_key: str
) -> str | None:
  """Returns `container_key`'s entry in `base-images`."""
  if not service:
    return None
  raw_base_images = service.template.annotations.get(
      revision.BASE_IMAGES_ANNOTATION
  )
  if not raw_base_images:
    return None
  try:
    base_images = json.loads(raw_base_images)
  except (json.JSONDecodeError, TypeError) as e:
    log.debug('failed to parse base images annotation: %s', e)
    return None
  if not isinstance(base_images, dict):
    return None
  return base_images.get(container_key)


def _FindContainer(
    service: service_lib.Service | None, container_name: str | None
) -> container_resource.Container | None:
  """Returns the named container of `service`, or None if it does not exist.

  Unlike `service.template.containers[name]`, this does not add a container to
  the service when the name is absent.

  Args:
    service: The existing Cloud Run service, or None if creating a new service.
    container_name: The container name, or None/'' for the ingress container.
  """
  if not service:
    return None
  if not container_name:
    return service.template.container
  for name, container in service.template.containers.items():
    if name == container_name:
      return container
  return None


def _GetExistingBuildConfig(
    service: service_lib.Service | None, container_name: str | None
) -> _BuildConfiguration:
  """Returns a copy of the container's existing build_config, or a new one."""
  container = _FindContainer(service, container_name)
  if container and container.build_config:
    return copy.deepcopy(container.build_config)
  return _BuildConfiguration()


def _GetSourceUriFromSourcesAnnotation(
    service: service_lib.Service | None, container_key: str
) -> str | None:
  """Returns `container_key`'s source URI from the `sources` annotation."""
  if not service or not service.source_deploy_source_location_map:
    return None
  try:
    sources = json.loads(service.source_deploy_source_location_map)
  except (json.JSONDecodeError, TypeError) as e:
    log.debug('failed to parse source location: %s', e)
    return None
  return sources.get(container_key) if isinstance(sources, dict) else None


def _IsEnrolledBySourceBuild(
    service: service_lib.Service | None, container_key: str
) -> bool:
  """Returns whether a previous unified build enrolled `container_key`.

  A `base-images` entry without a build config (from `--no-build` or
  `--local-build`) does not count; like the legacy build, a source build does
  not carry it over.

  Args:
    service: The existing Cloud Run service, or None if creating a new service.
    container_key: The annotation key for the container ('' for unnamed).
  """
  if not _HasExistingBuildConfig(service, container_key):
    return False
  return bool(_GetBaseImagesEntry(service, container_key))


def _HasExistingBuildConfig(
    service: service_lib.Service | None, container_key: str
) -> bool:
  """Returns whether `container_key` has been built from source before."""
  container = _FindContainer(service, container_key)
  return bool(container and container.build_config)


def _ShouldEnableAutomaticUpdates(
    service: service_lib.Service | None,
    container_args: parser_extensions.Namespace,
    container_key: str,
    roll_forward_legacy: bool = False,
) -> bool:
  """Returns whether automatic base image updates should be enabled.

  Precedence:
    1. Explicit `--[no-]automatic-updates`.
    2. `--clear-base-image` disables.
    3. A new service is enabled.
    4. Legacy `build-enable-automatic-updates` annotation when rolling forward
       a legacy build; without it the container keeps its enrollment (6).
    5. `--base-image` on a container the service does not have yet enables.
    6. The container's existing `base-images` entry (sticky).

  Args:
    service: The existing Cloud Run service, or None if creating a new service.
    container_args: The parsed arguments for the container.
    container_key: The annotation key for the container ('' for unnamed).
    roll_forward_legacy: Whether legacy build annotations are rolling forward.
  """
  if container_args.IsKnownAndSpecified('automatic_updates'):
    return bool(container_args.automatic_updates)
  if container_args.IsKnownAndSpecified('clear_base_image'):
    return False
  if service is None:
    return True
  if roll_forward_legacy:
    legacy_au = service.annotations.get(
        service_lib.RUN_FUNCTIONS_BUILD_ENABLE_AUTOMATIC_UPDATES
    )
    if legacy_au is not None:
      return legacy_au.lower() == 'true'
    # A legacy service has no build config, so read its entry directly.
    return bool(_GetBaseImagesEntry(service, container_key))
  if (
      container_args.IsKnownAndSpecified('base_image')
      and _FindContainer(service, container_key) is None
  ):
    return True
  return _IsEnrolledBySourceBuild(service, container_key)


def _GetBaseImagesAnnotationChange(
    service: service_lib.Service | None,
    container_args: parser_extensions.Namespace,
    container_key: str,
    build_config: _BuildConfiguration,
    roll_forward_legacy: bool = False,
) -> config_changes.BaseImagesAnnotationChange:
  """Returns the ABIU `base-images` revision annotation change.

  An enrolled container is pinned to its buildpacks base image, or `automatic`
  when the build has no build type (the server detects the runtime). A
  Dockerfile build is never enrolled.

  Args:
    service: The existing Cloud Run service, or None if creating a new service.
    container_args: The parsed arguments for the container.
    container_key: The annotation key for the container ('' for unnamed).
    build_config: The resolved build configuration for the container.
    roll_forward_legacy: Whether legacy build annotations are rolling forward.
  """
  if build_config.dockerBuild or not _ShouldEnableAutomaticUpdates(
      service, container_args, container_key, roll_forward_legacy
  ):
    return config_changes.BaseImagesAnnotationChange(deletes=[container_key])
  buildpacks = build_config.buildpacksBuild
  base_image = (
      buildpacks and buildpacks.buildBaseImageUri
  ) or _AUTOMATIC_BASE_IMAGE
  return config_changes.BaseImagesAnnotationChange(
      updates={container_key: base_image}
  )


_BUILD_SUCCESS_STATUS = 'SUCCESS'
_BUILD_FAILURE_STATUSES = frozenset(
    ['FAILURE', 'INTERNAL_ERROR', 'TIMEOUT', 'CANCELLED', 'EXPIRED']
)


def UpdateBuildStage(tracker, rev):
  """Updates the build stage from the container builds of `rev`.

  The stage shows the Cloud Build log URL, completes when every container
  build succeeded, and fails when one did not, with the same messages as the
  legacy build stage. A terminal revision also ends the stage: a ready one has
  been built, a failed one will not be.

  Args:
    tracker: StagedProgressTracker with the build stage running.
    rev: revision.Revision, the revision being built.
  """
  container_statuses = rev.status.containerStatuses if rev.status else []
  builds = [c.buildStatus for c in container_statuses if c.buildStatus]
  message = ' '.join(filter(None, (_BuildMessage(b) for b in builds))) or None
  statuses = {b.status for b in builds}
  if statuses & _BUILD_FAILURE_STATUSES:
    tracker.FailStage(stages.BUILD_READY, None, message)
  elif builds and statuses == {_BUILD_SUCCESS_STATUS}:
    tracker.CompleteStage(stages.BUILD_READY, message)
  elif rev.conditions.IsReady():
    # The revision is serving, so it has been built.
    tracker.CompleteStage(stages.BUILD_READY, message)
  elif rev.conditions.IsFailed():
    # The revision failed before its build finished.
    tracker.FailStage(
        stages.BUILD_READY, None, rev.conditions.DescriptiveMessage()
    )
  elif builds:
    tracker.UpdateStage(stages.BUILD_READY, message)


def _BuildMessage(build):
  """Returns the build stage message for a container build.

  The Cloud Build log URL is only known once the build has been scheduled, so
  a build that was just created has none yet.

  Args:
    build: BuildStatus message of a container.

  Returns:
    str, the message, or None if there is nothing to say.
  """
  if build.status in _BUILD_FAILURE_STATUSES:
    failed = 'Container build failed'
    if build.cloudBuildLogUrl:
      failed += ' and logs are available at [ {} ]'.format(
          build.cloudBuildLogUrl
      )
    return ' '.join(filter(None, [failed + '.', build.message]))
  if build.cloudBuildLogUrl:
    return 'Logs are available at [ {} ].'.format(build.cloudBuildLogUrl)
  return None
