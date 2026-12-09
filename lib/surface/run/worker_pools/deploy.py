# -*- coding: utf-8 -*- #
# Copyright 2024 Google LLC. All Rights Reserved.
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
"""Deploy a container to Cloud Run that will handle workloads that are not ingress based."""

from collections.abc import Mapping
import enum
import os.path
from typing import Any

from googlecloudsdk.api_lib.run import api_enabler
from googlecloudsdk.api_lib.run import run_util
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions as c_exceptions
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.artifacts import docker_util
from googlecloudsdk.command_lib.run import artifact_registry
from googlecloudsdk.command_lib.run import connection_context
from googlecloudsdk.command_lib.run import container_parser
from googlecloudsdk.command_lib.run import exceptions
from googlecloudsdk.command_lib.run import flags
from googlecloudsdk.command_lib.run import messages_util
from googlecloudsdk.command_lib.run import pretty_print
from googlecloudsdk.command_lib.run import resource_args
from googlecloudsdk.command_lib.run import resource_name_conversion
from googlecloudsdk.command_lib.run import stages
from googlecloudsdk.command_lib.run import validators
from googlecloudsdk.command_lib.run.sourcedeploys import source_container_context
from googlecloudsdk.command_lib.run.v2 import config_changes as config_changes_mod
from googlecloudsdk.command_lib.run.v2 import flags_parser
from googlecloudsdk.command_lib.run.v2 import worker_pools_operations
from googlecloudsdk.command_lib.util.concepts import concept_parsers
from googlecloudsdk.command_lib.util.concepts import presentation_specs
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources
from googlecloudsdk.core.console import progress_tracker

# A no-build container has no image of its own: it runs the base image with
# the uploaded source mounted, so the image field is set to this sentinel.
_NO_BUILD_IMAGE = 'scratch'


class BuildType(enum.Enum):
  DOCKERFILE = 'Dockerfile'
  BUILDPACKS = 'Buildpacks'


def ContainerArgGroup(release_track=base.ReleaseTrack.GA):
  """Returns an argument group with all container deploy args."""

  help_text = """
Container Flags

  The following flags apply to the container.
"""
  group = base.ArgumentGroup(help=help_text)
  group.AddArgument(flags.SourceAndImageFlags())
  group.AddArgument(flags.MutexEnvVarsFlags(release_track=release_track))
  group.AddArgument(flags.MemoryFlag())
  group.AddArgument(flags.CpuFlag(allow_fractional_cpu=False))
  group.AddArgument(flags.ArgsFlag())
  group.AddArgument(flags.WorkdirFlag())
  group.AddArgument(flags_parser.SecretsFlags())
  group.AddArgument(flags.DependsOnFlag())
  group.AddArgument(flags.CommandFlag())
  group.AddArgument(flags.AddVolumeMountFlag())
  group.AddArgument(flags.RemoveVolumeMountFlag())
  group.AddArgument(flags.ClearVolumeMountsFlag())
  group.AddArgument(flags.GpuFlag())
  if release_track != base.ReleaseTrack.GA:
    group.AddArgument(flags.SandboxLauncherFlag())
  if release_track == base.ReleaseTrack.ALPHA:
    group.AddArgument(flags.NoBuildArg())
    group.AddArgument(flags.BaseImageArg())

  return group


