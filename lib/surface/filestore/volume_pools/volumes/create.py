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
"""Create a Filestore volume."""

import textwrap

from googlecloudsdk.api_lib.filestore import volumes_client
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.filestore.volume_pools import flags
from googlecloudsdk.core import log


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Create(base.CreateCommand):
  """Create a Filestore volume."""

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Create a Filestore volume in a volume pool.

          To create a volume from a Filestore backup, use `volumes restore`.

          This command can fail for the following reasons:
            * A volume with the same name already exists in the volume pool.
            * The volume pool does not exist.
            * The active account does not have permission to create volumes.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To create a volume named `my-volume` in the volume pool `my-pool` in
          `us-central1` that is readable and writable from `10.0.0.0/24`, run:

            $ {command} my-volume \\
                --volume-pool=my-pool --location=us-central1 \\
                --ip-acl=ip-ranges=10.0.0.0/24,access-mode=read-write
          """),
  }

  @staticmethod
  def Args(parser):
    flags.AddVolumeCreateArgs(parser)
    parser.display_info.AddFormat('default')

  def Run(self, args):
    """Creates a Filestore volume.

    Args:
      args: argparse.Namespace, the parsed command line arguments.

    Returns:
      The created volume.
    """
    volume_ref = args.CONCEPTS.volume.Parse()
    client = volumes_client.VolumesClient(location=volume_ref.locationsId)
    volume = client.CreateVolume(
        volume_ref,
        quota_mib=args.quota,
        ip_acls=flags.ParseIpAcls(client.messages, args.ip_acl),
    )
    log.CreatedResource(volume_ref.Name(), kind='volume')
    return volume
