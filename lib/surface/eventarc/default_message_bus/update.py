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
"""Command to update the Eventarc default message bus."""

from googlecloudsdk.api_lib.eventarc import message_buses
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions
from googlecloudsdk.command_lib.eventarc import flags
from googlecloudsdk.command_lib.util.args import labels_util
from googlecloudsdk.core import log

_DETAILED_HELP = {
    'DESCRIPTION': (
        'Update the regional singleton Eventarc default message bus in a'
        ' location, including its logging configuration, customer-managed'
        ' encryption key, and labels.'
    ),
    'EXAMPLES': (
        """ \
        To update the logging configuration of the default message bus in location `us-central1`, run:

          $ {command} --location=us-central1 --logging-config=INFO

        To configure the default message bus in location `us-central1` with a Cloud KMS CryptoKey, run:

          $ {command} --location=us-central1 --crypto-key=projects/PROJECT_ID/locations/KMS_LOCATION/keyRings/KEYRING/cryptoKeys/KEY
        """
    ),
}


def _ValidateUpdateArgs(args):
  """Validates default message bus update flags."""
  if args.IsSpecified('crypto_key') and not (args.crypto_key or '').strip():
    raise exceptions.InvalidArgumentException(
        '--crypto-key',
        'Crypto key name cannot be empty. Use `--clear-crypto-key` to clear'
        ' the crypto key.',
    )


@base.Hidden
@base.ReleaseTracks(base.ReleaseTrack.GA)
@base.DefaultUniverseOnly
@base.RegionalEndpointsSupported
class Update(base.UpdateCommand):
  """Update the Eventarc default message bus."""

  detailed_help = _DETAILED_HELP

  @classmethod
  def Args(cls, parser):
    flags.AddLocationResourceArg(
        parser,
        'Location of the default message bus. This should be one of the'
        ' supported regions.',
        required=True,
    )
    flags.AddLoggingConfigArg(
        parser, 'Logging config of the default message bus.'
    )
    flags.AddCryptoKeyArg(
        parser, with_clear=True, resource_type='default message bus'
    )
    labels_util.AddUpdateLabelsFlags(parser)
    base.ASYNC_FLAG.AddToParser(parser)

  def Run(self, args):
    """Run the update command."""
    _ValidateUpdateArgs(args)
    location_ref = args.CONCEPTS.location.Parse()
    client = message_buses.DefaultMessageBusClientV1(
        location=location_ref.locationsId
    )

    log.debug(
        'Updating default message bus for project %s in location %s',
        location_ref.projectsId,
        location_ref.locationsId,
    )

    labels_update_result = labels_util.ProcessUpdateArgsLazy(
        args,
        client.LabelsValueClass(),
        lambda: client.Get(location_ref).labels,
    )

    try:
      update_mask = client.BuildUpdateMask(
          logging_config=args.IsSpecified('logging_config'),
          crypto_key=args.IsSpecified('crypto_key'),
          clear_crypto_key=args.clear_crypto_key,
          labels=labels_update_result.needs_update,
      )
    except message_buses.NoFieldsSpecifiedError:
      if not labels_util.Diff.FromUpdateArgs(args).MayHaveUpdates():
        raise
      log.status.Print('No update to perform.')
      return None

    operation = client.Patch(
        location_ref,
        client.BuildMessageBus(
            location_ref=location_ref,
            logging_config=args.logging_config,
            crypto_key_name=args.crypto_key,
            labels=labels_update_result.GetOrNone(),
        ),
        update_mask,
    )

    if args.async_:
      return operation
    return client.WaitFor(operation, 'Updating', location_ref)