@base.UniverseCompatible
@base.ReleaseTracks(base.ReleaseTrack.GA)
@base.RegionalEndpointsSupported
class Deploy(base.Command):
  """Create or update a Cloud Run worker-pool."""

  detailed_help = {
      'DESCRIPTION': (
          """\
          Creates or updates a Cloud Run worker-pool.
          """
      ),
      'EXAMPLES': (
          """\
          To deploy a container to the worker-pool `my-backend` on Cloud Run:

              $ {command} my-backend --image=us-docker.pkg.dev/project/image

          You may also omit the worker-pool name. Then a prompt will be displayed
          with a suggested default value:

              $ {command} --image=us-docker.pkg.dev/project/image
          """
      ),
  }

  @classmethod
  def CommonArgs(cls, parser):
    flags.AddBinAuthzPolicyFlags(parser)
    flags.AddBinAuthzBreakglassFlag(parser)
    flags_parser.AddCloudSQLFlags(parser)
    flags.AddCmekKeyFlag(parser)
    flags.AddCmekKeyRevocationActionTypeFlag(parser)
    flags.AddDescriptionFlag(parser)
    flags.AddEgressSettingsFlag(parser)
    flags.AddEncryptionKeyShutdownHoursFlag(parser)
    flags.AddRevisionSuffixArg(parser)
    flags.AddRuntimeFlag(parser)
    flags.AddVolumesFlags(parser, cls.ReleaseTrack())
    flags.AddWorkerPoolScalingFlag(parser, release_track=cls.ReleaseTrack())
    flags.AddInstancesFlag(parser)
    flags.AddVpcNetworkGroupFlagsForUpdate(parser, resource_kind='worker')
    flags.AddVpcConnectorArgs(parser)
    flags.RemoveContainersFlag().AddToParser(parser)
    flags.AddAsyncFlag(parser)
    flags.AddLabelsFlags(parser)
    flags.AddGeneralAnnotationFlags(parser)
    flags.AddServiceAccountFlag(parser)
    flags.AddClientNameAndVersionFlags(parser)
    flags.AddNoPromoteFlag(parser)
    flags.AddGpuTypeFlag(parser)
    flags.GpuZonalRedundancyFlag(parser)
    if cls.ReleaseTrack() != base.ReleaseTrack.GA:
      flags.AddDryRunFlag(parser)
    worker_pool_presentation = presentation_specs.ResourcePresentationSpec(
        'WORKER_POOL',
        resource_args.GetV2WorkerPoolResourceSpec(prompt=True),
        'WorkerPool to deploy to.',
        required=True,
        prefixes=False,
    )
    concept_parsers.ConceptParser([worker_pool_presentation]).AddToParser(
        parser
    )
    # No output by default, can be overridden by --format
    parser.display_info.AddFormat('none')

  @classmethod
  def Args(cls, parser) -> None:
    cls.CommonArgs(parser)
    container_args = ContainerArgGroup(cls.ReleaseTrack())
    container_parser.AddContainerFlags(
        parser, container_args, cls.ReleaseTrack()
    )

  def _GetBaseChanges(self, args):
    """Returns the worker pool config changes with some default settings."""
    changes = flags_parser.GetWorkerPoolConfigurationChanges(
        args, self.ReleaseTrack()
    )
    changes.insert(
        0,
        config_changes_mod.BinaryAuthorizationChange(
            breakglass_justification=None
        ),
    )
    changes.append(config_changes_mod.SetLaunchStageChange(self.ReleaseTrack()))
    return changes

  def _ValidateAndGetContainers(
      self, args: parser_extensions.Namespace
  ) -> dict[str, parser_extensions.Namespace]:
    if flags.FlagIsExplicitlySet(args, 'containers'):
      containers = args.containers
    else:
      containers = {'': args}

    if len(containers) > 10:
      raise c_exceptions.InvalidArgumentException(
          '--container', 'Worker pools may include at most 10 containers'
      )
    return containers

  def _ValidateAndGetSourceContainers(
      self, containers: dict[str, parser_extensions.Namespace]
  ) -> tuple[
      dict[str, parser_extensions.Namespace],
      dict[str, parser_extensions.Namespace],
  ]:
    """Validates source containers and groups them by build mode.

    Args:
      containers: map of container name to container args from the CLI input.

    Returns:
      A (legacy_build_containers, no_build_containers) tuple mapping container
      name to container args for legacy SubmitBuild and --no-build source
      containers.
    """
    # Containers without --image are deployed from source: --no-build sources
    # are uploaded as-is, and all other sources are built by Cloud Build.
    source_containers = {
        name: container
        for name, container in containers.items()
        if not container.IsSpecified('image')
    }

    validators.ValidateImplicitSourceContainers(source_containers)

    no_build_containers = {}
    legacy_build_containers = {}
    for name, container in source_containers.items():
      if getattr(container, 'no_build', False):
        no_build_containers[name] = container
      else:
        legacy_build_containers[name] = container

    validators.ValidateNoBuildFromSource(
        no_build_containers, self.ReleaseTrack()
    )

    # Any number of --no-build containers may be deployed together, but a
    # legacy SubmitBuild container cannot be combined with another source
    # container.
    if len(legacy_build_containers) > 1 or (
        legacy_build_containers and no_build_containers
    ):
      raise c_exceptions.InvalidArgumentException(
          '--source',
          'A Cloud Build source (--source without --no-build) must be the only'
          ' source; combining it with other --source containers is not'
          ' supported.',
      )

    for container in legacy_build_containers.values():
      # Currently, worker pool Cloud Build deployments do not pass --base-image
      # to SubmitBuild, so --base-image is only supported with --no-build or
      # prebuilt images.
      if getattr(container, 'base_image', None):
        raise c_exceptions.InvalidArgumentException(
            '--base-image',
            'Base image is not supported for worker pools built from source',
        )
    return legacy_build_containers, no_build_containers

  def _GetRequiredApis(self):
    if self.ReleaseTrack() == base.ReleaseTrack.GA:
      return [api_enabler.get_run_api()]
    return []

  def _PrepareLegacyBuildContext(
      self,
      args: parser_extensions.Namespace,
      legacy_build_containers: dict[str, parser_extensions.Namespace],
      skip_activation_prompt: bool,
      worker_pool_ref: resources.Resource,
  ) -> tuple[source_container_context.LegacyBuildSourceContainerContext, str]:
    # Only one container can be deployed from source
    name, container_args = next(iter(legacy_build_containers.items()))
    pack = None
    build_type = None
    repo_to_create = None
    source = container_args.source

    ar_repo = docker_util.DockerRepo(
        project_id=properties.VALUES.core.project.Get(required=True),
        location_id=artifact_registry.RepoRegion(args),
        repo_id='cloud-run-source-deploy',
    )
    if artifact_registry.ShouldCreateRepository(
        ar_repo, skip_activation_prompt=skip_activation_prompt
    ):
      repo_to_create = ar_repo
    # The image is built with latest tag. After build, the image digest
    # from the build result will be added to the image of the worker pool spec.
    container_args.image = '{repo}/{worker_pool}'.format(
        repo=ar_repo.GetDockerString(),
        worker_pool=worker_pool_ref.workerPoolsId,
    )
    docker_file = source + '/Dockerfile'
    if os.path.exists(docker_file):
      build_type = BuildType.DOCKERFILE
    else:
      pack = _CreateBuildPack(container_args, self.ReleaseTrack())
      build_type = BuildType.BUILDPACKS
    image = None if pack else container_args.image

    operation_message = (
        'Building using {build_type} and deploying container to'
    ).format(build_type=build_type.value)

    legacy_build_context = (
        source_container_context.LegacyBuildSourceContainerContext(
            build_image=image,
            build_pack=pack,
            build_source=source,
            repo_to_create=repo_to_create,
            deploy_from_source_container_name=name or None,
        )
    )

    return (
        legacy_build_context,
        operation_message,
    )

  def Run(self, args: parser_extensions.Namespace):
    """Deploy a WorkerPool container to Cloud Run."""
    containers = self._ValidateAndGetContainers(args)
    legacy_build_containers, no_build_containers = (
        self._ValidateAndGetSourceContainers(containers)
    )

    worker_pool_ref = args.CONCEPTS.worker_pool.Parse()
    flags.ValidateResource(worker_pool_ref)

    required_apis = self._GetRequiredApis()
    if legacy_build_containers:
      required_apis.append('artifactregistry.googleapis.com')
      required_apis.append('cloudbuild.googleapis.com')
    skip_activation_prompt = False
    if required_apis:
      skip_activation_prompt = api_enabler.check_and_enable_apis(
          properties.VALUES.core.project.Get(), required_apis
      )
    # Obtaining the connection context prompts the user to select a region if
    # one hasn't been provided. We want to do this prior to preparing a source
    # deploy so that we can use that region for the Artifact Registry repo.
    conn_context = connection_context.GetConnectionContext(
        args,
        flags.Product.RUN,
        self.ReleaseTrack(),
    )

    with run_util.GetGapicClientInstance(
        region=worker_pool_ref.locationsId
    ) as run_client:
      worker_pools_client = worker_pools_operations.WorkerPoolsOperations(
          run_client
      )
      # pre-fetch the worker pool in case it already exists.
      worker_pool = worker_pools_client.GetWorkerPool(worker_pool_ref)
      messages_util.MaybeLogDefaultGpuTypeMessageForV2Resource(
          args, worker_pool
      )

      source_container_contexts = [
          source_container_context.SourceContainerContext(
              name=name or None,
              base_image=getattr(container, 'base_image', None),
              source=container.source,
          )
          for name, container in no_build_containers.items()
      ]
      legacy_build_context = None
      operation_message = 'Deploying container to'
      if legacy_build_containers:
        (
            legacy_build_context,
            operation_message,
        ) = self._PrepareLegacyBuildContext(
            args,
            legacy_build_containers,
            skip_activation_prompt,
            worker_pool_ref,
        )
      elif source_container_contexts:
        operation_message = 'Deploying sources to'
      pretty_print.Info(
          messages_util.GetStartDeployMessage(
              conn_context,
              worker_pool_ref,
              operation_message,
              resource_kind_lower='worker pool',
          )
      )

      # A --no-build source runs on its base image, so the container image is
      # only a placeholder.
      for container_args in no_build_containers.values():
        container_args.image = _NO_BUILD_IMAGE
      # The base image changes must follow the deployment type switch changes,
      # because ClearSourceCodeChange also clears base_image_uri.
      config_changes = _GetDeploymentTypeSwitchChanges(containers)
      config_changes.extend(_GetBaseImageChanges(containers))

      config_changes.extend(self._GetBaseChanges(args))
      dry_run = getattr(args, 'dry_run', False)
      header = 'Deploying'
      if worker_pool is None:
        header += ' new worker pool'
      header += '...'
      if dry_run:
        header = 'Validating...'

      include_legacy_build = bool(legacy_build_containers) and not dry_run
      include_create_repo = bool(
          legacy_build_context
          and legacy_build_context.repo_to_create
          and not dry_run
      )
      include_upload_source = include_legacy_build or bool(
          source_container_contexts
      )

      with progress_tracker.StagedProgressTracker(
          header,
          stages.WorkerPoolStages(
              include_build=include_legacy_build,
              include_create_repo=include_create_repo,
              include_upload_source=include_upload_source,
          ),
          failure_message='Deployment failed',
          suppress_output=args.async_ or dry_run,
      ) as tracker:
        # TODO: b/432102851 - Add retry logic with zonal redundancy off.
        kwargs = {}
        if dry_run:
          kwargs['dry_run'] = True
        response = worker_pools_client.ReleaseWorkerPool(
            worker_pool_ref,
            config_changes,
            self.ReleaseTrack(),
            tracker=tracker,
            prefetch=worker_pool,
            source_container_contexts=source_container_contexts,
            legacy_build_context=legacy_build_context,
            skip_activation_prompt=skip_activation_prompt,
            force_new_revision=True,
            kms_key=args.key,
            **kwargs
        )
        if not response:
          raise exceptions.ArgumentError(
              'Cannot deploy worker pool [{}]'.format(
                  worker_pool_ref.workerPoolsId
              )
          )

      if dry_run:
        worker_pools_operations.WaitForOperation(response)
        pretty_print.Success(
            'Worker pool [{}] has been validated.'.format(
                worker_pool_ref.workerPoolsId
            )
        )
      elif args.async_:
        pretty_print.Success(
            'Worker pool [{{bold}}{worker_pool}{{reset}}] is being deployed '
            'asynchronously.'.format(worker_pool=worker_pool_ref.workerPoolsId)
        )
      else:
        worker_pools_operations.WaitForOperation(response)
        worker_pool_name = worker_pool_ref.workerPoolsId
        revision_name = None
        if response.metadata and response.metadata.latest_created_revision:
          revision_name = resource_name_conversion.GetNameFromFullChildName(
              response.metadata.latest_created_revision
          )
        pretty_print.Success(
            messages_util.GetSuccessMessageForSynchronousWorkerPoolDeploy(
                worker_pool_name,
                self.ReleaseTrack(),
                args.CONCEPTS.worker_pool.Parse().locationsId,
                revision_name,
            )
        )


