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
"""Validator for Serverless Orchestration API pipelines."""

import argparse
import ast
from collections.abc import Mapping, Sequence
import dataclasses
import json
import os
import pathlib
import re
from typing import Any

from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import errors
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import pipeline_loader
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.clients import gcs_client
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import dbt
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import sdp
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import source
from googlecloudsdk.command_lib.orchestration_pipelines.tools import yaml_processor
from googlecloudsdk.core import log

MODE_SYNTAX_ONLY = "syntax-only"
MODE_FULL = "full"
_SUPPORTED_MODES = (MODE_SYNTAX_ONLY, MODE_FULL)
_SUPPORTED_NBFORMAT_VERSIONS = frozenset({3, 4})
_ORCHESTRATION_SERVICE_RUNNER_LINE_RE = re.compile(
    r"""^runner[ \t]*:[ \t]+["']?"""
    f"{pipeline_loader.ORCHESTRATION_SERVICE_RUNNER}"
    r"""["']?(?:[ \t]+#.*)?[ \t]*$""",
    re.MULTILINE,
)


@dataclasses.dataclass(frozen=True)
class _ValidationTarget:
  """One pipeline YAML file and its optional deployment environment context."""

  pipeline_file_path: pathlib.Path
  environment_name: str | None
  deployment_file_path: pathlib.Path | None


def IsServerlessOrchestrationValidation(args: argparse.Namespace) -> bool:
  """Returns True if the target pipelines use `runner: orchestration_service`.

  Returns False when candidate YAML files are missing or belong to Cloud
  Composer so the Cloud Composer validation flow handles them. Also returns True
  when a candidate text has a top-level `runner: orchestration_service` line or
  when a targeted `deployment.yaml` environment sets `service_account` without
  `composer_environment` (unless a candidate sets another `runner`), so that
  this validator reports why invalid configs cannot be loaded.

  Args:
    args: The parsed command-line arguments.

  Returns:
    True if the target pipelines use `runner: orchestration_service`.

  Raises:
    errors.PipelineLoadError: If `runner: orchestration_service` is mixed with
      another runner, or if `deployment.yaml` is absent and `./pipeline.yaml`
      is malformed.
  """
  working_directory = pathlib.Path.cwd()
  deployment_file_path = (
      working_directory / yaml_processor.DEPLOYMENT_FILE_NAME
  )
  non_blank_pipeline_paths = _GetNonBlankPipelinePathArgs(args.pipeline_paths)
  environment_name = _GetNonBlankEnvironmentArg(args.environment)
  has_deployment_file = deployment_file_path.is_file()
  deployment_environments = None
  if has_deployment_file and (
      not non_blank_pipeline_paths or environment_name is not None
  ):
    deployment_environments = _GetDeploymentEnvironmentsFromFile(
        deployment_file_path
    )
  candidate_paths = _GetCandidatePipelinePathsForValidation(
      working_directory,
      non_blank_pipeline_paths,
      environment_name,
      has_deployment_file=has_deployment_file,
      deployment_environments=deployment_environments,
  )
  runner_fields, first_load_error = _GetRunnerFieldsFromCandidateFiles(
      candidate_paths
  )
  if pipeline_loader.ORCHESTRATION_SERVICE_RUNNER in runner_fields:
    pipeline_loader.VerifyAllPipelinesShareSameRunnerField(runner_fields)
    return True
  if (
      first_load_error is not None
      and not non_blank_pipeline_paths
      and pipeline_loader.HasStandaloneDefaultPipelineFile()
  ):
    raise first_load_error
  has_non_serverless_runner = any(
      runner_field is not None for runner_field in runner_fields
  )
  return (
      not has_non_serverless_runner
      and _DeclaresServerlessDeploymentEnvironment(
          deployment_environments, environment_name
      )
  )


