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
"""Initialize Google Cloud Express."""

from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import flags
from googlecloudsdk.command_lib.express import steps


@base.Hidden
@base.DefaultUniverseOnly
@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class Init(base.Command):
  """Initialize Google Cloud Express."""

  detailed_help = {
      'DESCRIPTION': (
          """
          {description}

          Provisions or selects a Starter Tier Google Cloud project (or reuses
          `projectId` from an existing `cloud-express.yaml`), creates or links
          a Firebase web app representing this Cloud Express app, and
          synchronizes app metadata between `cloud-express.yaml` and the
          Firebase web app's `express.cloud/*` labels.
          """
      ),
      'EXAMPLES': (
          """
          To initialize Google Cloud Express interactively, run:

            $ {command}

          To initialize non-interactively in a specific directory and accept
          required Terms of Service, run:

            $ {command} --quiet --directory=./my-app --region=us-east1 \\
                --auto-accept-tos-ids=cloud,starter-tier-additional-terms-of-service

          To link the current directory to an existing Firebase web app, run:

            $ {command} --web-app=1:123456789:web:abcdef
          """
      ),
  }

  @staticmethod
  def Args(parser):
    parser.display_info.AddFormat('none')
    flags.AddOnboardingArgs(parser)
    flags.AddAppInitArgs(parser)

  def Run(self, args):
    ctx = context.InitContext(
        command_path=' '.join(args.command_path),
        directory=args.directory,
        auto_accept_tos_ids=args.auto_accept_tos_ids,
        region=args.region,
        set_default_project=args.set_default_project,
        write_metadata=args.write_metadata,
        display_name=args.display_name,
        app_slug=args.app_slug,
        web_app=args.web_app,
    )
    return steps.RunExpressInit(ctx)
