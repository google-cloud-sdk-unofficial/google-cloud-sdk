# -*- coding: utf-8 -*- #
# Copyright 2018 Google LLC. All Rights Reserved.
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
"""Provides common arguments for the Run command surface."""

import argparse
import enum
import functools
import os
import re

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.container import kubeconfig
from googlecloudsdk.api_lib.run import container_resource
from googlecloudsdk.api_lib.run import global_methods
from googlecloudsdk.api_lib.run import k8s_object
from googlecloudsdk.api_lib.run import revision
from googlecloudsdk.api_lib.run import service
from googlecloudsdk.api_lib.run import traffic
from googlecloudsdk.api_lib.services import enable_api
from googlecloudsdk.api_lib.services import exceptions as services_exceptions
from googlecloudsdk.calliope import actions
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions as c_exceptions
from googlecloudsdk.calliope import property_actions
from googlecloudsdk.command_lib.functions.v2.deploy import env_vars_util
from googlecloudsdk.command_lib.run import config_changes
from googlecloudsdk.command_lib.run import exceptions as serverless_exceptions
from googlecloudsdk.command_lib.run import iap_users
from googlecloudsdk.command_lib.run import platforms
from googlecloudsdk.command_lib.run import preset_arg
from googlecloudsdk.command_lib.run import pretty_print
from googlecloudsdk.command_lib.run import resource_args
from googlecloudsdk.command_lib.run import secrets_mapping
from googlecloudsdk.command_lib.run import volumes
from googlecloudsdk.command_lib.util.args import labels_util
from googlecloudsdk.command_lib.util.args import map_util
from googlecloudsdk.command_lib.util.args import repeated
from googlecloudsdk.command_lib.util.concepts import concept_parsers
from googlecloudsdk.core import config
from googlecloudsdk.core import exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources
from googlecloudsdk.core.console import console_io
from googlecloudsdk.core.util import encoding
from googlecloudsdk.core.util import files

SERVICE_MESH_FLAG = base.Argument(
    '--mesh',
    help=(
        'Enables Cloud Service Mesh using the specified mesh resource name.'
        ' Mesh resource name must be in the format of'
        ' projects/PROJECT/locations/global/meshes/MESH_NAME or MESH_NAME. Will'
        ' default to the current project if only MESH_NAME is provided.'
    ),
)

IDENTITY_FLAG = base.Argument(
    '--identity',
    help=(
        'Configures a managed workload identity to be used by the service.'
        ' Must have the form //TRUST_DOMAIN/ns/NAMESPACE/sa/NAME.'
    ),
    hidden=True,
)


def IdentityCertificateFlag(hidden=False):
  return base.Argument(
      '--identity-certificate',
      help=(
          'Enables automatic provisioning of identity certificates from the'
          ' trust domain into the container environment. These certificates'
          ' are used to request certificate-bound access tokens for secure'
          ' service-to-service communication.'
      ),
      action=arg_parsers.StoreTrueFalseAction,
      hidden=hidden,
  )


_ALPHA_IDENTITY_TYPE_CHOICES = {
    'service-account': 'Uses a service account.',
    'workload-identity': 'Uses a managed identity.',
    'agent-identity': 'Assigns a SPIFFE agent identity.',
}

_IDENTITY_TYPE_CHOICES = {
    'service-account': 'Uses a service account.',
    'agent-identity': 'Assigns a SPIFFE agent identity.',
}


def IdentityTypeFlag(release_track=base.ReleaseTrack.GA, hidden=False):
  """Returns the --identity-type flag."""
  if release_track == base.ReleaseTrack.ALPHA:
    choices = _ALPHA_IDENTITY_TYPE_CHOICES
  else:
    choices = _IDENTITY_TYPE_CHOICES
  return base.ChoiceArgument(
      '--identity-type',
      choices=choices,
      help_str='Configures the type of identity assigned to the resource.',
      hidden=hidden,
  )


AMBIENT_NETWORKING_FLAG = base.Argument(
    '--ambient-networking',
    action=arg_parsers.StoreTrueFalseAction,
    help=(
        'Enables ambient networking for the resource, allowing it to'
        ' participate in a service mesh without sidecar injection. Use'
        ' `--ambient-scope` to choose the scope.'
    ),
)

_AMBIENT_SCOPE_CHOICES = {
    'global': 'Use global ambient networking.',
    'regional': 'Use regional ambient networking.',
}

AMBIENT_SCOPE_FLAG = base.ChoiceArgument(
    '--ambient-scope',
    choices=_AMBIENT_SCOPE_CHOICES,
    help_str=(
        'Configures the ambient networking scope. If ambient networking is'
        ' enabled and no scope is specified, the scope defaults to'
        ' `regional`. Cannot be used with `--no-ambient-networking`.'
    ),
)

_FUNCTIONAL_TYPE_CHOICES = {
    'agent': (
        'Registers the resource as an AI agent in Agent Registry. Requires'
        ' --identity-type=agent-identity.'
    ),
    'mcp-server': (
        'Registers the resource as a Model Context Protocol (MCP) server in'
        ' Agent Registry.'
    ),
}

_JOB_FUNCTIONAL_TYPE_CHOICES = {
    'agent': (
        'Registers the resource as an AI agent in Agent Registry. Requires'
        ' --identity-type=agent-identity.'
    ),
}


def FunctionalTypeFlag(resource='service', hidden=False):
  """Returns the --functional-type flag."""
  if resource == 'job':
    choices = _JOB_FUNCTIONAL_TYPE_CHOICES
  else:
    choices = _FUNCTIONAL_TYPE_CHOICES
  return base.ChoiceArgument(
      '--functional-type',
      choices=choices,
      help_str=(
          'Specifies the function of the resource for automatic registration in'
          ' Agent Registry. Once configured on a resource, this property is'
          ' immutable and cannot be changed or cleared.'
      ),
      hidden=hidden,
  )


MESH_DATAPLANE_FLAG = base.Argument(
    '--mesh-dataplane',
    help='Configures the mesh dataplane mode used by the Service.',
    action=arg_parsers.StoreOnceAction,
    type=str,
    choices=['sidecar', 'proxyless-grpc'],
    hidden=True,
)
# A list of preset that provide ingress containers that require a placeholder.
# TODO(b/436350694): Remove this constant once preset metadata is available.
INGRESS_CONTAINER_PRESETS = frozenset([
    'ollama',
    'static-website',
    'tagmanager',
])

PRIVATE_ACCESS_PRESETS = frozenset([
    'private-service',
])

PUBLIC_ACCESS_PRESETS = frozenset([
    'public-service',
])

_VISIBILITY_MODES = {
    'internal': 'Visible only within the cluster.',
    'external': 'Visible from outside the cluster.',
}

_INGRESS_MODES = {
    'all': 'Inbound requests from all sources are allowed.',
    'internal': (
        """\
        For Cloud Run, only inbound requests from VPC networks
        in the same project or VPC Service Controls perimeter, as well as
        Pub/Sub subscriptions and Eventarc events in the same project or VPC
        Service Controls perimeter are allowed. All other requests are rejected.
        See https://cloud.google.com/run/docs/securing/ingress for full details
        on the definition of internal traffic for Cloud Run.
        """
    ),
    'internal-and-cloud-load-balancing': (
        """\
        Only inbound requests from Google Cloud Load Balancing or a traffic
        source allowed by the internal option are allowed.
        """
    ),
}

_SANDBOX_CHOICES = {
    'gen1': 'Run the application in a first generation execution environment.',
    'gen2': 'Run the application in a second generation execution environment.',
}

_SANDBOX_IDENTITY_CHOICES = {
    'none': (
        'The sandboxed container is not given an identity and cannot reach the'
        ' metadata server.'
    ),
    'passthrough': (
        "The sandboxed container inherits the revision's identity."
    ),
}

_DEFAULT_KUBECONFIG_PATH = '~/.kube/config'

_POST_CMEK_KEY_REVOCATION_ACTION_TYPE_CHOICES = {
    'shut-down': (
        """\
        No new instances will be started and the existing instances will be shut
        down after CMEK key revocation.
        """
    ),
    'prevent-new': (
        'No new instances will be started after CMEK key revocation.'
    ),
}

_RESTART_POLICY_CHOICES = {
    'always': 'Always restart the container when it exits.',
    'on-failure': (
        'Restart the container only when it exits with a non-zero exit code.'
    ),
    'never': 'Never restart the container.',
}

_CONTAINER_NAME_TYPE = arg_parsers.RegexpValidator(
    '[a-z0-9]([a-z0-9-.]{0,61}[a-z0-9])?',
    'must conform to RFC 1123: only lowercase, digits, hyphens, and'
    ' periods are allowed, must begin and end with letter or digit, and'
    ' less than 64 characters.',
)

_SCALING_MODE_AUTOMATIC = 'automatic'

_SCALING_MODE_MANUAL = 'manual'

_SCALING_MODE_SESSION = 'session'


def StripKeys(d):
  return {k.strip(): v for k, v in d.items()}


def MapLStrip(seq):
  return [elem.lstrip() for elem in seq]


class KubeconfigError(exceptions.Error):
  pass


class Product(enum.Enum):
  RUN = 'Run'
  EVENTS = 'Events'
  STACKS = 'Stacks'


def AddImageArg(
    parser,
    required=True,
    image='us-docker.pkg.dev/cloudrun/container/hello:latest',
):
  """Add an image resource arg."""
  parser.add_argument(
      '--image',
      required=required,
      help='Name of the container image to deploy (e.g. `{image}`).'.format(
          image=image
      ),
  )


def ImageArg(
    required=True,
    image='us-docker.pkg.dev/cloudrun/container/hello:latest',
    mutex=True,
):
  """Image resource arg."""
  help_text = 'Name of the container image to deploy (e.g. `{image}`).'.format(
      image=image
  )
  if not mutex:
    help_text += (
        ' When used with --source, the image must be the URI of an Artifact '
        'Registry Docker repository in the Docker format '
        '($REGION-docker.pkg.dev/$PROJECT/$REPOSITORY") or '
        '($REGION-docker.pkg.dev/$PROJECT/$REPOSITORY/$IMAGE_NAME"). '
        'The image name must be the same as the name of the service.'
    )
  return base.Argument(
      '--image',
      required=required,
      help=help_text,
  )


def AddPlatformAndLocationFlags(parser, managed_only=False, anthos_only=False):
  """Adds flags used to determine the platform and the location of resource."""
  assert not (managed_only and anthos_only)
  AddPlatformArg(parser, managed_only, anthos_only)

  if managed_only:
    AddRegionArg(parser)
    return None

  if not anthos_only:
    # Add --region flag
    AddRegionArg(parser)

  # Add --cluster and --cluster-location (plus properties)
  concept_parsers.ConceptParser(
      [resource_args.CLUSTER_PRESENTATION]
  ).AddToParser(parser)

  # Add --kubeconfig and --context
  AddKubeconfigFlags(parser)


def AddAllowUnauthenticatedFlag(parser):
  """Add the --allow-unauthenticated flag."""
  parser.add_argument(
      '--allow-unauthenticated',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Whether to enable allowing unauthenticated access to the service. '
          'This may take a few moments to take effect.'
      ),
  )


def AddAllowUnencryptedBuildFlag(parser):
  """Add the --allow-unencrypted-build flag."""
  parser.add_argument(
      '--allow-unencrypted-build',
      action=actions.DeprecationAction(
          '--allow-unencrypted-build',
          removed=False,
          warn=(
              'The flag {flag_name} is deprecated. The CMEK compliance is now'
              ' available for the build process of source-based deployments.'
              ' For more details, see'
              ' https://cloud.google.com/run/docs/securing/using-cmek#source-deploy'
          ),
          action=arg_parsers.StoreTrueFalseAction,
      ),
      help=(
          'Whether to allow customer-managed encryption key (CMEK) deployments'
          ' without encrypting the build process. This means that only the'
          ' deployed container will be encrypted.'
      ),
      hidden=True,
  )


def AddAsyncFlag(parser, default_async_for_cluster=False):
  """Add an async flag."""
  help_text = """\
    Return immediately, without waiting for the operation in progress to
    complete. Defaults to --no-async."""
  if default_async_for_cluster:
    modified_async_flag = base.Argument(
        '--async',
        action=arg_parsers.StoreTrueFalseAction,
        dest='async_',
        help=help_text,
    )
    modified_async_flag.AddToParser(parser)
  else:
    base.ASYNC_FLAG.AddToParser(parser)


def AddEndpointVisibilityEnum(parser):
  """Add the --connectivity=[external|internal] flag."""
  parser.add_argument(
      '--connectivity',
      hidden=True,
      choices=_VISIBILITY_MODES,
      help=(
          "Defaults to 'external'. If 'external', the service can be "
          'invoked through the internet, in addition to through the cluster '
          'network.'
      ),
      action=actions.DeprecationAction(
          '--connectivity',
          warn=(
              'The {flag_name} flag is deprecated but will continue to be '
              'supported. Prefer to use the --ingress flag instead.'
          ),
      ),
  )


def AddIapFlag(parser):
  """Adds the --iap flag."""
  parser.add_argument(
      '--iap',
      action=arg_parsers.StoreTrueFalseAction,
      required=False,
      help='Whether to enable IAP for the Service.',
  )


# Principals are prefixed with their type, for example `user:` or
# `principal://`. Only the special identifiers have no prefix.
_IAP_PRINCIPAL_PATTERN = re.compile(
    r'^(allUsers|allAuthenticatedUsers|[a-zA-Z]+:\S+)$'
)


def _IapPrincipal(value):
  """Validates a principal of the --add-iap-users or --remove-iap-users flag."""
  if not _IAP_PRINCIPAL_PATTERN.match(value):
    raise arg_parsers.ArgumentTypeError(
        'Invalid principal [{}]: principals must be prefixed with their type,'
        ' for example `user:alice@example.com` or'
        ' `group:team@example.com`.'.format(value)
    )
  return value


def AddIapUsersFlags(parser):
  """Adds the --add-iap-users and --remove-iap-users flags."""
  parser.add_argument(
      '--add-iap-users',
      type=arg_parsers.ArgList(element_type=_IapPrincipal, min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='PRINCIPAL',
      help=(
          'Comma-separated list of principals to grant access to the service'
          ' through Identity-Aware Proxy (IAP). The principals are granted the'
          ' IAP-secured Web App User role (`roles/iap.httpsResourceAccessor`)'
          ' on the service. Principals must be prefixed with their type, for'
          ' example `user:alice@example.com`, `group:team@example.com`,'
          ' `serviceAccount:sa@project.iam.gserviceaccount.com`, or'
          ' `domain:example.com`. IAP must already be enabled on the service,'
          ' or be enabled with `--iap`. Principals that already have access'
          ' are skipped.'
      ),
  )
  parser.add_argument(
      '--remove-iap-users',
      type=arg_parsers.ArgList(element_type=_IapPrincipal, min_length=1),
      action=arg_parsers.UpdateAction,
      metavar='PRINCIPAL',
      help=(
          'Comma-separated list of principals to revoke access to the service'
          ' through Identity-Aware Proxy (IAP), in the same format as'
          ' `--add-iap-users`. Only the IAP-secured Web App User role bindings'
          ' granted on the service without IAM conditions are removed. Access'
          ' granted with IAM conditions, or on the project, is not affected.'
          ' If both `--add-iap-users` and `--remove-iap-users` are specified,'
          ' all changes are applied in a single update of the IAP policy of'
          ' the service.'
      ),
  )


def ValidateIapUsersFlags(args):
  """Validates the --add-iap-users and --remove-iap-users flags.

  Args:
    args: argparse.Namespace, the command arguments.

  Raises:
    ConflictingArgumentsException: if principals are added with --no-iap.
    InvalidArgumentException: if principals are both added and removed.
  """
  to_add = getattr(args, 'add_iap_users', None) or []
  to_remove = getattr(args, 'remove_iap_users', None) or []
  if to_add and FlagIsExplicitlySet(args, 'iap') and not args.iap:
    raise c_exceptions.ConflictingArgumentsException(
        '--add-iap-users', '--no-iap'
    )
  added_and_removed = sorted(set(to_add) & set(to_remove))
  if added_and_removed:
    raise c_exceptions.InvalidArgumentException(
        '--remove-iap-users',
        'Principals cannot be both added and removed: {}.'.format(
            ', '.join(added_and_removed)
        ),
    )


def ValidateIapEnabledForIapUsers(args, existing_service):
  """Validates that IAP is enabled on the service if IAP users are added.

  Args:
    args: argparse.Namespace, the command arguments.
    existing_service: service.Service, the service before the change, or None
      if the service does not exist yet.

  Raises:
    InvalidArgumentException: if principals are added to a service that will
      not have IAP enabled.
  """
  if not getattr(args, 'add_iap_users', None):
    return
  if FlagIsExplicitlySet(args, 'iap') and args.iap:
    return
  if existing_service is not None and (
      (existing_service.annotations.get(service.IAP_ANNOTATION) or '').lower()
      == 'true'
  ):
    return
  raise c_exceptions.InvalidArgumentException(
      '--add-iap-users',
      'IAP is not enabled on the service. Specify `--iap` to enable it.',
  )


def GetIapUsersChange(args):
  """Returns the requested changes to the principals with IAP access.

  Args:
    args: argparse.Namespace, the command arguments.

  Returns:
    iap_users.IapUsersChange, or None if no IAP users flags are specified.
  """
  to_add = getattr(args, 'add_iap_users', None)
  to_remove = getattr(args, 'remove_iap_users', None)
  if not to_add and not to_remove:
    return None
  return iap_users.IapUsersChange(
      to_add=tuple(to_add or ()), to_remove=tuple(to_remove or ())
  )


def AddIngressFlag(parser):
  """Adds the --ingress flag."""
  parser.add_argument(
      '--ingress',
      choices=_INGRESS_MODES,
      help=(
          'Set the ingress traffic sources allowed to call the service. For '
          'Cloud Run the `--[no-]allow-unauthenticated` flag '
          'separately controls the identities allowed to call the service.'
      ),
      default='all',
  )


def AddServiceFlag(parser):
  """Add a service resource flag."""
  parser.add_argument(
      '--service',
      required=False,
      help='Limit matched revisions to the given service.',
  )


def AddJobFlag(parser):
  """Add a job resource flag."""
  parser.add_argument(
      '--job', required=False, help='Limit matched resources to the given job.'
  )


def AddWorkerFlag(parser):
  """Add a worker resource flag."""
  parser.add_argument(
      '--worker',
      required=False,
      hidden=True,
      help='Limit matched revisions to the given worker.',
  )


def AddWorkerPoolFlag(parser):
  """Add a worker pool resource flag."""
  parser.add_argument(
      '--worker-pool',
      required=False,
      help='Limit matched revisions to the given worker.',
  )


def AddRegionArg(parser):
  """Add a region arg."""
  parser.add_argument(
      '--region',
      help=(
          'Region in which the resource can be found. '
          'Alternatively, set the property [run/region].'
      ),
  )


def AddInstanceArg(parser):
  """Add an instance arg for SSH."""
  parser.add_argument(
      '--instance',
      required=False,
      help='ID of a specific instance to SSH into.',
  )


def AddContainerArg(parser):
  """Add a container arg for SSH."""
  parser.add_argument(
      '--container',
      required=False,
      help='Name of a specific container to SSH into.',
  )


def AddRevisionArg(parser):
  """Add a revision arg for SSH."""
  parser.add_argument(
      '--revision',
      required=False,
      help='Name of a specific revision to SSH into.',
  )


def AddExecutionArg(parser):
  """Add an execution arg for SSH."""
  parser.add_argument(
      '--execution',
      required=True,
      help='Name of a specific execution to SSH into.',
  )


def AddTaskArg(parser):
  """Add a task arg for SSH."""
  parser.add_argument(
      '--task',
      type=arg_parsers.BoundedInt(lower_bound=0),
      required=False,
      help=(
          'Index of a specific task to SSH into. Defaults to 0 if the execution'
          ' has only 1 task; required if the execution has multiple tasks.'
      ),
  )


def AddSshFlag(parser, hidden=False):
  """Adds the --ssh flag to the given parser."""
  kwargs = {}
  if hidden:
    kwargs['hidden'] = True
  parser.add_argument(
      '--ssh',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Whether to enable SSH access to the container for'
          ' inspection and debugging.'
      ),
      **kwargs,
  )


def AddNoTrafficFlag(parser):
  """Add flag to deploy a revision with no traffic."""
  parser.add_argument(
      '--no-traffic',
      default=False,
      action='store_true',
      help=(
          'True to avoid sending traffic to the revision being deployed.'
          ' Setting this flag assigns any traffic assigned to the LATEST'
          ' revision to the specific revision bound to LATEST before the'
          ' deployment. The effect is that the revision being deployed will not'
          ' receive traffic.\n\nAfter a deployment with this flag the LATEST'
          ' revision will not receive traffic on future deployments. To restore'
          ' sending traffic to the LATEST revision by default, run the `gcloud'
          ' run services update-traffic` command with `--to-latest`.'
      ),
  )


def AddNoPromoteFlag(parser):
  """Adds flag to deploy a worker revision with/without instance assignment."""
  parser.add_argument(
      '--no-promote',
      default=False,
      action='store_true',
      help=(
          'True to avoid assign instances to the worker revision being'
          ' deployed. Setting this flag assigns any instances assigned to the'
          ' LATEST revision to the specific revision bound to LATEST before the'
          ' deployment. The effect is that the revision being deployed will not'
          ' receive instance split.\n\nAfter a deployment with this flag the'
          ' LATEST revision will not receive instances on future deployments.'
          ' To restore assigning instances to the LATEST revision by default,'
          ' run the `{parent_command}'
          ' update-instance-split` command with `--to-latest`.'
      ),
  )