def Validate(
    args: argparse.Namespace,
    *,
    storage_client: gcs_client.GcsClient | None = None,
) -> Mapping[str, Any]:
  """Validates Serverless Orchestration pipeline and deployment configurations.

  In `syntax-only` mode, runs offline checks across all targeted pipelines:
  YAML parsing, template substitution, schema validation, dbt/SDP model config
  and Python/notebook syntax checks, and source-directory staging rules.
  In `full` mode, runs all `syntax-only` checks first and then verifies that the
  staging Cloud Storage artifact bucket exists and is accessible.

  Args:
    args: The parsed command-line arguments.
    storage_client: Optional Cloud Storage client (injected in tests); defaults
      to a new `gcs_client.GcsClient()` per remote check when None.

  Returns:
    A mapping with `mode`, `pipelines` (a tuple of `pipeline_id`,
    `pipeline_path`, and `environment` dicts), and `status` (`VALID`).

  Raises:
    calliope_exceptions.BadArgumentException: If `--environment` is blank, or
      `--pipeline-paths` is empty, lists an empty path, or names a path missing
      from the target `deployment.yaml` environment.
    calliope_exceptions.InvalidArgumentException: If `--mode` is invalid.
    errors.PipelineLoadError: If a pipeline or deployment YAML is invalid.
    errors.PackagingError: If a dbt project, SDP data model, or source directory
      fails local validation.
    errors.ValidationError: If a task source file or live Cloud Storage bucket
      check fails, or duplicate pipeline IDs collide within an environment.
  """
  mode = args.mode
  _VerifyValidationMode(mode)
  targets = _GetValidationTargets(args)
  external_variables = pipeline_loader.CollectExternalVariables(args)
  dbt_packager = dbt.DbtPackager()
  sdp_packager = sdp.SdpPackager()
  source_packager = source.SourcePackager()

  loaded_pipelines = [
      _ValidatePipelineLocally(
          target,
          external_variables,
          dbt_packager,
          sdp_packager,
          source_packager,
      )
      for target in targets
  ]
  _VerifyNoDuplicatePipelinesInEnvironment(targets, loaded_pipelines)

  if mode == MODE_FULL:
    verified_targets: set[tuple[str, str | None, str | None]] = set()
    for loaded_pipeline in loaded_pipelines:
      _ValidatePipelineRemotely(
          loaded_pipeline,
          storage_client,
          verified_targets,
      )

  log.status.Print(
      f"Successfully finished {mode} validation for"
      f" {len(loaded_pipelines)} pipeline(s)."
  )
  return _BuildValidationResult(mode, targets, loaded_pipelines)


def _GetNonBlankPipelinePathArgs(
    pipeline_paths: Sequence[str] | None,
) -> Sequence[str]:
  """Returns the non-blank entries of `pipeline_paths`.

  Args:
    pipeline_paths: Raw `--pipeline-paths` values, or None when the flag is
      not set (returns an empty tuple).
  """
  if not pipeline_paths:
    return ()
  return tuple(path for path in pipeline_paths if path and path.strip())


def _GetNonBlankEnvironmentArg(environment: str | None) -> str | None:
  """Normalizes an `--environment` flag value for runner detection.

  Args:
    environment: Raw `--environment` flag value, or None when the flag is not
      set.

  Returns:
    `environment` when it contains at least one non-whitespace character, or
    None when `environment` is None, empty, or whitespace-only.
  """
  if environment and environment.strip():
    return environment
  return None


def _GetDeploymentEnvironmentsFromFile(
    deployment_file_path: pathlib.Path,
) -> Mapping[str, Any] | None:
  """Returns the `environments` mapping from `deployment.yaml`, if valid.

  Args:
    deployment_file_path: Path to an existing `deployment.yaml` file.

  Returns:
    The parsed `environments` mapping, or None when `deployment_file_path`
    cannot be loaded or its `environments` value is not a mapping.
  """
  try:
    deployment_yaml = pipeline_loader.LoadRawYamlMapping(deployment_file_path)
  except errors.PipelineLoadError as e:
    log.debug(
        "Failed to read deployment file during runner detection: %s",
        e,
    )
    return None
  environments = deployment_yaml.get(yaml_processor.ENVIRONMENTS_KEY)
  if not isinstance(environments, Mapping):
    return None
  return environments