def _CreateBuildPack(container, release_track=base.ReleaseTrack.GA):
  """A helper method to cofigure buildpack."""
  pack = [{'image': container.image}]
  if release_track != base.ReleaseTrack.GA:
    command_arg = getattr(container, 'command', None)
    if command_arg is not None:
      command = ' '.join(command_arg)
      pack[0].update(
          {'envs': ['GOOGLE_ENTRYPOINT="{command}"'.format(command=command)]}
      )
  return pack


def _GetDeploymentTypeSwitchChanges(
    containers: Mapping[str, Any],
) -> list[config_changes_mod.ContainerConfigChanger]:
  """Returns changes that clear fields left by a previous deployment type.

  Expects containers validated by _ValidateAndGetSourceContainers, so each one
  is deployed from --image, a legacy SubmitBuild source, or a --no-build
  source.

  ClearSourceCodeChange also clears base_image_uri, so apply these changes
  before _GetBaseImageChanges.

  Args:
    containers: map of container name to container args from the CLI input.

  Returns:
    A list of config changes that clear source fields on --image and legacy
    SubmitBuild containers.
  """
  return [
      config_changes_mod.ClearSourceCodeChange(
          container_name=name or None,
          non_ingress_type=True,
      )
      for name, container_args in containers.items()
      if not getattr(container_args, 'no_build', False)
  ]