def AddCpuThrottlingFlag(parser):
  """Adds flag for deploying a Cloud Run service with CPU throttling."""
  parser.add_argument(
      '--cpu-throttling',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Whether to throttle the CPU when the container is not actively '
          'serving requests.'
      ),
  )


def AddStartupCpuBoostFlag(parser):
  """Adds flag for deploying a Cloud Run service with startup CPU boost."""
  parser.add_argument(
      '--cpu-boost',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Whether to allocate extra CPU to containers on startup to reduce the'
          ' perceived latency of a cold start request. Enabled by default when'
          ' unspecified on new services.'
      ),
  )


def AddTokenFlag(parser):
  parser.add_argument(
      '--token',
      help=(
          'The specific identity token to add to all requests of the '
          'proxied service. If not specified, the identity token of '
          'the currently active authenticated account will be used '
          '(e.g. gcloud auth print-identity-token).'
      ),
  )


_DEFAULT_DEPLOY_TAG_HELP = """Traffic tag to assign to the newly
created revision."""


def AddDeployTagFlag(parser, help_text=_DEFAULT_DEPLOY_TAG_HELP):
  """Add flag to specify a tag for the new revision."""
  parser.add_argument('--tag', help=help_text)


def AddDeployFromComposeArgument(parser):
  """Add argument to specify the compose yaml file to be used for deploying to Cloud Run."""
  parser.add_argument(
      'compose_file',
      type=str,
      nargs='?',
      default=None,
      help=(
          'The compose yaml file to deploy from a Compose '
          'directory to Cloud Run.'
      ),
  )


def AddTrafficTagsFlags(parser):
  """Add flags for updating traffic tags for a service."""
  AddMapFlagsNoFile(
      parser,
      group_help=(
          'Specify traffic tags. Traffic tags can be '
          'assigned to a revision by name or to the '
          'latest ready revision. Assigning a tag to a '
          'revision generates a URL prefixed with the '
          'tag that allows addressing that revision '
          'directly, regardless of the percent traffic '
          'specified. Keys are tags. Values are revision names or '
          '"LATEST" for the latest ready revision. For example, '
          '--set-tags=candidate=LATEST,current='
          'myservice-v1 assigns the tag "candidate" '
          'to the latest ready revision and the tag'
          ' "current" to the revision with name '
          '"myservice-v1" and clears any existing tags. '
          'Changing tags does not '
          'affect the traffic percentage assigned to '
          'revisions. When using a tags flag and '
          'one or more of --to-latest and --to-revisions in the same '
          'command, the tags change occurs first then the traffic '
          'percentage change occurs.'
      ),
      flag_name='tags',
      key_metavar='TAG',
      value_metavar='REVISION',
  )


def AddUpdateTrafficFlags(parser):
  """Add flags for updating traffic assignments for a service."""

  @staticmethod
  def TrafficTargetKey(key):
    return key

  @staticmethod
  def TrafficPercentageValue(value):
    """Type validation for traffic percentage flag values."""
    try:
      result = int(value)
    except (TypeError, ValueError):
      raise serverless_exceptions.ArgumentError(
          'Traffic percentage value %s is not an integer.' % value
      )

    if result < 0 or result > 100:
      raise serverless_exceptions.ArgumentError(
          'Traffic percentage value %s is not between 0 and 100.' % value
      )
    return result

  group = parser.add_mutually_exclusive_group()

  group.add_argument(
      '--to-revisions',
      metavar='REVISION-NAME=PERCENTAGE',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(
          key_type=TrafficTargetKey.__func__,
          value_type=TrafficPercentageValue.__func__,
      ),
      help=(
          'Comma separated list of traffic assignments in the form'
          ' REVISION-NAME=PERCENTAGE. REVISION-NAME must be the name for a'
          " revision for the service as returned by 'gcloud beta run list"
          " revisions'. PERCENTAGE must be an integer percentage between 0 and"
          ' 100 inclusive.  Ex service-nw9hs=10,service-nw9hs=20 Up to 100'
          ' percent of traffic may be assigned. If 100 percent of traffic is'
          ' assigned,  the Service traffic is updated as specified. If under'
          ' 100 percent of traffic is assigned, the Service traffic is updated'
          ' as specified for revisions with assignments and traffic is scaled'
          ' up or down down proportionally as needed for revision that are'
          ' currently serving traffic but that do not have new assignments. For'
          ' example assume revision-1 is serving 40 percent of traffic and'
          ' revision-2 is serving 60 percent. If revision-1 is assigned 45'
          ' percent of traffic and no assignment is made for revision-2, the'
          ' service is updated with revsion-1 assigned 45 percent of traffic'
          ' and revision-2 scaled down to 55 percent. You can use "LATEST" as a'
          ' special revision name to always put the given percentage of traffic'
          ' on the latest ready revision.'
      ),
  )

  group.add_argument(
      '--to-tags',
      metavar='TAG=PERCENTAGE',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(
          key_type=TrafficTargetKey.__func__,
          value_type=TrafficPercentageValue.__func__,
      ),
      help=(
          'Comma separated list of traffic assignments in the form'
          ' TAG=PERCENTAGE. TAG must match a traffic tag on a revision of the'
          ' service. It may match a previously-set tag, or one assigned using'
          ' the `--set-tags` or `--update-tags` flags on this command.'
          ' PERCENTAGE must be an integer percentage between 0 and 100'
          ' inclusive. Up to 100 percent of traffic may be assigned. If 100'
          ' percent of traffic is assigned, the service traffic is updated as'
          ' specified. If under 100 percent of traffic is assigned, the service'
          ' traffic is updated as specified to the given tags, and other'
          ' traffic is scaled up or down proportionally. For example, assume'
          ' the revision tagged `next` is serving 40 percent of traffic and the'
          ' revision tagged `current` is serving 60 percent. If `next` is'
          ' assigned 45 percent of traffic and no assignment is made for'
          ' `current`, the service is updated with `next` assigned 45 percent'
          ' of traffic and `current` scaled down to 55 percent. '
      ),
  )

  group.add_argument(
      '--to-latest',
      default=False,
      action='store_true',
      help=(
          "True to assign 100 percent of traffic to the 'latest' "
          'revision of this service. Note that when a new revision is '
          "created, it will become the 'latest' and traffic will be "
          'directed to it. Defaults to False. Synonymous with '
          "'--to-revisions=LATEST=100'."
      ),
  )


def AddUpdateInstanceSplitFlags(parser):
  """Add flags for updating instance assignments for a worker."""

  @staticmethod
  def InstanceSplitTargetKey(key):
    return key

  @staticmethod
  def InstanceSplitPercentageValue(value):
    """Type validation for intance split percentage flag values."""
    try:
      result = int(value)
    except (TypeError, ValueError):
      raise serverless_exceptions.ArgumentError(
          'Instance split percentage value %s is not an integer.' % value
      )

    if result < 0 or result > 100:
      raise serverless_exceptions.ArgumentError(
          'Instance split percentage value %s is not between 0 and 100.' % value
      )
    return result

  group = parser.add_mutually_exclusive_group()

  group.add_argument(
      '--to-revisions',
      metavar='REVISION-NAME=PERCENTAGE',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(
          key_type=InstanceSplitTargetKey.__func__,
          value_type=InstanceSplitPercentageValue.__func__,
      ),
      help=(
          'Comma separated list of instance assignments in the form'
          ' REVISION-NAME=PERCENTAGE. REVISION-NAME must be the name for a'
          " revision for the worker as returned by 'gcloud run workers"
          " revisions list --worker=WORKER' . PERCENTAGE must be an integer"
          ' percentage between 0 and 100 inclusive.  Ex'
          ' worker-nw9hs=10,worker-nw9hs=20 Up to 100 percent of instances may'
          ' be assigned. If the total of 100 percent of instances is assigned,'
          ' the Worker instance split is updated as specified. If under 100'
          ' percent of instance split is assigned, the Worker instance split is'
          ' updated as specified for revisions with assignments and instance'
          ' split is scaled up or down proportionally as needed for revision'
          ' that are currently serving workload but that do not have new'
          ' assignments. For example assume revision-1 is serving 40 percent of'
          ' workload and revision-2 is serving 60 percent. If revision-1 is'
          ' assigned 45 percent of instances and no assignment is made for'
          ' revision-2, the worker is updated with revsion-1 assigned 45'
          ' percent of instances and revision-2 scaled down to 55 percent. You'
          ' can use "LATEST" as a special revision name to always put the given'
          ' percentage of instance split on the latest ready revision.'
      ),
  )

  group.add_argument(
      '--to-latest',
      default=False,
      action='store_true',
      help=(
          "True to assign 100 percent of instances to the 'latest' revision of"
          ' this service. Note that when a new revision is created, it will'
          " become the 'latest' and instances will be fully assigned to it"
          ' unless configured otherwise using `--[no-]promote` flag. Defaults'
          " to False. Synonymous with '--to-revisions=LATEST=100'."
      ),
  )


def AddSetCloudSQLFlag(parser):
  """Add only the --set-cloudsql-instances flag."""
  parser.add_argument(
      '--set-cloudsql-instances',
      type=arg_parsers.ArgList(),
      metavar='CLOUDSQL-INSTANCES',
      help="""You can specify a name of a Cloud SQL instance if it's in the same
      project and region as your Cloud Run resource; otherwise specify
      <project>:<region>:<instance> for the instance.""",
  )


def AddCloudSQLFlags(parser):
  """Add flags for setting CloudSQL stuff."""
  repeated.AddPrimitiveArgs(
      parser,
      'Service',
      'cloudsql-instances',
      'Cloud SQL instances',
      auto_group_help=False,
      additional_help="""\
      These flags modify the Cloud SQL instances this Service connects to.
      You can specify a name of a Cloud SQL instance if it's in the same
      project and region as your Cloud Run service; otherwise specify
      <project>:<region>:<instance> for the instance.""",
  )


def AddVolumesFlags(parser, release_track):
  """Add flags for adding and removing volumes."""
  group = parser.add_group()
  group.add_argument(
      '--add-volume',
      type=arg_parsers.ArgDict(required_keys=['type']),
      action='append',
      metavar='KEY=VALUE',
      help=(
          'Adds a volume to the Cloud Run resource. To add more than one '
          'volume, specify this flag multiple times.'
          ' Volumes must have a `type` key. '
          'Volumes must have a `name` key if `mount-path` is not specified. '
          'A `name` key is optional if `mount-path` is specified.'
          'Only certain values are supported for `type`. Depending on the '
          'provided type, other keys will be required. The following types '
          'are supported with the specified additional keys:\n\n'
          + volumes.volume_help(release_track)
      ),
  )
  group.add_argument(
      '--remove-volume',
      type=arg_parsers.ArgList(),
      action=arg_parsers.UpdateAction,
      metavar='VOLUME',
      help='Removes volumes from the Cloud Run resource.',
  )
  group.add_argument(
      '--clear-volumes',
      action='store_true',
      help=(
          'Remove all existing volumes from the Cloud Run resource, including'
          ' volumes mounted as secrets'
      ),
  )


def AddVolumeMountFlag():
  """Returns container flag for adding a volume mount."""

  def _LimitMountKeys(key):
    if key not in {'volume', 'mount-path'}:
      raise serverless_exceptions.ArgumentError(
          'Key [{}] not recognized for volume mount. Only keys "volume" and'
          ' "mount-path" are supported'.format(key)
      )
    return key

  return base.Argument(
      '--add-volume-mount',
      action='append',
      type=arg_parsers.ArgDict(
          required_keys=['volume', 'mount-path'], key_type=_LimitMountKeys
      ),
      metavar='volume=NAME,mount-path=MOUNT_PATH',
      help=(
          'Adds a mount to the current container. Must contain the keys'
          ' `volume=NAME` and `mount-path=/PATH` where NAME is the name of a'
          ' volume on this resource and PATH is the path within the'
          " container's filesystem to mount this volume."
      ),
  )


def RemoveVolumeMountFlag():
  """Returns container flag for removing a volume mount."""
  return base.Argument(
      '--remove-volume-mount',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgList(),
      metavar='MOUNT_PATH',
      help=(
          'Removes the volume mounted at the specified path from the current'
          ' container.'
      ),
  )


def ClearVolumeMountsFlag():
  """Returns container flag for clearing volume mounts."""
  return base.Argument(
      '--clear-volume-mounts',
      action='store_true',
      help='Remove all existing mounts from the current container.',
  )


def MapFlagsNoFile(
    flag_name,
    group_help='',
    long_name=None,
    key_type=None,
    value_type=None,
    key_metavar='KEY',
    value_metavar='VALUE',
    hidden=False,
):
  """Create an argument group like map_util.AddUpdateMapFlags but without the file one.

  Args:
    flag_name: The name for the property to be used in flag names
    group_help: Help text for the group of flags
    long_name: The name for the property to be used in help text
    key_type: A function to apply to map keys.
    value_type: A function to apply to map values.
    key_metavar: Metavariable to list for the key.
    value_metavar: Metavariable to list for the value.
    hidden: Whether the group should be hidden.

  Returns:
    A mutually exclusive group for the map flags.
  """
  if not long_name:
    long_name = flag_name

  group = base.ArgumentGroup(mutex=True, help=group_help, hidden=hidden)
  update_remove_group = base.ArgumentGroup(
      help=(
          'Only --update-{0} and --remove-{0} can be used together. If both '
          'are specified, --remove-{0} will be applied first.'
      ).format(flag_name)
  )
  update_remove_group.AddArgument(
      map_util.MapUpdateFlag(
          flag_name,
          long_name,
          key_type=key_type,
          value_type=value_type,
          key_metavar=key_metavar,
          value_metavar=value_metavar,
      )
  )
  update_remove_group.AddArgument(
      map_util.MapRemoveFlag(
          flag_name,
          long_name,
          key_type=key_type,
          key_metavar=key_metavar,
      )
  )
  group.AddArgument(update_remove_group)
  group.AddArgument(map_util.MapClearFlag(flag_name, long_name))
  group.AddArgument(
      map_util.MapSetFlag(
          flag_name,
          long_name,
          key_type=key_type,
          value_type=value_type,
          key_metavar=key_metavar,
          value_metavar=value_metavar,
      )
  )
  return group


def AddMapFlagsNoFile(
    parser,
    flag_name,
    group_help='',
    long_name=None,
    key_type=None,
    value_type=None,
    key_metavar='KEY',
    value_metavar='VALUE',
):
  """Add flags like map_util.AddUpdateMapFlags but without the file one.

  Args:
    parser: The argument parser
    flag_name: The name for the property to be used in flag names
    group_help: Help text for the group of flags
    long_name: The name for the property to be used in help text
    key_type: A function to apply to map keys.
    value_type: A function to apply to map values.
    key_metavar: Metavariable to list for the key.
    value_metavar: Metavariable to list for the value.

  Returns:
    A mutually exclusive group for the map flags.
  """
  return MapFlagsNoFile(
      flag_name,
      group_help,
      long_name,
      key_type,
      value_type,
      key_metavar=key_metavar,
      value_metavar=value_metavar,
  ).AddToParser(parser)


def AddSetEnvVarsFlag(parser):
  """Add only the --set-env-vars flag."""
  parser.add_argument(
      '--set-env-vars',
      metavar='KEY=VALUE',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(
          key_type=env_vars_util.EnvVarKeyType,
          value_type=env_vars_util.EnvVarValueType,
      ),
      help='List of key-value pairs to set as environment variables.',
  )


def MutexEnvVarsFlags(release_track=base.ReleaseTrack.GA):
  """Return argument group for setting, updating and deleting env vars."""
  del release_track  # Unused in this function.
  group = MapFlagsNoFile(
      'env-vars',
      long_name='environment variables',
      key_type=env_vars_util.EnvVarKeyType,
      value_type=env_vars_util.EnvVarValueType,
  )
  group.AddArgument(
      base.Argument(
          '--env-vars-file',
          metavar='FILE_PATH',
          type=map_util.ArgDictWithYAMLOrEnv(
              key_type=env_vars_util.EnvVarKeyType,
              value_type=env_vars_util.EnvVarValueType,
          ),
          help="""\
Path to a local YAML or ENV file with definitions for all environment
variables. All existing environment variables will be removed before
the new environment variables are added. Example YAML content:

  ```
  KEY_1: "value1"
  KEY_2: "value 2"
  ```

Example ENV content:

  ```
  KEY_1="value1"
  KEY_2="value 2"
  ```""",
      )
  )
  return group


def MutexBuildEnvVarsFlags():
  """Return argument group for setting, updating and deleting build env vars."""
  group = MapFlagsNoFile(
      'build-env-vars',
      long_name='build environment variables',
      key_type=env_vars_util.EnvVarKeyType,
      value_type=env_vars_util.EnvVarValueType,
  )
  group.AddArgument(
      base.Argument(
          '--build-env-vars-file',
          metavar='FILE_PATH',
          type=map_util.ArgDictFile(
              key_type=env_vars_util.EnvVarKeyType,
              value_type=env_vars_util.EnvVarValueType,
          ),
          help="""Path to a local YAML file with definitions for all build
            environment variables. All existing build environment variables will
            be removed before the new build environment variables are added.
            Example YAML content:

              ```
              KEY_1: "value1"
              KEY_2: "value 2"
              ```
            """,
      )
  )
  return group


def AddMutexEnvVarsFlags(parser):
  """Add flags for setting, updating and deleting env vars."""
  return MutexEnvVarsFlags().AddToParser(parser)


def AddMutexEnvVarsFlagsForCreate(parser):
  """Add flags for setting env vars."""
  group = parser.add_mutually_exclusive_group()
  AddSetEnvVarsFlag(group)
  group.add_argument(
      '--env-vars-file',
      metavar='FILE_PATH',
      type=map_util.ArgDictFile(
          key_type=env_vars_util.EnvVarKeyType,
          value_type=env_vars_util.EnvVarValueType,
      ),
      help="""Path to a local YAML file with definitions for all environment
            variables. Example YAML content:

              ```
              KEY_1: "value1"
              KEY_2: "value 2"
              ```
            """,
  )


def OverrideEnvVarsFlag():
  """Creates a flag for overrding container's evn vars args."""
  return base.Argument(
      '--update-env-vars',
      metavar='KEY=VALUE',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(
          key_type=env_vars_util.EnvVarKeyType,
          value_type=env_vars_util.EnvVarValueType,
      ),
      help=(
          'List of key-value pairs to set as environment variables overrides'
          ' for an execution of a job. If provided, an execution will be'
          ' created with the merge result of the input values and the existing'
          ' environment variables. New value overrides existing value if they'
          ' have the same key. If not provided, existing environment variables'
          ' are used.'
      ),
  )


def AddOverrideEnvVarsFlag(parser):
  """Add the --update-env-vars flag."""
  OverrideEnvVarsFlag().AddToParser(parser)


def MemoryFlag():
  return base.Argument('--memory', help='Set a memory limit. Ex: 1024Mi, 4Gi.')


def AddMemoryFlag(parser):
  MemoryFlag().AddToParser(parser)


def CpuFlag(allow_fractional_cpu: bool = True):
  """Create the --cpu flag."""
  if not allow_fractional_cpu:
    help_msg = (
        'Set a CPU limit in Kubernetes cpu units.\n\n'
        'Cloud Run supports values 1, 2, 4, and 8.'
        '  Some CPU values requires a minimum Memory `--memory` value.'
    )
  else:
    help_msg = (
        'Set a CPU limit in Kubernetes cpu units.\n\n'
        'Cloud Run supports values fractional values below 1, 1, 2, 4, and 8.'
        '  Some CPU values requires a minimum Memory `--memory` value.'
    )
  return base.Argument('--cpu', help=help_msg)


def AddCpuFlag(parser, allow_fractional_cpu=True):
  """Add the --cpu flag."""
  CpuFlag(allow_fractional_cpu=allow_fractional_cpu).AddToParser(parser)


def AddGpuTypeFlag(parser):
  """Add the --gpu-type flag."""
  parser.add_argument(
      '--gpu-type',
      metavar='GPU_TYPE',
      help='The GPU type to use.',
  )


def GpuFlag():
  """Add the --gpu flag."""
  return base.Argument(
      '--gpu',
      metavar='GPU',
      help=(
          'Cloud Run supports values 0 or 1.'
          '  1 gpu also requires a minimum 4 `--cpu` value and'
          '  a minimum 16Gi `--memory` value.'
      ),
  )


def GpuZonalRedundancyFlag(parser):
  """Add the --gpu-zonal-redundancy flag."""
  return parser.add_argument(
      '--gpu-zonal-redundancy',
      action=arg_parsers.StoreTrueFalseAction,
      help='Set GPU zonal redundancy.',
  )


_SUPPORTED_LIVENESS_PROBE_KEYS = (
    'initialDelaySeconds',
    'timeoutSeconds',
    'periodSeconds',
    'failureThreshold',
    'httpGet.port',
    'httpGet.path',
    'grpc.port',
    'grpc.service',
)
_SUPPORTED_STARTUP_PROBE_KEYS = (
    'initialDelaySeconds',
    'timeoutSeconds',
    'periodSeconds',
    'failureThreshold',
    'httpGet.port',
    'httpGet.path',
    'grpc.port',
    'grpc.service',
    'tcpSocket.port',
)

_SUPPORTED_READINESS_PROBE_KEYS = (
    'timeoutSeconds',
    'periodSeconds',
    'failureThreshold',
    'successThreshold',
    'httpGet.port',
    'httpGet.path',
    'grpc.port',
    'grpc.service',
)


