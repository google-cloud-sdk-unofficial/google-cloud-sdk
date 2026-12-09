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
"""Fetch the live quota usage report for a Cloud NetApp Volume."""

import textwrap

from googlecloudsdk.api_lib.netapp.volumes.quota_rules import client as quota_rules_client
from googlecloudsdk.api_lib.netapp.volumes.quota_rules import filter_rewrite
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.netapp import flags
from googlecloudsdk.command_lib.util.concepts import concept_parsers
from googlecloudsdk.core.resource import resource_projection_spec


@base.RegionalEndpointsSupported
@base.DefaultUniverseOnly
@base.Hidden
@base.ReleaseTracks(base.ReleaseTrack.BETA)
class Report(base.ListCommand):
  """Fetch the live quota usage report for a Cloud NetApp Volume."""

  _RELEASE_TRACK = base.ReleaseTrack.BETA

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Fetches the live quota usage report (explicit and derived quotas) for
          a Cloud NetApp Volume.

          You can download the report in CSV format by passing `--format` with a
          `csv(...)` projection (for example, `type`, `target`, `diskLimitMib`,
          `diskUsedBytes`, `usedPercent`, and `derived`) and redirecting the
          output to a local file. For more formatting options, run
          `$ gcloud topic formats`.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To fetch the quota usage report for a Volume named `vol1` in location
          `us-central1`, run:

              $ {command} vol1 --location=us-central1

          To filter quota report entries where `usedPercent` is at least 80,
          run:

              $ {command} vol1 --location=us-central1 \\
                --filter="usedPercent >= 80"

          To download the quota usage report for `vol1` in CSV format to a local
          file, run:

              $ {command} vol1 --location=us-central1 \\
                --format="csv(type, target, diskLimitMib, diskUsedBytes, \\
                  usedPercent, derived)" > quota_report.csv
          """),
  }

  @staticmethod
  def Args(parser):
    concept_parsers.ConceptParser([
        flags.GetVolumePresentationSpec(
            'Volume to fetch the quota report for.'
        )
    ]).AddToParser(parser)
    base.URI_FLAG.RemoveFromParser(parser)
    parser.display_info.AddFormat(
        'table(type, target, diskLimitMib, diskUsedBytes, usedPercent, derived)'
    )

  def Run(self, args):
    """Run the report command."""
    volume_ref = args.CONCEPTS.volume.Parse()
    display_info = args.GetDisplayInfo()
    defaults = resource_projection_spec.ProjectionSpec(
        symbols=display_info.transforms,
        aliases=display_info.aliases,
    )
    args.filter, server_filter = filter_rewrite.Backend().Rewrite(
        args.filter, defaults=defaults
    )
    pager_limit = (
        None if (args.filter or getattr(args, 'sort_by', None)) else args.limit
    )
    client = quota_rules_client.QuotaRulesClient(
        release_track=self._RELEASE_TRACK,
        location=volume_ref.locationsId,
    )
    return client.FetchQuotaReport(
        volume_ref,
        server_filter=server_filter,
        limit=pager_limit,
        page_size=args.page_size,
    )