def _GetCandidatePipelinePathsForValidation(
    working_directory: pathlib.Path,
    non_blank_pipeline_paths: Sequence[str],
    environment_name: str | None,
    *,
    has_deployment_file: bool,
    deployment_environments: Mapping[str, Any] | None,
) -> Sequence[pathlib.Path]:
  """Returns candidate pipeline file paths to inspect for runner detection.

  Args:
    working_directory: Current working directory used to resolve relative paths.
    non_blank_pipeline_paths: Non-blank `--pipeline-paths` arguments; takes
      precedence over `deployment.yaml` and `./pipeline.yaml` when non-empty.
    environment_name: Non-blank `--environment` name, or None when unset or
      blank (inspects all environments in `./deployment.yaml` if present, or
      `./pipeline.yaml` only if that file exists on disk).
    has_deployment_file: Whether `./deployment.yaml` exists on disk.
    deployment_environments: Parsed `environments` mapping from
      `./deployment.yaml`, or None when `deployment.yaml` is absent, unused, or
      unreadable.
  """
  if non_blank_pipeline_paths:
    return [
        working_directory / raw_path for raw_path in non_blank_pipeline_paths
    ]
  if has_deployment_file:
    return _GetCandidatePipelinePathsFromDeploymentEnvironments(
        working_directory, deployment_environments, environment_name
    )
  default_pipeline_path = (
      working_directory / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME
  )
  if environment_name or default_pipeline_path.is_file():
    return [default_pipeline_path]
  return ()


def _GetCandidatePipelinePathsFromDeploymentEnvironments(
    base_directory: pathlib.Path,
    deployment_environments: Mapping[str, Any] | None,
    environment_name: str | None = None,
) -> Sequence[pathlib.Path]:
  """Returns candidate pipeline paths from parsed `deployment.yaml` environments.

  Args:
    base_directory: Directory containing `deployment.yaml`.
    deployment_environments: Parsed `environments` mapping from
      `deployment.yaml`, or None when `deployment.yaml` could not be parsed
      (returns an empty sequence).
    environment_name: Target environment name to inspect, or None to inspect
      all environments in `deployment_environments`.
  """
  if deployment_environments is None:
    return ()
  if environment_name:
    target_configs = (deployment_environments.get(environment_name),)
  else:
    target_configs = tuple(deployment_environments.values())
  candidate_paths: list[pathlib.Path] = []
  for environment_config in target_configs:
    candidate_paths.extend(
        _GetCandidatePipelinePathsFromEnvironmentConfig(
            base_directory, environment_config
        )
    )
  return candidate_paths


def _GetCandidatePipelinePathsFromEnvironmentConfig(
    base_directory: pathlib.Path,
    environment_config: Any,
) -> Sequence[pathlib.Path]:
  """Returns candidate pipeline paths declared by one environment mapping."""
  if not isinstance(environment_config, Mapping):
    return ()
  default_path = base_directory / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME
  pipeline_entries = environment_config.get("pipelines")
  if pipeline_entries is None:
    return (default_path,)
  if not isinstance(pipeline_entries, list):
    return ()
  if not pipeline_entries:
    return (default_path,)
  return tuple(
      base_directory / entry["source"]
      for entry in pipeline_entries
      if isinstance(entry, Mapping)
      and isinstance(entry.get("source"), str)
      and entry["source"].strip()
  )


def _GetRunnerFieldsFromCandidateFiles(
    candidate_paths: Sequence[pathlib.Path],
) -> tuple[Sequence[Any], errors.PipelineLoadError | None]:
  """Inspects unique `candidate_paths` for top-level `runner` values.

  Args:
    candidate_paths: Candidate pipeline YAML paths to inspect.

  Returns:
    A `(runner_fields, first_load_error)` tuple. `runner_fields` contains each
    parsed file's `runner` value (including None when omitted) plus
    `orchestration_service` for unparsable files matching the runner-line regex;
    unreadable or missing files without that line are omitted.
    `first_load_error` is the first `PipelineLoadError` raised while reading a
    candidate, or None if every candidate parsed cleanly.
  """
  runner_fields: list[Any] = []
  first_load_error: errors.PipelineLoadError | None = None
  seen_paths: set[pathlib.Path] = set()
  for candidate_path in candidate_paths:
    normalized_path = pipeline_loader.NormalizePath(candidate_path)
    if normalized_path in seen_paths:
      continue
    seen_paths.add(normalized_path)
    try:
      raw_yaml = pipeline_loader.LoadRawYamlMapping(candidate_path)
    except errors.PipelineLoadError as e:
      if first_load_error is None:
        first_load_error = e
      # The Cloud Composer flow would report a misleading error for this file,
      # or none at all when it is the implicit `./pipeline.yaml`.
      if _DeclaresOrchestrationServiceRunner(candidate_path):
        runner_fields.append(pipeline_loader.ORCHESTRATION_SERVICE_RUNNER)
      continue
    runner_fields.append(raw_yaml.get("runner"))
  return runner_fields, first_load_error


