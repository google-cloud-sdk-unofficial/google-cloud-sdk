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
"""Utilities for gcloud dataproc serverless-runtime-profiles commands."""

from collections.abc import Mapping, Sequence

from apitools.base.py import encoding
from googlecloudsdk.api_lib.dataproc import dataproc as dp
from googlecloudsdk.api_lib.dataproc import exceptions
from googlecloudsdk.api_lib.dataproc import util as dataproc_util
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import parser_arguments
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.util.args import labels_util
from googlecloudsdk.core import log
from googlecloudsdk.core import resources
from googlecloudsdk.generated_clients.apis.dataproc.v2 import dataproc_v2_messages


_DISPLAY_NAME_HELP = (
    'Human-readable display name for the serverless runtime profile.'
)

_DESCRIPTION_HELP = (
    'Human-readable description of the serverless runtime profile.'
)

_VERSION_HELP = 'Serverless runtime version (for example, `2.2`).'

_ENVIRONMENT_HELP = (
    'ID or full resource name of a Managed Service for Apache Spark '
    'environment '
    '(`projects/PROJECT/locations/LOCATION/environments/ENVIRONMENT`) to '
    'execute the serverless runtime with.'
)

_BASE_ENVIRONMENT_VERSION_HELP = (
    'Predefined base environment version to execute the serverless runtime '
    'with (for example, `1.0` or `2.0`), without a custom environment '
    'resource.'
)

_PROPERTIES_HELP = 'Serverless execution configuration properties.'

_SERVICE_ACCOUNT_HELP = (
    'IAM service account to use for serverless compute execution. Specify '
    'either a service account email '
    '(`ACCOUNT@PROJECT.iam.gserviceaccount.com`) or full resource name '
    '(`projects/PROJECT/serviceAccounts/EMAIL`).'
)

_SUBNETWORK_HELP = (
    'VPC subnetwork in which serverless compute workloads run. Must be in the '
    'same region as the serverless runtime profile. Specify either a '
    'subnetwork ID (for example, `my-subnetwork`), which resolves in the '
    'project and region of the profile, or a full resource name '
    '(`projects/PROJECT/regions/REGION/subnetworks/SUBNETWORK`) or Compute '
    'Engine subnetwork URI.'
)

_NETWORK_TAGS_HELP = (
    'Compute Engine network tags to attach to serverless compute VM instances '
    'for applying firewall rules and network routing.'
)

_KMS_KEY_HELP = (
    'Customer-Managed Encryption Key (CMEK) used to encrypt disks '
    '(`projects/PROJECT/locations/LOCATION/keyRings/KEY_RING/cryptoKeys/'
    'CRYPTO_KEY`).'
)

_CONTAINER_IMAGE_HELP = (
    'Custom Artifact Registry container image for the serverless runtime '
    'environment (for example, '
    '`us-west1-docker.pkg.dev/my-project/my-repo/spark-custom:latest`).'
)

_RESOURCE_MANAGER_TAGS_HELP = (
    'Resource Manager tags to associate with the serverless runtime profile, '
    'in numeric (`tagKeys/TAG_KEY_ID=tagValues/TAG_VALUE_ID`) or namespaced '
    '(`ORG_OR_PROJECT_ID/TAG_KEY_SHORT_NAME=TAG_VALUE_SHORT_NAME`) format.'
)

_ETAG_HELP = (
    'Current etag of the serverless runtime profile. If specified, the request '
    'is performed only if the etag matches the current etag of the serverless '
    'runtime profile, avoiding race conditions with concurrent updates.'
)


def AddEtagFlag(parser: parser_arguments.ArgumentInterceptor) -> None:
  """Adds the `--etag` flag to the given parser.

  Args:
    parser: The argparse parser to add the flag to.
  """
  parser.add_argument(
      '--etag',
      help=_ETAG_HELP,
  )


def ResolveEnvironmentName(
    environment: str | None, profile_ref: resources.Resource
) -> str | None:
  """Resolves a short environment ID or returns a full resource name.

  Args:
    environment: An environment ID or full resource name, or None.
    profile_ref: The resource reference of the serverless runtime profile being
      created or updated. Its project and location are used to expand a short
      ID.

  Returns:
    The full resource name of the environment, or None if `environment` is
    empty.
  """
  if not environment:
    return None
  if environment.startswith('projects/'):
    return environment
  return resources.REGISTRY.Parse(
      environment,
      params={
          'projectsId': profile_ref.projectsId,
          'locationsId': profile_ref.locationsId,
      },
      collection='dataproc.projects.locations.environments',
      api_version=profile_ref.GetCollectionInfo().api_version,
  ).RelativeName()