def _GetBaseImageChanges(
    containers: Mapping[str, Any],
) -> list[config_changes_mod.BaseImageUriChange]:
  """Returns base_image_uri config changes for containers.

  Args:
    containers: map of container name to container args from the CLI input.

  Returns:
    A list of config changes setting or clearing base image URI.
  """
  changes = []
  for name, container_args in containers.items():
    if getattr(container_args, 'clear_base_image', False):
      changes.append(
          config_changes_mod.BaseImageUriChange(
              '',
              container_name=name or None,
              non_ingress_type=True,
          )
      )
    elif flags.FlagIsExplicitlySet(container_args, 'base_image'):
      changes.append(
          config_changes_mod.BaseImageUriChange(
              container_args.base_image,
              container_name=name or None,
              non_ingress_type=True,
          )
      )
  return changes


@base.ReleaseTracks(base.ReleaseTrack.BETA)
class BetaDeploy(Deploy):
  """Create or update a Cloud Run worker-pool."""

  @classmethod
  def Args(cls, parser) -> None:
    cls.CommonArgs(parser)
    flags.AddWorkerPoolCpuUtilizationFlag(parser)
    flags.AddWorkerPoolClearCpuUtilizationFlag(parser)
    flags.AddWorkerPoolMinInstancesFlag(parser)
    flags.AddWorkerPoolMaxInstancesFlag(parser)
    container_args = ContainerArgGroup(cls.ReleaseTrack())
    container_parser.AddContainerFlags(
        parser, container_args, cls.ReleaseTrack()
    )


BetaDeploy.__doc__ = Deploy.__doc__


@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class AlphaDeploy(BetaDeploy):
  """Create or update a Cloud Run worker-pool."""

  @classmethod
  def Args(cls, parser) -> None:
    super(AlphaDeploy, cls).Args(parser)
    flags.AddGracePeriodFlag(parser, object_to_shutdown='worker pool instances')
    # Worker Pool flag
    flags.AddWorkerPoolAddPubsubSubscriptionFlag(parser)
    flags.AddWorkerPoolRemovePubsubSubscriptionFlag(parser)
    flags.AddWorkerPoolClearPubsubSubscriptionsFlag(parser)
    flags.AddSshFlag(parser, hidden=True)


AlphaDeploy.__doc__ = Deploy.__doc__
