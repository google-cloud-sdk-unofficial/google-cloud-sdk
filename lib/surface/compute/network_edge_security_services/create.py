# -*- coding: utf-8 -*- #
# Copyright 2021 Google LLC. All Rights Reserved.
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
"""Command for creating network edge security services."""


from googlecloudsdk.api_lib.compute import base_classes
from googlecloudsdk.api_lib.compute.network_edge_security_services import client
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.compute import resource_manager_tags_utils
from googlecloudsdk.command_lib.compute.network_edge_security_services import flags
from googlecloudsdk.command_lib.compute.security_policies import (
    flags as security_policy_flags)


@base.UniverseCompatible
class Create(base.CreateCommand):
  r"""Create a Compute Engine network edge security service.

  *{command}* is used to create network edge security services.

  ## EXAMPLES

  To create a network edge security service with the name 'my-service' in region
  'us-central1', run:

    $ {command} my-service \
      --region=us-central1

  To create a network edge security service with the name 'my-service' with
  security policy 'my-policy' attached in region 'us-central1', run:

    $ {command} my-service \
      --security-policy=my-policy \
      --region=us-central1
  """

  NETWORK_EDGE_SECURITY_SERVICE_ARG = None
  SECURITY_POLICY_ARG = None

  @classmethod
  def _SupportResourceManagerTags(cls):
    return cls.ReleaseTrack() == base.ReleaseTrack.PREVIEW

  @classmethod
  def Args(cls, parser):
    cls.NETWORK_EDGE_SECURITY_SERVICE_ARG = (
        flags.NetworkEdgeSecurityServiceArgument())
    cls.NETWORK_EDGE_SECURITY_SERVICE_ARG.AddArgument(
        parser, operation_type='create')
    cls.SECURITY_POLICY_ARG = (
        security_policy_flags.SecurityPolicyRegionalArgumentForTargetResource(
            resource='network edge security service',
            short_help=(
                'Name or URI of an existing Google Cloud Armor security'
                ' policy to associate with this network edge security service.'
                ' This value must be provided as a standard string referencing'
                ' the policy resource, rather than a complex configuration file'
                ' or inline policy definition.'
            ),
            region_help_text=(
                'Google Cloud region of the security policy to operate on,'
                ' formatted as a plain string (for example, `us-central1`).'
                ' This value overrides the default `compute/region` property'
                ' value for this command invocation.'
            ),
        )
    )
    cls.SECURITY_POLICY_ARG.AddArgument(parser)

    parser.add_argument(
        '--description',
        help=('An optional, textual description for the network edge security '
              'service.'))
    if cls._SupportResourceManagerTags():
      flags.AddResourceManagerTags(parser)

    parser.display_info.AddCacheUpdater(
        flags.NetworkEdgeSecurityServicesCompleter)

  def Run(self, args):
    holder = base_classes.ComputeApiHolder(self.ReleaseTrack())
    ref = self.NETWORK_EDGE_SECURITY_SERVICE_ARG.ResolveAsResource(
        args, holder.resources)
    network_edge_security_service = client.NetworkEdgeSecurityService(
        ref, compute_client=holder.client)

    resource = holder.client.messages.NetworkEdgeSecurityService(
        name=ref.Name(), description=args.description)
    if args.IsSpecified('security_policy'):
      security_policy_ref = self.SECURITY_POLICY_ARG.ResolveAsResource(
          args, holder.resources).SelfLink()
      resource.securityPolicy = security_policy_ref
    if args.IsKnownAndSpecified('resource_manager_tags'):
      resource.params = _CreateNetworkEdgeSecurityServiceParams(
          holder.client.messages, args.resource_manager_tags
      )

    return network_edge_security_service.Create(resource)


def _CreateNetworkEdgeSecurityServiceParams(messages, resource_manager_tags):
  resource_manager_tags_map = (
      resource_manager_tags_utils.GetResourceManagerTags(resource_manager_tags)
  )
  params = messages.NetworkEdgeSecurityServiceParams
  additional_properties = [
      params.ResourceManagerTagsValue.AdditionalProperty(key=key, value=value)
      for key, value in sorted(resource_manager_tags_map.items())
  ]
  return params(
      resourceManagerTags=params.ResourceManagerTagsValue(
          additionalProperties=additional_properties
      )
  )