def AddCreateServerlessRuntimeProfileFlags(
    parser: parser_arguments.ArgumentInterceptor,
) -> None:
  """Adds flags for `serverless-runtime-profiles create`.

  Args:
    parser: The argparse parser to add the flags to.
  """
  parser.add_argument(
      '--display-name',
      help=_DISPLAY_NAME_HELP,
  )
  parser.add_argument(
      '--description',
      help=_DESCRIPTION_HELP,
  )
  config_group = parser.add_group(
      required=True,
      help='Serverless runtime compute configuration.',
  )
  config_group.add_argument(
      '--version',
      help=_VERSION_HELP,
  )
  environment_group = config_group.add_mutually_exclusive_group()
  environment_group.add_argument(
      '--environment',
      help=_ENVIRONMENT_HELP,
  )
  environment_group.add_argument(
      '--base-environment-version',
      help=_BASE_ENVIRONMENT_VERSION_HELP,
  )
  config_group.add_argument(
      '--properties',
      type=arg_parsers.ArgDict(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='PROPERTY=VALUE',
      help=_PROPERTIES_HELP,
  )
  config_group.add_argument(
      '--service-account',
      help=_SERVICE_ACCOUNT_HELP,
  )
  config_group.add_argument(
      '--subnetwork',
      help=_SUBNETWORK_HELP,
  )
  config_group.add_argument(
      '--network-tags',
      type=arg_parsers.ArgList(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='TAG',
      help=_NETWORK_TAGS_HELP,
  )
  config_group.add_argument(
      '--kms-key',
      help=_KMS_KEY_HELP,
  )
  config_group.add_argument(
      '--container-image',
      help=_CONTAINER_IMAGE_HELP,
  )
  parser.add_argument(
      '--resource-manager-tags',
      type=arg_parsers.ArgDict(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='KEY=VALUE',
      help=_RESOURCE_MANAGER_TAGS_HELP,
  )
  labels_util.AddCreateLabelsFlags(parser)


def AddUpdateServerlessRuntimeProfileFlags(
    parser: parser_arguments.ArgumentInterceptor,
) -> None:
  """Adds flags for `serverless-runtime-profiles update`.

  Args:
    parser: The argparse parser to add the flags to.
  """
  display_name_group = parser.add_mutually_exclusive_group()
  display_name_group.add_argument(
      '--display-name',
      help=_DISPLAY_NAME_HELP,
  )
  display_name_group.add_argument(
      '--clear-display-name',
      action='store_true',
      help='Clear the display name from the profile.',
  )

  description_group = parser.add_mutually_exclusive_group()
  description_group.add_argument(
      '--description',
      help=_DESCRIPTION_HELP,
  )
  description_group.add_argument(
      '--clear-description',
      action='store_true',
      help='Clear the description from the profile.',
  )

  version_group = parser.add_mutually_exclusive_group()
  version_group.add_argument(
      '--version',
      help=_VERSION_HELP + ' The specified version replaces the existing one.',
  )
  version_group.add_argument(
      '--clear-version',
      action='store_true',
      help='Clear the serverless runtime version from the profile.',
  )

  environment_group = parser.add_mutually_exclusive_group()
  environment_group.add_argument(
      '--environment',
      help=(
          _ENVIRONMENT_HELP
          + ' Setting this clears any predefined `--base-environment-version`.'
      ),
  )
  environment_group.add_argument(
      '--base-environment-version',
      help=(
          _BASE_ENVIRONMENT_VERSION_HELP
          + ' Setting this clears any custom `--environment`.'
      ),
  )
  environment_group.add_argument(
      '--clear-environment',
      action='store_true',
      help='Clear the custom environment reference from the profile.',
  )
  environment_group.add_argument(
      '--clear-base-environment-version',
      action='store_true',
      help=(
          'Clear the predefined base environment version from the profile.'
      ),
  )

  properties_group = parser.add_mutually_exclusive_group()
  properties_group.add_argument(
      '--properties',
      type=arg_parsers.ArgDict(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='PROPERTY=VALUE',
      help=(
          _PROPERTIES_HELP
          + ' The specified properties replace the existing property map.'
      ),
  )
  properties_group.add_argument(
      '--clear-properties',
      action='store_true',
      help=(
          'Clear all serverless execution configuration properties from the '
          'profile.'
      ),
  )

  service_account_group = parser.add_mutually_exclusive_group()
  service_account_group.add_argument(
      '--service-account',
      help=(
          _SERVICE_ACCOUNT_HELP
          + ' The specified service account replaces the existing one.'
      ),
  )
  service_account_group.add_argument(
      '--clear-service-account',
      action='store_true',
      help='Clear the IAM service account from the profile.',
  )

  subnetwork_group = parser.add_mutually_exclusive_group()
  subnetwork_group.add_argument(
      '--subnetwork',
      help=(
          _SUBNETWORK_HELP
          + ' The specified subnetwork replaces the existing one.'
      ),
  )
  subnetwork_group.add_argument(
      '--clear-subnetwork',
      action='store_true',
      help='Clear the VPC subnetwork from the profile.',
  )

  network_tags_group = parser.add_mutually_exclusive_group()
  network_tags_group.add_argument(
      '--network-tags',
      type=arg_parsers.ArgList(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='TAG',
      help=(
          _NETWORK_TAGS_HELP
          + ' The specified tags replace the existing network tag list.'
      ),
  )
  network_tags_group.add_argument(
      '--clear-network-tags',
      action='store_true',
      help='Clear all Compute Engine network tags from the profile.',
  )

  kms_key_group = parser.add_mutually_exclusive_group()
  kms_key_group.add_argument(
      '--kms-key',
      help=_KMS_KEY_HELP + ' The specified key replaces the existing one.',
  )
  kms_key_group.add_argument(
      '--clear-kms-key',
      action='store_true',
      help='Clear the Customer-Managed Encryption Key (CMEK) from the profile.',
  )

  container_image_group = parser.add_mutually_exclusive_group()
  container_image_group.add_argument(
      '--container-image',
      help=(
          _CONTAINER_IMAGE_HELP
          + ' The specified container image replaces the existing one.'
      ),
  )
  container_image_group.add_argument(
      '--clear-container-image',
      action='store_true',
      help='Clear the custom container image from the profile.',
  )

  rm_tags_group = parser.add_mutually_exclusive_group()
  rm_tags_group.add_argument(
      '--resource-manager-tags',
      type=arg_parsers.ArgDict(min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='KEY=VALUE',
      help=(
          _RESOURCE_MANAGER_TAGS_HELP
          + ' The specified tags replace the existing Resource Manager tags.'
      ),
  )
  rm_tags_group.add_argument(
      '--clear-resource-manager-tags',
      action='store_true',
      help='Clear all Resource Manager tags from the profile.',
  )

  AddEtagFlag(parser)
  labels_util.AddUpdateLabelsFlags(parser)


def _GetOrCreateServerlessRuntimeConfig(
    dataproc: dp.Dataproc,
    profile: dataproc_v2_messages.ServerlessRuntimeProfile,
) -> dataproc_v2_messages.ServerlessRuntimeConfig:
  """Returns the profile's `config`, creating it if unset.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    profile: The serverless runtime profile being built.

  Returns:
    The `ServerlessRuntimeConfig` message set on the profile.
  """
  if profile.config is None:
    profile.config = dataproc.messages.ServerlessRuntimeConfig()
  return profile.config


def ValidateNonEmptyStringFlag(value: str | None, flag_name: str) -> str:
  """Validates that an explicitly specified string flag is non-blank.

  Args:
    value: The raw flag value.
    flag_name: The CLI flag name (for example, `--version`) for error reporting.

  Returns:
    The validated non-blank string value.

  Raises:
    exceptions.ArgumentError: If `value` is empty or contains only whitespace.
  """
  if not value or not value.strip():
    raise exceptions.ArgumentError(
        '`{0}` must not be empty.'.format(flag_name)
    )
  return value


def _ValidateProperties(properties_map: Mapping[str, str]) -> None:
  """Validates that all property keys in `--properties` are non-blank."""
  if any(not key or not key.strip() for key in properties_map):
    raise exceptions.ArgumentError('`--properties` keys must not be empty.')


def _ValidateNetworkTags(network_tags: Sequence[str]) -> list[str]:
  """Validates that all tags in `--network-tags` are non-blank."""
  if any(not tag or not tag.strip() for tag in network_tags):
    raise exceptions.ArgumentError('`--network-tags` values must not be empty.')
  return list(network_tags)


def _ValidateResourceManagerTags(tags_map: Mapping[str, str]) -> None:
  """Validates that all keys and values in `--resource-manager-tags` are set."""
  if any(
      not key or not key.strip() or not value or not value.strip()
      for key, value in tags_map.items()
  ):
    raise exceptions.ArgumentError(
        '`--resource-manager-tags` keys and values must not be empty.'
    )


def BuildServerlessRuntimeProfileForCreate(
    dataproc: dp.Dataproc,
    args: parser_extensions.Namespace,
    profile_ref: resources.Resource,
) -> dataproc_v2_messages.ServerlessRuntimeProfile:
  """Builds a ServerlessRuntimeProfile message from parsed create flags.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    args: The parsed arguments of `serverless-runtime-profiles create`.
    profile_ref: The resource reference of the profile to create.

  Returns:
    The serverless runtime profile to send in the create request.

  Raises:
    exceptions.ArgumentError: If a required string, list, or map flag value is
      empty.
  """
  messages = dataproc.messages
  profile = messages.ServerlessRuntimeProfile(name=profile_ref.RelativeName())

  if args.IsSpecified('display_name'):
    profile.displayName = args.display_name

  if args.IsSpecified('description'):
    profile.description = args.description

  if args.IsSpecified('version'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).version = (
        ValidateNonEmptyStringFlag(args.version, '--version')
    )

  if args.IsSpecified('environment'):
    env_value = ValidateNonEmptyStringFlag(args.environment, '--environment')
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).environment = (
        ResolveEnvironmentName(env_value, profile_ref)
    )
  elif args.IsSpecified('base_environment_version'):
    _GetOrCreateServerlessRuntimeConfig(
        dataproc, profile
    ).environmentVersion = ValidateNonEmptyStringFlag(
        args.base_environment_version, '--base-environment-version'
    )

  if args.IsSpecified('properties'):
    _ValidateProperties(args.properties)
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).properties = (
        encoding.DictToAdditionalPropertyMessage(
            args.properties,
            messages.ServerlessRuntimeConfig.PropertiesValue,
            sort_items=True,
        )
    )

  if args.IsSpecified('service_account'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).serviceAccount = (
        ValidateNonEmptyStringFlag(args.service_account, '--service-account')
    )

  if args.IsSpecified('subnetwork'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).subnetwork = (
        ValidateNonEmptyStringFlag(args.subnetwork, '--subnetwork')
    )

  if args.IsSpecified('network_tags'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).networkTags = (
        _ValidateNetworkTags(args.network_tags)
    )

  if args.IsSpecified('kms_key'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).cryptoKeyName = (
        ValidateNonEmptyStringFlag(args.kms_key, '--kms-key')
    )

  if args.IsSpecified('container_image'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).containerImage = (
        ValidateNonEmptyStringFlag(args.container_image, '--container-image')
    )

  if args.IsSpecified('resource_manager_tags'):
    _ValidateResourceManagerTags(args.resource_manager_tags)
    profile.tags = encoding.DictToAdditionalPropertyMessage(
        args.resource_manager_tags,
        messages.ServerlessRuntimeProfile.TagsValue,
        sort_items=True,
    )

  profile.labels = labels_util.ParseCreateArgs(
      args, messages.ServerlessRuntimeProfile.LabelsValue
  )

  return profile


def BuildServerlessRuntimeProfileForUpdate(
    dataproc: dp.Dataproc,
    args: parser_extensions.Namespace,
    profile_ref: resources.Resource,
) -> tuple[dataproc_v2_messages.ServerlessRuntimeProfile, list[str]]:
  """Builds a ServerlessRuntimeProfile message and updateMask list from flags.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    args: The parsed arguments of `serverless-runtime-profiles update`.
    profile_ref: The resource reference of the profile to update.

  Returns:
    A tuple of the serverless runtime profile to send in the patch request and
    the list of changed field paths to use as the update mask.

  Raises:
    exceptions.ArgumentError: If no updatable field was specified or a flag
      value is invalid.
  """
  messages = dataproc.messages
  profile = messages.ServerlessRuntimeProfile(name=profile_ref.RelativeName())
  changed_fields = []

  if args.IsSpecified('etag'):
    profile.etag = ValidateNonEmptyStringFlag(args.etag, '--etag')

  if args.IsSpecified('display_name'):
    profile.displayName = args.display_name
    changed_fields.append('display_name')
  elif args.clear_display_name:
    changed_fields.append('display_name')

  if args.IsSpecified('description'):
    profile.description = args.description
    changed_fields.append('description')
  elif args.clear_description:
    changed_fields.append('description')

  if args.IsSpecified('version'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).version = (
        ValidateNonEmptyStringFlag(args.version, '--version')
    )
    changed_fields.append('config.version')
  elif args.clear_version:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.version')

  if args.IsSpecified('environment'):
    env_value = ValidateNonEmptyStringFlag(args.environment, '--environment')
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).environment = (
        ResolveEnvironmentName(env_value, profile_ref)
    )
    changed_fields.append('config.environment')
  elif args.IsSpecified('base_environment_version'):
    _GetOrCreateServerlessRuntimeConfig(
        dataproc, profile
    ).environmentVersion = ValidateNonEmptyStringFlag(
        args.base_environment_version, '--base-environment-version'
    )
    changed_fields.append('config.environment_version')
  elif args.clear_environment:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.environment')
  elif args.clear_base_environment_version:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.environment_version')

  if args.IsSpecified('properties'):
    _ValidateProperties(args.properties)
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).properties = (
        encoding.DictToAdditionalPropertyMessage(
            args.properties,
            messages.ServerlessRuntimeConfig.PropertiesValue,
            sort_items=True,
        )
    )
    changed_fields.append('config.properties')
  elif args.clear_properties:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).properties = (
        messages.ServerlessRuntimeConfig.PropertiesValue()
    )
    changed_fields.append('config.properties')

  if args.IsSpecified('service_account'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).serviceAccount = (
        ValidateNonEmptyStringFlag(args.service_account, '--service-account')
    )
    changed_fields.append('config.service_account')
  elif args.clear_service_account:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.service_account')

  if args.IsSpecified('subnetwork'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).subnetwork = (
        ValidateNonEmptyStringFlag(args.subnetwork, '--subnetwork')
    )
    changed_fields.append('config.subnetwork')
  elif args.clear_subnetwork:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.subnetwork')

  if args.IsSpecified('network_tags'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).networkTags = (
        _ValidateNetworkTags(args.network_tags)
    )
    changed_fields.append('config.network_tags')
  elif args.clear_network_tags:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).networkTags = []
    changed_fields.append('config.network_tags')

  if args.IsSpecified('kms_key'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).cryptoKeyName = (
        ValidateNonEmptyStringFlag(args.kms_key, '--kms-key')
    )
    changed_fields.append('config.crypto_key_name')
  elif args.clear_kms_key:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.crypto_key_name')

  if args.IsSpecified('container_image'):
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile).containerImage = (
        ValidateNonEmptyStringFlag(args.container_image, '--container-image')
    )
    changed_fields.append('config.container_image')
  elif args.clear_container_image:
    _GetOrCreateServerlessRuntimeConfig(dataproc, profile)
    changed_fields.append('config.container_image')

  if args.IsSpecified('resource_manager_tags'):
    _ValidateResourceManagerTags(args.resource_manager_tags)
    profile.tags = encoding.DictToAdditionalPropertyMessage(
        args.resource_manager_tags,
        messages.ServerlessRuntimeProfile.TagsValue,
        sort_items=True,
    )
    changed_fields.append('tags')
  elif args.clear_resource_manager_tags:
    profile.tags = messages.ServerlessRuntimeProfile.TagsValue()
    changed_fields.append('tags')

  fetched_profile = None

  def _GetCurrentLabels():
    nonlocal fetched_profile
    get_request = (
        messages.DataprocProjectsLocationsServerlessRuntimeProfilesGetRequest(
            name=profile_ref.RelativeName()
        )
    )
    fetched_profile = (
        dataproc.client.projects_locations_serverlessRuntimeProfiles.Get(
            get_request
        )
    )
    return fetched_profile.labels

  labels_update = labels_util.ProcessUpdateArgsLazy(
      args,
      messages.ServerlessRuntimeProfile.LabelsValue,
      orig_labels_thunk=_GetCurrentLabels,
  )
  if labels_update.needs_update:
    profile.labels = labels_update.labels
    changed_fields.append('labels')
    if (
        not args.IsSpecified('etag')
        and fetched_profile is not None
        and fetched_profile.etag
    ):
      profile.etag = fetched_profile.etag

  if not changed_fields:
    raise exceptions.ArgumentError(
        'Must specify at least one serverless runtime profile parameter to '
        'update.'
    )

  return profile, changed_fields


