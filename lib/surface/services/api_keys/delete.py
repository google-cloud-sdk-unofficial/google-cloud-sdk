# -*- coding: utf-8 -*- #
# Copyright 2020 Google Inc. All Rights Reserved.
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
"""services api-keys delete command."""


import functools

from googlecloudsdk.api_lib.services import apikeys
from googlecloudsdk.api_lib.services import services_util
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.express import hooks as express_hooks
from googlecloudsdk.command_lib.services import common_flags
from googlecloudsdk.core import log

OP_BASE_CMD = 'gcloud services operations '
OP_WAIT_CMD = OP_BASE_CMD + 'wait {0}'


@base.UniverseCompatible
@base.ReleaseTracks(
    base.ReleaseTrack.ALPHA, base.ReleaseTrack.BETA, base.ReleaseTrack.GA
)
class Delete(base.DeleteCommand):
  """Delete an API key.

  Delete an API key.

  ## EXAMPLES

   Delete an API Key :

   $ {command} projects/myproject/locations/global/keys/1234

   $ {command} 1234
  """

  @staticmethod
  def Args(parser):

    common_flags.key_flag(parser=parser, suffix='to delete')
    common_flags.check_existing_usage_flag(parser=parser, action='deleted')
    base.ASYNC_FLAG.AddToParser(parser)

  @express_hooks.TrackCommand('services.api-keys.delete')
  def Run(self, args):
    """Run command.

    Args:
      args: an argparse namespace. All the arguments that were provided to this
        command invocation.

    Returns:
      The response from the Delete API call.
    """

    client = apikeys.GetClientInstance(self.ReleaseTrack())
    messages = apikeys.GetMessagesModule(self.ReleaseTrack())

    key_ref = args.CONCEPTS.key.Parse()
    enum_cls = (
        messages.ApikeysProjectsLocationsKeysDeleteRequest.CheckExistingUsageValueValuesEnum
    )
    check_existing_usage = common_flags.get_check_existing_usage_enum(
        args, enum_cls
    )

    request = messages.ApikeysProjectsLocationsKeysDeleteRequest(
        name=key_ref.RelativeName(),
        checkExistingUsage=check_existing_usage,
    )
    op = client.projects_locations_keys.Delete(request)

    if not op.done:
      if args.async_:
        cmd = OP_WAIT_CMD.format(op.name)
        log.status.Print('Asynchronous operation is in progress... '
                         'Use the following command to wait for its '
                         'completion:\n {0}'.format(cmd))
        return op
      op = services_util.WaitOperation(
          op.name,
          functools.partial(
              apikeys.GetOperation, release_track=self.ReleaseTrack()
          ),
      )
    services_util.PrintOperationWithResponse(op)
    return op