def _ProbeFlag(probe_type, supported_keys):
  """Create a flag for the given probe type.

  Args:
    probe_type: Probe type, either 'startup' or 'liveness'
    supported_keys: supported keys for the given probe type

  Returns:
    A flag.
  """

  def _LimitKeys(key):
    if key not in supported_keys:
      raise serverless_exceptions.ArgumentError(
          'Key [{}] not recognized for {} probe.'.format(key, probe_type)
      )
    return key

  supported_keys_str = ', '.join(supported_keys)
  return base.Argument(
      '--{}-probe'.format(probe_type),
      metavar='KEY=VALUE',
      type=arg_parsers.ArgDict(
          key_type=_LimitKeys,
      ),
      help=f"""\
          Comma separated settings for {probe_type} probe in the form KEY=VALUE.
          Each key stands for a field of the probe described in
          https://cloud.google.com/run/docs/reference/rest/v1/Container#Probe.
          Currently supported keys are: {supported_keys_str}.

          For example, to set a probe with 10s timeout and HTTP probe requests
          sent to 8080 port of the container:

              $ --{probe_type}-probe=timeoutSeconds=10,httpGet.port=8080

          To remove existing probe:

              $ --{probe_type}-probe=""
          """.format(probe_type=probe_type, supported_keys=supported_keys_str),
  )


def StartupProbeFlag():
  """Create the --startup-probe flag."""
  return _ProbeFlag('startup', _SUPPORTED_STARTUP_PROBE_KEYS)


def LivenessProbeFlag():
  """Create the --liveness-probe flag."""
  return _ProbeFlag('liveness', _SUPPORTED_LIVENESS_PROBE_KEYS)


def ReadinessProbeFlag():
  """Create the --readiness-probe flag."""
  return _ProbeFlag('readiness', _SUPPORTED_READINESS_PROBE_KEYS)


def _ConcurrencyValue(value):
  """Returns True if value is an int > 0 or 'default'."""
  try:
    return value == 'default' or int(value) > 0
  except ValueError:
    return False


def AddConcurrencyFlag(parser):
  parser.add_argument(
      '--concurrency',
      type=arg_parsers.CustomFunctionValidator(
          _ConcurrencyValue, 'must be an integer greater than 0 or "default".'
      ),
      help=(
          'Set the maximum number of concurrent requests allowed per '
          'container instance. Leave concurrency unspecified or provide the '
          "special value 'default' to receive the server default value."
      ),
  )


def AddTimeoutFlag(parser):
  parser.add_argument(
      '--timeout',
      type=arg_parsers.Duration(lower_bound='1s'),
      help=(
          'Set the maximum request execution time (timeout). It is specified as'
          ' a duration; for example, "10m5s" is ten minutes, and five seconds.'
          ' If you don\'t specify a unit, seconds is assumed. For example, "10"'
          ' is 10 seconds.'
      ),
  )


def _TerminationGracePeriodValue(value):
  """Returns True if value is a whole number of seconds between 0 and 600s, 'default', or empty string."""
  try:
    config_changes.ParseTerminationGracePeriodFlag(value)
    return True
  except serverless_exceptions.ConfigurationError:
    return False


def AddGracePeriodFlag(parser, object_to_shutdown='instances'):
  """Add a grace period flag."""
  parser.add_argument(
      '--grace-period',
      type=arg_parsers.CustomFunctionValidator(
          _TerminationGracePeriodValue,
          'must be a duration between 0s and 600s or "default".',
      ),
      help=(
          'The duration between SIGTERM and SIGKILL when shutting down '
          f'{object_to_shutdown}. For example, "10s", "5m". If you don\'t '
          'specify a unit, seconds is assumed. For example, "10" is 10 '
          'seconds. Specify 0s to skip SIGTERM and force kill immediately. '
          'Leave unspecified or specify "default" to revert back to the '
          'default value. This feature is in private preview and is only '
          'available to allowlisted projects. Contact your account team or '
          'support to get your project allowlisted.'
      ),
  )


def AddServiceAccountFlag(parser):
  """Add the --service-account flag."""
  help_text = (
      'the email address of an IAM service account associated with the revision'
      ' of the service. The service account represents the identity of the'
      ' running revision, and determines what permissions the revision has. '
  )
  parser.add_argument('--service-account', help=help_text)


def AddPlatformArg(parser, managed_only=False, anthos_only=False):
  """Add a platform arg."""
  assert not (managed_only and anthos_only)
  choices = platforms.PLATFORMS
  if managed_only:
    choices = platforms.PLATFORMS_MANAGED_ONLY
  if anthos_only:
    choices = platforms.PLATFORMS_ANTHOS_ONLY
  parser.add_argument(
      '--platform',
      choices=choices,
      action=property_actions.StoreProperty(properties.VALUES.run.platform),
      default=platforms.PLATFORM_MANAGED,
      hidden=True,
      help=(
          'Target platform for running commands. '
          'Alternatively, set the property [run/platform]. '
      ),
  )


def AddKubeconfigFlags(parser):
  parser.add_argument(
      '--kubeconfig',
      hidden=True,
      help=(
          'The absolute path to your kubectl config file. If not specified, '
          'the colon- or semicolon-delimited list of paths specified by '
          '$KUBECONFIG will be used. If $KUBECONFIG is unset, this defaults to '
          '`{}`.'.format(_DEFAULT_KUBECONFIG_PATH)
      ),
  )
  parser.add_argument(
      '--context',
      hidden=True,
      help=(
          'The name of the context in your kubectl config file to use for '
          'connecting.'
      ),
  )


def AddRevisionSuffixArg(parser):
  parser.add_argument(
      '--revision-suffix',
      help=(
          'Specify the suffix of the revision name. Revision names always '
          'start with the service name automatically. For example, specifying '
          "[--revision-suffix=v1] for a service named 'helloworld', "
          "would lead to a revision named 'helloworld-v1'. Set empty string to "
          'clear the suffix and resume server-assigned naming.'
      ),
  )


def AddSandboxArg(parser, hidden=False):
  parser.add_argument(
      '--execution-environment',
      choices=_SANDBOX_CHOICES,
      hidden=hidden,
      help='Selects the execution environment where the application will run.',
  )


def AddVpcConnectorArg(parser):
  parser.add_argument(
      '--vpc-connector',
      help='Set a VPC connector for this resource.',
  )


def AddVpcConnectorArgs(parser):
  AddVpcConnectorArg(parser)
  parser.add_argument(
      '--clear-vpc-connector',
      action='store_true',
      help='Remove the VPC connector for this resource.',
  )


def AddEgressSettingsFlag(parser):
  """Adds a flag for configuring VPC egress for fully-managed."""
  parser.add_argument(
      '--vpc-egress',
      help=(
          'Specify which of the outbound traffic to send through Direct VPC'
          ' egress or the VPC connector for this resource. This resource must'
          ' have Direct VPC egress enabled or a VPC connector to set this flag.'
      ),
      choices={
          container_resource.EGRESS_SETTINGS_PRIVATE_RANGES_ONLY: (
              'Default option. Sends outbound traffic to private IP addresses'
              ' (RFC 1918 and Private Google Access IPs) through Direct VPC'
              ' egress or the VPC connector.\n\nTraffic to other Cloud Run'
              ' services might require additional configuration. See'
              ' https://cloud.google.com/run/docs/securing/private-networking#send_requests_to_other_services_and_services'
              ' for more information.'
          ),
          container_resource.EGRESS_SETTINGS_ALL_TRAFFIC: (
              'Sends all outbound traffic through Direct VPC egress or the VPC'
              ' connector.'
          ),
          container_resource.EGRESS_SETTINGS_ALL: (
              '(DEPRECATED) Sends all outbound traffic through Direct VPC'
              ' egress or the VPC connector. Provides the same functionality'
              " as '{all_traffic}'. Prefer to use '{all_traffic}'"
              ' instead.'.format(
                  all_traffic=container_resource.EGRESS_SETTINGS_ALL_TRAFFIC
              )
          ),
      },
  )


def SetSecretsFlag():
  return base.Argument(
      '--set-secrets',
      metavar='KEY=SECRET_NAME:SECRET_VERSION',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgDict(),
      help=(
          'Specify secrets to provide as environment variables. '
          "For example: '--set-secrets=ENV=mysecret:latest,"
          "OTHER_ENV=othersecret:1' "
          'will create an environment variable named ENV whose value is the '
          "latest version of secret 'mysecret' and an environment variable "
          "OTHER_ENV whose value is version of 1 of secret 'othersecret'."
      ),
  )


def AddSetSecretsFlag(parser):
  SetSecretsFlag().AddToParser(parser)


def SecretsFlags():
  """Creates flags for creating, updating, and deleting secrets."""
  return MapFlagsNoFile(
      group_help=(
          'Specify secrets to mount or provide as environment '
          "variables. Keys starting with a forward slash '/' are mount "
          'paths. All other keys correspond to environment variables. '
          'Values should be in the form SECRET_NAME:SECRET_VERSION. '
          'For example: '
          "'--update-secrets=/secrets/api/key=mysecret:latest,"
          "ENV=othersecret:1' "
          "will mount a volume at '/secrets/api' containing a file "
          "'key' with the latest version of secret 'mysecret'. "
          'An environment variable named ENV will also be created '
          "whose value is version 1 of secret 'othersecret'."
      ),
      flag_name='secrets',
  )


def AddSecretsFlags(parser):
  """Adds flags for creating, updating, and deleting secrets."""
  SecretsFlags().AddToParser(parser)


CONFIG_MAP_FLAGS = MapFlagsNoFile(
    group_help=(
        'Specify config map to mount or provide as environment '
        "variables. Keys starting with a forward slash '/' are mount "
        'paths. All other keys correspond to environment variables. '
        'The values associated with each of these should be in the '
        'form CONFIG_MAP_NAME:KEY_IN_CONFIG_MAP; you may omit the '
        'key within the config map to specify a mount of all keys '
        'within the config map. For example: '
        "'--update-config-maps=/my/path=myconfig,"
        "ENV=otherconfig:key.json' "
        "will create a volume with config map 'myconfig' "
        "and mount that volume at '/my/path'. Because no config map "
        "key was specified, all keys in 'myconfig' will be included. "
        'An environment variable named ENV will also be created '
        "whose value is the value of 'key.json' in 'otherconfig. Not "
        'supported on the fully managed version of Cloud Run.'
    ),
    flag_name='config-maps',
    hidden=True,
)


def AddDescriptionFlag(parser):
  parser.add_argument(
      '--description',
      help='Provides an optional, human-readable description of the service.',
  )


def AddMessageFlag(parser):
  parser.add_argument(
      '--message',
      hidden=True,
      help='Human-readable message describing the revision change.',
  )


def AddLabelsFlag(parser, extra_message=''):
  """Add only the --labels flag."""
  labels_util.GetCreateLabelsFlag(
      extra_message=extra_message, validate_keys=False, validate_values=False
  ).AddToParser(parser)


def AddLabelsFlags(parser):
  """Adds update command labels flags to an argparse parser.

  Args:
    parser: The argparse parser to add the flags to.
  """
  group = parser.add_group()
  add_group = group.add_mutually_exclusive_group()
  AddLabelsFlag(add_group, 'An alias to --update-labels.')
  labels_util.GetUpdateLabelsFlag(
      '', validate_keys=False, validate_values=False
  ).AddToParser(add_group)
  remove_group = group.add_mutually_exclusive_group()
  labels_util.GetClearLabelsFlag().AddToParser(remove_group)
  labels_util.GetRemoveLabelsFlag('').AddToParser(remove_group)


def AddGeneralAnnotationFlags(parser):
  """Adds the update command annotation flag to an argparse parser.

  Args:
    parser: The argparse parser to add the flags to.
  """
  parser.add_argument(
      '--update-annotations',
      metavar='KEY=VALUE',
      type=arg_parsers.ArgDict(),
      action=arg_parsers.UpdateAction,
      hidden=True,
      help=(
          'List of annotation KEY=VALUE pairs to update. If an annotation '
          'exists, its value is modified. Otherwise, a new annotation is '
          'created.'
      ),
  )


class ScaleValue:
  """Type for min/max-instances flag values."""

  def __init__(self, value):
    self.restore_default = value == 'default'
    if not self.restore_default:
      try:
        self.instance_count = int(value)
      except (TypeError, ValueError):
        raise serverless_exceptions.ArgumentError(
            "Instance count value %s is not an integer or 'default'." % value
        )

      if self.instance_count < 0:
        raise serverless_exceptions.ArgumentError(
            'Instance count value %s is negative.' % value
        )


class ServiceUtilizationValue:
  """Type for service scaling utilization target values."""

  _MAX_UTILIZATION = 0.95

  def __init__(self, value):
    self.restore_default = value == 'default'
    if value == 'disabled':
      self.utilization = float(0.0)
      return
    if not self.restore_default:
      try:
        self.utilization = float(value)
      except (TypeError, ValueError) as e:
        raise serverless_exceptions.ArgumentError(
            "Utilization value %s is not a decimal, 'default', or 'disabled'."
            % value
        ) from e

      if self.utilization != 0.0 and self.utilization < 0.1:
        raise serverless_exceptions.ArgumentError(
            'Utilization value %s is less than 0.1.' % value
        )
      if self.utilization > self._MAX_UTILIZATION:
        raise serverless_exceptions.ArgumentError(
            'Utilization value %s is greater than %.2f.'
            % (value, self._MAX_UTILIZATION)
        )


class ServiceCpuUtilizationValue(ServiceUtilizationValue):
  """Type for service CPU scaling utilization target values.

  The API caps the CPU utilization target at 0.90, which is lower than the cap
  for the other service scaling utilization targets.
  """

  _MAX_UTILIZATION = 0.90


class WorkerPoolUtilizationValue:
  """Type for worker pool scaling utilization target values."""

  def __init__(self, value):
    self.restore_default = value == 'default'
    if not self.restore_default:
      try:
        self.utilization = float(value)
      except (TypeError, ValueError) as e:
        raise serverless_exceptions.ArgumentError(
            "Utilization value %s is not a decimal or 'default'." % value
        ) from e


class ScalingValue:
  """Type for --scaling flag values.

  Input values could be 'auto' for automatic scaling, 'session' for session
  scaling, or an integer to support manual scaling mode with the integer value
  as instance count.
  """

  def __init__(self, value, allow_session=False):
    self.auto_scaling = value == 'auto'
    self.session_scaling = value == 'session' and allow_session
    if not self.auto_scaling and not self.session_scaling:
      try:
        self.instance_count = int(value)
      except (TypeError, ValueError) as exc:
        if allow_session:
          raise serverless_exceptions.ArgumentError(
              "Input value '%s' for --scaling flag is not an integer nor 'auto'"
              " nor 'session'." % value
          ) from exc
        raise serverless_exceptions.ArgumentError(
            "Input value '%s' for --scaling flag is not an integer nor 'auto'."
            % value
        ) from exc

      if self.instance_count < 0:
        if allow_session:
          raise serverless_exceptions.ArgumentError(
              "Input value '%s' for --scaling flag should be a positive integer"
              " or 'auto' or 'session'." % value
          )
        raise serverless_exceptions.ArgumentError(
            "Input value '%s' for --scaling flag should be a positive integer"
            " or 'auto'." % value
        )


class InstanceValue:
  """Type for --instances flag values."""

  def __init__(self, value):
    try:
      self.instance_count = int(value)
    except (TypeError, ValueError):
      raise serverless_exceptions.ArgumentError(
          "Input value '%s' for --instances flag is not an integer." % value
      )

    if self.instance_count < 0:
      raise serverless_exceptions.ArgumentError(
          'Input value for --instances flag should be a non-negative'
          ' integer. Input value: %s' % value
      )


def AddMinInstancesFlag(parser, resource_kind='service'):
  """Add min scaling flag."""
  resource = 'Service' if resource_kind == 'service' else 'Worker'
  parser.add_argument(
      '--min-instances',
      type=ScaleValue,
      help=(
          'The minimum number of container instances to run for this Revision '
          " or 'default' to remove. This setting is immutably set on each new "
          ' Revision and modifying its value will deploy a another Revision.'
          ' Consider using --min to set the minimum number of instances across'
          f' all revisions of the {resource} which may be modified dynamically.'
      ),
  )


def AddServiceMinMaxInstancesFlag(parser):
  """Add service-level min scaling flag."""
  parser.add_argument(
      '--min',
      type=ScaleValue,
      help=(
          'The minimum number of container instances to run for this Service '
          "or 'default' to remove. These instances will be divided among all "
          'Revisions receiving a percentage of traffic and can be modified '
          'without deploying a new Revision.'
      ),
  )

  parser.add_argument(
      '--service-min-instances',
      type=ScaleValue,
      hidden=True,
      help=(
          'The minimum number of container instances to run for this Service '
          "or 'default' to remove. These instances will be divided among all "
          'Revisions receiving a percentage of traffic and can be modified '
          'without deploying a new Revision.'
      ),
  )

  parser.add_argument(
      '--max',
      type=ScaleValue,
      help=(
          'The maximum number of container instances to run for this Service. '
          'This instance limit will be divided among all Revisions receiving a '
          'percentage of traffic and can be modified without deploying a new '
          'Revision.'
      ),
  )

  parser.add_argument(
      '--service-max-instances',
      type=ScaleValue,
      hidden=True,
      help=(
          'The maximum number of container instances for this Service to run. '
          'This instance limit will be divided among all Revisions receiving a '
          'percentage of traffic.'
      ),
  )


def AddWorkerPoolMinInstancesFlag(parser, *, hidden=False):
  """Add min instances flag for worker pools."""
  parser.add_argument(
      '--min',
      type=ScaleValue,
      hidden=hidden,
      help=(
          'The minimum number of container instances to run for this WorkerPool'
          " or 'default' to use system default of 1. These instances will be"
          ' divided among all Revisions receiving a percentage of instance'
          ' assignments and can be modified without deploying a new Revision.'
      ),
  )


def AddWorkerPoolMaxInstancesFlag(parser, *, hidden=False):
  """Add max instances flag for worker pools."""
  parser.add_argument(
      '--max',
      type=ScaleValue,
      hidden=hidden,
      help=(
          'The maximum number of container instances to run for this WorkerPool'
          " or 'default' to use system default of 100. This instance limit will"
          ' be divided among all Revisions receiving a percentage of instance'
          ' assignments and can be modified without deploying a new Revision. '
      ),
  )


def AddMaxInstancesFlag(parser, resource_kind='service'):
  """Add max scaling flag."""
  help_text = (
      'The maximum number of container instances for this Revision '
      "to run or 'default' to remove. This setting is immutably set on each "
      'new Revision and modifying its value will deploy another Revision. '
  )
  if resource_kind == 'worker':
    help_text = (
        'The maximum number of container instances for this Revision '
        "to run or 'default' to remove. This setting is immutably set on each "
        'new Revision and modifying its value will deploy another Revision. '
        'Consider using --max to set the maximum number of instances across '
        'all revisions of the Worker which may be modified dynamically.'
    )
  parser.add_argument(
      '--max-instances',
      type=ScaleValue,
      help=help_text,
  )


def AddScalingFlag(parser, release_track=base.ReleaseTrack.GA):
  """Add scaling flag for services."""
  allow_session = release_track == base.ReleaseTrack.ALPHA
  if allow_session:
    help_text = (
        'The scaling mode to use for this service. Flag value could be'
        ' either "auto" for automatic scaling, "session" for session'
        ' scaling, or a positive integer to configure manual scaling with'
        ' the given integer as a fixed instance count.'
    )
    scaling_type = functools.partial(ScalingValue, allow_session=True)
  else:
    help_text = (
        'The scaling mode to use for this service. Flag value could be'
        ' either "auto" for automatic scaling, or a positive integer to'
        ' configure manual scaling with the given integer as a fixed instance'
        ' count.'
    )
    scaling_type = ScalingValue
  parser.add_argument(
      '--scaling',
      type=scaling_type,
      help=help_text,
  )


def AddWorkerPoolScalingFlag(
    parser, release_track=base.ReleaseTrack.GA
) -> None:
  """Add scaling flag for worker pools."""
  if release_track == base.ReleaseTrack.ALPHA:
    help_text = (
        'The scaling mode to use for this WorkerPool. Flag value could be'
        ' either "auto" for automatic scaling, or a positive integer to'
        ' configure manual scaling with the given integer as a fixed instance'
        ' count. If "auto" is specified without any other scaling factor (CPU'
        ' utilization or a Pub/Sub subscription), it will default to CPU'
        ' utilization scaling with the system default target.'
    )
  else:
    help_text = (
        'The scaling mode to use for this WorkerPool. Flag value could be'
        ' either "auto" for automatic scaling, or a positive integer to'
        ' configure manual scaling with the given integer as a fixed instance'
        ' count. If "auto" is specified without any other scaling factor (CPU'
        ' utilization), it will default to CPU utilization scaling with the'
        ' system default target.'
    )
  parser.add_argument(
      '--scaling',
      type=ScalingValue,
      hidden=release_track not in (
          base.ReleaseTrack.ALPHA,
          base.ReleaseTrack.BETA,
      ),
      help=help_text,
  )


def AddInstancesFlag(parser):
  """Add instances flag for worker pools."""
  parser.add_argument(
      '--instances',
      type=InstanceValue,
      help=(
          'The number of instances to run for this WorkerPool. Flag value'
          ' should be a positive integer to configure manual scaling with the'
          ' given integer as a fixed instance count.'
      ),
  )