def WaitForServerlessRuntimeProfileOperation(
    dataproc: dp.Dataproc,
    operation: dataproc_v2_messages.Operation,
    profile_ref: resources.Resource,
    message: str,
    timeout_s: int,
) -> dataproc_v2_messages.ServerlessRuntimeProfile:
  """Waits for a profile create/update LRO and returns the profile.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    operation: The long-running operation returned by the create/update call.
    profile_ref: The resource reference of the serverless runtime profile.
    message: The message to display while waiting.
    timeout_s: The number of seconds to wait for the operation to complete.

  Returns:
    The serverless runtime profile fetched after the operation completes.

  Raises:
    OperationError: If the operation times out or finishes with an error.
  """
  dataproc_util.WaitForOperation(
      dataproc,
      operation,
      message=message,
      timeout_s=timeout_s,
  )
  get_request = dataproc.messages.DataprocProjectsLocationsServerlessRuntimeProfilesGetRequest(
      name=profile_ref.RelativeName()
  )
  return dataproc.client.projects_locations_serverlessRuntimeProfiles.Get(
      get_request
  )


def CreateServerlessRuntimeProfile(
    dataproc: dp.Dataproc,
    profile_ref: resources.Resource,
    profile: dataproc_v2_messages.ServerlessRuntimeProfile,
    args: parser_extensions.Namespace,
) -> (
    dataproc_v2_messages.Operation
    | dataproc_v2_messages.ServerlessRuntimeProfile
):
  """Creates a ServerlessRuntimeProfile and waits unless `--async` is set.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    profile_ref: The resource reference of the profile to create.
    profile: The serverless runtime profile to create.
    args: The parsed command arguments; must have `async_` and `timeout`.

  Returns:
    The operation if `--async` is set, otherwise the created profile.
  """
  profile.name = profile_ref.RelativeName()
  request = dataproc.messages.DataprocProjectsLocationsServerlessRuntimeProfilesCreateRequest(
      parent=profile_ref.Parent().RelativeName(),
      serverlessRuntimeProfileId=profile_ref.Name(),
      serverlessRuntimeProfile=profile,
      requestId=dataproc_util.GetUniqueId(),
  )
  operation = (
      dataproc.client.projects_locations_serverlessRuntimeProfiles.Create(
          request
      )
  )
  if args.async_:
    log.status.Print(
        'Creating [{0}] with operation [{1}].'.format(
            profile_ref.RelativeName(), operation.name
        )
    )
    return operation
  result = WaitForServerlessRuntimeProfileOperation(
      dataproc,
      operation,
      profile_ref,
      message=(
          "Waiting for serverless runtime profile '{0}' creation operation"
          .format(profile_ref.Name())
      ),
      timeout_s=args.timeout,
  )
  log.CreatedResource(profile_ref.RelativeName())
  return result


