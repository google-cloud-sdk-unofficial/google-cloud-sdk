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
"""Upgrade a Starter Tier project to standard Cloud Billing."""

from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.express import add_billing
from googlecloudsdk.command_lib.express import flags


@base.Hidden
@base.DefaultUniverseOnly
@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class AddBilling(base.Command):
  """Upgrade a Starter Tier project by adding Cloud Billing."""

  detailed_help = {
      'DESCRIPTION': (
          """
          {description}

          Checks whether the active Google Cloud Express project is currently on
          the Starter Tier and opens (or prints) the Google Cloud Console URL to
          upgrade the project to standard Cloud Billing.
          """
      ),
      'EXAMPLES': (
          """
          To open the Cloud Console billing upgrade page in your browser, run:

            $ {command}

          To print the upgrade URL without opening a browser, run:

            $ {command} --no-launch-browser
          """
      ),
  }

  @staticmethod
  def Args(parser):
    parser.display_info.AddFormat('none')
    flags.AddDirectoryArg(parser)
    flags.AddLaunchBrowserArg(parser)

  def Run(self, args):
    project = args.project if args.IsKnownAndSpecified('project') else None
    return add_billing.RunAddBilling(
        directory=args.directory,
        launch_browser=args.launch_browser,
        project=project,
    )
