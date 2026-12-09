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
"""Freeze a Filestore volume."""

import textwrap

from googlecloudsdk.api_lib.filestore import volumes_client
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.filestore.volume_pools import flags
from googlecloudsdk.core import log
from googlecloudsdk.core.console import console_io


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Freeze(base.Command):
  """Freeze a Filestore volume."""

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Freeze a `HOT` or `WARM` Filestore volume, moving it to `COLD`.

          Freezing removes the volume's IP ACLs and releases it from its
          physical share, so NFS clients lose access until the volume is
          unfrozen with `volumes unfreeze`. The command prompts for
          confirmation.

          This command can fail for the following reasons:
            * The volume specified does not exist.
            * The volume is already `COLD`.
            * Volume freeze and unfreeze are not enabled for the project.
            * The active account does not have permission to update the
              given volume.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To freeze the volume `my-volume` in the volume pool `my-pool` in
          `us-central1`, run:

            $ {command} my-volume --volume-pool=my-pool --location=us-central1
          """),
  }

  @staticmethod
  def Args(parser):
    flags.AddVolumeFreezeArgs(parser)
    parser.display_info.AddFormat('default')

  def Run(self, args):
    """Freezes a Filestore volume.

    Args:
      args: argparse.Namespace, the parsed command line arguments.

    Returns:
      The updated volume.
    """
    volume_ref = args.CONCEPTS.volume.Parse()
    name = volume_ref.Name()
    console_io.PromptContinue(
        message=(
            'Volume [{}] will be frozen. Its IP ACLs will be removed and NFS'
            ' clients will lose access until the volume is unfrozen.'.format(
                name
            )
        ),
        cancel_on_no=True,
    )
    client = volumes_client.VolumesClient(location=volume_ref.locationsId)
    volume_type = client.messages.Volume
    # The service only moves a volume to COLD when it has no IP ACLs, so clear
    # them in the same request.
    volume = volume_type(
        name=volume_ref.RelativeName(),
        state=volume_type.StateValueValuesEnum.COLD,
        ipAcls=[],
    )
    result = client.UpdateVolume(volume_ref, volume, 'state,ip_acls')
    log.status.Print('Froze volume [{}].'.format(name))
    return result