def UpdateServerlessRuntimeProfile(
    dataproc: dp.Dataproc,
    profile_ref: resources.Resource,
    profile: dataproc_v2_messages.ServerlessRuntimeProfile,
    update_mask: Sequence[str],
    args: parser_extensions.Namespace,
) -> (
    dataproc_v2_messages.Operation
    | dataproc_v2_messages.ServerlessRuntimeProfile
):
  """Updates a ServerlessRuntimeProfile and waits unless `--async` is set.

  Args:
    dataproc: The API wrapper, which must use the v2 API.
    profile_ref: The resource reference of the profile to update.
    profile: The serverless runtime profile with the fields to update.
    update_mask: The sequence of field paths to update.
    args: The parsed command arguments; must have `async_` and `timeout`.

  Returns:
    The operation if `--async` is set, otherwise the updated profile.
  """
  profile.name = profile_ref.RelativeName()
  request = dataproc.messages.DataprocProjectsLocationsServerlessRuntimeProfilesPatchRequest(
      name=profile_ref.RelativeName(),
      serverlessRuntimeProfile=profile,
      updateMask=','.join(update_mask),
      requestId=dataproc_util.GetUniqueId(),
  )
  operation = (
      dataproc.client.projects_locations_serverlessRuntimeProfiles.Patch(
          request
      )
  )
  if args.async_:
    log.status.Print(
        'Updating [{0}] with operation [{1}].'.format(
            profile_ref.RelativeName(), operation.name
        )
    )
    return operation
  result = WaitForServerlessRuntimeProfileOperation(
      dataproc,
      operation,
      profile_ref,
      message=(
          "Waiting for serverless runtime profile '{0}' update operation"
          .format(profile_ref.Name())
      ),
      timeout_s=args.timeout,
  )
  log.UpdatedResource(profile_ref.RelativeName())
  return result
