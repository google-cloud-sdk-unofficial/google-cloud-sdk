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
"""Utility functions for BigQuery translation commands."""

import functools
import json
import os
import pkgutil
import typing

from googlecloudsdk.api_lib.bq import util as api_util
from googlecloudsdk.api_lib.storage import storage_util
from googlecloudsdk.api_lib.util import waiter
from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.bq import command_utils
from googlecloudsdk.command_lib.storage import storage_parallel
from googlecloudsdk.core import exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources

_WORKFLOWS_COLLECTION = 'bigquerymigration.projects.locations.workflows'


@functools.cache
def _get_dialect_registry():
  """Gets dialect registry: input_dialects, output_dialects, dialect_pairs.

  The mapping is loaded from a JSON resource file.

  Returns:
    A dict with dialect registry.

  Raises:
    exceptions.Error: If the dialect registry fails to load.
  """
  try:
    data = pkgutil.get_data(
        'surface.bq.migration', 'dialect_registry.json'
    )
    if data is None:
      raise exceptions.Error(
          'Could not read dialect_registry.json from package data.'
      )
    registry = json.loads(data.decode('utf-8'))
    return registry
  except Exception as e:
    raise exceptions.Error(f'Failed to load dialect registry: {e}')


def _get_ga_supported_dialects_hint(
    registry: typing.Mapping[str, typing.Any],
    target_legacy_batch_name: str,
) -> str:
  """Returns a hint listing only GA-supported dialects from the registry."""
  ga_input_name_to_legacy: dict[str, list[str]] = {}
  for dialect in registry.get('input_dialects', []):
    if dialect.get('status') == 'GA':
      name = dialect.get('name')
      legacy_name = dialect.get('legacy_batch_name') or name
      if name and legacy_name:
        ga_input_name_to_legacy.setdefault(name, []).append(legacy_name)

  ga_output_name_to_legacy: dict[str, str] = {}
  for dialect in registry.get('output_dialects', []):
    if dialect.get('status') == 'GA':
      name = dialect.get('name')
      legacy_name = dialect.get('legacy_batch_name') or name
      if name and legacy_name:
        ga_output_name_to_legacy[name] = legacy_name

  ga_sources_by_target: dict[str, set[str]] = {}
  for pair in registry.get('dialect_pairs', []):
    if pair.get('status') != 'GA' or not pair.get('legacy_batch_name'):
      continue
    src_name = pair.get('source_name')
    tgt_name = pair.get('target_name')
    tgt_legacy = ga_output_name_to_legacy.get(tgt_name)
    if not tgt_legacy or src_name not in ga_input_name_to_legacy:
      continue
    for src_legacy in ga_input_name_to_legacy[src_name]:
      if f'{src_legacy}2{tgt_legacy}_Translation' in pair.get(
          'legacy_batch_name', []
      ):
        ga_sources_by_target.setdefault(tgt_legacy, set()).add(src_name)

  ga_sources = sorted(ga_sources_by_target.get(target_legacy_batch_name, ()))
  if ga_sources:
    return (
        f' Supported source dialects for {target_legacy_batch_name}: '
        f'{", ".join(ga_sources)}.'
    )
  ga_targets = sorted(ga_sources_by_target.keys())
  if ga_targets:
    return f' Supported target dialects: {", ".join(ga_targets)}.'
  return ''