def _DeclaresOrchestrationServiceRunner(
    pipeline_file_path: pathlib.Path,
) -> bool:
  """Returns True if the file text declares the Orchestration service runner.

  Looks for a top-level `runner: orchestration_service` line without parsing
  the YAML, for pipeline files that cannot be parsed.

  Args:
    pipeline_file_path: Path to the pipeline YAML file.
  """
  try:
    file_content = pipeline_file_path.read_text(encoding="utf-8-sig")
  except (OSError, ValueError):
    return False
  return _ORCHESTRATION_SERVICE_RUNNER_LINE_RE.search(file_content) is not None


def _DeclaresServerlessDeploymentEnvironment(
    deployment_environments: Mapping[str, Any] | None,
    environment_name: str | None,
) -> bool:
  """Returns True if targeted `deployment.yaml` environments are serverless.

  Args:
    deployment_environments: Parsed `environments` mapping from
      `./deployment.yaml`, or None when `deployment.yaml` is absent, unused, or
      unreadable (returns False).
    environment_name: Non-blank `--environment` name to check, or None to check
      all environments in `deployment_environments`.
  """
  if deployment_environments is None:
    return False
  target_names = (
      (environment_name,)
      if environment_name
      else tuple(deployment_environments)
  )
  return any(
      _IsServerlessEnvironmentMapping(deployment_environments.get(name))
      for name in target_names
  )


def _IsServerlessEnvironmentMapping(environment_config: Any) -> bool:
  """Returns True if `environment_config` sets serverless-only fields."""
  if not isinstance(environment_config, Mapping):
    return False
  if environment_config.get("resources") and environment_config.get(
      "pipelines"
  ) in (None, []):
    return False
  service_account = environment_config.get("service_account")
  return (
      isinstance(service_account, str)
      and bool(service_account.strip())
      and environment_config.get("composer_environment") is None
  )


def _VerifyValidationMode(mode: str) -> None:
  """Verifies `--mode` is one of `_SUPPORTED_MODES`."""
  if mode not in _SUPPORTED_MODES:
    raise calliope_exceptions.InvalidArgumentException(
        "--mode",
        f"Unsupported validation mode '{mode}'; expected one of"
        f" {', '.join(_SUPPORTED_MODES)}.",
    )


def _GetValidationTargets(
    args: argparse.Namespace,
) -> Sequence[_ValidationTarget]:
  """Returns the ordered list of pipeline files and environments to validate."""
  environment_name = _GetValidatedEnvironmentArg(args.environment)
  _VerifyPipelinePathsArg(args.pipeline_paths)
  working_directory = pathlib.Path.cwd()
  if environment_name is not None:
    targets = _GetValidationTargetsForEnvironment(
        args, environment_name, working_directory
    )
  elif args.pipeline_paths is not None:
    targets = [
        _ValidationTarget(
            pipeline_file_path=_GetPipelinePathFromArg(
                raw_path, working_directory
            ),
            environment_name=None,
            deployment_file_path=None,
        )
        for raw_path in args.pipeline_paths
    ]
  else:
    deployment_file_path = (
        working_directory / yaml_processor.DEPLOYMENT_FILE_NAME
    )
    if deployment_file_path.is_file():
      targets = _GetValidationTargetsFromDeploymentFile(deployment_file_path)
    else:
      targets = [
          _ValidationTarget(
              pipeline_file_path=(
                  working_directory / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME
              ),
              environment_name=None,
              deployment_file_path=None,
          )
      ]
  return _DeduplicateValidationTargets(targets)


def _GetValidatedEnvironmentArg(environment: str | None) -> str | None:
  """Returns `environment`, rejecting an empty or whitespace-only flag value."""
  if environment is None:
    return None
  if not environment.strip():
    raise calliope_exceptions.BadArgumentException(
        "--environment", "Environment name must not be empty."
    )
  return environment