def CommandFlag():
  """Create a flag for specifying container's startup command."""
  return base.Argument(
      '--command',
      metavar='COMMAND',
      type=arg_parsers.ArgList(),
      action=arg_parsers.UpdateAction,
      help=(
          'Entrypoint for the container image. If not specified, the '
          "container image's default Entrypoint is run. "
          'To reset this field to its default, pass an empty string.'
      ),
  )


def AddCommandFlag(parser):
  """Add flags for specifying container's startup command."""
  CommandFlag().AddToParser(parser)


def WorkdirFlag():
  """Create a flag for specifying a container's working directory."""
  return base.Argument(
      '--workdir',
      help=(
          'Working directory of the container process. '
          "If not specified, the container image's default working directory "
          'is used. To reset this field to its default, pass an empty string.'
      ),
  )


def AddWorkdirFlag(parser):
  """Add a flag for specifying a container's working directory."""
  WorkdirFlag().AddToParser(parser)


def ArgsFlag(for_execution_overrides=False):
  """Creates a flag for specifying container's startup args."""
  help_text = (
      'Comma-separated arguments passed to the command run by the container'
      ' image.'
  )
  if for_execution_overrides:
    help_text += (
        ' If provided, an execution will be created with the input values.'
        ' Otherwise, the existing arguments of the job are used.'
    )
  else:
    help_text += (
        " If not specified and no '--command' is provided, the"
        " container image's default Cmd is used. Otherwise, if not specified,"
        ' no arguments are passed. To reset this field to its default, pass'
        ' an empty string.'
    )
  return base.Argument(
      '--args',
      metavar='ARG',
      type=arg_parsers.ArgList(),
      action=arg_parsers.UpdateAction,
      help=help_text,
  )


def AddArgsFlag(parser, for_execution_overrides=False):
  """Add flags for specifying container's startup args."""
  ArgsFlag(for_execution_overrides=for_execution_overrides).AddToParser(parser)


def SandboxLauncherFlag():
  """Add the --sandbox-launcher flag."""
  return base.Argument(
      '--sandbox-launcher',
      action=arg_parsers.StoreTrueFalseAction,
      help='Set the container as a sandbox supervisor to launch sandboxes.',
  )


def SandboxFlags():
  """Returns an argument group with all per-container sandbox flags."""
  help_text = """\
Sandbox Flags

The following flags configure the sandbox for a container. The container must
already be sandboxed, or be sandboxed by `--sandbox` in the same command, for
the other flags in this group to be accepted.

Settings that are not named are left unchanged, so a single flag can be updated
without restating the rest of the sandbox configuration.
"""
  group = base.ArgumentGroup(help=help_text, hidden=True)
  group.AddArgument(
      base.Argument(
          '--sandbox',
          action=arg_parsers.StoreTrueFalseAction,
          hidden=True,
          help=(
              'Run this container in a sandbox, isolating it from the host.'
              ' Specify `--no-sandbox` to remove the sandbox along with every'
              ' setting nested under it.'
          ),
      )
  )
  group.AddArgument(
      base.ChoiceArgument(
          '--sandbox-identity',
          choices=_SANDBOX_IDENTITY_CHOICES,
          hidden=True,
          help_str=(
              'Configure the identity given to the sandboxed container.'
              ' Defaults to `none`.'
          ),
      )
  )
  return group


def AddDeployHealthCheckFlag(parser):
  """Add flag enable and disable deploy health check."""
  parser.add_argument(
      '--deploy-health-check',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Schedules a single instance of the Revision and waits for it to'
          ' pass its startup probe for the deployment to succeed. If disabled,'
          ' the startup probe runs only when the revision is first started via'
          ' invocation or by setting min-instances. This check is enabled by'
          ' default when unspecified.'
      ),
  )


def AddDefaultUrlFlag(parser, resource_kind='service'):
  """Add flag enable and disable default url."""
  parser.add_argument(
      '--default-url',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          f'Toggles the default url for a run {resource_kind}. This is enabled'
          ' by default if not specified.'
      ),
  )


def AddInvokerIamCheckFlag(parser):
  """Add flag enable and disable invoker iam check."""
  parser.add_argument(
      '--invoker-iam-check',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Optionally disable invoker IAM checks. More info at '
          'https://cloud.google.com/run/docs/securing/managing-access#invoker_check.'
      ),
  )


def AddPublicFlag(parser):
  """Add flag to make the service public."""
  parser.add_argument(
      '--public',
      action='store_true',
      help=(
          'Make the service public by disabling invoker IAM checks and IAP. '
          'Equivalent to setting --no-invoker-iam-check and --no-iap.'
      ),
  )


def AddRegionsArg(parser, hidden=False):
  """Add a multi-regional 'regions' arg."""
  parser.add_argument(
      '--regions',
      hidden=hidden,
      help=(
          'Comma-separated list of regions in which the multi-region Service'
          ' can be found.'
      ),
  )


def AddAddRegionsArg(parser):
  parser.add_argument(
      '--add-regions',
      hidden=True,
      help='Additional regions to deploy the multi-region Service',
  )


def AddRemoveRegionsArg(parser):
  parser.add_argument(
      '--remove-regions',
      hidden=True,
      help='Existing egions to remove the multi-region Service from',
  )


def AddClientNameAndVersionFlags(parser):
  """Add flags for specifying the client name and version annotations."""
  parser.add_argument(
      '--client-name',
      hidden=True,
      help=(
          "Name of the client handling the deployment. Defaults to ``global'' "
          'if this and --client-version are both unspecified.'
      ),
  )
  parser.add_argument(
      '--client-version',
      hidden=True,
      help=(
          'Version of the client handling the deployment. Defaults to the'
          ' current gcloud version if this and --client-name are both'
          ' unspecified.'
      ),
  )


def AddCmekKeyFlag(parser, with_clear=True):
  """Add CMEK key flag."""
  policy_group = parser
  if with_clear:
    policy_group = parser.add_mutually_exclusive_group()
    policy_group.add_argument(
        '--clear-key',
        default=False,
        action='store_true',
        help='Remove any previously set CMEK key reference.',
    )
  policy_group.add_argument(
      '--key', help='CMEK key reference to encrypt the container with.'
  )


def AddCmekKeyRevocationActionTypeFlag(
    parser, with_clear=True, hidden=False
):
  """Add post CMEK key revocation action type flag."""
  policy_group = parser
  if with_clear:
    policy_group = parser.add_mutually_exclusive_group(hidden=hidden)
    policy_group.add_argument(
        '--clear-post-key-revocation-action-type',
        default=False,
        action='store_true',
        hidden=hidden,
        help='Remove any previously set post CMEK key revocation action type.',
    )
  policy_group.add_argument(
      '--post-key-revocation-action-type',
      choices=_POST_CMEK_KEY_REVOCATION_ACTION_TYPE_CHOICES,
      hidden=hidden,
      help='Action type after CMEK key revocation.',
  )


def AddEncryptionKeyShutdownHoursFlag(parser, with_clear=True, hidden=False):
  """Add Cmek key shutdown hours flag."""
  policy_group = parser
  if with_clear:
    policy_group = parser.add_mutually_exclusive_group(hidden=hidden)
    policy_group.add_argument(
        '--clear-encryption-key-shutdown-hours',
        default=False,
        action='store_true',
        hidden=hidden,
        help='Remove any previously set CMEK key shutdown hours setting.',
    )
  policy_group.add_argument(
      '--encryption-key-shutdown-hours',
      hidden=hidden,
      help=(
          'The number of hours to wait before an automatic shutdown server'
          ' after CMEK key revocation is detected.'
      ),
  )


def _PortValue(value):
  """Returns True if port value is an int within range or 'default'."""
  try:
    return value == 'default' or (1 <= int(value) <= 65535)
  except ValueError:
    return False


_DEFAULT_PORT_HELP = """Container port to receive requests at. Also sets
the $PORT environment variable. Must be a number between 1 and 65535, inclusive.
To unset this field, pass the special value "default".
If updating an existing service with a TCP startup probe pointing to the
previous container port, this will also update the probe port.
"""


def PortArg(help_text=_DEFAULT_PORT_HELP):
  """Port argument for overriding $PORT."""
  return base.Argument(
      '--port',
      type=arg_parsers.CustomFunctionValidator(
          _PortValue,
          'must be an integer between 1 and 65535, inclusive, or "default".',
      ),
      help=help_text,
  )


def AddPortFlag(parser, help_text=_DEFAULT_PORT_HELP):
  """Add port flag to override $PORT."""
  parser.add_argument(
      '--port',
      type=arg_parsers.CustomFunctionValidator(
          _PortValue,
          'must be an integer between 1 and 65535, inclusive, or "default".',
      ),
      help=help_text,
  )


def Http2Flag(resource_kind: str = 'service') -> base.Argument:
  """Create http/2 flag to set the port name."""
  return base.Argument(
      '--use-http2',
      action=arg_parsers.StoreTrueFalseAction,
      help=f'Whether to use HTTP/2 for connections to the {resource_kind}.',
  )


def AddHttp2Flag(parser):
  """Add http/2 flag to set the port name."""
  Http2Flag().AddToParser(parser)


def AddParallelismFlag(parser):
  """Add job parallelism/concurrency flag."""
  parser.add_argument(
      '--parallelism',
      type=arg_parsers.BoundedInt(lower_bound=0),
      help=(
          'Number of tasks that may run concurrently. Must be less than or'
          ' equal to the number of tasks. Set to 0 to unset.'
      ),
  )


def AddDelayExecutionFlag(parser):
  """Add job delay execution flag."""
  parser.add_argument(
      '--delay-execution',
      action=arg_parsers.StoreTrueFalseAction,
      help='True if the executions of the job can be delayed to start.',
  )


def AddTasksFlag(parser, for_execution_overrides=False):
  """Add job number of tasks flag which maps to job.spec.template.spec.task_count."""
  help_text = (
      'Number of tasks that must run to completion for the execution to be'
      ' considered done.'
  )
  if for_execution_overrides:
    help_text += (
        ' If provided, an execution will be created with this value. Otherwise'
        ' the existing task count of the job is used.'
    )
    parser.add_argument(
        '--tasks',
        type=arg_parsers.BoundedInt(lower_bound=1),
        help=help_text,
    )
  else:
    parser.add_argument(
        '--tasks',
        type=arg_parsers.BoundedInt(lower_bound=1),
        default=1,
        help=help_text,
    )


def AddMaxRetriesFlag(parser):
  """Add job max retries flag to specify number of task restarts."""
  parser.add_argument(
      '--max-retries',
      type=arg_parsers.BoundedInt(lower_bound=0),
      help=(
          'Number of times a task is allowed to restart in case of '
          'failure before being failed permanently. This applies per-task, not '
          'per-job. If set to 0, tasks will only run once and never be '
          'retried on failure.'
      ),
  )


def AddRestartPolicyFlag(parser):
  """Add instance restart policy flag."""
  parser.add_argument(
      '--restart-policy',
      choices=_RESTART_POLICY_CHOICES,
      metavar='POLICY',
      type=str.lower,
      help="""\
      Set the restart policy for the instance. If not specified, the default is
      `on-failure`.
      """,
  )


def AddWaitForCompletionFlag(parser, implies_execute_now=False):
  """Add job flag to poll until completion on create."""
  help_text = (
      'Wait until the execution has completed running before exiting. '
      'If not set, gcloud exits successfully when the execution has started.'
  )
  if implies_execute_now:
    help_text += '  Implies --execute-now.'
  parser.add_argument(
      '--wait', default=False, action='store_true', help=help_text
  )


def AddTaskTimeoutFlags(parser, for_execution_overrides=False):
  """Add job flags for job and task deadline."""
  help_text = (
      ' In the case of retries, this deadline applies to each attempt of a'
      ' task. If the task attempt does not complete within this time, it will'
      ' be killed. It is specified as a duration; for example, "10m5s" is ten'
      " minutes, and five seconds. If you don't specify a unit, seconds is"
      ' assumed. For example, "10" is 10 seconds.'
  )
  if for_execution_overrides:
    help_text = (
        'The existing maximum time (deadline) a job task attempt can run for.'
        ' If provided, an execution will be created with this value. Otherwise'
        ' existing maximum time of the job is used.'
        + help_text
    )
  else:
    help_text = (
        'Set the maximum time (deadline) a job task attempt can run for.'
        + help_text
    )
  parser.add_argument(
      '--task-timeout',
      type=arg_parsers.Duration(lower_bound='1s'),
      help=help_text,
  )


def AddBinAuthzPolicyFlags(parser, with_clear=True):
  """Add flags for BinAuthz."""
  policy_group = parser
  if with_clear:
    policy_group = parser.add_mutually_exclusive_group()
    policy_group.add_argument(
        '--clear-binary-authorization',
        default=False,
        action='store_true',
        help='Remove any previously set Binary Authorization policy.',
    )
  policy_group.add_argument(
      '--binary-authorization',
      metavar='POLICY',
      # Don't actually validate the value here, let that happen server-side
      # so the future change to support named policies will be backwards
      # compatible with older gcloud versions.
      help=(
          'Binary Authorization policy to check against. This must be set to '
          '"default".'
      ),
  )


def AddBinAuthzBreakglassFlag(parser):
  parser.add_argument(
      '--breakglass',
      metavar='JUSTIFICATION',
      help=(
          'Justification to bypass Binary Authorization policy constraints '
          'and allow the operation. See '
          'https://cloud.google.com/binary-authorization/docs/using-breakglass '
          'for more information. '
          'Next update or deploy command will automatically clear existing '
          'breakglass justification.'
      ),
  )


def AddVpcNetworkFlags(parser, resource_kind='service'):
  """Add flags for setting VPC network."""
  parser.add_argument(
      '--network',
      metavar='NETWORK',
      help=(
          'The VPC network that the Cloud Run {kind} will be able to send'
          ' traffic to. If --subnet is also specified, subnet must be a'
          ' subnetwork of the network specified by this --network flag. To'
          ' clear existing VPC network settings, use --clear-network.'.format(
              kind=resource_kind
          )
      ),
  )


def AddVpcSubnetFlags(parser, resource_kind='service'):
  """Add flags for setting VPC subnetwork."""
  parser.add_argument(
      '--subnet',
      metavar='SUBNET',
      help=(
          'The VPC subnetwork that the Cloud Run {kind} will get IPs from. The'
          ' subnetwork must be `/26` or larger. If --network is also specified,'
          ' subnet must be a subnetwork of the network specified by the'
          ' --network flag. If --network is not specified, network will be'
          ' looked up from this subnetwork. To clear existing VPC network'
          ' settings, use --clear-network.'.format(kind=resource_kind)
      ),
  )


def AddVpcNetworkTagsFlags(parser, resource_kind='service'):
  """Add flags for setting VPC network tags."""
  parser.add_argument(
      '--network-tags',
      metavar='TAG',
      type=arg_parsers.ArgList(),
      action=arg_parsers.UpdateAction,
      help=(
          'Applies the given network tags (comma separated) to the '
          'Cloud Run {kind}. '
          'To clear existing tags, use --clear-network-tags.'.format(
              kind=resource_kind
          )
      ),
  )


def AddClearVpcNetworkFlags(parser, resource_kind='service'):
  """Add flags for clearing VPC network."""
  parser.add_argument(
      '--clear-network',
      action='store_true',
      help=(
          'Disconnect this Cloud Run {kind} from the VPC network it is'
          ' connected to.'.format(kind=resource_kind)
      ),
  )


def AddClearVpcNetworkTagsFlags(parser, resource_kind='service'):
  """Add flags for clearing VPC network tags."""
  parser.add_argument(
      '--clear-network-tags',
      action='store_true',
      help=(
          'Clears all existing network tags from the Cloud Run {kind}. '.format(
              kind=resource_kind
          )
      ),
  )


def AddVpcNetworkGroupFlags(parser, resource_kind='service', is_update=False):
  """Add flags for all VPC network settings."""
  group = parser.add_argument_group('Direct VPC egress setting flags group.')
  AddVpcNetworkFlags(group, resource_kind)
  AddVpcSubnetFlags(group, resource_kind)
  if not is_update:
    AddVpcNetworkTagsFlags(group, resource_kind)
    return
  tags_group = group.add_mutually_exclusive_group()
  AddVpcNetworkTagsFlags(tags_group, resource_kind)
  AddClearVpcNetworkTagsFlags(tags_group, resource_kind)


def AddVpcNetworkGroupFlagsForCreate(parser, resource_kind='service'):
  """Add flags for all VPC network settings when creating a resource."""
  AddVpcNetworkGroupFlags(parser, resource_kind, is_update=False)


def AddVpcNetworkGroupFlagsForUpdate(parser, resource_kind='service'):
  """Add flags for all VPC network settings when updating a resource."""
  group = parser.add_mutually_exclusive_group()
  AddVpcNetworkGroupFlags(group, resource_kind, is_update=True)
  AddClearVpcNetworkFlags(group, resource_kind)


def AddCustomAudiencesFlag(parser):
  """Add flags for setting custom audiences."""
  repeated.AddPrimitiveArgs(
      parser,
      'Service',
      'custom-audiences',
      'custom audiences',
      auto_group_help=False,
      additional_help=(
          'These flags modify the custom audiences that can be '
          'used in the audience field of ID token for '
          'authenticated requests.'
      ),
  )


def AddSessionAffinityFlag(parser):
  """Add session affinity flag to enable session affinity."""
  parser.add_argument(
      '--session-affinity',
      action=arg_parsers.StoreTrueFalseAction,
      help='Whether to enable session affinity for connections to the service.',
  )


def AddRuntimeFlag(parser):
  """Add flags for Wasm runtime."""
  parser.add_argument(
      '--runtime',
      metavar='RUNTIME',
      hidden=True,
      help=(
          'The runtime to use. "wasm" for WebAssembly runtime, '
          '"default" for the default Linux runtime.'
      ),
  )


def AddOverflowScalingFlag(parser):
  """Add flag to enable overflow scaling."""
  parser.add_argument(
      '--overflow-scaling',
      hidden=True,
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Whether to start instances for new requests when no capacity is'
          ' available on existing instances. This behavior is enabled by'
          ' default i.e. Overflow instances will be started if a request cannot'
          ' be handled by the existing instances. Enables rapid scaling in'
          ' response to traffic spikes. When disabled, only Scheduled instances'
          ' will be started, based on the configured scaling factors and'
          ' targets. Use --overflow-scaling to enable and --no-overflow-scaling'
          ' to disable.'
      ),
  )


def AddCpuUtilizationFlag(parser, *, hidden=False) -> None:
  """Add flag to modify cpu utilization scaling target for services."""
  help_text = (
      'This represents the CPU utilization target threshold for scaling up'
      ' new instances. Set any value between 0.1 and 0.90 inclusive. To'
      ' unset this field, pass the special value "default". To disable this'
      ' scaling factor, pass the value "disabled". Please note that values'
      ' are rounded at the second decimal place. CPU and concurrency scaling'
      ' cannot both be disabled.'
  )
  parser.add_argument(
      '--scaling-cpu-target',
      hidden=hidden,
      type=ServiceCpuUtilizationValue,
      help=help_text,
  )


def AddWorkerPoolCpuUtilizationFlag(parser, *, hidden=False) -> None:
  """Add flag to modify cpu utilization scaling target for worker pools."""
  help_text = (
      'This represents the CPU utilization target threshold for scaling up'
      ' new instances. Set a value between 0.1 and 0.90 inclusive, or "default"'
      ' to use the system default target. Values are rounded to the second'
      ' decimal place.'
  )
  parser.add_argument(
      '--scaling-cpu-target',
      hidden=hidden,
      type=WorkerPoolUtilizationValue,
      help=help_text,
  )


def AddWorkerPoolClearCpuUtilizationFlag(parser, *, hidden=False) -> None:
  """Add flag to clear cpu utilization scaling target for worker pools."""
  help_text = 'Clears the CPU utilization scaling target.'
  parser.add_argument(
      '--clear-scaling-cpu-target',
      action='store_true',
      hidden=hidden,
      help=help_text,
  )


def AddWorkerPoolAddPubsubSubscriptionFlag(parser, *, hidden=False) -> None:
  """Add flag to add a Pub/Sub scaling subscription to a worker pool."""
  parser.add_argument(
      '--add-scaling-pubsub-subscription',
      hidden=hidden,
      type=arg_parsers.ArgDict(required_keys=['subscription']),
      action='append',
      metavar='KEY=VALUE',
      help=(
          'Adds a Pub/Sub subscription scaling target to the worker pool. To'
          ' add more than one subscription, specify this flag multiple times.'
          ' This feature is in private preview and is only available to'
          ' allowlisted projects. Contact your account team or support to get'
          ' your project allowlisted. Keys supported:\n\n'
          '*subscription*::: (Required) The Pub/Sub subscription name or'
          ' resource name (e.g. `my-sub` or'
          ' `projects/PROJECT/subscriptions/my-sub`).\n\n'
          '*target*::: (Optional) The target value for the unacknowledged'
          ' messages backlog per instance. Set to a positive integer, or'
          ' "default". If omitted or set to "default", the system default'
          ' target is used.'
      ),
  )


def AddWorkerPoolRemovePubsubSubscriptionFlag(parser, *, hidden=False) -> None:
  """Add flag to remove Pub/Sub scaling subscriptions from a worker pool."""
  parser.add_argument(
      '--remove-scaling-pubsub-subscription',
      hidden=hidden,
      type=arg_parsers.ArgList(),
      action=arg_parsers.UpdateAction,
      metavar='SUBSCRIPTION',
      help=(
          'Removes one or more Pub/Sub scaling subscriptions from the worker'
          ' pool. Subscriptions can be specified as a name (e.g. `my-sub`) or'
          ' full resource name (e.g. `projects/PROJECT/subscriptions/my-sub`).'
          ' Specify a comma-separated list or pass the flag multiple times.'
          ' This feature is in private preview and is only available to'
          ' allowlisted projects. Contact your account team or support to get'
          ' your project allowlisted.'
      ),
  )