def get_task_type(source_dialect: str, target_dialect: str) -> str:
  """Returns the translation task type based on the source dialect."""
  registry = _get_dialect_registry()
  source_dialect_map = {}
  for dialect in registry.get('input_dialects', []):
    legacy_name = dialect.get('legacy_batch_name')
    name = dialect.get('name')
    if legacy_name:
      if name:
        source_dialect_map[name.lower()] = legacy_name
      source_dialect_map[legacy_name.lower()] = legacy_name
    elif name:
      source_dialect_map[name.lower()] = name
  source_legacy_batch_name = source_dialect_map.get(
      source_dialect.lower(), source_dialect
  )
  target_dialect_map = {}
  for dialect in registry.get('output_dialects', []):
    legacy_name = dialect.get('legacy_batch_name')
    name = dialect.get('name')
    if legacy_name:
      if name:
        target_dialect_map[name.lower()] = legacy_name
      target_dialect_map[legacy_name.lower()] = legacy_name
    elif name:
      target_dialect_map[name.lower()] = name
  target_legacy_batch_name = target_dialect_map.get(
      target_dialect.lower(), target_dialect
  )
  task_type = (
      f'{source_legacy_batch_name}2{target_legacy_batch_name}_Translation'
  )
  valid_task_type = False
  for pair in registry['dialect_pairs']:
    if task_type in pair.get('legacy_batch_name', []):
      valid_task_type = True
      break
  if not valid_task_type:
    hint = _get_ga_supported_dialects_hint(registry, target_legacy_batch_name)
    raise exceptions.Error(
        f'Translation from {source_dialect} to {target_dialect} is not'
        f' supported.{hint}'
    )
  return task_type


def _build_file_upload_tasks(
    local_path: str,
    target_uri: str,
    is_file: bool = False,
) -> list[storage_parallel.FileUploadTask]:
  """Constructs FileUploadTask objects for local files or directory tree.

  Args:
    local_path: The local directory or file path.
    target_uri: The destination Cloud Storage URI.
    is_file: Whether local_path is a single file.

  Returns:
    List of storage_parallel.FileUploadTask objects.

  Raises:
    calliope_exceptions.BadFileException: If local_path does not exist or is not
      the expected type.
  """
  if is_file:
    if not os.path.isfile(local_path):
      raise calliope_exceptions.BadFileException(
          f'[{local_path}] is not a valid file.'
      )
    dest_ref = storage_util.ObjectReference.FromUrl(target_uri)
    return [storage_parallel.FileUploadTask(local_path, dest_ref)]

  if not os.path.isdir(local_path):
    raise calliope_exceptions.BadFileException(
        f'[{local_path}] is not a valid directory.'
    )

  if not target_uri.endswith('/'):
    target_uri += '/'

  tasks = []
  for root, _, files in os.walk(local_path):
    for file in sorted(files):
      file_path = os.path.join(root, file)
      rel_path = os.path.relpath(file_path, local_path)
      rel_path = rel_path.replace(os.sep, '/')
      curr_target_uri = target_uri + rel_path
      dest_ref = storage_util.ObjectReference.FromUrl(curr_target_uri)
      tasks.append(storage_parallel.FileUploadTask(file_path, dest_ref))
  return tasks


def upload_local_files_to_gcs(
    local_path: str,
    target_uri: str,
    is_file: bool = False,
    num_threads: int = storage_parallel.DEFAULT_NUM_THREADS,
) -> None:
  """Uploads local files or a directory tree to a Cloud Storage URI.

  Args:
    local_path: The local directory or file path.
    target_uri: The destination Cloud Storage URI.
    is_file: Whether local_path is a single file.
    num_threads: Number of threads for parallel directory uploads.

  Raises:
    calliope_exceptions.BadFileException: If local_path does not exist or is not
      the expected type.
  """
  tasks = _build_file_upload_tasks(local_path, target_uri, is_file=is_file)
  if tasks:
    storage_parallel.UploadFiles(tasks, num_threads=num_threads)


def validate_target_gcs_path(target_gcs_path: str) -> None:
  """Validates that target_gcs_path is a valid Cloud Storage URI."""
  if not storage_util.ObjectReference.IsStorageUrl(target_gcs_path):
    raise calliope_exceptions.InvalidArgumentException(
        '--target-gcs-path',
        'Must be a valid Cloud Storage URI.',
    )


