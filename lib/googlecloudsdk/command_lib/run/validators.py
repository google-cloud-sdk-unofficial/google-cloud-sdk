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
"""Functions for validating flags and configurations for Cloud Run commands."""

import re
from typing import Any, Mapping

from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions as c_exceptions
from googlecloudsdk.command_lib.run import exceptions
from googlecloudsdk.command_lib.run import flags
from googlecloudsdk.command_lib.run import local_build
from googlecloudsdk.core import log
from googlecloudsdk.core.console import console_io

_IMAGE_URI_REGEX = (
    r'(?P<region>[\w-]+)-docker\.pkg\.dev/(?P<project_id>[\w-]+)/'
    r'(?P<repo_name>[\w-]+)/(?P<service_name>[\w-]+)(?:/(.+))?$'
)

# Matches the name of a static runtime base image, such as `static24`.
_STATIC_BASE_IMAGE_NAME_REGEX = re.compile(r'^static\d+$')


def _IsIngressContainer(container):
  """Returns True if the container is an ingress container."""
  return container.IsSpecified('port') or container.IsSpecified('use_http2')


def ValidateIngressContainer(containers):
  if len(containers) > 1:
    ingress_containers = [
        c for c in containers.values() if _IsIngressContainer(c)
    ]
    if len(ingress_containers) != 1:
      raise c_exceptions.InvalidArgumentException(
          '--container',
          'Exactly one container must specify --port or --use-http2',
      )


def ValidateContainerLimit(containers):
  if len(containers) > 10:
    raise c_exceptions.InvalidArgumentException(
        '--container', 'Services may include at most 10 containers'
    )


def ValidateNoAutomaticUpdatesForContainers(
    deploy_from_source, containers, release_track
):
  for name, container in containers.items():
    if container.IsSpecified('automatic_updates'):
      is_not_source = name not in deploy_from_source
      is_no_build = release_track != base.ReleaseTrack.GA and getattr(
          container, 'no_build', False
      )
      if is_not_source or is_no_build:
        raise c_exceptions.InvalidArgumentException(
            '--automatic-updates',
            '--automatic-updates can only be specified in the container that'
            ' builds from source.',
        )


def ValidateBaseImageFlags(source_containers: Mapping[str, Any]) -> None:
  """Validates base image flag combinations for unified build containers.

  `--base-image=automatic` needs a source build to detect the runtime in, and
  `--clear-base-image` leaves nothing to enroll in automatic updates.

  Args:
    source_containers: The map of source container name to container object.

  Raises:
    InvalidArgumentException: If the flags contradict each other.
  """
  for container in source_containers.values():
    base_image = getattr(container, 'base_image', None)
    automatic_updates = getattr(container, 'automatic_updates', None)
    is_automatic = bool(base_image) and base_image.lower() == 'automatic'
    if is_automatic and not IsSourceBuild(container):
      raise c_exceptions.InvalidArgumentException(
          '--base-image',
          '--base-image=automatic cannot be used with --no-build or'
          ' --local-build.',
      )
    if getattr(container, 'clear_base_image', False) and automatic_updates:
      raise c_exceptions.InvalidArgumentException(
          '--clear-base-image',
          '--clear-base-image cannot be combined with --automatic-updates. Use'
          ' --base-image=automatic --automatic-updates to enable automatic'
          ' runtime detection instead.',
      )


def ValidateImplicitSourceContainers(
    source_containers: Mapping[str, Any],
) -> None:
  """Validates containers implicitly using source."""
  # allows at most one container that implicitly uses source
  containers_has_no_source_or_image = [
      name
      for name, container in source_containers.items()
      if not flags.FlagIsExplicitlySet(container, 'source')
  ]
  if len(containers_has_no_source_or_image) > 1:
    raise exceptions.RequiredImageArgumentException(
        containers_has_no_source_or_image
    )

  # helper to prompt for source if not provided.
  for name, container in source_containers.items():
    if not flags.FlagIsExplicitlySet(container, 'source'):
      if console_io.CanPrompt():
        container.source = flags.PromptForDefaultSource(name)
      else:
        if name:
          message = (
              'Container {} requires a container image to deploy (e.g.'
              ' `gcr.io/cloudrun/hello:latest`) if no build source is'
              ' provided.'.format(name)
          )
        else:
          message = (
              'Requires a container image to deploy (e.g.'
              ' `gcr.io/cloudrun/hello:latest`) if no build source is'
              ' provided.'
          )
        raise c_exceptions.RequiredArgumentException(
            '--image',
            message,
        )

  # ensure no_build and local_build are not used together.
  for container in source_containers.values():
    if getattr(container, 'no_build', False) and getattr(
        container, 'local_build', False
    ):
      raise c_exceptions.ConflictingArgumentsException(
          '--no-build', '--local-build'
      )


def ValidateUnifiedBuildContainers(
    deploy_from_source, containers, enable_unified_build
):
  if not enable_unified_build:
    return
  if len(containers) > 1:
    for _, container in deploy_from_source.items():
      if IsSourceBuild(container) and not _IsIngressContainer(container):
        raise c_exceptions.InvalidArgumentException(
            '--container',
            'Building sidecars from source is currently not supported when'
            ' using unified build.',
        )


def ValidateNoBuildFromSource(
    source_containers: Mapping[str, Any],
    release_track: base.ReleaseTrack,
) -> None:
  """Extra validation for Zip deployments.

  This is a no-op for if the --no-build flag is not set.

  Args:
    source_containers: The map of source container name to container object.
    release_track: The release track of the command.
  """
  for _, container_args in source_containers.items():
    if not IsNoBuildFromSource(release_track, container_args):
      continue

    if not getattr(container_args, 'base_image', None):
      raise c_exceptions.InvalidArgumentException(
          '--no-build',
          'Source deployment must specify --base-image when skipping Cloud'
          ' Build.',
      )
    if (
        container_args.IsSpecified('image')
        and getattr(container_args, 'image') != 'scratch'
    ):
      raise c_exceptions.InvalidArgumentException(
          '--image',
          'Source deployment --image must be set to "scratch" when skipping'
          'Cloud Build.',
      )