def _VerifyPipelinePathsArg(pipeline_paths: Sequence[str] | None) -> None:
  """Verifies `--pipeline-paths` is non-empty when the flag is supplied."""
  if pipeline_paths is not None and not pipeline_paths:
    raise calliope_exceptions.BadArgumentException(
        "--pipeline-paths", "Pipeline path must not be empty."
    )


def _GetValidationTargetsForEnvironment(
    args: argparse.Namespace,
    environment_name: str,
    working_directory: pathlib.Path,
) -> Sequence[_ValidationTarget]:
  """Returns targets when `--environment` is provided."""
  deployment_file_path = working_directory / yaml_processor.DEPLOYMENT_FILE_NAME
  if deployment_file_path.is_file():
    listed_pipeline_paths = (
        pipeline_loader.GetPipelineFilePathsFromDeploymentFile(
            deployment_file_path,
            environment_name,
        )
    )
    effective_pipeline_paths = listed_pipeline_paths or (
        deployment_file_path.parent
        / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME,
    )
    if args.pipeline_paths is not None:
      selected_paths = _GetValidatedPipelinePathsInEnvironment(
          args.pipeline_paths,
          deployment_file_path,
          effective_pipeline_paths,
          environment_name,
      )
    else:
      selected_paths = effective_pipeline_paths
    return [
        _ValidationTarget(
            pipeline_file_path=path,
            environment_name=environment_name,
            deployment_file_path=deployment_file_path,
        )
        for path in selected_paths
    ]

  if args.pipeline_paths is not None:
    selected_paths = [
        _GetPipelinePathFromArg(raw_path, working_directory)
        for raw_path in args.pipeline_paths
    ]
  else:
    selected_paths = [
        working_directory / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME
    ]
  return [
      _ValidationTarget(
          pipeline_file_path=path,
          environment_name=environment_name,
          deployment_file_path=None,
      )
      for path in selected_paths
  ]


def _GetValidatedPipelinePathsInEnvironment(
    raw_pipeline_paths: Sequence[str],
    deployment_file_path: pathlib.Path,
    listed_pipeline_paths: Sequence[pathlib.Path],
    environment_name: str,
) -> Sequence[pathlib.Path]:
  """Verifies each `--pipeline-paths` item belongs to `environment_name`."""
  listed_by_normalized = {
      pipeline_loader.NormalizePath(path): path
      for path in listed_pipeline_paths
  }
  selected_paths: list[pathlib.Path] = []
  for raw_path in raw_pipeline_paths:
    candidate = _GetPipelinePathFromArg(raw_path, deployment_file_path.parent)
    matched_path = listed_by_normalized.get(
        pipeline_loader.NormalizePath(candidate)
    )
    if matched_path is None:
      raise calliope_exceptions.BadArgumentException(
          "--pipeline-paths",
          f"Pipeline path '{raw_path}' not found in deployment environment"
          f" '{environment_name}'.",
      )
    selected_paths.append(matched_path)
  return selected_paths


def _GetPipelinePathFromArg(
    raw_path: str, base_directory: pathlib.Path
) -> pathlib.Path:
  """Validates one `--pipeline-paths` entry and joins it to `base_directory`."""
  if not raw_path or not raw_path.strip():
    raise calliope_exceptions.BadArgumentException(
        "--pipeline-paths", "Pipeline path must not be empty."
    )
  return base_directory / raw_path


def _GetValidationTargetsFromDeploymentFile(
    deployment_file_path: pathlib.Path,
) -> Sequence[_ValidationTarget]:
  """Returns targets for every environment declared in `deployment.yaml`."""
  pipeline_paths_by_environment = (
      pipeline_loader.GetPipelineFilePathsByEnvironment(deployment_file_path)
  )
  if not pipeline_paths_by_environment:
    raise errors.PipelineLoadError(
        f"No environments found in '{deployment_file_path}'."
    )
  default_pipeline_paths = (
      deployment_file_path.parent / pipeline_loader.DEFAULT_PIPELINE_FILE_NAME,
  )
  targets: list[_ValidationTarget] = []
  for (
      environment_name,
      listed_pipeline_paths,
  ) in pipeline_paths_by_environment.items():
    for path in listed_pipeline_paths or default_pipeline_paths:
      targets.append(
          _ValidationTarget(
              pipeline_file_path=path,
              environment_name=environment_name,
              deployment_file_path=deployment_file_path,
          )
      )
  return targets


