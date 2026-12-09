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
"""Command to publish events to the Eventarc default message bus."""

from googlecloudsdk.api_lib.eventarc import message_buses
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.eventarc import flags
from googlecloudsdk.core import log

_DETAILED_HELP = {
    'DESCRIPTION': (
        'Publish a CloudEvent to the regional singleton Eventarc default'
        ' message bus in a location using CloudEvent flags, a JSON message, or'
        ' a base64-encoded Avro message.'
    ),
    'EXAMPLES': (
        """ \
        To publish an event to the default message bus in location `us-central1` with CloudEvent flags, run:

          $ {command} --location=us-central1 --event-id=1234 --event-type=event-provider.event.v1.eventType --event-source="//event-provider/event/source" --event-data='{"key": "value"}' --event-attributes=attribute1=value

        To publish an event to the default message bus in location `us-central1` with a JSON message, run:

          $ {command} --location=us-central1 --json-message='{"id": "1234", "type": "event-provider.event.v1.eventType", "source": "//event-provider/event/source", "specversion": "1.0", "data": {"key": "value"}}'

        To publish a base64-encoded Avro message to the default message bus in location `us-central1`, run:

          $ {command} --location=us-central1 --avro-message="CARpZAYIMTIzNAxzb3VyY2UGKC8vZXhhbXBsZS5jb20vc291cmNlFnNwZWN2ZXJzaW9uBgYxLjAIdHlwZQYiY29tLmV4YW1wbGUuZXZlbnQADB57ImtleSI6InZhbHVlIn0="
        """
    ),
}


@base.Hidden
@base.ReleaseTracks(base.ReleaseTrack.GA)
@base.DefaultUniverseOnly
@base.RegionalEndpointsSupported
class Publish(base.SilentCommand):
  """Publish an event to the Eventarc default message bus."""

  detailed_help = _DETAILED_HELP

  @classmethod
  def Args(cls, parser):
    flags.AddDefaultMessageBusPublishingArgs(parser)

  def Run(self, args):
    """Run the publish command."""
    location_ref = args.CONCEPTS.location.Parse()
    client = message_buses.DefaultMessageBusPublishingClientV1(
        location=location_ref.locationsId
    )
    log.debug(
        'Publishing to default message bus for project %s in location %s',
        location_ref.projectsId,
        location_ref.locationsId,
    )
    response = client.Publish(
        location_ref,
        args.json_message,
        args.avro_message,
        args.event_id,
        args.event_type,
        args.event_source,
        args.event_data,
        args.event_attributes,
    )
    log.status.Print('Event published successfully.')
    return response
