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
"""Implements command to trace the lineage of a source data warehouse."""

from googlecloudsdk.api_lib.bq import util as api_util
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.bq.migration import lineage_utils
from googlecloudsdk.command_lib.bq.migration import translation_utils as utils


@base.RegionalEndpointsSupported
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
@base.UniverseCompatible
class Trace(base.Command):
  """Trace the data lineage of a source data warehouse.

  Traces how data flows between the tables and columns of a source data
  warehouse from its query logs and metadata. Extract metadata and query logs
  from the source system as ZIP archives (for example, using
  `gcloud alpha bq migration metadata extract` and
  `gcloud alpha bq migration query-logs extract`), upload them to a Cloud
  Storage folder, and pass the folder with `--source-gcs-uris` (or upload a
  local folder with `--source-local-dirs`). Supported source systems are
  Teradata, Redshift, Snowflake, and BigQuery.

  The lineage job can take several hours for large inputs. Pass `--async` to
  return right after the job is created, and check its status later with
  `{parent_command} describe`. When the job finishes, the URL of the web app
  that visualizes the lineage is in `webappUri`. Opening the web app requires
  the `bigquerymigration.lineageDbs.query` IAM permission.

  ## EXAMPLES

  To trace the lineage of the query logs and metadata in a Cloud Storage folder
  in location `us-central1`, run:

    $ {command} --location=us-central1
    --source-gcs-uris=gs://my-bucket/extracted-logs/

  To upload extracted metadata and query log archives from a local directory
  and trace their lineage without waiting for the job to finish, run:

    $ {command} --location=us-central1
    --source-local-dirs=./extracted-logs=gs://my-bucket/extracted-logs/ --async
  """

  @staticmethod
  def Args(parser):
    parser.add_argument(
        '--location',
        required=True,
        help='The location to run the lineage job in.',
    )
    sources = parser.add_group(
        required=True,
        help=(
            'The extracted metadata and query log archives to trace the'
            ' lineage of.'
        ),
    )
    sources.add_argument(
        '--source-gcs-uris',
        type=arg_parsers.ArgList(),
        metavar='URI',
        help=(
            'List of Cloud Storage folder URIs containing the extracted'
            ' metadata and query log ZIP archives. All files under the'
            ' folders are processed.'
        ),
    )
    sources.add_argument(
        '--source-local-dirs',
        type=arg_parsers.ArgDict(),
        metavar='LOCAL_DIR=CLOUD_STORAGE_URI',
        help=(
            'Map of local directories to their corresponding Cloud Storage URIs'
            ' (e.g., local_dir=gs://bucket/path). The local directories will be'
            ' uploaded to the specified Cloud Storage URIs before the lineage'
            ' job starts, and those Cloud Storage URIs will be automatically'
            ' included in the lineage job.'
        ),
    )
    base.ASYNC_FLAG.AddToParser(parser)

  def Run(self, args):
    # Lineage only reads folders, so there are no individual source files.
    gcs_uris, _ = utils.validate_source_inputs_and_upload_local_files(
        source_gcs_uris=args.source_gcs_uris or [],
        source_gcs_files=[],
        source_local_dirs=args.source_local_dirs or {},
        source_local_files={},
    )

    client = api_util.GetMigrationApiClient(location=args.location)
    messages = client.MESSAGES_MODULE

    source_target_mapping = utils.build_source_target_mappings(
        messages, gcs_uris=gcs_uris, gcs_files=[]
    )
    # Lineage jobs store their results in the lineage database that the web
    # app reads, not in Cloud Storage, so there is no target path.
    translation_details = utils.build_translation_details(
        messages,
        target_gcs_path=None,
        source_target_mapping=source_target_mapping,
        target_types=[lineage_utils.LINEAGE_TARGET_TYPE],
    )
    task = messages.GoogleCloudBigqueryMigrationV2MigrationTask(
        type=lineage_utils.LINEAGE_TASK_TYPE,
        translationDetails=translation_details,
    )
    workflow = utils.build_migration_workflow(
        messages, lineage_utils.LINEAGE_TASK_KEY, task
    )
    request = utils.build_create_workflow_request(
        messages, args.location, workflow
    )

    return utils.execute_workflow(
        migration_service=client.projects_locations_workflows,
        workflow_request=request,
        task_type=lineage_utils.LINEAGE_TASK_TYPE,
        is_async=args.async_,
        location=args.location,
        operation_message='Tracing lineage',
        completion_message='Lineage job finished with state',
        workflow_type_label='lineage job',
        submitted_message='Lineage request submitted successfully.',
        id_label='Lineage ID',
        describe_command=' '.join(args.command_path[:-1] + ['describe']),
        task_key=lineage_utils.LINEAGE_TASK_KEY,
        result_extractor=lineage_utils.extract_lineage_result,
    )