def AddWorkerPoolClearPubsubSubscriptionsFlag(parser, *, hidden=False) -> None:
  """Add flag to clear all Pub/Sub scaling subscriptions from a worker pool."""
  parser.add_argument(
      '--clear-scaling-pubsub-subscriptions',
      hidden=hidden,
      action='store_true',
      default=False,
      help=(
          'Clears all Pub/Sub scaling subscriptions from the worker pool. This'
          ' feature is in private preview and is only available to allowlisted'
          ' projects. Contact your account team or support to get your project'
          ' allowlisted.'
      ),
  )


def AddConcurrencyUtilizationFlag(parser):
  """Add flag to modify scaling concurrency utilization."""
  parser.add_argument(
      '--scaling-concurrency-target',
      type=ServiceUtilizationValue,
      help=(
          'This represents the concurrency utilization target threshold for'
          ' scaling up new instances. Set any value between 0.1 and 0.95'
          ' inclusive. To unset this field, pass the special value "default".'
          ' To disable this scaling factor, pass the value "disabled". Please'
          ' note that values are rounded at the second decimal place, and that'
          ' CPU and concurrency scaling cannot both be disabled.'
      ),
  )


def HasChanges(args, flags):
  """True iff any of the passed flags are set."""
  return any(FlagIsExplicitlySet(args, flag) for flag in flags)


def HasEnvChanges(args):
  """True iff any of the env var flags are set."""
  env_flags = [
      'update_env_vars',
      'set_env_vars',
      'remove_env_vars',
      'clear_env_vars',
      'env_vars_file',
  ]
  return HasChanges(args, env_flags)


def HasCloudSQLChanges(args):
  """True iff any of the cloudsql flags are set."""
  instances_flags = [
      'add_cloudsql_instances',
      'set_cloudsql_instances',
      'remove_cloudsql_instances',
      'clear_cloudsql_instances',
  ]
  return HasChanges(args, instances_flags)


def EnabledCloudSqlApiRequired(args):
  """True iff flags that add or set cloud sql instances are set."""
  instances_flags = (
      'add_cloudsql_instances',
      'set_cloudsql_instances',
  )
  return HasChanges(args, instances_flags)


def HasLabelChanges(args):
  """True iff any of the label flags are set."""
  label_flags = ['labels', 'update_labels', 'clear_labels', 'remove_labels']
  return HasChanges(args, label_flags)


def HasSecretsChanges(args):
  """True iff any of the secret flags are set."""
  secret_flags = [
      'update_secrets',
      'set_secrets',
      'remove_secrets',
      'clear_secrets',
  ]
  return HasChanges(args, secret_flags)


def _HasConfigMapsChanges(args):
  """True iff any of the config maps flags are set."""
  config_maps_flags = [
      'update_config_maps',
      'set_config_maps',
      'remove_config_maps',
      'clear_config_maps',
  ]
  return HasChanges(args, config_maps_flags)


def _HasTrafficTagsChanges(args):
  """True iff any of the traffic tags flags are set."""
  tags_flags = ['update_tags', 'set_tags', 'remove_tags', 'clear_tags']
  return HasChanges(args, tags_flags)


def _HasTrafficChanges(args):
  """True iff any of the traffic flags are set."""
  traffic_flags = ['to_revisions', 'to_tags', 'to_latest']
  return HasChanges(args, traffic_flags) or _HasTrafficTagsChanges(args)


def HasInstanceSplitChanges(args):
  """True iff any of the instance split flags are set."""
  traffic_flags = ['to_revisions', 'to_latest']
  return HasChanges(args, traffic_flags)


def _HasCustomAudiencesChanges(args):
  """True iff any of the custom audiences flags are set."""
  instances_flags = [
      'add_custom_audiences',
      'set_custom_audiences',
      'remove_custom_audiences',
      'clear_custom_audiences',
  ]
  return HasChanges(args, instances_flags)


def HasExecutionOverrides(args):
  overrides_flags = [
      'args',
      'update_env_vars',
      'task_timeout',
      'tasks',
      'delay_execution',
  ]
  return HasChanges(args, overrides_flags) or FlagIsExplicitlySet(
      args, 'containers'
  )


def HasContainerOverrides(args):
  return HasTopLevelContainerOverride(args) or FlagIsExplicitlySet(
      args, 'containers'
  )


def HasTopLevelContainerOverride(args):
  overrides_flags = [
      'args',
      'update_env_vars',
  ]
  return HasChanges(args, overrides_flags)


def _GetEnvChanges(args, **kwargs):
  """Return config_changes.EnvVarLiteralChanges for given args."""
  return config_changes.EnvVarLiteralChanges(
      updates=StripKeys(
          getattr(args, 'update_env_vars', None)
          or args.set_env_vars
          or args.env_vars_file
          or {}
      ),
      removes=MapLStrip(getattr(args, 'remove_env_vars', None) or []),
      clear_others=bool(
          args.set_env_vars or args.env_vars_file or args.clear_env_vars
      ),
      **kwargs,
  )


def _GetScalingChanges(args):
  """Returns the list of changes for scaling for given args."""
  result = []
  if 'min_instances' in args and args.min_instances is not None:
    scale_value = args.min_instances
    if scale_value.restore_default or scale_value.instance_count == 0:
      result.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.MIN_SCALE_ANNOTATION
          )
      )
    else:
      result.append(
          config_changes.SetTemplateAnnotationChange(
              revision.MIN_SCALE_ANNOTATION, str(scale_value.instance_count)
          )
      )
  if 'max_instances' in args and args.max_instances is not None:
    scale_value = args.max_instances
    if scale_value.restore_default:
      result.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.MAX_SCALE_ANNOTATION
          )
      )
    else:
      result.append(
          config_changes.SetTemplateAnnotationChange(
              revision.MAX_SCALE_ANNOTATION, str(scale_value.instance_count)
          )
      )
  return result


def _GetServiceScalingChanges(args):
  """Return the changes for service-level scaling for the given args."""
  result = []
  min_scale_value = getattr(args, 'service_min_instances', None) or getattr(
      args, 'min', None
  )
  if min_scale_value is not None:
    if min_scale_value.restore_default or min_scale_value.instance_count == 0:
      result.append(
          config_changes.DeleteAnnotationChange(
              service.SERVICE_MIN_SCALE_ANNOTATION
          )
      )
    else:
      result.append(
          config_changes.SetAnnotationChange(
              service.SERVICE_MIN_SCALE_ANNOTATION,
              str(min_scale_value.instance_count),
          )
      )

  max_scale_value = getattr(args, 'service_max_instances', None) or getattr(
      args, 'max', None
  )
  if max_scale_value is not None:
    if getattr(args, 'scaling', None) and not args.scaling.auto_scaling:
      # TODO(b/373873152): this validation should expand to service min instance
      # once we enforce the use of manual instance count for manual scaling.
      raise serverless_exceptions.ConfigurationError(
          'Cannot set service max instances when scaling mode is manual.'
      )
    result.append(
        config_changes.SetAnnotationChange(
            service.SERVICE_MAX_SCALE_ANNOTATION,
            str(max_scale_value.instance_count),
        )
    )
  if 'scaling' in args and args.scaling is not None:
    scaling_val = args.scaling
    # Automatic scaling mode
    if scaling_val.auto_scaling:
      # Remove manual instance count annotation
      result.append(
          config_changes.DeleteAnnotationChange(
              service.MANUAL_INSTANCE_COUNT_ANNOTATION
          )
      )
      result.append(
          config_changes.SetAnnotationChange(
              service.SERVICE_SCALING_MODE_ANNOTATION,
              _SCALING_MODE_AUTOMATIC,
          )
      )
    # Session scaling mode
    elif scaling_val.session_scaling:
      # Remove manual instance count annotation
      result.append(
          config_changes.DeleteAnnotationChange(
              service.MANUAL_INSTANCE_COUNT_ANNOTATION
          )
      )
      result.append(
          config_changes.SetAnnotationChange(
              service.SERVICE_SCALING_MODE_ANNOTATION,
              _SCALING_MODE_SESSION,
          )
      )
    # Manual scaling mode with flag value as an instance count.
    else:
      # Remove service min annotation
      result.append(
          config_changes.DeleteAnnotationChange(
              service.SERVICE_MIN_SCALE_ANNOTATION
          )
      )
      # Remove service max annotation
      result.append(
          config_changes.DeleteAnnotationChange(
              service.SERVICE_MAX_SCALE_ANNOTATION
          )
      )
      # Add scaling mode 'manual' and manual instance count annotation
      result.append(
          config_changes.SetAnnotationChange(
              service.SERVICE_SCALING_MODE_ANNOTATION,
              _SCALING_MODE_MANUAL,
          )
      )
      result.append(
          config_changes.SetAnnotationChange(
              service.MANUAL_INSTANCE_COUNT_ANNOTATION,
              str(scaling_val.instance_count),
          )
      )
  return result


def _IsVolumeMountKey(key):
  """Returns True if the key refers to a volume mount."""
  return key.startswith('/')


def _ValidatedMountPoint(key):
  if _IsVolumeMountKey(key):
    segments = key.split('/')
    too_short = len(segments) < 3
    if not too_short:
      disallowed = {'', '.', '..'}
      all_legal_segments = all(seg not in disallowed for seg in segments[1:])
      if all_legal_segments:
        return key
  raise serverless_exceptions.ConfigurationError(
      'Mount path [{}] must be in the form /<mountPath>/<path>'.format(key)
  )


def _GetSecretsChanges(
    args, container_name=None, release_track=base.ReleaseTrack.GA
):
  """Return secret env var and volume changes for given args."""
  volume_kwargs = {}
  env_kwargs = {}

  updates = StripKeys(
      getattr(args, 'update_secrets', None) or args.set_secrets or {}
  )
  volume_kwargs['updates'] = {
      k: secrets_mapping.ReachableSecret(
          v, _ValidatedMountPoint(k), release_track=release_track
      )
      for k, v in updates.items()
      if _IsVolumeMountKey(k)
  }
  env_kwargs['updates'] = {
      k: secrets_mapping.ReachableSecret(v, k, release_track=release_track)
      for k, v in updates.items()
      if not _IsVolumeMountKey(k)
  }

  removes = MapLStrip(getattr(args, 'remove_secrets', None) or [])
  volume_kwargs['removes'] = [k for k in removes if _IsVolumeMountKey(k)]
  env_kwargs['removes'] = [k for k in removes if not _IsVolumeMountKey(k)]

  clear_others = bool(args.set_secrets or args.clear_secrets)
  env_kwargs['clear_others'] = clear_others
  volume_kwargs['clear_others'] = clear_others

  secret_changes = []
  if any(env_kwargs.values()):
    secret_changes.append(
        config_changes.SecretEnvVarChanges(
            container_name=container_name, **env_kwargs
        )
    )
  if any(volume_kwargs.values()):
    secret_changes.append(
        config_changes.SecretVolumeChanges(
            container_name=container_name, **volume_kwargs
        )
    )
  return secret_changes


def _GetConfigMapsChanges(args):
  """Return config map env var and volume changes for given args."""
  volume_kwargs = {}
  env_kwargs = {}

  updates = StripKeys(
      getattr(args, 'update_config_maps', None) or args.set_config_maps or {}
  )
  volume_kwargs['updates'] = {
      k: v for k, v in updates.items() if _IsVolumeMountKey(k)
  }
  env_kwargs['updates'] = {
      k: v for k, v in updates.items() if not _IsVolumeMountKey(k)
  }

  removes = MapLStrip(getattr(args, 'remove_config_maps', None) or [])
  volume_kwargs['removes'] = [k for k in removes if _IsVolumeMountKey(k)]
  env_kwargs['removes'] = [k for k in removes if not _IsVolumeMountKey(k)]

  clear_others = bool(args.set_config_maps or args.clear_config_maps)
  env_kwargs['clear_others'] = clear_others
  volume_kwargs['clear_others'] = clear_others

  config_maps_changes = []
  if any(env_kwargs.values()):
    config_maps_changes.append(
        config_changes.ConfigMapEnvVarChanges(**env_kwargs)
    )
  if any(volume_kwargs.values()):
    config_maps_changes.append(
        config_changes.ConfigMapVolumeChanges(**volume_kwargs)
    )
  return config_maps_changes


def _GetOverFlowScalingChanges(args):
  """Return overflow scaling changes for given args."""
  config_maps_changes = []
  if FlagIsExplicitlySet(args, 'overflow_scaling'):
    config_maps_changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.OVERFLOW_SCALING_ANNOTATION,
            str(args.overflow_scaling).lower(),
        )
    )
  return config_maps_changes


def _GetCpuUtilizationChanges(args):
  """Return cpu utilization scaling changes for given args."""
  config_maps_changes = []
  if FlagIsExplicitlySet(args, 'scaling_cpu_target'):
    if args.scaling_cpu_target.restore_default:
      config_maps_changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.CPU_UTILIZATION_ANNOTATION
          )
      )
    else:
      config_maps_changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.CPU_UTILIZATION_ANNOTATION,
              str(args.scaling_cpu_target.utilization),
          )
      )
  return config_maps_changes


def _GetConcurrencyUtilizationChanges(args):
  """Return concurrency utilization scaling changes for given args."""
  config_maps_changes = []
  if FlagIsExplicitlySet(args, 'scaling_concurrency_target'):
    if args.scaling_concurrency_target.restore_default:
      config_maps_changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.CONCURRENCY_UTILIZATION_ANNOTATION
          )
      )
    else:
      config_maps_changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.CONCURRENCY_UTILIZATION_ANNOTATION,
              str(args.scaling_concurrency_target.utilization),
          )
      )
  return config_maps_changes


def PromptToEnableApi(service_name):
  """Prompts to enable the API and throws if the answer is no.

  Args:
    service_name: str, The service token of the API to prompt for.
  """
  if not properties.VALUES.core.should_prompt_to_enable_api.GetBool():
    return

  project = properties.VALUES.core.project.Get(required=True)
  # Don't prompt to enable an already enabled API
  if not enable_api.IsServiceEnabled(project, service_name):
    if console_io.PromptContinue(
        default=False,
        cancel_on_no=True,
        prompt_string=(
            'API [{}] not enabled on project [{}]. '
            'Would you like to enable and retry (this will take a '
            'few minutes)?'
        ).format(service_name, project),
    ):
      enable_api.EnableService(project, service_name)


_CLOUD_SQL_API_SERVICE_TOKEN = 'sql-component.googleapis.com'
_CLOUD_SQL_ADMIN_API_SERVICE_TOKEN = 'sqladmin.googleapis.com'


def CheckCloudSQLApiEnablement():
  if not properties.VALUES.core.should_prompt_to_enable_api.GetBool():
    return
  try:
    PromptToEnableApi(_CLOUD_SQL_API_SERVICE_TOKEN)
    PromptToEnableApi(_CLOUD_SQL_ADMIN_API_SERVICE_TOKEN)
  except (
      services_exceptions.GetServicePermissionDeniedException,
      apitools_exceptions.HttpError,
  ):
    log.status.Print(
        'Skipped validating Cloud SQL API and Cloud SQL Admin API'
        ' enablement due to an issue contacting the Service Usage '
        ' API. Please ensure the Cloud SQL API and Cloud SQL Admin'
        ' API are activated (see '
        'https://console.cloud.google.com/apis/dashboard).'
    )


def _GetTrafficChanges(args):
  """Returns a changes for traffic assignment based on the flags."""
  update_tags = args.update_tags or args.set_tags or {}
  remove_tags = args.remove_tags or []
  clear_other_tags = bool(args.set_tags) or args.clear_tags
  by_tag = False
  if args.to_latest:
    # Mutually exclusive flag with to-revisions, to-tags
    new_percentages = {traffic.LATEST_REVISION_KEY: 100}
  elif args.to_revisions:
    new_percentages = args.to_revisions
  elif FlagIsExplicitlySet(args, 'to_tags'):
    new_percentages = args.to_tags
    by_tag = True
  else:
    new_percentages = {}

  return config_changes.TrafficChanges(
      new_percentages,
      by_tag,
      update_tags,
      remove_tags,
      clear_other_tags,
  )


def _GetIngressChanges(args):
  """Returns changes to ingress traffic allowed based on the flags."""
  platform = platforms.GetPlatform()
  if platform == platforms.PLATFORM_MANAGED:
    return config_changes.SetAnnotationChange(
        service.INGRESS_ANNOTATION, args.ingress
    )
  elif args.ingress == service.INGRESS_INTERNAL:
    return config_changes.EndpointVisibilityChange(True)
  elif args.ingress == service.INGRESS_ALL:
    return config_changes.EndpointVisibilityChange(False)
  else:
    raise serverless_exceptions.ConfigurationError(
        'Ingress value `{}` is not supported on platform `{}`.'.format(
            args.ingress, platform
        )
    )


def _GetBaseImagesToSet(container_args):
  """Returns a dict of base images to set."""

  return {
      name: args.base_image
      for (name, args) in container_args.items()
      if hasattr(args, 'base_image') and args.base_image
  }


def _GetBaseImagesToClear(container_args):
  """Returns a list of containers to clear base images from."""

  return [
      name
      for name, args in container_args.items()
      if hasattr(args, 'clear_base_image') and args.clear_base_image
  ]


def _GetBaseImageChanges(args):
  """Returns changes to base image based on the flags."""
  base_images_to_set = _GetBaseImagesToSet(args.containers)
  base_images_to_clear = _GetBaseImagesToClear(args.containers)
  if base_images_to_set or base_images_to_clear:
    return [
        config_changes.BaseImagesAnnotationChange(
            updates=base_images_to_set, deletes=base_images_to_clear
        ),
    ]
  return []


def _PrependClientNameAndVersionChange(args, changes):
  """Set client name and version regardless of whether or not it was specified."""
  if 'client_name' in args:
    is_either_specified = args.IsSpecified('client_name') or args.IsSpecified(
        'client_version'
    )
    changes.insert(
        0,
        config_changes.SetClientNameAndVersionAnnotationChange(
            args.client_name if is_either_specified else 'gcloud',
            args.client_version
            if is_either_specified
            else config.CLOUD_SDK_VERSION,
            set_on_template=config_changes.AdjustsTemplate(changes),
        ),
    )


_SANDBOX_FLAG_DESTS = (
    'sandbox',
    'sandbox_identity',
)


def _GetSandboxChanges(args, container_name=None):
  """Returns sandbox config changes for args, if any sandbox flag is set.

  All sandbox flags are folded into a single change so that the changer can
  resolve them against each other and against the container's existing sandbox
  configuration.

  Args:
    args: The parsed args to read the sandbox flags from.
    container_name: Name of the container to modify, or None for the primary
      container.
  """
  if not any(FlagIsExplicitlySet(args, dest) for dest in _SANDBOX_FLAG_DESTS):
    return []
  return [
      config_changes.ContainerSandboxChange(
          sandbox=getattr(args, 'sandbox', None),
          identity=getattr(args, 'sandbox_identity', None),
          container_name=container_name,
      )
  ]