def _DeduplicateValidationTargets(
    targets: Sequence[_ValidationTarget],
) -> Sequence[_ValidationTarget]:
  """Preserves order while removing duplicate `(environment, path)` targets."""
  deduplicated: list[_ValidationTarget] = []
  seen: set[tuple[str | None, pathlib.Path]] = set()
  for target in targets:
    key = (
        target.environment_name,
        pipeline_loader.NormalizePath(target.pipeline_file_path),
    )
    if key not in seen:
      seen.add(key)
      deduplicated.append(target)
  return deduplicated


def _ValidatePipelineLocally(
    target: _ValidationTarget,
    external_variables: Mapping[str, Any],
    dbt_packager: dbt.DbtPackager,
    sdp_packager: sdp.SdpPackager,
    source_packager: source.SourcePackager,
) -> pipeline_loader.LoadedPipeline:
  """Runs offline YAML, model, source-staging, and task-file validation."""
  loaded_pipeline = pipeline_loader.LoadPipelineFile(
      target.pipeline_file_path,
      environment_name=target.environment_name,
      deployment_file_path=target.deployment_file_path,
      external_variables=external_variables,
      resolve_default_artifact_bucket=False,
  )
  for data_model in loaded_pipeline.data_models:
    if isinstance(data_model, pipeline_loader.DbtModelSpec):
      dbt_packager.Validate(data_model, loaded_pipeline.target)
    else:
      sdp_packager.Validate(data_model, loaded_pipeline.template_variables)
  source_packager.Validate(loaded_pipeline)
  # Only `pyspark` and `notebook` tasks have a main file. The loader verifies
  # the query of a `sql` task.
  if isinstance(loaded_pipeline.task, pipeline_loader.TaskSpec):
    _VerifyTaskFileSyntax(loaded_pipeline.task)
  return loaded_pipeline


def _VerifyTaskFileSyntax(task: pipeline_loader.TaskSpec) -> None:
  """Validates syntax of the single task's main file locally."""
  source_description = f"Task '{task.main_file_path}'"
  if task.task_type == pipeline_loader.PYSPARK_TASK_TYPE:
    _VerifyPythonFileSyntax(task.main_file, source_description)
  elif task.task_type == pipeline_loader.NOTEBOOK_TASK_TYPE:
    _VerifyNotebookFileSyntax(task.main_file, source_description)


def _VerifyPythonFileSyntax(
    file_path: pathlib.Path, source_description: str
) -> None:
  """Parses a Python source file with `ast.parse`."""
  try:
    source_bytes = file_path.read_bytes()
  except OSError as e:
    raise errors.ValidationError(
        f"{source_description}: failed to read '{file_path}': {e}"
    ) from e
  try:
    ast.parse(source_bytes, filename=str(file_path))
  except (SyntaxError, ValueError, RecursionError) as e:
    raise errors.ValidationError(
        f"{source_description}: Python syntax error in '{file_path}': {e}"
    ) from e


def _VerifyNotebookFileSyntax(
    file_path: pathlib.Path, source_description: str
) -> None:
  """Verifies a `.ipynb` file is valid UTF-8 Jupyter notebook JSON (v3/v4)."""
  try:
    raw_bytes = file_path.read_bytes()
  except OSError as e:
    raise errors.ValidationError(
        f"{source_description}: failed to read '{file_path}': {e}"
    ) from e
  try:
    parsed_notebook = json.loads(raw_bytes.decode("utf-8"))
  except (UnicodeDecodeError, ValueError, RecursionError) as e:
    raise errors.ValidationError(
        f"{source_description}: invalid notebook JSON in '{file_path}': {e}"
    ) from e
  _VerifyNotebookStructure(parsed_notebook, file_path, source_description)


