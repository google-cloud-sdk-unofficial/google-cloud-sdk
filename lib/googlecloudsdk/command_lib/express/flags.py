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
"""Shared CLI flag definitions for `gcloud express` commands."""

from __future__ import annotations

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.command_lib.onboarding import user_inputs


def AddDirectoryArg(parser) -> None:
  """Adds `--directory` for locating or writing `cloud-express.yaml`."""
  parser.add_argument(
      '--directory',
      metavar='DIRECTORY',
      help=(
          'Directory containing `cloud-express.yaml`. When specified,'
          ' `<DIRECTORY>/cloud-express.yaml` is read and written directly'
          ' without searching parent directories.'
      ),
  )


def AddOnboardingArgs(parser) -> None:
  """Adds flags shared by `express init` and `express projects create`."""
  valid_tos = ', '.join(user_inputs.VALID_TOS_IDS)
  parser.add_argument(
      '--auto-accept-tos-ids',
      type=arg_parsers.ArgList(),
      metavar='TOS_ID',
      help=(
          'List of Terms of Service IDs to automatically accept without'
          f' prompting. Valid values are: {valid_tos}.'
      ),
  )
  parser.add_argument(
      user_inputs.REGION_FLAG,
      metavar='REGION',
      help=(
          'Google Cloud region (for example, `us-east1`) where resources'
          ' associated with the project will be provisioned. Use this to'
          ' select a region without prompting. Ignored if no region'
          ' selection is required. If a region selection is required, this'
          ' flag is not specified, and prompts are disabled (for example,'
          ' with `--quiet` or in a non-interactive session), the available'
          ' regions are listed and the command fails.'
      ),
  )
  AddDirectoryArg(parser)
  parser.add_argument(
      '--set-default-project',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Update the active `core/project` property to the onboarded'
          ' project. Sets directly when `core/project` is unset, prompts in'
          ' interactive sessions when `core/project` is already set to a'
          ' different project, and leaves `core/project` unchanged when'
          ' `--no-set-default-project` is specified.'
      ),
  )
  parser.add_argument(
      '--write-metadata',
      action=arg_parsers.StoreTrueFalseAction,
      help=(
          'Write resolved project and app metadata to `cloud-express.yaml`.'
          ' Prompts in interactive sessions when creating a new file without'
          ' `--directory`, writes directly when `--write-metadata` is'
          ' specified, and skips creating or updating `cloud-express.yaml`'
          ' when `--no-write-metadata` is specified.'
      ),
  )


def AddAppInitArgs(parser) -> None:
  """Adds app-level flags specific to `express init`."""
  parser.add_argument(
      '--app-slug',
      metavar='APP_SLUG',
      help=(
          'Project-unique, label-safe slug identifying this Cloud Express app'
          ' (1 to 30 lowercase alphanumeric characters or hyphens, starting'
          ' with a lowercase letter and not ending with a hyphen). Defaults'
          ' to a slug derived from `--display-name` or the target directory'
          ' name.'
      ),
  )
  parser.add_argument(
      '--display-name',
      metavar='DISPLAY_NAME',
      help=(
          'Human-readable display name for this Cloud Express app and its'
          ' Firebase web app. Defaults to the target directory name.'
      ),
  )
  parser.add_argument(
      '--web-app',
      metavar='WEB_APP',
      help=(
          'Existing Firebase web app ID (for example, `1:123:web:abc`) or full'
          ' resource name (`projects/<PROJECT>/webApps/<APP_ID>`) to link to'
          ' this directory instead of creating a new Firebase web app.'
      ),
  )


def AddLaunchBrowserArg(parser) -> None:
  """Adds `--[no-]launch-browser` for `express projects add-billing`."""
  parser.add_argument(
      '--launch-browser',
      action='store_true',
      default=True,
      help=(
          'Launch a web browser to complete project billing setup. Use'
          ' `--no-launch-browser` to print the upgrade URL without opening a'
          ' browser.'
      ),
  )