def _GetConfigurationChanges(args, release_track=base.ReleaseTrack.GA):
  """Returns a list of changes shared by multiple resources, based on the flags set."""
  changes = []

  # FlagIsExplicitlySet can't be used here because args.image is also set from
  # code in deploy.py.
  if hasattr(args, 'image') and args.image is not None:
    changes.append(config_changes.ImageChange(args.image))

  if HasEnvChanges(args):
    changes.append(_GetEnvChanges(args))

  if HasCloudSQLChanges(args):
    region = GetRegion(args)
    project = getattr(
        args, 'project', None
    ) or properties.VALUES.core.project.Get(required=True)
    if EnabledCloudSqlApiRequired(args):
      CheckCloudSQLApiEnablement()
    changes.append(
        config_changes.CloudSQLChanges.FromArgs(
            project=project, region=region, args=args
        )
    )

  # we need to sandwich secrets changes between removing and adding volumes
  # because secrets changes can also impact volumes
  if (
      FlagIsExplicitlySet(args, 'remove_volume_mount')
      and args.remove_volume_mount
  ) or (
      FlagIsExplicitlySet(args, 'clear_volume_mounts')
      and args.clear_volume_mounts
  ):
    changes.append(
        config_changes.RemoveVolumeMountChange(
            removed_mounts=args.remove_volume_mount,
            clear_mounts=args.clear_volume_mounts,
        )
    )
  if (FlagIsExplicitlySet(args, 'remove_volume') and args.remove_volume) or (
      FlagIsExplicitlySet(args, 'clear_volumes') and args.clear_volumes
  ):
    changes.append(
        config_changes.RemoveVolumeChange(
            args.remove_volume, args.clear_volumes
        )
    )
  if HasSecretsChanges(args):
    changes.extend(_GetSecretsChanges(args, release_track=release_track))
  if FlagIsExplicitlySet(args, 'add_volume') and args.add_volume:
    # Volume names must be generated before calling AddVolumeChange
    _ValidateAndMaybeGenerateVolumeNames(args)
    changes.append(
        config_changes.AddVolumeChange(args.add_volume, release_track)
    )
    _MaybeAddVolumeMountChange(args, changes)

  if FlagIsExplicitlySet(args, 'add_volume_mount') and args.add_volume_mount:
    changes.append(
        config_changes.AddVolumeMountChange(new_mounts=args.add_volume_mount)
    )
  if _HasConfigMapsChanges(args):
    changes.extend(_GetConfigMapsChanges(args))

  if 'cpu' in args and args.cpu:
    changes.append(config_changes.ResourceChanges(cpu=args.cpu))
  if 'memory' in args and args.memory:
    changes.append(config_changes.ResourceChanges(memory=args.memory))
  if 'gpu' in args and args.gpu:
    changes.append(config_changes.ResourceChanges(gpu=args.gpu))
    if args.gpu == '0':
      changes.append(config_changes.GpuTypeChange(gpu_type=''))
      changes.append(
          config_changes.GpuZonalRedundancyChange(gpu_zonal_redundancy=None)
      )
  if FlagIsExplicitlySet(args, 'sandbox_launcher'):
    changes.append(
        config_changes.SandboxLauncherChange(
            sandbox_launcher=args.sandbox_launcher
        )
    )
  changes.extend(_GetSandboxChanges(args))
  if FlagIsExplicitlySet(args, 'gpu_zonal_redundancy'):
    changes.append(
        config_changes.GpuZonalRedundancyChange(
            gpu_zonal_redundancy=args.gpu_zonal_redundancy
        )
    )
  if FlagIsExplicitlySet(args, 'startup_probe'):
    if args.startup_probe:
      changes.append(
          config_changes.StartupProbeChanges(settings=args.startup_probe)
      )
    else:
      changes.append(config_changes.StartupProbeChanges(clear=True))
  if FlagIsExplicitlySet(args, 'liveness_probe'):
    if args.liveness_probe:
      changes.append(
          config_changes.LivenessProbeChanges(settings=args.liveness_probe)
      )
    else:
      changes.append(config_changes.LivenessProbeChanges(clear=True))
  if FlagIsExplicitlySet(args, 'readiness_probe'):
    if args.readiness_probe:
      changes.append(
          config_changes.ReadinessProbeChanges(settings=args.readiness_probe)
      )
    else:
      changes.append(config_changes.ReadinessProbeChanges(clear=True))
  if 'service_account' in args and args.service_account:
    changes.append(
        config_changes.ServiceAccountChanges(
            service_account=args.service_account
        )
    )
  if HasLabelChanges(args):
    additions = (
        args.labels
        if FlagIsExplicitlySet(args, 'labels')
        else args.update_labels
    )
    diff = labels_util.Diff(
        additions=additions,
        subtractions=args.remove_labels if 'remove_labels' in args else [],
        clear=args.clear_labels if 'clear_labels' in args else False,
    )
    if diff.MayHaveUpdates():
      changes.append(config_changes.LabelChanges(diff))
  if 'vpc_connector' in args and args.vpc_connector:
    changes.append(config_changes.VpcConnectorChange(args.vpc_connector))
  if FlagIsExplicitlySet(args, 'vpc_egress'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            container_resource.EGRESS_SETTINGS_ANNOTATION, args.vpc_egress
        )
    )
  if 'clear_vpc_connector' in args and args.clear_vpc_connector:
    # MUST be after 'vpc_egress' change.
    changes.append(config_changes.ClearVpcConnectorChange())
  if 'command' in args and args.command is not None:
    # Allow passing an empty string here to reset the field
    changes.append(config_changes.ContainerCommandChange(args.command))
  if 'args' in args and args.args is not None:
    # Allow passing an empty string here to reset the field
    changes.append(config_changes.ContainerArgsChange(args.args))
  if 'workdir' in args and args.workdir is not None:
    # Allow passing an empty string here to reset the field
    changes.append(config_changes.ContainerWorkdirChange(args.workdir))
  if FlagIsExplicitlySet(args, 'binary_authorization'):
    changes.append(
        config_changes.SetAnnotationChange(
            k8s_object.BINAUTHZ_POLICY_ANNOTATION, args.binary_authorization
        )
    )
  if FlagIsExplicitlySet(args, 'clear_binary_authorization'):
    changes.append(
        config_changes.DeleteAnnotationChange(
            k8s_object.BINAUTHZ_POLICY_ANNOTATION
        )
    )
  if FlagIsExplicitlySet(args, 'breakglass'):
    changes.append(
        config_changes.SetAnnotationChange(
            k8s_object.BINAUTHZ_BREAKGLASS_ANNOTATION, args.breakglass
        )
    )
  if FlagIsExplicitlySet(args, 'key'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            container_resource.CMEK_KEY_ANNOTATION, args.key
        )
    )
  if FlagIsExplicitlySet(args, 'post_key_revocation_action_type'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            container_resource.POST_CMEK_KEY_REVOCATION_ACTION_TYPE_ANNOTATION,
            args.post_key_revocation_action_type,
        )
    )
  if FlagIsExplicitlySet(args, 'encryption_key_shutdown_hours'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            container_resource.ENCRYPTION_KEY_SHUTDOWN_HOURS_ANNOTATION,
            args.encryption_key_shutdown_hours,
        )
    )
  if FlagIsExplicitlySet(args, 'clear_key'):
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.CMEK_KEY_ANNOTATION
        )
    )
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.POST_CMEK_KEY_REVOCATION_ACTION_TYPE_ANNOTATION
        )
    )
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.ENCRYPTION_KEY_SHUTDOWN_HOURS_ANNOTATION
        )
    )
  if FlagIsExplicitlySet(args, 'clear_post_key_revocation_action_type'):
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.POST_CMEK_KEY_REVOCATION_ACTION_TYPE_ANNOTATION
        )
    )
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.ENCRYPTION_KEY_SHUTDOWN_HOURS_ANNOTATION
        )
    )
  if FlagIsExplicitlySet(args, 'clear_encryption_key_shutdown_hours'):
    changes.append(
        config_changes.DeleteTemplateAnnotationChange(
            container_resource.ENCRYPTION_KEY_SHUTDOWN_HOURS_ANNOTATION
        )
    )
  if FlagIsExplicitlySet(args, 'description'):
    changes.append(
        config_changes.SetAnnotationChange(
            k8s_object.DESCRIPTION_ANNOTATION, args.description
        )
    )
  if 'execution_environment' in args and args.execution_environment:
    changes.append(config_changes.SandboxChange(args.execution_environment))
  if (
      FlagIsExplicitlySet(args, 'network')
      or FlagIsExplicitlySet(args, 'subnet')
      or FlagIsExplicitlySet(args, 'network_tags')
      or FlagIsExplicitlySet(args, 'clear_network_tags')
  ):
    network_tags_is_set = FlagIsExplicitlySet(args, 'clear_network_tags')
    network_tags = None
    if FlagIsExplicitlySet(args, 'network_tags'):
      network_tags_is_set = True
      network_tags = args.network_tags
    changes.append(
        config_changes.NetworkInterfacesChange(
            FlagIsExplicitlySet(args, 'network'),
            args.network,
            FlagIsExplicitlySet(args, 'subnet'),
            args.subnet,
            network_tags_is_set,
            network_tags,
        )
    )
  if 'clear_network' in args and args.clear_network:
    # MUST be after 'vpc_egress' change.
    changes.append(config_changes.ClearNetworkInterfacesChange())
  if _HasCustomAudiencesChanges(args):
    changes.append(config_changes.CustomAudiencesChanges(args))

  if FlagIsExplicitlySet(args, 'remove_containers'):
    changes.append(
        config_changes.RemoveContainersChange.FromContainerNames(
            args.remove_containers
        )
    )
    # Add an empty ContainerDependenciesChange to update dependencies.
    changes.append(config_changes.ContainerDependenciesChange())

  if FlagIsExplicitlySet(args, 'containers'):
    for container_name, container_args in args.containers.items():
      changes.extend(
          _GetContainerConfigurationChanges(
              container_args,
              container_name=container_name,
              release_track=release_track,
          )
      )

  if FlagIsExplicitlySet(args, 'mesh'):
    if args.mesh:
      changes.append(
          config_changes.SetServiceMeshChange(
              project=properties.VALUES.core.project.Get(required=True),
              mesh_name=args.mesh,
          )
      )
    else:
      changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.MESH_ANNOTATION
          )
      )
  if FlagIsExplicitlySet(args, 'identity'):
    if args.identity:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.IDENTITY_ANNOTATION, args.identity
          )
      )
    else:
      changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.IDENTITY_ANNOTATION
          )
      )
  if FlagIsExplicitlySet(args, 'identity_certificate'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.IDENTITY_CERTIFICATE_ENABLED_ANNOTATION,
            str(args.identity_certificate).lower(),
        )
    )
  if FlagIsExplicitlySet(args, 'identity_type'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.IDENTITY_TYPE_ANNOTATION,
            args.identity_type,
        )
    )
  if FlagIsExplicitlySet(args, 'mesh_dataplane'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.MESH_DATAPLANE_ANNOTATION,
            args.mesh_dataplane,
        )
    )
  if (
      FlagIsExplicitlySet(args, 'ambient_scope')
      and FlagIsExplicitlySet(args, 'ambient_networking')
      and not args.ambient_networking
  ):
    raise serverless_exceptions.ArgumentError(
        'Cannot specify --ambient-scope with --no-ambient-networking.'
    )
  if FlagIsExplicitlySet(args, 'ambient_networking'):
    if args.ambient_networking:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.AMBIENT_NETWORKING_ANNOTATION,
              'true',
          )
      )
    else:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.AMBIENT_NETWORKING_ANNOTATION,
              'false',
          )
      )
      changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.AMBIENT_SCOPE_ANNOTATION,
          )
      )
  if FlagIsExplicitlySet(args, 'ambient_scope'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.AMBIENT_SCOPE_ANNOTATION,
            args.ambient_scope,
        )
    )

  if FlagIsExplicitlySet(args, 'base_image'):
    changes.append(
        config_changes.IngressContainerBaseImagesAnnotationChange(
            base_image=args.base_image
        )
    )
  if FlagIsExplicitlySet(args, 'clear_base_image'):
    changes.append(
        config_changes.IngressContainerBaseImagesAnnotationChange(
            base_image=None
        )
    )
  if FlagIsExplicitlySet(args, 'preset'):
    changes.append(
        config_changes.PresetChange(
            type=args.preset['name'], config=args.preset['params']
        )
    )

  if FlagIsExplicitlySet(args, 'clear_presets'):
    changes.append(
        config_changes.RemovePresetsChange(clear_presets=args.clear_presets)
    )
  if FlagIsExplicitlySet(args, 'functional_type'):
    _MaybePrintFunctionalTypeWarning(args.functional_type)
    changes.append(
        config_changes.SetAnnotationChange(
            service.FUNCTIONAL_TYPE_ANNOTATION,
            args.functional_type,
        )
    )
  return changes


def _ValidateAndMaybeGenerateVolumeNames(args):
  """Validates used of the volumes shortcut and generates volume names when needed.

  Specifically, it checks that the 'mount-path' parameter is not being used
  with the --containers flag and that the volume type is an allowed type. If
  validation succeeds and the volume also needs a name, one is generated.

  Args:
    args: The argparse namespace containing the parsed command line arguments.
  """
  uses_containers_flag = FlagIsExplicitlySet(args, 'containers')
  for volume in args.add_volume:
    # If mount-path is specified, the user is attempting to use the volumes
    # shortcut.
    if 'mount-path' in volume:
      # The volumes shortcut is not compatible with the --containers flag.
      if uses_containers_flag:
        raise serverless_exceptions.ConfigurationError(
            'When using the --containers flag, "mount-path" cannot be'
            ' specified under the --add-volume flag. Instead, specify'
            ' "mount-path" using the --add-volume-mount flag after the'
            ' --container flag of the container the volume should be'
            ' mounted to.'
        )
      # Generate a name if the user has not specified one.
      if 'name' not in volume:
        volume['name'] = config_changes.GenerateVolumeName(volume['type'])


def _MaybeAddVolumeMountChange(args, changes):
  """Adds a VolumeMountChange to the list of changes if applicable.

  This function checks if new volume mounts should be added based on the
  `--add-volume` flag in ALPHA release track. If a volume in `args.add_volume`
  has a 'mount-path', a corresponding AddVolumeMountChange
  is appended to the `changes` list.

  Args:
    args: The argparse namespace containing the parsed command line arguments.
    changes: A list of configuration changes to append to.
  """
  new_volume_mounts = []
  for volume in args.add_volume:
    if 'mount-path' in volume and 'name' in volume:
      volume_mount_args = {
          'volume': volume['name'],
          'mount-path': volume['mount-path'],
      }
      new_volume_mounts.append(volume_mount_args)
  if new_volume_mounts:
    changes.append(
        config_changes.AddVolumeMountChange(
            new_mounts=new_volume_mounts,
        )
    )


def _GetContainerConfigurationChanges(
    container_args, container_name=None, release_track=base.ReleaseTrack.GA
):
  """Returns per-container configuration changes."""
  changes = []
  # FlagIsExplicitlySet can't be used here because args.image is also set from
  # code in deploy.py.
  if hasattr(container_args, 'image') and container_args.image is not None:
    changes.append(
        config_changes.ImageChange(
            container_args.image, container_name=container_name
        )
    )
  if HasEnvChanges(container_args):
    changes.append(
        _GetEnvChanges(container_args, container_name=container_name)
    )
  if container_args.IsSpecified('cpu'):
    changes.append(
        config_changes.ResourceChanges(
            cpu=container_args.cpu, container_name=container_name
        )
    )
  if container_args.IsSpecified('memory'):
    changes.append(
        config_changes.ResourceChanges(
            memory=container_args.memory, container_name=container_name
        )
    )
  if FlagIsExplicitlySet(container_args, 'sandbox_launcher'):
    changes.append(
        config_changes.SandboxLauncherChange(
            sandbox_launcher=container_args.sandbox_launcher,
            container_name=container_name,
        )
    )
  changes.extend(
      _GetSandboxChanges(container_args, container_name=container_name)
  )
  if FlagIsExplicitlySet(container_args, 'startup_probe'):
    if container_args.startup_probe:
      changes.append(
          config_changes.StartupProbeChanges(
              settings=container_args.startup_probe,
              container_name=container_name,
          )
      )
    else:
      changes.append(
          config_changes.StartupProbeChanges(
              clear=True, container_name=container_name
          )
      )
  if FlagIsExplicitlySet(container_args, 'liveness_probe'):
    if container_args.liveness_probe:
      changes.append(
          config_changes.LivenessProbeChanges(
              settings=container_args.liveness_probe,
              container_name=container_name,
          )
      )
    else:
      changes.append(
          config_changes.LivenessProbeChanges(
              clear=True, container_name=container_name
          )
      )
  if FlagIsExplicitlySet(container_args, 'readiness_probe'):
    if container_args.readiness_probe:
      changes.append(
          config_changes.ReadinessProbeChanges(
              settings=container_args.liveness_probe,
              container_name=container_name,
          )
      )
    else:
      changes.append(
          config_changes.ReadinessProbeChanges(
              clear=True, container_name=container_name
          )
      )
  # TODO(b/332909160): Change to IsKnown when gpu flags goes GA
  if container_args.IsKnownAndSpecified('gpu'):
    changes.append(
        config_changes.ResourceChanges(
            gpu=container_args.gpu, container_name=container_name
        )
    )
  if container_args.IsSpecified('command'):
    # Allow passing an empty string here to reset the field
    changes.append(
        config_changes.ContainerCommandChange(
            container_args.command, container_name=container_name
        )
    )
  if container_args.IsSpecified('args'):
    # Allow passing an empty string here to reset the field
    changes.append(
        config_changes.ContainerArgsChange(
            container_args.args, container_name=container_name
        )
    )
  if FlagIsExplicitlySet(
      container_args, 'remove_volume_mount'
  ) or FlagIsExplicitlySet(container_args, 'clear_volume_mounts'):
    changes.append(
        config_changes.RemoveVolumeMountChange(
            removed_mounts=container_args.remove_volume_mount,
            clear_mounts=container_args.clear_volume_mounts,
            container_name=container_name,
        )
    )
  if HasSecretsChanges(container_args):
    changes.extend(
        _GetSecretsChanges(
            container_args,
            container_name=container_name,
            release_track=release_track,
        )
    )
  if FlagIsExplicitlySet(container_args, 'add_volume_mount'):
    changes.append(
        config_changes.AddVolumeMountChange(
            new_mounts=container_args.add_volume_mount,
            container_name=container_name,
        )
    )
  return changes


def _GetIapChanges(args):
  """Returns the list of changes for IAP for given args."""
  if FlagIsExplicitlySet(args, 'public') and args.public:
    return [config_changes.DeleteAnnotationChange(service.IAP_ANNOTATION)]
  if getattr(args, 'iap', None) is None:
    # flag not specified in the current command, carry over the existing value
    # on the Service
    return []

  if args.iap:
    return [config_changes.SetAnnotationChange(service.IAP_ANNOTATION, 'true')]
  else:
    return [config_changes.DeleteAnnotationChange(service.IAP_ANNOTATION)]


def GetServiceConfigurationChanges(args, release_track=base.ReleaseTrack.GA):
  """Returns a list of changes to the service config, based on the flags set."""
  changes = _GetConfigurationChanges(args, release_track=release_track)

  changes.extend(_GetScalingChanges(args))
  changes.extend(_GetServiceScalingChanges(args))
  if _HasTrafficChanges(args):
    changes.append(_GetTrafficChanges(args))
  if 'no_traffic' in args and args.no_traffic:
    changes.append(config_changes.NoTrafficChange())
  if 'concurrency' in args and args.concurrency:
    changes.append(config_changes.ConcurrencyChanges.FromFlag(args.concurrency))
  if 'timeout' in args and args.timeout:
    changes.append(config_changes.TimeoutChanges(timeout=args.timeout))
  if FlagIsExplicitlySet(args, 'grace_period'):
    changes.append(
        config_changes.TerminationGracePeriodChanges.FromFlag(args.grace_period)
    )
  if 'update_annotations' in args and args.update_annotations:
    for key, value in args.update_annotations.items():
      changes.append(config_changes.SetAnnotationChange(key, value))
  if FlagIsExplicitlySet(args, 'revision_suffix'):
    changes.append(config_changes.RevisionNameChanges(args.revision_suffix))
  if FlagIsExplicitlySet(args, 'message'):
    changes.append(
        config_changes.SetTemplateAnnotationChange(
            revision.CHANGE_MESSAGE_ANNOTATION, args.message
        )
    )
  if 'connectivity' in args and args.connectivity:
    if args.connectivity == 'internal':
      changes.append(config_changes.EndpointVisibilityChange(True))
    elif args.connectivity == 'external':
      changes.append(config_changes.EndpointVisibilityChange(False))
  if FlagIsExplicitlySet(args, 'ingress'):
    changes.append(_GetIngressChanges(args))
  if FlagIsExplicitlySet(args, 'port'):
    changes.append(config_changes.ContainerPortChange(port=args.port))
  if FlagIsExplicitlySet(args, 'use_http2'):
    changes.append(config_changes.ContainerPortChange(use_http2=args.use_http2))
  if FlagIsExplicitlySet(args, 'tag') and args.tag:
    # MUST be after 'revision_suffix' change
    changes.append(config_changes.TagOnDeployChange(args.tag))
  if FlagIsExplicitlySet(args, 'cpu_throttling'):
    changes.append(
        config_changes.CpuThrottlingChange(throttling=args.cpu_throttling)
    )
  if FlagIsExplicitlySet(args, 'cpu_boost'):
    changes.append(
        config_changes.StartupCpuBoostChange(cpu_boost=args.cpu_boost)
    )
  if FlagIsExplicitlySet(args, 'deploy_health_check'):
    changes.append(
        config_changes.HealthCheckChange(health_check=args.deploy_health_check)
    )
  if FlagIsExplicitlySet(args, 'default_url'):
    changes.append(
        config_changes.DefaultUrlChange(default_url=args.default_url)
    )
  if FlagIsExplicitlySet(args, 'invoker_iam_check'):
    changes.append(
        config_changes.InvokerIamChange(
            invoker_iam_check=args.invoker_iam_check
        )
    )
  elif FlagIsExplicitlySet(args, 'public') and args.public:
    changes.append(config_changes.InvokerIamChange(invoker_iam_check=False))
  if FlagIsExplicitlySet(args, 'session_affinity'):
    if args.session_affinity:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              revision.SESSION_AFFINITY_ANNOTATION,
              str(args.session_affinity).lower(),
          )
      )
    else:
      changes.append(
          config_changes.DeleteTemplateAnnotationChange(
              revision.SESSION_AFFINITY_ANNOTATION
          )
      )
  if FlagIsExplicitlySet(args, 'ssh'):
    if args.ssh:
      changes.append(
          config_changes.SetAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'true'
          )
      )
    else:
      changes.append(
          config_changes.SetAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'false'
          )
      )

  if FlagIsExplicitlySet(args, 'runtime'):
    changes.append(config_changes.RuntimeChange(runtime=args.runtime))

  if 'gpu_type' in args and args.gpu_type:
    changes.append(config_changes.GpuTypeChange(gpu_type=args.gpu_type))

  _PrependClientNameAndVersionChange(args, changes)

  if FlagIsExplicitlySet(args, 'depends_on'):
    changes.append(
        config_changes.ContainerDependenciesChange({'': args.depends_on})
    )

  if FlagIsExplicitlySet(args, 'containers'):
    for container_name, container_args in args.containers.items():
      changes.extend(
          _GetContainerIngressChanges(container_args, container_name)
      )
    dependency_changes = {
        container_name: container_args.depends_on
        for container_name, container_args in args.containers.items()
        if container_args.IsSpecified('depends_on')
    }
    if dependency_changes:
      changes.append(
          config_changes.ContainerDependenciesChange(dependency_changes)
      )
    base_image_changes = _GetBaseImageChanges(args)
    if base_image_changes:
      changes.extend(base_image_changes)
  if FlagIsExplicitlySet(args, 'domain'):
    changes.append(
        config_changes.MultiRegionDomainNameChange(domain_name=args.domain)
    )

  changes.extend(_GetIapChanges(args))
  changes.extend(_GetOverFlowScalingChanges(args))
  changes.extend(_GetCpuUtilizationChanges(args))
  changes.extend(_GetConcurrencyUtilizationChanges(args))
  return changes


