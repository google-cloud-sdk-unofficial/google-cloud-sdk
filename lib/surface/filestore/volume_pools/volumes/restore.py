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
"""Restore a Filestore backup into a new volume."""

import textwrap
import uuid

from googlecloudsdk.api_lib.filestore import volumes_client
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.filestore.volume_pools import flags
from googlecloudsdk.core import log


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Restore(base.Command):
  """Restore a Filestore backup into a new volume."""

  detailed_help = {
      'DESCRIPTION': textwrap.dedent("""\
          Restore a Filestore backup into a new volume in a volume pool.

          Unlike `gcloud filestore instances restore`, which overwrites an
          existing file share, this command always creates a new volume. The
          backup must have been taken from a volume in the same volume pool.

          This command can fail for the following reasons:
            * A volume with the same name already exists in the volume pool.
            * The backup does not exist, is not ready, or was taken from a
              volume in a different volume pool.
            * The active account does not have permission to create volumes.
          """),
      'EXAMPLES': textwrap.dedent("""\
          To restore the backup `my-backup` into a new volume named
          `my-clone` in the volume pool `my-pool` in `us-central1`, run:

            $ {command} my-clone \\
                --volume-pool=my-pool --location=us-central1 \\
                --source-backup=my-backup \\
                --ip-acl=ip-ranges=10.0.0.0/24,access-mode=read-write
          """),
  }

  @staticmethod
  def Args(parser):
    flags.AddVolumeRestoreArgs(parser)
    parser.display_info.AddFormat('default')

  def Run(self, args):
    """Restores a Filestore backup into a new volume.

    Args:
      args: argparse.Namespace, the parsed command line arguments.

    Returns:
      The created volume, or the long-running operation if --async is given.
    """
    volume_ref = args.CONCEPTS.volume.Parse()
    backup_name = flags.GetSourceBackupName(volume_ref, args.source_backup)
    client = volumes_client.VolumesClient(location=volume_ref.locationsId)
    operation = client.CreateVolumeFromSource(
        volume_ref,
        backup_name,
        request_id=str(uuid.uuid4()),
        ip_acls=flags.ParseIpAcls(client.messages, args.ip_acl),
    )
    name = volume_ref.Name()
    if args.async_:
      log.status.Print(
          'Restore request issued for volume [{}].\n'
          'Check operation [{}] for status.'.format(name, operation.name)
      )
      return operation

    client.WaitForOperation(
        client.GetOperationRef(operation),
        'Waiting for backup [{}] to be restored into volume [{}]'.format(
            backup_name.split('/')[-1], name
        ),
    )
    # The operation response type is not part of the public API, so read the
    # created volume back instead of parsing operation.response.
    volume = client.GetVolume(volume_ref)
    log.CreatedResource(name, kind='volume')
    return volume