def _VerifyNotebookStructure(
    parsed_notebook: Any, file_path: pathlib.Path, source_description: str
) -> None:
  """Verifies top-level Jupyter notebook structure and required keys."""
  if not isinstance(parsed_notebook, Mapping):
    raise errors.ValidationError(
        f"{source_description}: notebook '{file_path}' must contain a JSON"
        " object."
    )
  nbformat = parsed_notebook.get("nbformat")
  if (
      isinstance(nbformat, bool)
      or not isinstance(nbformat, int)
      or nbformat not in _SUPPORTED_NBFORMAT_VERSIONS
  ):
    raise errors.ValidationError(
        f"{source_description}: notebook '{file_path}' must set integer"
        " `nbformat` 3 or 4."
    )
  if not isinstance(parsed_notebook.get("metadata"), Mapping):
    raise errors.ValidationError(
        f"{source_description}: notebook '{file_path}' must contain a"
        " `metadata` mapping."
    )
  cells_key = "cells" if nbformat == 4 else "worksheets"
  if not isinstance(parsed_notebook.get(cells_key), list):
    raise errors.ValidationError(
        f"{source_description}: notebook '{file_path}' must contain a"
        f" `{cells_key}` list."
    )


def _VerifyNoDuplicatePipelinesInEnvironment(
    targets: Sequence[_ValidationTarget],
    loaded_pipelines: Sequence[pipeline_loader.LoadedPipeline],
) -> None:
  """Verifies no two files in the same environment share a pipeline resource."""
  seen: dict[tuple[str | None, str, str, str], pathlib.Path] = {}
  for target, loaded in zip(targets, loaded_pipelines, strict=True):
    key = (
        target.environment_name,
        loaded.project,
        loaded.location,
        loaded.pipeline_id,
    )
    previous_path = seen.get(key)
    if previous_path is not None:
      raise errors.ValidationError(
          f"Duplicate `pipelineId` '{loaded.pipeline_id}' for project"
          f" '{loaded.project}' and location '{loaded.location}' in"
          f" '{previous_path}' and '{target.pipeline_file_path}'."
      )
    seen[key] = target.pipeline_file_path


def _ValidatePipelineRemotely(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
    storage_client: gcs_client.GcsClient | None,
    verified_targets: set[tuple[str, str | None, str | None]],
) -> None:
  """Verifies that the staging Cloud Storage artifact bucket is usable."""
  # Runtime-only buckets and objects (`outputArtifactStorage`, SDP `storage`,
  # and `jarUris`) are read by the pipeline's execution service account at
  # compile or run time, not by the caller during `deploy`.
  project = loaded_pipeline.project
  explicit_bucket = loaded_pipeline.artifact_bucket
  target_key = (
      (project, explicit_bucket, None)
      if explicit_bucket is not None
      else (project, None, loaded_pipeline.location)
  )
  if target_key in verified_targets:
    return
  with pipeline_loader.UseProjectForApiCalls(project):
    if explicit_bucket is None:
      default_bucket = pipeline_loader.GetDefaultArtifactBucket(
          project, loaded_pipeline.location
      )
      artifact_bucket = default_bucket.bucket
      expected_project_number: str | None = default_bucket.project_number
    else:
      artifact_bucket = explicit_bucket
      expected_project_number = None
    (storage_client or gcs_client.GcsClient()).VerifyBucketExists(
        artifact_bucket,
        expected_project_number=expected_project_number,
    )
    verified_targets.add(target_key)


def _BuildValidationResult(
    mode: str,
    targets: Sequence[_ValidationTarget],
    loaded_pipelines: Sequence[pipeline_loader.LoadedPipeline],
) -> Mapping[str, Any]:
  """Builds the validation result mapping returned by `validate`."""
  working_directory = pathlib.Path.cwd()
  pipelines = tuple(
      {
          "pipeline_id": loaded.pipeline_id,
          "pipeline_path": _FormatPipelinePath(
              target.pipeline_file_path, working_directory
          ),
          "environment": (
              target.environment_name
              if target.deployment_file_path is not None
              else None
          ),
      }
      for target, loaded in zip(targets, loaded_pipelines, strict=True)
  )
  return {"mode": mode, "pipelines": pipelines, "status": "VALID"}


def _FormatPipelinePath(
    pipeline_file_path: pathlib.Path, working_directory: pathlib.Path
) -> str:
  """Returns the path relative to `working_directory`, else an absolute path."""
  try:
    return (
        pathlib.Path(os.path.abspath(pipeline_file_path))
        .relative_to(os.path.abspath(working_directory))
        .as_posix()
    )
  except ValueError:
    return os.path.abspath(pipeline_file_path)
