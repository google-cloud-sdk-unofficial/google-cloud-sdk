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
"""Command to remove an IAM policy binding from a GDC connected zone."""

from typing import Any

from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.edge_cloud.zone import zone_iam_util
from googlecloudsdk.command_lib.iam import iam_util

_API_NAME = 'edgecontainer'
_API_VERSION = 'v1alpha'


@base.RegionalEndpointsNotSupported
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
@base.DefaultUniverseOnly
class RemoveIamPolicyBinding(base.Command):
  """Remove an IAM policy binding from a GDC connected zone."""

  detailed_help = {
      'DESCRIPTION': (
          """\
          Remove an IAM policy binding from a Google Distributed Cloud connected
          zone.

          Only the named principal is removed from the named role; every other
          binding on the zone is preserved. If the role is left with no members,
          the empty binding is pruned from the policy.
          """
      ),
      'EXAMPLES': (
          """\
          To revoke `roles/aiplatform.geminiDeveloper` from a service account on
          zone `sample-zone`, run:

            $ {command} sample-zone --project=sample-project \\
                --location=us-central1 \\
                --member='serviceAccount:projects/sample-project/locations/us-central1/serviceAccounts/sample-sa' \\
                --role='roles/aiplatform.geminiDeveloper'
          """
      ),
  }

  @staticmethod
  def Args(parser):
    zone_iam_util.AddZoneResourceArg(
        parser, 'to remove the IAM policy binding from'
    )
    base.URI_FLAG.RemoveFromParser(parser)
    iam_util.AddArgsForRemoveIamPolicyBinding(
        parser, add_condition=False, hide_special_member_types=True
    )

  def Run(self, args):
    client: Any = apis.GetClientInstance(_API_NAME, _API_VERSION)
    messages: Any = apis.GetMessagesModule(_API_NAME, _API_VERSION)
    zone_ref = args.CONCEPTS.zone.Parse()

    policy = client.projects_locations_zones.GetIamPolicy(
        messages.EdgecontainerProjectsLocationsZonesGetIamPolicyRequest(
            name=zone_ref.RelativeName()
        )
    )

    zone_iam_util.RemoveBindingFromZoneIamPolicy(policy, args.member, args.role)

    result = client.projects_locations_zones.SetIamPolicy(
        messages.EdgecontainerProjectsLocationsZonesSetIamPolicyRequest(
            name=zone_ref.RelativeName(),
            setIamPolicyRequest=messages.SetIamPolicyRequest(policy=policy),
        )
    )

    iam_util.LogSetIamPolicy(zone_ref.Name(), 'zone')
    return result
