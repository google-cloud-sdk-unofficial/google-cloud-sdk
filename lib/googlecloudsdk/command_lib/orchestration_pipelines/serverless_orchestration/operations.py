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
"""Management operations for Serverless Orchestration pipelines and runs."""

import argparse
from collections.abc import Callable, Mapping
import pathlib
import re
import time
from typing import Any

from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import errors
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import pipeline_loader
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.clients import orchestration_client
from googlecloudsdk.command_lib.orchestration_pipelines.tools import yaml_processor
from googlecloudsdk.core import log

_RUNNER_LOCATION_PATH_RE = re.compile(
    r"projects/(?P<project>[^/\s]+)/locations/(?P<location>[^/\s]+)/?"
)
_NON_TERMINAL_INITIAL_RUN_STATES = frozenset(
    {None, "STATE_UNSPECIFIED", "PENDING"}
)

UseProjectForApiCalls = pipeline_loader.UseProjectForApiCalls


def GetOrchestrationServicePrefix() -> str:
  """Returns the `//orchestration.<universe_domain>/` runner prefix."""
  return f"//orchestration.{pipeline_loader.GetUniverseDomain()}/"


def IsServerlessRunner(runner: str | None) -> bool:
  """Returns True when `runner` targets the Serverless Orchestration API."""
  return bool(runner and runner.startswith(GetOrchestrationServicePrefix()))


def IsServerlessEnvironment(args: argparse.Namespace) -> bool:
  """Returns True when `--environment` names a non-Composer deployment."""
  if getattr(args, "runner", None) or not getattr(args, "environment", None):
    return False
  deployment_path = pathlib.Path.cwd() / yaml_processor.DEPLOYMENT_FILE_NAME
  if not deployment_path.is_file():
    return False
  try:
    deployment_yaml = pipeline_loader.LoadRawYamlMapping(deployment_path)
  except errors.PipelineLoadError:
    return False
  environments = deployment_yaml.get(yaml_processor.ENVIRONMENTS_KEY)
  if not isinstance(environments, Mapping):
    return False
  env_config = environments.get(args.environment)
  return (
      isinstance(env_config, Mapping)
      and env_config.get("composer_environment") is None
  )


def IsServerlessCommand(args: argparse.Namespace) -> bool:
  """Returns True if `args` targets Serverless Orchestration."""
  return IsServerlessRunner(
      getattr(args, "runner", None)
  ) or IsServerlessEnvironment(args)


def ResolveProjectAndLocation(args: argparse.Namespace) -> tuple[str, str]:
  """Resolves `(project, location)` from `--runner` or `deployment.yaml`."""
  if getattr(args, "environment", None) and not getattr(args, "runner", None):
    environment = pipeline_loader.LoadServerlessEnvironment(args)
    return str(environment.project).strip(), str(environment.region).strip()
  runner_field = str(getattr(args, "runner", None) or "")
  expected_prefix = GetOrchestrationServicePrefix()
  location_match = None
  if runner_field.startswith(expected_prefix):
    location_match = _RUNNER_LOCATION_PATH_RE.fullmatch(
        runner_field.removeprefix(expected_prefix)
    )
  if location_match is None:
    raise calliope_exceptions.InvalidArgumentException(
        "--runner",
        "Runner must be an Orchestration location resource name. "
        f'Example: "{expected_prefix}projects/PROJECT_ID/locations/LOCATION"',
    )
  return location_match["project"], location_match["location"]


def _VerifyUnsupportedFlagsAreUnset(
    args: argparse.Namespace, flags: Mapping[str, str]
) -> None:
  """Raises `InvalidArgumentException` if a Composer-only flag is set."""
  for flag_name, attr_name in flags.items():
    if getattr(args, attr_name, None):
      raise calliope_exceptions.InvalidArgumentException(
          flag_name,
          "This flag is not supported for Serverless Orchestration pipelines.",
      )