def validate_source_inputs_and_upload_local_files(
    source_gcs_uris: typing.Sequence[str],
    source_gcs_files: typing.Sequence[str],
    source_local_dirs: typing.Mapping[str, str],
    source_local_files: typing.Mapping[str, str],
) -> tuple[list[str], list[str]]:
  """Validates source inputs and uploads local files to Cloud Storage.

  Args:
    source_gcs_uris: List of Cloud Storage URI prefixes containing source files.
    source_gcs_files: List of Cloud Storage URIs pointing to individual files.
    source_local_dirs: Map of local directories to Cloud Storage destination
      URIs.
    source_local_files: Map of local files to Cloud Storage destination URIs.

  Returns:
    A tuple of (gcs_uris, gcs_files).

  Raises:
    calliope_exceptions.MinimumArgumentException: If no source inputs are
      specified.
  """
  if not (
      source_gcs_uris
      or source_gcs_files
      or source_local_dirs
      or source_local_files
  ):
    raise calliope_exceptions.MinimumArgumentException([
        '--source-gcs-uris',
        '--source-gcs-files',
        '--source-local-dirs',
        '--source-local-files',
    ])

  gcs_uris = list(source_gcs_uris)
  gcs_files = list(source_gcs_files)
  tasks_to_upload = []

  for local_d, gcs_u in source_local_dirs.items():
    if not gcs_u.endswith('/'):
      gcs_u += '/'
    tasks_to_upload.extend(
        _build_file_upload_tasks(local_d, gcs_u, is_file=False)
    )
    if gcs_u not in gcs_uris:
      gcs_uris.append(gcs_u)

  for local_f, gcs_f in source_local_files.items():
    tasks_to_upload.extend(
        _build_file_upload_tasks(local_f, gcs_f, is_file=True)
    )
    if gcs_f not in gcs_files:
      gcs_files.append(gcs_f)

  if tasks_to_upload:
    storage_parallel.UploadFiles(tasks_to_upload)

  return gcs_uris, gcs_files


def build_source_target_mappings(
    messages,
    gcs_uris: typing.Sequence[str],
    gcs_files: typing.Sequence[str],
) -> list[typing.Any]:
  """Builds a list of SourceTargetMapping messages from GCS URIs and files."""
  source_target_mapping = []
  target_spec = messages.GoogleCloudBigqueryMigrationV2TargetSpec()

  for base_uri in gcs_uris:
    source_target_mapping.append(
        messages.GoogleCloudBigqueryMigrationV2SourceTargetMapping(
            sourceSpec=messages.GoogleCloudBigqueryMigrationV2SourceSpec(
                baseUri=base_uri
            ),
            targetSpec=target_spec,
        )
    )

  for file_uri in gcs_files:
    source_target_mapping.append(
        messages.GoogleCloudBigqueryMigrationV2SourceTargetMapping(
            sourceSpec=messages.GoogleCloudBigqueryMigrationV2SourceSpec(
                gcsFilePath=file_uri
            ),
            targetSpec=target_spec,
        )
    )

  return source_target_mapping


def build_translation_details(
    messages,
    target_gcs_path: typing.Optional[str],
    source_target_mapping: typing.Sequence[typing.Any],
    target_types: typing.Sequence[str],
):
  """Builds a TranslationDetails message.

  Args:
    messages: The bigquerymigration messages module.
    target_gcs_path: The Cloud Storage URI the task writes its outputs to, or
      None for tasks that don't write to Cloud Storage, such as lineage jobs.
    source_target_mapping: The SourceTargetMapping messages of the inputs.
    target_types: The output types to generate.

  Returns:
    A `GoogleCloudBigqueryMigrationV2TranslationDetails` message.
  """
  return messages.GoogleCloudBigqueryMigrationV2TranslationDetails(
      targetBaseUri=target_gcs_path,
      sourceTargetMapping=list(source_target_mapping),
      targetTypes=list(target_types),
  )


