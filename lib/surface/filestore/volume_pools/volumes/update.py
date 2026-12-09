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
"""Update a Filestore volume."""

import textwrap

from googlecloudsdk.api_lib.filestore import volumes_client
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions
from googlecloudsdk.command_lib.filestore.volume_pools import flags
from googlecloudsdk.core import log
from googlecloudsdk.core.console import console_io


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Update(base.UpdateCommand):
  """Update a Filestore volume."""

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Update the quota or IP ACLs of a Filestore volume.

          The service accepts one kind of change per request, so `--quota`,
          `--ip-acl`, and `--clear-ip-acls` are mutually exclusive. IP ACL
          changes can cut off NFS clients, so they prompt for confirmation.
          Setting IP ACLs on a `WARM` volume activates it.

          To freeze or unfreeze a volume, use `volumes freeze` and
          `volumes unfreeze`.

          This command can fail for the following reasons:
            * The volume specified does not exist.
            * The new quota is smaller than the current quota.
            * The volume is `WARM` and `--quota` is given, or the volume is
              `COLD` and `--ip-acl` or `--clear-ip-acls` is given.
            * The active account does not have permission to update the
              given volume.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To grow the quota of the volume `my-volume` in the volume pool
          `my-pool` in `us-central1` to 4 GiB, run:

            $ {command} my-volume \\
                --volume-pool=my-pool --location=us-central1 --quota=4GiB

          To replace the IP ACLs of the volume, or to activate a `WARM`
          volume, run:

            $ {command} my-volume \\
                --volume-pool=my-pool --location=us-central1 \\
                --ip-acl=ip-ranges=10.0.1.0/24,access-mode=read-only

          To remove all IP ACLs from the volume, run:

            $ {command} my-volume \\
                --volume-pool=my-pool --location=us-central1 --clear-ip-acls
          """),
  }

  @staticmethod
  def Args(parser):
    flags.AddVolumeUpdateArgs(parser)
    parser.display_info.AddFormat('default')

  def Run(self, args):
    """Updates a Filestore volume.

    Args:
      args: argparse.Namespace, the parsed command line arguments.

    Returns:
      The updated volume.
    """
    volume_ref = args.CONCEPTS.volume.Parse()
    client = volumes_client.VolumesClient(location=volume_ref.locationsId)
    volume_type = client.messages.Volume
    volume = volume_type(name=volume_ref.RelativeName())
    name = volume_ref.Name()

    if args.IsSpecified('quota'):
      volume.quotaMib = args.quota
      update_mask = 'quota_mib'
    elif args.IsSpecified('ip_acl'):
      volume.ipAcls = flags.ParseIpAcls(client.messages, args.ip_acl)
      states = volume_type.StateValueValuesEnum
      current_state = client.GetVolume(volume_ref).state
      if current_state == states.COLD:
        raise exceptions.InvalidArgumentException(
            '--ip-acl',
            'Volume [{}] is COLD. Use `volumes unfreeze --ip-acl` to unfreeze'
            ' it with new IP ACLs.'.format(name),
        )
      if current_state == states.WARM:
        # The service accepts a standalone ip_acls update only on HOT
        # volumes. A WARM volume has no clients and is activated by setting
        # state=HOT together with the ACLs.
        volume.state = states.HOT
        update_mask = 'state,ip_acls'
      else:
        console_io.PromptContinue(
            message=(
                'All IP ACLs of volume [{}] will be replaced. NFS clients'
                ' outside the new ACLs will lose access.'.format(name)
            ),
            cancel_on_no=True,
        )
        update_mask = 'ip_acls'
    elif args.IsSpecified('clear_ip_acls'):
      console_io.PromptContinue(
          message=(
              'All IP ACLs of volume [{}] will be removed. NFS clients will'
              ' lose access to the volume.'.format(name)
          ),
          cancel_on_no=True,
      )
      volume.ipAcls = []
      update_mask = 'ip_acls'
    else:
      raise exceptions.OneOfArgumentsRequiredException(
          ['--quota', '--ip-acl', '--clear-ip-acls'],
          'Specify the volume setting to update.',
      )

    result = client.UpdateVolume(volume_ref, volume, update_mask)
    log.UpdatedResource(name, kind='volume')
    return result