def _MaybePrintFunctionalTypeWarning(functional_type):
  """Prints a warning if the functional type is set to 'agent'."""
  if functional_type == 'agent':
    pretty_print.Info(
        '\n{bold}WARNING:{reset} Updating the functional type to an agent also'
        ' requires\nupdating its identity to agent_identity. Make sure to'
        ' update the IAM\npolicies on the agent_identity to ensure no issues'
        ' with connectivity\nto other services.\n'
    )


def _GetContainerIngressChanges(
    container_args: argparse.Namespace, container_name: str | None = None
) -> list[config_changes.ContainerPortChange]:
  """Returns per-container ingress changes.

  Args:
    container_args: The container-specific arguments.
    container_name: The name of the container to apply changes to.

  Returns:
    The changes to apply to the container ingress configuration.
  """
  changes = []
  if container_args.IsSpecified('port'):
    changes.append(
        config_changes.ContainerPortChange(
            container_name=container_name, port=container_args.port
        )
    )
  if container_args.IsSpecified('use_http2'):
    changes.append(
        config_changes.ContainerPortChange(
            use_http2=container_args.use_http2, container_name=container_name
        )
    )
  return changes


def GetJobConfigurationChanges(args, release_track=base.ReleaseTrack.GA):
  """Returns a list of changes to the job config, based on the flags set."""
  changes = _GetConfigurationChanges(args, release_track=release_track)
  # Deletes existing breakglass annotation first.
  changes.insert(
      0,
      config_changes.DeleteAnnotationChange(
          k8s_object.BINAUTHZ_BREAKGLASS_ANNOTATION
      ),
  )

  if FlagIsExplicitlySet(args, 'parallelism'):
    changes.append(
        config_changes.ExecutionTemplateSpecChange(
            'parallelism', args.parallelism
        )
    )
  if FlagIsExplicitlySet(args, 'delay_execution'):
    changes.append(
        config_changes.DelayExecutionChange(
            delay_execution=args.delay_execution
        )
    )
  if FlagIsExplicitlySet(args, 'tasks'):
    changes.append(
        config_changes.ExecutionTemplateSpecChange('taskCount', args.tasks)
    )
  if FlagIsExplicitlySet(args, 'image'):
    changes.append(config_changes.JobNonceChange())
  if FlagIsExplicitlySet(args, 'max_retries'):
    changes.append(config_changes.JobMaxRetriesChange(args.max_retries))
  if FlagIsExplicitlySet(args, 'task_timeout'):
    changes.append(config_changes.JobTaskTimeoutChange(args.task_timeout))
  if FlagIsExplicitlySet(args, 'grace_period'):
    changes.append(
        config_changes.JobTaskTerminationGracePeriodChange.FromFlag(
            args.grace_period
        )
    )
  if 'gpu_type' in args and args.gpu_type:
    changes.append(config_changes.GpuTypeChange(gpu_type=args.gpu_type))
  if FlagIsExplicitlySet(args, 'ssh'):
    if args.ssh:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'true'
          )
      )
    else:
      changes.append(
          config_changes.SetTemplateAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'false'
          )
      )

  _PrependClientNameAndVersionChange(args, changes)

  if FlagIsExplicitlySet(args, 'containers'):
    dependency_changes = {
        container_name: container_args.depends_on
        for container_name, container_args in args.containers.items()
        if container_args.IsSpecified('depends_on')
    }
    if dependency_changes:
      changes.append(
          config_changes.ContainerDependenciesChange(dependency_changes)
      )
    base_image_changes = _GetBaseImageChanges(args)
    if base_image_changes:
      changes.extend(base_image_changes)

  return changes


def GetInstanceConfigurationChanges(args, release_track=base.ReleaseTrack.GA):
  """Returns a list of changes to the instance config, based on the flags set."""
  changes = _GetConfigurationChanges(args, release_track=release_track)
  if 'gpu_type' in args and args.gpu_type:
    changes.append(config_changes.GpuTypeChange(gpu_type=args.gpu_type))
  if 'update_annotations' in args and args.update_annotations:
    for key, value in args.update_annotations.items():
      changes.append(config_changes.SetAnnotationChange(key, value))

  if FlagIsExplicitlySet(args, 'ingress'):
    changes.append(_GetIngressChanges(args))
  if FlagIsExplicitlySet(args, 'port'):
    changes.append(config_changes.ContainerPortChange(port=args.port))
  if FlagIsExplicitlySet(args, 'use_http2'):
    changes.append(config_changes.ContainerPortChange(use_http2=args.use_http2))
  if FlagIsExplicitlySet(args, 'invoker_iam_check'):
    changes.append(
        config_changes.InvokerIamChange(
            invoker_iam_check=args.invoker_iam_check
        )
    )
  elif FlagIsExplicitlySet(args, 'public') and args.public:
    changes.append(config_changes.InvokerIamChange(invoker_iam_check=False))
  if FlagIsExplicitlySet(args, 'default_url'):
    changes.append(
        config_changes.DefaultUrlChange(default_url=args.default_url)
    )
  if FlagIsExplicitlySet(args, 'grace_period'):
    changes.append(
        config_changes.TerminationGracePeriodChanges.FromFlag(args.grace_period)
    )
  if FlagIsExplicitlySet(args, 'restart_policy'):
    changes.append(
        config_changes.RestartPolicyChange(restart_policy=args.restart_policy)
    )
  if FlagIsExplicitlySet(args, 'ssh'):
    if args.ssh:
      changes.append(
          config_changes.SetAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'true'
          )
      )
    else:
      changes.append(
          config_changes.SetAnnotationChange(
              k8s_object.SSH_ENABLED_ANNOTATION, 'false'
          )
      )

  _PrependClientNameAndVersionChange(args, changes)

  if FlagIsExplicitlySet(args, 'containers'):
    for container_name, container_args in args.containers.items():
      changes.extend(
          _GetContainerIngressChanges(container_args, container_name)
      )
    dependency_changes = {
        container_name: container_args.depends_on
        for container_name, container_args in args.containers.items()
        if container_args.IsSpecified('depends_on')
    }
    if dependency_changes:
      changes.append(
          config_changes.ContainerDependenciesChange(dependency_changes)
      )
    base_image_changes = _GetBaseImageChanges(args)
    if base_image_changes:
      changes.extend(base_image_changes)

  changes.extend(_GetIapChanges(args))
  return changes


def GetExecutionOverridesChangesForValidation(args):
  """Returns a list of config changes caused by overrides for validation."""
  changes = []
  # Include env var overrides to prevent from overriding secrets/config_maps
  # that could also be mapped as env vars.
  if FlagIsExplicitlySet(args, 'update_env_vars'):
    changes.append(
        config_changes.EnvVarLiteralChanges(
            updates=StripKeys(getattr(args, 'update_env_vars', None) or {}),
        )
    )
  if FlagIsExplicitlySet(args, 'containers'):
    for container_name, container_args in args.containers.items():
      if HasEnvChanges(container_args):
        changes.append(
            config_changes.EnvVarLiteralChanges(
                updates=StripKeys(
                    getattr(container_args, 'update_env_vars', None) or {}
                ),
                container_name=container_name,
            )
        )
  return changes


def ValidateResource(resource_ref):
  """Validate resource name."""
  # Valid resource names comprise only alphanumeric characters and dashes. Must
  # not begin or end with a dash, and must not contain more than 63 characters.
  # Must be lowercase.
  k8s_resource_name_regex = re.compile(
      r'(?=^[a-z0-9-]{1,63}$)(?!^\-.*)(?!.*\-$)'
  )
  if not k8s_resource_name_regex.match(resource_ref.Name()):
    raise serverless_exceptions.ArgumentError(
        'Invalid resource name [{}]. The name must use only lowercase '
        'alphanumeric characters and dashes, cannot begin or end with a dash, '
        'and cannot be longer than 63 characters.'.format(resource_ref.Name())
    )


def PromptForRegion(
    parsed_args=None,
    release_track=None,
    custom_check_response_func=None,
):
  """Prompt for region from list of available regions.

  This method is referenced by the declaritive iam commands as a fallthrough
  for getting the region.

  Args:
    parsed_args: Optional args namespace.
    release_track: Optional release track.
    custom_check_response_func: Optional custom check_response callback.

  Returns:
    The region specified by the user, str
  """
  client = None
  all_regions = []

  if release_track in [base.ReleaseTrack.ALPHA, base.ReleaseTrack.BETA]:
    # Check if resource with this name exists in any region
    service_name = getattr(parsed_args, 'SERVICE', None)
    job_name = getattr(parsed_args, 'JOB', None)
    worker_pool_name = getattr(parsed_args, 'WORKER_POOL', None)
    instance_name = getattr(parsed_args, 'INSTANCE', None)

    if service_name or job_name or worker_pool_name or instance_name:
      if not client:
        client = global_methods.GetServerlessClientInstance(
            custom_check_response_func=custom_check_response_func
        )

    if service_name:
      services = global_methods.ListServices(
          client, field_selector='metadata.name={}'.format(service_name)
      )
      for s in services:
        if s.name == service_name:
          if console_io.CanPrompt():
            if console_io.PromptContinue(
                message='A service named [{}] was found in region {}.'.format(
                    s.name, s.region
                ),
                prompt_string='Use region {}?'.format(s.region),
                default=True,
            ):
              return s.region
          else:
            raise serverless_exceptions.ArgumentError(
                'You must specify a region. Either use the `--region` flag '
                'or set the run/region property. A service named [{}] was '
                'found in region {}, run the command again with --region {}'
                .format(s.name, s.region, s.region)
            )
          break

    elif job_name:
      namespace_ref = resources.REGISTRY.Parse(
          properties.VALUES.core.project.Get(required=True),
          collection='run.namespaces',
      )
      jobs = global_methods.ListJobs(client, namespace_ref)
      for j in jobs:
        if j.name == job_name:
          if console_io.CanPrompt():
            if console_io.PromptContinue(
                message='A job named [{}] was found in region {}.'.format(
                    j.name, j.region
                ),
                prompt_string='Use region {}?'.format(j.region),
                default=True,
            ):
              return j.region
          else:
            raise serverless_exceptions.ArgumentError(
                'You must specify a region. Either use the `--region` flag '
                'or set the run/region property. A job named [{}] was '
                'found in region {}, run the command again with --region {}'
                .format(j.name, j.region, j.region)
            )
          break

    elif worker_pool_name:
      namespace_ref = resources.REGISTRY.Parse(
          properties.VALUES.core.project.Get(required=True),
          collection='run.namespaces',
      )
      worker_pools = global_methods.ListWorkerPools(client, namespace_ref)
      for w in worker_pools:
        if w.name == worker_pool_name:
          if console_io.CanPrompt():
            if console_io.PromptContinue(
                message=(
                    'A worker pool named [{}] was found in region {}.'.format(
                        w.name, w.region
                    )
                ),
                prompt_string='Use region {}?'.format(w.region),
                default=True,
            ):
              return w.region
          else:
            raise serverless_exceptions.ArgumentError(
                'You must specify a region. Either use the `--region` flag '
                'or set the run/region property. A worker pool named [{}] was '
                'found in region {}, run the command again with --region {}'
                .format(w.name, w.region, w.region)
            )
          break

    elif instance_name:
      namespace_ref = resources.REGISTRY.Parse(
          properties.VALUES.core.project.Get(required=True),
          collection='run.namespaces',
      )
      instances = global_methods.ListInstances(client, namespace_ref)
      for i in instances:
        if i.name == instance_name:
          if console_io.CanPrompt():
            if console_io.PromptContinue(
                message=(
                    'An instance named [{}] was found in region {}.'.format(
                        i.name, i.region
                    )
                ),
                prompt_string='Use region {}?'.format(i.region),
                default=True,
            ):
              return i.region
          else:
            raise serverless_exceptions.ArgumentError(
                'You must specify a region. Either use the `--region` flag '
                'or set the run/region property. An instance named [{}] was '
                'found in region {}, run the command again with --region {}'
                .format(i.name, i.region, i.region)
            )
          break

  if console_io.CanPrompt():
    if not client:
      client = global_methods.GetServerlessClientInstance(
          custom_check_response_func=custom_check_response_func
      )
    all_regions = global_methods.ListRegions(client)
    image = getattr(parsed_args, 'image', None)
    if image:
      inferred_region, _ = resource_args.ParseArImage(image)
      if inferred_region and inferred_region in all_regions:
        if console_io.PromptContinue(
            prompt_string='Do you want to deploy to region {}'.format(
                inferred_region
            ),
            default=True,
        ):
          return inferred_region

    idx = console_io.PromptChoice(
        all_regions,
        message='Please specify a region:\n',
        cancel_option=True,
        allow_freeform=True,
    )
    region = all_regions[idx]
    log.status.Print(
        'To make this the default region, run '
        '`gcloud config set run/region {}`.\n'.format(region)
    )
    return region


def GetMultiRegion(args):
  """Returns a list of regions if regions is defined, or region is a multi-region, empty otherwise.

  Args:
    args: Namespace, The args namespace.
  """
  regions = (
      getattr(args, 'regions', None)
      if FlagIsExplicitlySet(args, 'regions')
      else None
  )
  region = getattr(args, 'region', None)
  if region and regions:
    raise c_exceptions.InvalidArgumentException(
        parameter_name='--regions',
        message='--region and --regions are mutually exclusive.',
    )
  if region and len(region.split(',')) > 1:
    return region
  return regions


def GetFirstRegion(args):
  """Returns the first region if multi-region is defined. Empty otherwise."""
  multi_region = GetMultiRegion(args)
  if not multi_region:
    return None
  regions = multi_region.split(',')
  if regions:
    return regions[0]
  return None


def GetRegion(
    args,
    prompt=False,
    region_label=None,
    release_track=None,
    custom_check_response_func=None,
):
  """Prompt for region if not provided.

  Region is decided in the following order:
  - region argument;
  - region label
  - run/region gcloud config;
  - prompt user.

  Args:
    args: Namespace, The args namespace.
    prompt: bool, whether to attempt to prompt.
    region_label: a k8s label for the region
    release_track: Optional release track.
    custom_check_response_func: Optional custom check_response callback.

  Returns:
    A str representing region.
  """
  if getattr(args, 'region', None):
    return args.region
  if region_label is not None:
    return region_label
  if properties.VALUES.run.region.IsExplicitlySet():
    return properties.VALUES.run.region.Get()
  if prompt:
    region = PromptForRegion(
        parsed_args=args,
        release_track=release_track,
        custom_check_response_func=custom_check_response_func,
    )
    if region:
      # set the region on args, so we're not embarassed the next time we call
      # GetRegion
      args.region = region
      return region


def GetProjectID(args):
  """Get Project ID if provided, or raise error.

  Project ID is decided in the following order:
  - project argument;
  - core/project gcloud config;

  Also validate that the project ID is not a project number.

  Args:
    args: Namespace, The args namespace.

  Returns:
    A str representing project ID.
  Raises:
    ArgumentError: if project ID is not provided.
  """
  args.project = getattr(args, 'project', None)
  base.RequireProjectID(args)
  if args.project:
    return args.project
  if properties.VALUES.core.project.IsExplicitlySet():
    return properties.VALUES.core.project.Get()
  raise serverless_exceptions.ArgumentError(
      'Missing required argument [project]. Set --project flag to PROJECT ID or'
      ' set core/project property to PROJECT ID.'
  )


def GetAllowUnauthenticated(
    args, client=None, service_ref=None, prompt=False, region_override=None
):
  """Return bool for the explicit intent to allow unauth invocations or None.

  If --[no-]allow-unauthenticated is set, return that value. If not set,
  prompt for value if desired. If prompting not necessary or doable,
  return None, indicating that no action needs to be taken.

  Args:
    args: Namespace, The args namespace
    client: from googlecloudsdk.command_lib.run import serverless_operations
      serverless_operations.ServerlessOperations object
    service_ref: service resource reference (e.g. args.CONCEPTS.service.Parse())
    prompt: bool, whether to attempt to prompt.
    region_override: If present, will use instead of currently selected region.

  Returns:
    bool indicating whether to allow/unallow unauthenticated or None if N/A
  """
  if getattr(args, 'allow_unauthenticated', None) is not None:
    return args.allow_unauthenticated

  if (
      FlagIsExplicitlySet(args, 'invoker_iam_check')
      and not args.invoker_iam_check
  ) or (FlagIsExplicitlySet(args, 'public') and args.public):
    return None
  if prompt:
    # Need to check if the user has permissions before we prompt
    assert client is not None and service_ref is not None
    if client.CanSetIamPolicyBinding(
        service_ref, region_override=region_override
    ):
      return console_io.PromptContinue(
          prompt_string='Allow unauthenticated invocations to [{}]'.format(
              service_ref.servicesId
          ),
          default=False,
      )
    else:
      pretty_print.Info(
          'This service will require authentication to be invoked.'
      )
  return None


def ValidatePublicFlags(args):
  """Validates that --public is not used with conflicting flags."""
  if FlagIsExplicitlySet(args, 'public') and args.public:
    if FlagIsExplicitlySet(args, 'iap') and args.iap:
      raise c_exceptions.ConflictingArgumentsException('--public', '--iap')
    if FlagIsExplicitlySet(args, 'add_iap_users'):
      raise c_exceptions.ConflictingArgumentsException(
          '--public', '--add-iap-users'
      )
    if (
        FlagIsExplicitlySet(args, 'invoker_iam_check')
        and args.invoker_iam_check
    ):
      raise c_exceptions.ConflictingArgumentsException(
          '--public', '--invoker-iam-check'
      )
    if (
        FlagIsExplicitlySet(args, 'allow_unauthenticated')
        and not args.allow_unauthenticated
    ):
      raise c_exceptions.ConflictingArgumentsException(
          '--public', '--no-allow-unauthenticated'
      )


def GetKubeconfig(file_path=None):
  """Get config from kubeconfig file.

  Get config from potentially 3 different places, falling back to the next
  option as necessary:
  1. file_path specified as argument by the user
  2. List of file paths specified in $KUBECONFIG
  3. Default config path (~/.kube/config)

  Args:
    file_path: str, the path to the kubeconfig if provided by the user

  Returns:
    dict: config object

  Raises:
    KubeconfigError: if $KUBECONFIG is set but contains no valid paths
  """
  if file_path:
    return kubeconfig.Kubeconfig.LoadFromFile(files.ExpandHomeDir(file_path))
  if encoding.GetEncodedValue(os.environ, 'KUBECONFIG'):
    config_paths = encoding.GetEncodedValue(os.environ, 'KUBECONFIG').split(
        os.pathsep
    )
    kube_config = None
    # Merge together all valid paths into single config
    for path in config_paths:
      try:
        other_config = kubeconfig.Kubeconfig.LoadFromFile(
            files.ExpandHomeDir(path)
        )
        if not kube_config:
          kube_config = other_config
        else:
          kube_config.Merge(other_config)
      except kubeconfig.Error:
        pass
    if not kube_config:
      raise KubeconfigError('No valid file paths found in $KUBECONFIG')
    return kube_config
  return kubeconfig.Kubeconfig.LoadFromFile(
      files.ExpandHomeDir(_DEFAULT_KUBECONFIG_PATH)
  )


def FlagIsExplicitlySet(args, flag):
  """Return True if --flag is explicitly passed by the user."""
  # hasattr check is to allow the same code to work for release tracks that
  # don't have the args at all yet.
  return hasattr(args, flag) and args.IsSpecified(flag)


def VerifyManagedFlags(args, release_track, product):
  """Raise ConfigurationError if args aren't valid for managed Cloud Run."""

  if product == Product.EVENTS:
    raise serverless_exceptions.ConfigurationError(
        'The flag --platform={0} is not supported. '
        'Instead of using the flag --platform={0} in "gcloud events", '
        'run "gcloud eventarc".'.format(platforms.PLATFORM_MANAGED)
    )

  error_msg = (
      'The `{flag}` flag is not supported on the fully managed '
      'version of Cloud Run. Specify `--platform {platform}` or run '
      '`gcloud config set run/platform {platform}` to work with '
      '{platform_desc}.'
  )

  if FlagIsExplicitlySet(args, 'connectivity'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--connectivity=[internal|external]',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'namespace'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--namespace',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'cluster'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--cluster',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'cluster_location'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--cluster-location',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if _HasConfigMapsChanges(args):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--[update|set|remove|clear]-config-maps',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'broker'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--broker',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'custom_type') and product == Product.EVENTS:
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--custom-type',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'kubeconfig'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--kubeconfig',
            platform=platforms.PLATFORM_KUBERNETES,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_KUBERNETES
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'context'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--context',
            platform=platforms.PLATFORM_KUBERNETES,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_KUBERNETES
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'trigger_filters'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--trigger-filters',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )


