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
"""Command to describe the Eventarc default message bus."""

from googlecloudsdk.api_lib.eventarc import message_buses
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.eventarc import flags

_DETAILED_HELP = {
    'DESCRIPTION': (
        'Describe the regional singleton Eventarc default message bus in a'
        ' location, including its logging configuration, encryption key, and'
        ' labels.'
    ),
    'EXAMPLES': (
        """ \
        To describe the default message bus in location `us-central1`, run:

          $ {command} --location=us-central1
        """
    ),
}


@base.Hidden
@base.ReleaseTracks(base.ReleaseTrack.GA)
@base.DefaultUniverseOnly
@base.RegionalEndpointsSupported
class Describe(base.DescribeCommand):
  """Describe the Eventarc default message bus."""

  detailed_help = _DETAILED_HELP

  @classmethod
  def Args(cls, parser):
    flags.AddLocationResourceArg(
        parser,
        'Location of the default message bus. This should be one of the'
        ' supported regions.',
        required=True,
    )

  def Run(self, args):
    location_ref = args.CONCEPTS.location.Parse()
    client = message_buses.DefaultMessageBusClientV1(
        location=location_ref.locationsId
    )
    return client.Get(location_ref)