def _ValidateIdValue(raw_value: Any, flag_name: str, description: str) -> str:
  """Validates a resource ID value (non-empty, without `/` path separators)."""
  if not isinstance(raw_value, str) or not raw_value.strip():
    raise calliope_exceptions.RequiredArgumentException(flag_name, description)
  clean_value = raw_value.strip()
  if "/" in clean_value:
    raise calliope_exceptions.InvalidArgumentException(
        flag_name, f"{flag_name} must be a resource ID, not a resource path."
    )
  return clean_value


def GetValidatedIdFromArgs(
    args: argparse.Namespace, attr_name: str, flag_name: str, description: str
) -> str:
  """Validates a resource ID flag (non-empty, without `/` path separators)."""
  return _ValidateIdValue(
      getattr(args, attr_name, None), flag_name, description
  )


def _ResolveDeletePipelineId(args: argparse.Namespace) -> str:
  """Resolves the pipeline ID from `pipeline.yaml` or `--bundle`."""
  bundle_id = GetValidatedIdFromArgs(
      args, "bundle", "--bundle", "The ID of the pipeline to delete."
  )
  if bundle_id != "default":
    return bundle_id
  paths = pipeline_loader.GetPipelineFilePaths(
      getattr(args, "environment", None)
  )
  if len(paths) != 1 or not paths[0].is_file():
    raise calliope_exceptions.InvalidArgumentException(
        "--bundle",
        "Specify the pipeline ID in `--bundle` when a single `pipeline.yaml`"
        " cannot be resolved from the current directory.",
    )
  pipeline_path = paths[0]
  pipeline_yaml = pipeline_loader.LoadRawYamlMapping(pipeline_path)
  raw_id = pipeline_yaml.get("pipelineId")
  if not isinstance(raw_id, str) or not raw_id.strip():
    raise errors.PipelineLoadError(
        f"`pipelineId` must be a non-empty string in '{pipeline_path}'."
    )
  if pipeline_loader.ContainsMaskedTemplateTag(raw_id):
    raise errors.PipelineLoadError(
        f"`pipelineId` cannot use template variables in '{pipeline_path}'."
    )
  return _ValidateIdValue(raw_id, "pipelineId", "The pipeline ID.")


def QueryNodeRuns(
    api_client: orchestration_client.OrchestrationClient,
    run_name: str,
    sleep_fn: Callable[[float], None] | None = None,
    max_attempts: int = 1,
) -> list[dict[str, Any]]:
  """Queries `nodeRuns` of `run_name`, optionally retrying if unpopulated."""
  if not run_name:
    return []
  for attempt in range(max_attempts):
    try:
      graph = api_client.QueryPipelineRunGraph(run_name)
    except errors.OrchestrationApiError as e:
      log.warning("Failed to query pipeline run graph for %s: %s", run_name, e)
      return []
    if not isinstance(graph, Mapping):
      return []
    node_runs = graph.get("nodeRuns")
    if isinstance(node_runs, list) and node_runs:
      return [dict(node) for node in node_runs if isinstance(node, Mapping)]
    if attempt + 1 < max_attempts:
      (sleep_fn or time.sleep)(1.5)
  return []


def DescribePipeline(
    args: argparse.Namespace,
    *,
    api_client: orchestration_client.OrchestrationClient | None = None,
) -> dict[str, Any]:
  """Returns `{"pipelines": [pipeline]}` for the requested pipeline."""
  pipeline_id = GetValidatedIdFromArgs(
      args, "pipeline", "--pipeline", "The ID of the pipeline to describe."
  )
  project, location = ResolveProjectAndLocation(args)
  name = f"projects/{project}/locations/{location}/pipelines/{pipeline_id}"
  with UseProjectForApiCalls(project):
    client = api_client or orchestration_client.OrchestrationClient()
    pipeline = client.GetPipeline(name)
  if pipeline is None:
    log.status.Print(f"No pipeline found for {name}.")
    return {"pipelines": []}
  return {"pipelines": [dict(pipeline)]}