def IsNoBuildFromSource(release_track, container_args):
  """Checks if this is a source deployment that should skip the Cloud Build step."""
  if release_track == base.ReleaseTrack.GA:
    return False

  # Read the attribute instead of IsSpecified:
  # ApplyStaticBaseImageNoBuildDefault turns no_build on for static base images
  # without the flag being passed.
  return bool(getattr(container_args, 'no_build', False))


def IsStaticBaseImage(base_image: str | None) -> bool:
  """Checks if the base image is a static runtime, such as `static24`.

  Args:
    base_image: The --base-image value: a runtime alias (`static24`) or a full
      image path whose last segment is the runtime name, optionally followed by
      a tag or digest.

  Returns:
    True if the base image is a static runtime.
  """
  if not base_image:
    return False
  name = base_image.rsplit('/', 1)[-1]
  name = name.split('@', 1)[0].split(':', 1)[0]
  return bool(_STATIC_BASE_IMAGE_NAME_REGEX.match(name))


def ApplyStaticBaseImageNoBuildDefault(
    source_containers: Mapping[str, Any],
    release_track: base.ReleaseTrack,
) -> None:
  """Makes source deployments on a static base image skip Cloud Build.

  Static runtimes serve the source files as they are, so there is nothing to
  build. A source container that passes --base-image with a static runtime is
  treated as if --no-build was passed. Alpha only.

  Must be called after ValidateImplicitSourceContainers, which resolves the
  implicit source, and before anything reads the container's no_build value.

  Args:
    source_containers: The map of source container name to container object.
    release_track: The release track of the command.
  """
  if release_track != base.ReleaseTrack.ALPHA:
    return

  for container_args in source_containers.values():
    if not getattr(container_args, 'source', None):
      continue
    if getattr(container_args, 'no_build', False) or getattr(
        container_args, 'local_build', False
    ):
      continue
    base_image = getattr(container_args, 'base_image', None)
    if not IsStaticBaseImage(base_image):
      continue
    container_args.no_build = True
    log.status.Print(
        'Static base image [{}] deploys the source without a build. Skipping'
        ' build.'.format(base_image)
    )


def IsLocalBuildFromSource(release_track, container_args):
  """Checks if this is a source deployment that should use local build."""
  if release_track != base.ReleaseTrack.ALPHA:
    return False

  return container_args.IsSpecified('local_build')


def IsSourceBuild(container_args: Any) -> bool:
  """Checks if the container is a source deployment that requires a build.

  Must be called after ValidateImplicitSourceContainers: when neither --image
  nor --source is given, that validator prompts for the source and assigns it
  to `container_args.source`. Reading the attribute (instead of IsSpecified)
  is what lets this pick up the prompted value; before the prompt an implicit
  source container still has `source=None` and would read as an image deploy.

  Args:
    container_args: command line arguments for the container.

  Returns:
    True for legacy and unified source builds, False for image deploys and for
    source deploys using --no-build or --local-build.
  """
  return (
      bool(getattr(container_args, 'source', None))
      and not getattr(container_args, 'no_build', False)
      and not getattr(container_args, 'local_build', False)
  )


def GetValidLocalBuildSourceContainer(release_track, build_from_source):
  """Checks if this is a local build source deployment."""
  if release_track != base.ReleaseTrack.ALPHA:
    return None
  if not build_from_source:
    return None
  local_build_containers = [
      container
      for container in build_from_source.values()
      if flags.FlagIsExplicitlySet(container, 'local_build')
  ]

  if len(local_build_containers) > 1:
    raise c_exceptions.InvalidArgumentException(
        '--local-build',
        'At most one container can be built locally.',
    )

  if local_build_containers:
    if (
        local_build_containers[0].IsSpecified('image')
        and getattr(local_build_containers[0], 'image') != 'scratch'
    ):
      raise c_exceptions.InvalidArgumentException(
          '--image',
          'Source deployment --image must be set to "scratch" when skipping'
          'Cloud Build.',
      )
    local_build.ValidateLocalBuildSource(local_build_containers[0].source)
    return local_build_containers[0]

  return None


def ValidateServiceNameFromImage(image_uri, service_id):
  """Checks the service extracted from the image uri matches the service id."""
  match = re.match(_IMAGE_URI_REGEX, image_uri)
  if (
      match
      and match.group('service_name')
      and match.group('service_name') != service_id
  ):
    raise c_exceptions.InvalidArgumentException(
        '--image',
        'The service name found in the Artifact Registry repository path, '
        f'{image_uri}, does not match the service name, {service_id}.',
    )


def ValidateCmekSource(source: str) -> None:
  """Checks that a CMEK deployment source is a pre-configured GCS object.

  Args:
    source: The source location, either a local path or a `gs://` URL.

  Raises:
    exceptions.ArgumentError: If the source is not a `gs://` URL.
  """
  if not (isinstance(source, str) and source.startswith('gs://')):
    raise exceptions.ArgumentError(
        f'Invalid source location: {source}.'
        ' Deployments encrypted with a customer-managed encryption key (CMEK)'
        ' expect the source to be passed in a pre-configured Cloud Storage'
        ' bucket. See'
        ' https://cloud.google.com/run/docs/securing/using-cmek#source-deploy'
        ' for more details.'
    )
