# -*- coding: utf-8 -*- #
# Copyright 2022 Google LLC. All Rights Reserved.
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
"""Command for starting Workstations."""

from googlecloudsdk.api_lib.workstations import workstations
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.workstations import flags as workstations_flags


@base.UniverseCompatible
@base.RegionalEndpointsSupported
@base.ReleaseTracks(
    base.ReleaseTrack.GA, base.ReleaseTrack.BETA, base.ReleaseTrack.ALPHA
)
class Start(base.Command):
  """Start a workstation.

  Start a workstation.

  ## EXAMPLES

    To start (or resume) a workstation, run

      $ {command} WORKSTATION
  """

  @classmethod
  def Args(cls, parser):
    workstations_flags.AddAsyncFlag(parser)
    workstations_flags.AddBoost(parser)
    workstations_flags.AddWorkstationResourceArg(parser)
    if cls.ReleaseTrack() != base.ReleaseTrack.GA:
      workstations_flags.AddPushOAuthCredentialsFlag(
          parser, block_until_interrupted=True
      )

  def Collection(self):
    return 'workstations.projects.locations.workstationClusters.workstationConfigs.workstations'

  def Run(self, args):
    if getattr(args, 'async_', False) and getattr(
        args, 'push_oauth_credentials', False
    ):
      raise calliope_exceptions.ConflictingArgumentsException(
          '--async', '--push-oauth-credentials'
      )
    location = args.CONCEPTS.workstation.Parse().locationsId
    client = workstations.Workstations(self.ReleaseTrack(), location=location)
    if getattr(args, 'push_oauth_credentials', False):
      client.ValidateLocalOAuthCredentials()
    response = client.Start(args)
    if getattr(args, 'push_oauth_credentials', False):
      client.PushAndRefreshCredentials(args)
    return response
