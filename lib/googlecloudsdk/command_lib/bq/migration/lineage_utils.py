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
"""Utility functions for BigQuery migration lineage commands."""

import typing

from googlecloudsdk.command_lib.bq.migration import translation_utils

# The migration task type of lineage jobs on the push orchestration
# infrastructure.
LINEAGE_TASK_TYPE = 'Experimental_Lineage'
# The key of the lineage task in the migration workflow's task map.
LINEAGE_TASK_KEY = 'lineage_task'
# The task output type (and the only supported target type) of lineage jobs.
LINEAGE_TARGET_TYPE = 'LINEAGE'


def extract_lineage_result(workflow) -> dict[str, typing.Any]:
  """Extracts the lineage web app and console URIs from a migration workflow.

  Args:
    workflow: A `GoogleCloudBigqueryMigrationV2MigrationWorkflow` message
      created by `gcloud bq migration lineage trace`.

  Returns:
    A dict with `webappUri` and `consoleUri` entries for those URIs that are
    already set on the workflow's lineage task.
  """
  result = {}
  task = translation_utils.get_workflow_task(workflow, LINEAGE_TASK_KEY)
  if task is None or task.taskResult is None:
    return result

  translation_task_result = task.taskResult.translationTaskResult
  if translation_task_result and translation_task_result.consoleUri:
    result['consoleUri'] = translation_task_result.consoleUri

  lineage_task_output = translation_utils.get_task_output(
      task, LINEAGE_TARGET_TYPE
  )
  lineage_output = (
      lineage_task_output.lineageOutput if lineage_task_output else None
  )
  if lineage_output and lineage_output.webappUri:
    result['webappUri'] = lineage_output.webappUri

  return result
