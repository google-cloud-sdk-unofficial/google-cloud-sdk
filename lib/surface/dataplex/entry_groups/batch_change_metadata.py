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
"""`gcloud alpha dataplex entry-groups batch-change-metadata` command."""

from googlecloudsdk.api_lib.dataplex import entry_group
from googlecloudsdk.api_lib.util import exceptions as gcloud_exception
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.dataplex import parsers as dataplex_parsers
from googlecloudsdk.command_lib.dataplex import resource_args
from googlecloudsdk.core import log
from googlecloudsdk.core.util import text

# Exit status of the command when some, but not all, of the changes fail.
_PARTIAL_FAILURE_EXIT_CODE = 2


@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
@base.DefaultUniverseOnly
class BatchChangeMetadata(base.Command):
  """Apply a batch of metadata changes to a Dataplex entry group."""

  detailed_help = {
      'DESCRIPTION': (
          """\
          Apply a batch of metadata changes to a Dataplex entry group.

          Each change creates, updates or deletes one entry or entry link in
          the entry group. Each resource can be changed at most once per batch,
          and the service limits the number of changes in a batch. Each change
          requires the permissions of the corresponding single-resource method,
          for example `dataplex.entries.create` to create an entry.

          The command waits for the operation to finish, unless `--async` is
          set. The changes are applied independently, so some of them can fail
          while the others are applied. Without `--async`, the command exits
          with status:

          * `0` if all changes were applied.
          * `1` if the `--changes` file is invalid, the request was rejected
            or the operation failed, for example because none of the changes
            could be applied. If available, the error message includes the
            errors of the individual changes. If the operation failed for
            another reason or the command stopped waiting for it, some of the
            changes might have been applied.
          * `2` if some changes failed. The `failedRequests` field of the
            output maps the 0-based position of each failed change in the
            `--changes` file to its error. Invalid command-line usage, such as
            a missing required flag, also results in exit status `2`.

          With `--async`, the command prints the operation and exits with
          status `0` once the service accepts the request.
          """
      ),
      'EXAMPLES': (
          """\
          To apply the changes in `changes.yaml` to the entry group `my-group`
          in location `us-central1`, run:

            $ {command} my-group --location=us-central1 --changes=changes.yaml --description="Nightly metadata sync"

          To start applying the changes without waiting for the operation to
          finish, run:

            $ {command} my-group --location=us-central1 --changes=changes.yaml --async

          For example, the following `changes.yaml` creates an entry, sets an
          aspect on another entry and deletes an entry link.

          ```yaml
          - createEntryRequest:
              entryId: my-entry
              entry:
                entryType: projects/my-project/locations/global/entryTypes/my-type
          - updateEntryRequest:
              updateMask: aspects
              entry:
                name: projects/my-project/locations/us-central1/entryGroups/my-group/entries/other-entry
                aspects:
                  my-project.global.my-aspect-type:
                    data:
                      owner: data-team
          - deleteEntryLinkRequest:
              name: projects/my-project/locations/us-central1/entryGroups/my-group/entryLinks/my-link
          ```
          """
      ),
  }

  @staticmethod
  def Args(parser):
    resource_args.AddDataplexEntryGroupResourceArg(
        parser, 'to apply the metadata changes to.'
    )
    parser.add_argument(
        '--changes',
        metavar='YAML_OR_JSON_FILE',
        required=True,
        help=(
            'Path to a YAML or JSON file that contains the list of changes to'
            ' apply, or `-` to read the list from standard input. Each change'
            ' must set exactly one of `createEntryRequest`,'
            ' `updateEntryRequest`, `deleteEntryRequest`,'
            ' `createEntryLinkRequest`, `updateEntryLinkRequest` or'
            ' `deleteEntryLinkRequest` to the corresponding request of the'
            ' Dataplex API, in its REST (camelCase) format. The `parent` field'
            ' of create requests can be omitted.'
        ),
    )
    parser.add_argument(
        '--description', help='Text description of the batch change.'
    )
    # TODO(b/564890653): Add --validate-only, mutually exclusive with --async,
    # once the API supports validate_only.
    base.ASYNC_FLAG.AddToParser(parser)

  @gcloud_exception.CatchHTTPErrorRaiseHTTPException()
  def Run(self, args):
    entry_group_ref = args.CONCEPTS.entry_group.Parse()
    entry_group_name = entry_group_ref.RelativeName()
    changes = dataplex_parsers.ParseBatchChanges(args.changes)
    changes_text = f'{len(changes)} {text.Pluralize(len(changes), "change")}'

    operation = entry_group.BatchChangeMetadata(
        entry_group_ref, changes, description=args.description
    )
    if args.async_:
      log.status.Print(
          f'Applying {changes_text} to entry group [{entry_group_name}] with'
          f' operation [{operation.name}].'
      )
      return operation

    response = entry_group.WaitForBatchChangeMetadata(operation)
    failed_requests = entry_group.GetFailedRequests(response)
    if failed_requests:
      log.error(
          f'{len(failed_requests)} of {changes_text} failed. See'
          ' failedRequests in the output for details.'
      )
      self.exit_code = _PARTIAL_FAILURE_EXIT_CODE
    else:
      log.status.Print(
          f'Applied {changes_text} to entry group [{entry_group_name}].'
      )
    return response
