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
"""Unfreeze a Filestore volume."""

import textwrap
import uuid

from googlecloudsdk.api_lib.filestore import volumes_client
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.filestore.volume_pools import flags
from googlecloudsdk.core import log


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Unfreeze(base.Command):
  """Unfreeze a COLD Filestore volume."""

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Unfreeze a `COLD` Filestore volume, binding it to a physical share
          again so it can be mounted.

          This command can fail for the following reasons:
            * The volume specified does not exist.
            * The volume is not `COLD`.
            * Volume freeze and unfreeze are not enabled for the project.
            * The active account does not have permission to update the
              given volume.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To unfreeze the volume `my-volume` in the volume pool `my-pool` in
          `us-central1` and let the service restore its access rules, run:

            $ {command} my-volume --volume-pool=my-pool --location=us-central1

          To unfreeze the volume and allow read-write access from
          `10.0.0.0/24`, run:

            $ {command} my-volume \\
                --volume-pool=my-pool --location=us-central1 \\
                --ip-acl=ip-ranges=10.0.0.0/24,access-mode=read-write
          """),
  }

  @staticmethod
  def Args(parser):
    flags.AddVolumeUnfreezeArgs(parser)
    parser.display_info.AddFormat('default')

  def Run(self, args):
    """Unfreezes a Filestore volume.

    Args:
      args: argparse.Namespace, the parsed command line arguments.

    Returns:
      The unfrozen volume, or the long-running operation if --async is given.
    """
    volume_ref = args.CONCEPTS.volume.Parse()
    client = volumes_client.VolumesClient(location=volume_ref.locationsId)
    operation = client.UnfreezeVolume(
        volume_ref,
        request_id=str(uuid.uuid4()),
        ip_acls=flags.ParseIpAcls(client.messages, args.ip_acl),
    )
    name = volume_ref.Name()
    if args.async_:
      log.status.Print(
          'Unfreeze request issued for volume [{}].\n'
          'Check operation [{}] for status.'.format(name, operation.name)
      )
      return operation

    client.WaitForOperation(
        client.GetOperationRef(operation),
        'Waiting for volume [{}] to be unfrozen'.format(name),
    )
    volume = client.GetVolume(volume_ref)
    log.status.Print('Unfroze volume [{}].'.format(name))
    return volume