def VerifyGKEFlags(args, release_track, product):
  """Raise ConfigurationError if args includes OnePlatform only arguments."""
  error_msg = (
      'The `{flag}` flag is not supported with Cloud Run for Anthos '
      'deployed on Google Cloud. Specify `--platform {platform}` or '
      'run `gcloud config set run/platform {platform}` to work with '
      '{platform_desc}.'
  )

  if FlagIsExplicitlySet(args, 'allow_unauthenticated'):
    raise serverless_exceptions.ConfigurationError(
        'The `--[no-]allow-unauthenticated` flag is not supported with '
        'Cloud Run for Anthos deployed on Google Cloud. All deployed '
        'services allow unauthenticated requests. The `--connectivity` '
        'flag can limit which network a service is available on to reduce '
        'access.'
    )

  if FlagIsExplicitlySet(args, 'connectivity') and FlagIsExplicitlySet(
      args, 'ingress'
  ):
    raise serverless_exceptions.ConfigurationError(
        'Cannot specify both the `--connectivity` and `--ingress` flags.'
        ' `--connectivity` is deprecated in favor of `--ingress`.'
    )

  if FlagIsExplicitlySet(args, 'region'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--region',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'execution_environment'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--execution-environment',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'vpc_connector'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--vpc-connector',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_vpc_connector'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-vpc-connector',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'vpc_egress'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--vpc-egress',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'binary_authorization'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--binary-authorization',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_binary_authorization'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-binary-authorization',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'breakglass'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--breakglass',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'network'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--network',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'subnet'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--subnet',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'network-tags'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--network-tags',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'key'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--key',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'post_key_revocation_action_type'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--post-key-revocation-action-type',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'encryption_key_shutdown_hours'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--encryption-key-shutdown-hours',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_key'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-key',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_post_key_revocation_action_type'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-post-key-revocation-action-type',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_encryption_key_shutdown_hours'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-encryption-key-shutdown-hours',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'set_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--set-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'add_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--add-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'remove_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--remove-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'session_affinity'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--session-affinity',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'kubeconfig'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--kubeconfig',
            platform=platforms.PLATFORM_KUBERNETES,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_KUBERNETES
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'context'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--context',
            platform=platforms.PLATFORM_KUBERNETES,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_KUBERNETES
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'add_volume'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--add-volume',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'iap'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--iap',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  for iap_users_flag in ('add_iap_users', 'remove_iap_users'):
    if FlagIsExplicitlySet(args, iap_users_flag):
      raise serverless_exceptions.ConfigurationError(
          error_msg.format(
              flag='--' + iap_users_flag.replace('_', '-'),
              platform=platforms.PLATFORM_MANAGED,
              platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                  platforms.PLATFORM_MANAGED
              ],
          )
      )


def VerifyKubernetesFlags(args, release_track, product):
  """Raise ConfigurationError if args includes OnePlatform or GKE only arguments."""
  error_msg = (
      'The `{flag}` flag is not supported with Cloud Run for Anthos '
      'deployed on VMware. Specify `--platform {platform}` or run '
      '`gcloud config set run/platform {platform}` to work with '
      '{platform_desc}.'
  )

  if FlagIsExplicitlySet(args, 'allow_unauthenticated'):
    raise serverless_exceptions.ConfigurationError(
        'The `--[no-]allow-unauthenticated` flag is not supported with '
        'Cloud Run for Anthos deployed on VMware. All deployed '
        'services allow unauthenticated requests. The `--connectivity` '
        'flag can limit which network a service is available on to reduce '
        'access.'
    )

  if FlagIsExplicitlySet(args, 'connectivity') and FlagIsExplicitlySet(
      args, 'ingress'
  ):
    raise serverless_exceptions.ConfigurationError(
        'Cannot specify both the `--connectivity` and `--ingress` flags.'
        ' `--connectivity` is deprecated in favor of `--ingress`.'
    )

  if FlagIsExplicitlySet(args, 'region'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--region',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'execution_environment'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--execution-environment',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'vpc_connector'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--vpc-connector',
            platform='managed',
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS['managed'],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_vpc_connector'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-vpc-connector',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'vpc_egress'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--vpc-egress',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'binary_authorization'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--binary-authorization',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_binary_authorization'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-binary-authorization',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'breakglass'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--breakglass',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'key'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--key',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'post_key_revocation_action_type'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--post-key-revocation-action-type',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'encryption_key_shutdown_hours'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--encryption-key-shutdown-hours',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_key'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-key',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_post_key_revocation_action_type'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-post-key-revocation-action-type',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_encryption_key_shutdown_hours'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-encryption-key-shutdown-hours',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'set_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--set-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'add_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--add-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'remove_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--remove-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'clear_custom_audiences'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--clear-custom-audiences',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'session_affinity'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--session-affinity',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'cluster'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--cluster',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'cluster_location'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--cluster-location',
            platform=platforms.PLATFORM_GKE,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_GKE
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'add_volume'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--add-volume',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  if FlagIsExplicitlySet(args, 'iap'):
    raise serverless_exceptions.ConfigurationError(
        error_msg.format(
            flag='--iap',
            platform=platforms.PLATFORM_MANAGED,
            platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                platforms.PLATFORM_MANAGED
            ],
        )
    )

  for iap_users_flag in ('add_iap_users', 'remove_iap_users'):
    if FlagIsExplicitlySet(args, iap_users_flag):
      raise serverless_exceptions.ConfigurationError(
          error_msg.format(
              flag='--' + iap_users_flag.replace('_', '-'),
              platform=platforms.PLATFORM_MANAGED,
              platform_desc=platforms.PLATFORM_SHORT_DESCRIPTIONS[
                  platforms.PLATFORM_MANAGED
              ],
          )
      )


def GetAndValidatePlatform(args, release_track, product):
  """Returns the platform to run on and validates specified flags.

  A given command may support multiple platforms, but not every flag is
  supported by every platform. This method validates that all specified flags
  are supported by the specified platform.

  Args:
    args: Namespace, The args namespace.
    release_track: base.ReleaseTrack, calliope release track.
    product: Product, which product the command was executed for (e.g. Run or
      Events).

  Raises:
    ArgumentError if an unknown platform type is found.
  """
  platform = platforms.GetPlatform()
  if platform == platforms.PLATFORM_MANAGED:
    VerifyManagedFlags(args, release_track, product)
  elif platform == platforms.PLATFORM_GKE:
    VerifyGKEFlags(args, release_track, product)
  elif platform == platforms.PLATFORM_KUBERNETES:
    VerifyKubernetesFlags(args, release_track, product)
  if platform not in platforms.PLATFORMS:
    raise serverless_exceptions.ArgumentError(
        'Invalid target platform specified: [{}].\n'
        'Available platforms:\n{}'.format(
            platform,
            '\n'.join([
                '- {}: {}'.format(k, v) for k, v in platforms.PLATFORMS.items()
            ]),
        )
    )
  return platform


def ValidateManagedPlatform(args, release_track, product):
  """Validates the platform being 'managed' only and specified flags.

  A given command only supports 'managed' platform, but not every flag is
  supported by every platform. This method validates that platform set for the
  given command is 'managed' and all specified flags
  are supported by the 'managed' platform.

  Args:
    args: Namespace, The args namespace.
    release_track: base.ReleaseTrack, calliope release track.
    product: Product, which product the command was executed for (e.g. Run or
      Events).

  Raises:
    ArgumentError if the platform type is not 'managed'.
  """
  platform = platforms.GetPlatform()
  if platform != platforms.PLATFORM_MANAGED:
    raise serverless_exceptions.ArgumentError(
        'Invalid target platform specified: [{}].\n'
        'This command is only supported for platform "managed".\n'.format(
            platform
        )
    )
  VerifyManagedFlags(args, release_track, product)


def AddTaskFilterFlags(parser):
  """Add filter flags for task list."""
  parser.add_argument(
      '--succeeded',
      action='append_const',
      dest='filter_flags',
      const='Succeeded',
      help='Include succeeded tasks.',
  )
  parser.add_argument(
      '--failed',
      action='append_const',
      dest='filter_flags',
      const='Failed',
      help='Include failed tasks.',
  )
  parser.add_argument(
      '--cancelled',
      action='append_const',
      dest='filter_flags',
      const='Cancelled',
      help='Include cancelled tasks.',
  )
  parser.add_argument(
      '--running',
      action='append_const',
      dest='filter_flags',
      const='Running',
      help='Include running tasks.',
  )
  parser.add_argument(
      '--abandoned',
      action='append_const',
      dest='filter_flags',
      const='Abandoned',
      help='Include abandoned tasks.',
  )
  parser.add_argument(
      '--pending',
      action='append_const',
      dest='filter_flags',
      const='Pending',
      help='Include pending tasks.',
  )
  parser.add_argument(
      '--completed',
      action=arg_parsers.ExtendConstAction,
      dest='filter_flags',
      const=['Succeeded', 'Failed', 'Cancelled'],
      help='Include succeeded, failed, and cancelled tasks.',
  )
  parser.add_argument(
      '--no-completed',
      action=arg_parsers.ExtendConstAction,
      dest='filter_flags',
      const=['Running', 'Pending'],
      help='Include running and pending tasks.',
  )
  parser.add_argument(
      '--started',
      action=arg_parsers.ExtendConstAction,
      dest='filter_flags',
      const=['Succeeded', 'Failed', 'Cancelled', 'Running'],
      help='Include running, succeeded, failed, and cancelled tasks.',
  )
  parser.add_argument(
      '--no-started',
      action=arg_parsers.ExtendConstAction,
      dest='filter_flags',
      const=['Pending', 'Abandoned'],
      help='Include pending and abandoned tasks.',
  )


def AddExecuteNowFlag(parser):
  """Add --execute-now flag for Job creation or update."""
  parser.add_argument(
      '--execute-now',
      action='store_true',
      help='Execute the job immediately after the creation or update '
      + ' completes. gcloud exits once the job has started unless the '
      + '`--wait` flag is set.',
  )


def SourceArg():
  return base.Argument(
      '--source',
      help=(
          'The location of the source to build. If a Dockerfile is present in'
          ' the source code directory, it will be built using that Dockerfile,'
          ' otherwise it will use Google Cloud buildpacks. See'
          ' https://cloud.google.com/run/docs/deploying-source-code for more'
          ' details. The location can be a directory on a local disk or a'
          ' gzipped archive file (.tar.gz) in Google Cloud Storage. If the'
          ' source is a local directory, this command skips the files specified'
          ' in the `--ignore-file`. If `--ignore-file` is not specified, use'
          ' `.gcloudignore` file. If a `.gcloudignore` file is absent and a'
          ' `.gitignore` file is present in the local source directory, gcloud'
          ' will use a generated Git-compatible `.gcloudignore` file that'
          ' respects your .gitignored files. The global `.gitignore` is not'
          ' respected. For more information on `.gcloudignore`, see `gcloud'
          ' topic gcloudignore`.'
      ),
  )


def NoBuildArg(hidden: bool = False):
  return base.Argument(
      '--no-build',
      action='store_true',
      default=False,
      hidden=hidden,
      help=(
          'When set, the cloud build step will be skipped and the provided'
          ' source code will be extracted directly on the base image. Your'
          ' source code must contain all the dependencies for your application.'
          ' See https://cloud.google.com/run/docs/deploying-source-code for'
          ' more details.'
      ),
  )


def RunUploadFlag():
  """Create the --run-upload flag."""
  return base.Argument(
      '--run-upload',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Specifies that the source should be uploaded via Cloud Run'
          ' UploadSource API.'
      ),
  )


def LocalBuildArg():
  return base.Argument(
      '--local-build',
      action='store_true',
      default=False,
      help=(
          'When set, the application dependencies are installed and runtime '
          'configurations (like base-image, cmd, args) are prepared locally '
          'on your machine using your local development environment, and the '
          'resulting packaged source archive is deployed directly to Cloud Run '
          'without building a container image.\n\n'
          'Note: Required development tools (e.g., required language '
          'runtimes like node, python, etc. and package managers like npm, '
          'pip, uv, etc.) must be pre-installed on your local machine.'
      ),
  )


def SourceAndImageFlags(
    image='us-docker.pkg.dev/cloudrun/container/hello:latest',
    mutex=True,
    no_build_enabled=False,
    local_build_enabled=False,
    release_track=base.ReleaseTrack.GA,
):
  """Returns a group of flags for deploy source, an image or source code."""
  group = base.ArgumentGroup(mutex=mutex)
  group.AddArgument(ImageArg(required=False, image=image, mutex=mutex))
  group.AddArgument(SourceArg())
  if no_build_enabled:
    if release_track != base.ReleaseTrack.GA:
      group.AddArgument(NoBuildArg())
    if local_build_enabled and release_track == base.ReleaseTrack.ALPHA:
      group.AddArgument(LocalBuildArg())
    if IsRunUploadSupported(release_track):
      group.AddArgument(RunUploadFlag())
  return group


def IsRunUploadSupported(release_track):
  return properties.IsDefaultUniverse() and release_track in (
      base.ReleaseTrack.ALPHA,
      base.ReleaseTrack.BETA,
  )


def ContainerFlag():
  """Create a dummy --container flag for usage."""

  help_text = """
  Specifies a container by name. Flags following --container will apply to the specified container.

  Flags that are not container-specific must be specified before --container.
  """
  return base.Argument(
      '--container',
      metavar='CONTAINER',
      dest='containers',
      help=help_text,
  )


def RemoveContainersFlag():
  return base.Argument(
      '--remove-containers',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgList(element_type=_CONTAINER_NAME_TYPE, max_length=9),
      metavar='CONTAINER',
      help='List of containers to remove.',
  )


def DependsOnFlag():
  return base.Argument(
      '--depends-on',
      action=arg_parsers.UpdateAction,
      type=arg_parsers.ArgList(element_type=_CONTAINER_NAME_TYPE, max_length=9),
      metavar='CONTAINER',
      help='List of container dependencies to add to the current container.',
  )


def PromptForDefaultSource(container_name=None):
  """Prompt for source code location when image flag is not set.

  Returns:
    The source code location
  Args:
    container_name: The name of the container to prompt for.
  """
  if console_io.CanPrompt():
    pretty_print.Info(
        'Deploying from source. To deploy a container use [--image]. '
        'See https://cloud.google.com/run/docs/deploying-source-code '
        'for more details.'
    )
    cwd = files.GetCWD()
    if container_name:
      message = 'Source code location for {container}'.format(
          container=container_name
      )
    else:
      message = 'Source code location'
    source = console_io.PromptWithDefault(message=message, default=cwd)

    log.status.Print(
        'For subsequent deployments, use the `--source .` command to deploy the'
        ' current directory without a confirmation prompt.\n'
    )
    return source


def PromptForClearCommand():
  """Prompt for clearing --command when user tries to deploy function to CR."""
  if console_io.CanPrompt():
    message = (
        'Deploying a function to Cloud Run has the effect of removing any value'
        ' previously set for --command in the same container.'
    )
    return console_io.PromptContinue(
        message=message,
        default=False,
    )
  return False


def AddDryRunFlag(parser):
  """Add --dry-run flag."""
  parser.add_argument(
      '--dry-run',
      action='store_true',
      default=False,
      help=(
          'If set to true, only validates the configuration. The configuration'
          ' is not applied.'
      ),
  )


def AddDevFlag(parser):
  """Add --dev flag."""
  parser.add_argument(
      '--dev',
      action='store_true',
      default=False,
      hidden=True,
      help='If set to true, will execute the command in development mode.',
  )


def AddDebugFlag(parser):
  """Add --debug or -d flag."""
  parser.add_argument(
      '-d',
      '--debug',
      action='store_true',
      default=False,
      help='If set to true, enables debug mode',
  )


def FunctionArg():
  """Specify that the deployed resource is a function."""
  return base.Argument(
      '--function',
      help=(
          'Specifies that the deployed object is a function. If a value'
          ' is provided, that value is used as the entrypoint.'
      ),
  )


# TODO(b/312784518) link to/list supported values
def BaseImageArg(hidden: bool = False) -> base.ArgumentGroup:
  """Adds automatic base image update related flags."""
  group = base.ArgumentGroup(mutex=True, hidden=hidden)
  group.AddArgument(
      base.Argument(
          '--base-image',
          hidden=hidden,
          help=(
              'Specifies the base image to be used for automatic base image'
              ' updates. When deploying from source using the Google Cloud'
              ' buildpacks, this flag will also override the base image used'
              ' for the application image. See'
              ' https://cloud.google.com/run/docs/configuring/services/automatic-base-image-updates'
              ' for more details.'
          ),
      )
  )
  group.AddArgument(
      base.Argument(
          '--clear-base-image',
          action='store_true',
          hidden=hidden,
          help='Opts out of automatic base image updates.',
      )
  )
  return group


def AutomaticUpdatesFlag():
  """Adds automatic base image update related flags."""
  return base.Argument(
      '--automatic-updates',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Indicates whether automatic base image updates should be enabled for'
          ' an image built from source.'
      ),
  )


def BuildWorkerPoolMutexGroup():
  """Add flags for specifying Cloud Build private pool."""
  group = base.ArgumentGroup(mutex=True)
  group.AddArgument(
      base.Argument(
          '--build-worker-pool',
          help="""
          Name of the Cloud Build private pool that should be used to build
          the function. The format of this field is
          `projects/${PROJECT}/locations/${LOCATION}/workerPools/${WORKERPOOL}`
          where ${PROJECT} is the project id and ${LOCATION} is the location where
          the worker pool is defined and ${WORKERPOOL} is the short name of the
          worker pool.
        """,
      ),
  )
  group.AddArgument(
      base.Argument(
          '--clear-build-worker-pool',
          action='store_true',
          help="""
          Clears the Cloud Build private pool field.
        """,
      ),
  )
  return group


def AddCommandAndFunctionFlag():
  """Add --function and --command flag, which are mutually exclusive."""
  group = base.ArgumentGroup(mutex=True)
  group.AddArgument(FunctionArg())
  group.AddArgument(CommandFlag())
  return group


def BuildServiceAccountMutexGroup():
  """Adds flags for configuring the build service account for Cloud Function."""
  group = base.ArgumentGroup(mutex=True)
  group.AddArgument(BuildServiceAccountFlag())
  group.AddArgument(ClearBuildServiceAccountFlag())
  return group


def ServiceAccount(value: str):
  """Define a Service acccount type which needs to follow the pattern projects/<projectId>/serviceAccounts/<serviceAccount>.

  Args:
    value: The service account provided by the user. Empty string is allowed
      which means build service account will be cleared.

  Returns:
    The service account provided by the user after validation.
  Raises:
    ArgumentError if the service account value does not follow the pattern
    projects/<projectId>/serviceAccounts/<serviceAccount>.
  """
  service_account_regex = re.compile(
      r'^projects\/[^/]+\/serviceAccounts\/[^/]+$'
  )
  if value and not service_account_regex.match(value):
    raise serverless_exceptions.ArgumentError(
        'Invalid service account value [{}]. The service account value must '
        'follow the pattern '
        'projects/<projectId>/serviceAccounts/<serviceAccount>.'.format(value)
    )
  return value


def BuildServiceAccountFlag():
  """Adds flag to specify a service account to use for the build for source deploy builds."""
  return base.Argument(
      '--build-service-account',
      type=ServiceAccount,
      help="""\
      Specifies the service account to use to execute the build. Applies only
      to source deploy builds using the Build API.
      """,
  )


def ClearBuildServiceAccountFlag():
  """Adds flag to clear build service account."""
  return base.Argument(
      '--clear-build-service-account',
      action='store_true',
      help='Clears the Cloud Build service account field.',
  )


def ShouldRetryNoZonalRedundancy(args, error_message):
  if (
      serverless_exceptions.REDEPLOY_GPU_WITH_FLAG_MESSAGE not in error_message
      or FlagIsExplicitlySet(args, 'gpu_zonal_redundancy')
      or FlagIsExplicitlySet(args, 'quiet')
  ):
    return False
  return console_io.PromptContinue(
      prompt_string=error_message.replace(
          serverless_exceptions.REDEPLOY_GPU_WITH_FLAG_MESSAGE,
          'Would you like to deploy with no zonal redundancy instead?',
      ),
      default=True,
      cancel_on_no=True,
  )


def AddPresetFlags(parser):
  """Add the --preset flag and other preset related flags."""
  group = parser.add_mutually_exclusive_group(hidden=True)
  PresetFlag().AddToParser(group)
  AddClearPresetFlag(group)


def PresetFlag():
  """Create a --preset flag."""
  return base.Argument(
      '--preset',
      type=preset_arg.PresetArg(),
      metavar='PRESET',
      help='Specifies a preset to be used for the deployment.',
      hidden=True,
  )


def AddClearPresetFlag(parser):
  """Add the --clear-presets flag."""
  parser.add_argument(
      '--clear-presets',
      help='Clears all presets from the deployment.',
      action='store_true',
      default=False,
      hidden=True,
  )


def DevSyncCleanupFlag(parser):
  return parser.add_argument(
      '--cleanup',
      action='store_true',
      default=False,
      help=(
          'If set, the Cloud Run resource created for the dev sync session is'
          ' deleted when the session terminates. Not supported when syncing to'
          ' an existing resource.'
      ),
  )


def DevSyncTailLogsFlag(parser):
  return parser.add_argument(
      '--tail-logs',
      action='store_true',
      default=True,
      help=(
          'Log tailing is enabled by default for developers. Setting this'
          ' flag to false disables automated log streaming.'
      ),
  )


def DevSyncProxyFlag(parser):
  return parser.add_argument(
      '--proxy',
      action='store_true',
      default=True,
      help=(
          'Starts the Cloud Run proxy to connect locally to the private'
          ' resource.'
      ),
  )


def DevSyncProxyPortFlag(parser):
  return parser.add_argument(
      '--proxy-port',
      type=arg_parsers.CustomFunctionValidator(
          _PortValue,
          'must be an integer between 1 and 65535, inclusive.',
      ),
      default=None,
      help=(
          'Local port number to expose the proxied instance or service.'
          ' If not specified, it will be set to 8080.'
      ),
  )
