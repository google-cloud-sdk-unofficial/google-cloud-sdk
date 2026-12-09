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
"""Flags and helpers for Cloud Build Pipelines CLI commands."""

import json
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.cloudbuild import resource_args

# Server-side `ListPipelineRuns` filter that matches inline pipeline runs. An
# inline run is created from a definition sent in the request, so it has no
# parent `pipeline` resource name.
_INLINE_PIPELINE_RUNS_FILTER = 'NOT pipeline:*'


def ModifyListPipelineRunsRequest(unused_ref, args, request):
  """Populates AIP-160 filter from --pipeline, --inline, and --state flags."""
  filters = []
  if (pipeline := getattr(args, 'pipeline', None)) is not None:
    filters.append(f'pipeline={json.dumps(pipeline)}')
  if args.inline:
    filters.append(_INLINE_PIPELINE_RUNS_FILTER)
  if state := getattr(args, 'state', None):
    filters.append(f'state="{state.strip().upper().replace("-", "_")}"')
  if filters:
    request.filter = ' AND '.join(filters)
  return request


def AddFileFlag(parser, required=False, help_text=None):
  """Add the --file flag."""
  parser.add_argument(
      '--file',
      required=required,
      help=(
          help_text or 'Path to the pipeline definition file (YAML or JSON).'
      ),
  )


def AddDryRunFlag(parser):
  """Add the --dry-run flag."""
  parser.add_argument(
      '--dry-run',
      action='store_true',
      default=False,
      help='Validate syntax and permissions without persisting changes.',
  )


def AddParamsFlag(parser):
  """Add the --params flag."""
  parser.add_argument(
      '--params',
      metavar='KEY=VALUE',
      type=arg_parsers.ArgDict(),
      help=(
          'Comma-separated key-value parameter overrides passed to the '
          'pipeline run (for example, `ENV=staging,IMAGE_TAG=v1.2.0`). These '
          'values override default parameter definitions in the pipeline '
          'configuration.'
      ),
  )


def AddStreamLogsFlag(parser):
  """Add the --stream-logs flag."""
  parser.add_argument(
      '--stream-logs',
      action='store_true',
      default=False,
      help=(
          'If set, stream raw container build logs from all active stages '
          'with `[<stage-id>]` prefixes instead of rendering the collapsible '
          'stage progress tree.'
      ),
  )


def AddPipelineApplyFlags(parser):
  """Add all flags for the `gcloud builds pipelines apply` command."""
  # Supplies the PIPELINE positional along with --region, and resolves the ID
  # from `name` in the file named by --file when it is omitted.
  resource_args.AddPipelineResourceArg(parser, 'to apply', from_file=True)
  AddFileFlag(parser, required=True)
  AddDryRunFlag(parser)


def AddPipelineRunFlags(parser):
  """Add all flags for the `gcloud builds pipelines run` command."""
  parser.add_argument(
      'pipeline',
      metavar='PIPELINE',
      nargs='?',
      help=(
          'ID of the pipeline or fully qualified identifier for the pipeline '
          'to run. Mutually exclusive with `--file`; specify either '
          '`PIPELINE` or `--file`.'
      ),
  )
  AddFileFlag(
      parser,
      help_text=(
          'Path to a local pipeline definition file (YAML or JSON) to run '
          'inline without creating a persistent Pipeline resource. Mutually '
          'exclusive with `PIPELINE`; specify either `PIPELINE` or `--file`.'
      ),
  )
  # TODO(b/587473622): Add --service-account in a modal group with --file to
  # set or override the inline pipeline orchestration service account.
  resource_args.AddLocationResourceArg(parser, 'for the pipeline run')
  AddParamsFlag(parser)
  execution_group = parser.add_group(mutex=True)
  base.ASYNC_FLAG.AddToParser(execution_group)
  AddStreamLogsFlag(execution_group)