def DeletePipeline(
    args: argparse.Namespace,
    *,
    api_client: orchestration_client.OrchestrationClient | None = None,
) -> dict[str, str]:
  """Deletes a Serverless Orchestration pipeline and waits for completion."""
  pipeline_id = _ResolveDeletePipelineId(args)
  project, location = ResolveProjectAndLocation(args)
  name = f"projects/{project}/locations/{location}/pipelines/{pipeline_id}"
  with UseProjectForApiCalls(project):
    client = api_client or orchestration_client.OrchestrationClient()
    log.status.Print(f"Deleting pipeline '{pipeline_id}'...")
    operation = client.DeletePipeline(name)
    try:
      client.WaitOperation(operation)
    except KeyboardInterrupt:
      reason = (
          "Deletion interrupted; operation"
          f" {operation.get('name')} continues in the background."
      )
      log.status.Print(reason)
      return {"result": "success", "reason": reason}
  log.status.Print(f"Successfully deleted pipeline '{pipeline_id}'.")
  return {"result": "success"}


def ListPipelines(
    args: argparse.Namespace,
    *,
    api_client: orchestration_client.OrchestrationClient | None = None,
) -> dict[str, Any]:
  """Lists Serverless Orchestration pipelines in `(project, location)`."""
  _VerifyUnsupportedFlagsAreUnset(
      args, {"--bundle": "bundle", "--version": "version", "--owner": "owner"}
  )
  project, location = ResolveProjectAndLocation(args)
  parent = f"projects/{project}/locations/{location}"
  with UseProjectForApiCalls(project):
    client = api_client or orchestration_client.OrchestrationClient()
    response = client.ListPipelines(parent)
  pipelines = response.get("pipelines") if isinstance(response, Mapping) else ()
  return {"pipelines": list(pipelines or ())}


def ListPipelineRuns(
    args: argparse.Namespace,
    *,
    api_client: orchestration_client.OrchestrationClient | None = None,
) -> dict[str, Any]:
  """Lists runs of a Serverless Orchestration pipeline, newest first."""
  _VerifyUnsupportedFlagsAreUnset(args, {"--version": "version"})
  pipeline_id = GetValidatedIdFromArgs(
      args,
      "pipeline",
      "--pipeline",
      "The ID of the pipeline to list pipeline runs for.",
  )
  project, location = ResolveProjectAndLocation(args)
  name = f"projects/{project}/locations/{location}/pipelines/{pipeline_id}"
  with UseProjectForApiCalls(project):
    client = api_client or orchestration_client.OrchestrationClient()
    response = client.ListPipelineRuns(name, order_by="create_time desc")
  runs = response.get("pipelineRuns") if isinstance(response, Mapping) else ()
  return {"pipeline_runs": list(runs or ())}


def DescribePipelineRun(
    args: argparse.Namespace,
    *,
    api_client: orchestration_client.OrchestrationClient | None = None,
) -> dict[str, Any]:
  """Describes one Serverless Orchestration pipeline run and its node graph."""
  pipeline_id = GetValidatedIdFromArgs(
      args,
      "pipeline",
      "--pipeline",
      "The ID of the pipeline the run belongs to.",
  )
  run_id = GetValidatedIdFromArgs(
      args, "run_id", "--run-id", "The ID of the pipeline run."
  )
  project, location = ResolveProjectAndLocation(args)
  run_name = (
      f"projects/{project}/locations/{location}/pipelines/{pipeline_id}/"
      f"runs/{run_id}"
  )
  with UseProjectForApiCalls(project):
    client = api_client or orchestration_client.OrchestrationClient()
    try:
      run = client.GetPipelineRun(run_name)
    except errors.OrchestrationApiError as e:
      if e.code == "NOT_FOUND":
        log.status.Print(f"No pipeline run found for {run_name}.")
        return {"pipelineRuns": []}
      raise
    node_runs = (
        []
        if run.get("state") in _NON_TERMINAL_INITIAL_RUN_STATES
        else QueryNodeRuns(client, run_name)
    )
  run_dict = dict(run)
  if node_runs:
    run_dict["nodeRuns"] = node_runs
  return {"pipelineRuns": [run_dict]}