def build_migration_workflow(messages, task_key: str, task):
  """Wraps a single MigrationTask into a MigrationWorkflow."""
  workflow_cls = messages.GoogleCloudBigqueryMigrationV2MigrationWorkflow
  prop_cls = workflow_cls.TasksValue.AdditionalProperty
  workflow_tasks_value = workflow_cls.TasksValue(
      additionalProperties=[prop_cls(key=task_key, value=task)]
  )
  return workflow_cls(tasks=workflow_tasks_value)


def build_create_workflow_request(messages, location: str, workflow):
  """Builds the request that creates `workflow` in the current project."""
  project = properties.VALUES.core.project.Get(required=True)
  parent_ref = resources.REGISTRY.Create(
      'bigquerymigration.projects.locations',
      projectsId=project,
      locationsId=location,
  )
  return messages.BigquerymigrationProjectsLocationsWorkflowsCreateRequest(
      parent=parent_ref.RelativeName(),
      googleCloudBigqueryMigrationV2MigrationWorkflow=workflow,
  )


def get_workflow(workflow_id: str, location: str):
  """Fetches a migration workflow by ID or full resource name."""
  project = properties.VALUES.core.project.Get(required=True)
  client = api_util.GetMigrationApiClient(location=location)
  workflow_ref = resources.REGISTRY.Parse(
      workflow_id,
      params={
          'projectsId': project,
          'locationsId': location,
      },
      collection=_WORKFLOWS_COLLECTION,
  )
  messages = client.MESSAGES_MODULE
  request = messages.BigquerymigrationProjectsLocationsWorkflowsGetRequest(
      name=workflow_ref.RelativeName(),
  )
  return client.projects_locations_workflows.Get(request)


def get_workflow_task(workflow, task_key: str):
  """Returns the task stored under `task_key` in a workflow, or None.

  Args:
    workflow: A `GoogleCloudBigqueryMigrationV2MigrationWorkflow` message.
    task_key: The key of the task in the workflow's task map.
  """
  if not workflow.tasks:
    return None
  for prop in workflow.tasks.additionalProperties:
    if prop.key == task_key:
      return prop.value
  return None


def get_task_output(task, output_type: str):
  """Returns the task output of the given type (for example `LINEAGE`), or None.

  Args:
    task: A `GoogleCloudBigqueryMigrationV2MigrationTask` message.
    output_type: The key of the output in the task result's output map.
  """
  if not task.taskResult or not task.taskResult.taskOutputs:
    return None
  for prop in task.taskResult.taskOutputs.additionalProperties:
    if prop.key == output_type:
      return prop.value
  return None


def get_task_error(task):
  """Returns the most specific processing error of a task, or None.

  Tasks on the push orchestration infrastructure, such as lineage jobs, only
  carry a generic `FAILED_ARTIFACTS` error themselves and store the error that
  explains the failure on the failed task output.

  Args:
    task: A `GoogleCloudBigqueryMigrationV2MigrationTask` message.
  """
  if task.taskResult and task.taskResult.taskOutputs:
    for prop in task.taskResult.taskOutputs.additionalProperties:
      if prop.value.processingError:
        return prop.value.processingError
  return task.processingError


def format_error_info(error_info) -> str:
  """Formats a `GoogleRpcErrorInfo` message for an error message."""
  if error_info is None:
    return 'Unknown error'
  parts = [error_info.reason] if error_info.reason else []
  metadata = {}
  if error_info.metadata:
    metadata = {
        prop.key: prop.value
        for prop in error_info.metadata.additionalProperties
    }
  details = metadata.get('error_details') or metadata.get('message')
  if details:
    parts.append(details)
  elif metadata:
    parts.append(
        ', '.join(f'{key}={value}' for key, value in sorted(metadata.items()))
    )
  return ': '.join(parts) if parts else 'Unknown error'


def execute_workflow(
    migration_service,
    workflow_request,
    task_type: str,
    is_async: bool,
    location: str,
    operation_message: str = 'Running batch translation',
    completion_message: str = 'Batch translation workflow finished with state',
    workflow_type_label: str = 'batch translation',
    submitted_message: str = 'Translation request submitted successfully.',
    id_label: str = 'Translation ID',
    describe_command: str = 'gcloud bq migration translation describe',
    task_key: typing.Optional[str] = None,
    result_extractor: typing.Optional[
        typing.Callable[[typing.Any], typing.Mapping[str, typing.Any]]
    ] = None,
) -> dict[str, typing.Any]:
  """Creates workflow and handles async response or sync waiter polling.

  Args:
    migration_service: The workflows API service.
    workflow_request: The CreateMigrationWorkflow request to send.
    task_type: The migration task type, echoed in the result.
    is_async: Whether to return right after the workflow is created.
    location: The location of the workflow.
    operation_message: Progress message shown while waiting for the workflow.
    completion_message: Message printed with the final workflow state.
    workflow_type_label: Human-readable workflow type used in error messages.
    submitted_message: Message printed when the workflow is created in async
      mode.
    id_label: Label of the workflow ID in status messages, for example
      `Translation ID`.
    describe_command: The gcloud command that describes the workflow, printed in
      status messages.
    task_key: Optional key of the workflow's task. When set, a workflow that
      completes with the task in state `FAILED` raises an error with the task's
      processing error instead of being reported as finished.
    result_extractor: Optional callable that receives the workflow returned by
      the API and returns extra entries to merge into the result.

  Returns:
    A dict with the workflow `name`, `type` and `state`, plus any entries
    returned by `result_extractor`.

  Raises:
    exceptions.Error: If `task_key` is set and the task failed.
    waiter.TimeoutError: If the workflow does not finish in time.
  """
  response = migration_service.Create(workflow_request)

  workflow_ref = resources.REGISTRY.ParseRelativeName(
      response.name,
      collection=_WORKFLOWS_COLLECTION,
  )
  workflow_id = workflow_ref.Name()
  describe_hint = (
      'To check the status of this request, run:\n'
      f'{describe_command} {workflow_id} --location={location}'
  )

  if is_async:
    log.status.Print(
        f'{submitted_message}\n{id_label}: {workflow_id}\n\n{describe_hint}'
    )
    if hasattr(response.state, 'name'):
      state = response.state.name
    elif response.state:
      state = str(response.state)
    else:
      state = 'PENDING'
    result = {
        'name': response.name,
        'type': task_type,
        'state': state,
    }
    if result_extractor:
      result.update(result_extractor(response))
    return result

  poller = command_utils.BqMigrationWorkflowPoller(migration_service)

  try:
    wait_response = waiter.WaitFor(
        poller=poller,
        operation_ref=workflow_ref,
        message=f'{operation_message} [{response.name}]',
    )
  except waiter.TimeoutError as exc:
    raise waiter.TimeoutError(
        f'The {workflow_type_label} is taking longer than expected to complete'
        ' and has timed out locally. The operation may still be underway'
        f' remotely.\n\n{id_label}: {workflow_id}\n\n{describe_hint}'
    ) from exc

  if task_key:
    task = get_workflow_task(wait_response, task_key)
    if task is not None and task.state and task.state.name == 'FAILED':
      raise exceptions.Error(
          f'The {workflow_type_label} failed:'
          f' {format_error_info(get_task_error(task))}\n\n'
          f'{id_label}: {workflow_id}\n\n{describe_hint}'
      )

  if hasattr(wait_response.state, 'name'):
    state = wait_response.state.name
  elif wait_response.state:
    state = str(wait_response.state)
  else:
    state = 'COMPLETED'
  log.status.Print(f'{completion_message}: {state}')
  log.status.Print(f'{id_label}: {workflow_id}')

  result = {
      'name': wait_response.name,
      'type': task_type,
      'state': state,
  }
  if result_extractor:
    result.update(result_extractor(wait_response))
  return result
