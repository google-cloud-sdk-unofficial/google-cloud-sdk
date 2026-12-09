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
"""Compiles a loaded pipeline and its uploaded artifacts into an API body."""

from collections.abc import Mapping, Sequence
import dataclasses
import os
import pathlib
from typing import Any

from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import errors
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import pipeline_loader
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.clients import gcs_client
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import dbt
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import sdp


@dataclasses.dataclass(frozen=True)
class CompiledPipeline:
  """Compiled Orchestration API `Pipeline` resource and request payload.

  Attributes:
    parent: Parent location resource name (`projects/*/locations/*`).
    pipeline_id: Pipeline identifier under `parent`.
    body: `Pipeline` resource fields sent in the create or update request, keyed
      by their JSON (camelCase) names. `triggers` and `slaConfigs` are only set
      when the pipeline YAML defines them.
    version_id: Deployment version identifier.
  """

  parent: str
  pipeline_id: str
  body: Mapping[str, Any]
  version_id: str

  @property
  def name(self) -> str:
    """Full resource name of the pipeline."""
    return f"{self.parent}/pipelines/{self.pipeline_id}"


def BuildPipelineResourceName(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
) -> str:
  """Returns the `projects/*/locations/*/pipelines/*` name of the pipeline.

  Args:
    loaded_pipeline: The validated pipeline and environment model.

  Returns:
    The full resource name of the pipeline being deployed.
  """
  return (
      f"{_BuildParentResourceName(loaded_pipeline)}"
      f"/pipelines/{loaded_pipeline.pipeline_id}"
  )


def CompilePipeline(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
    version_id: str,
) -> CompiledPipeline:
  """Builds the Orchestration API `Pipeline` payload for `loaded_pipeline`.

  A data pipeline makes every dbt data model and every SDP data model a
  `DataModel` of one `DataPipeline`. A dbt data model runs the uploaded archive
  of its project on the Google-managed dbt runtime; an SDP data model runs the
  uploaded `sdp_bundle.zip` on Serverless Spark with its `executionConfig`.

  A task pipeline makes its task the pipeline's `PipelineSpec.task`. A
  `pyspark` or `notebook` task runs the task's main file on Managed Spark from
  the pipeline's source directory, where the deployer uploads the main file at
  its `mainFilePath`. A `sql` task runs its query on BigQuery or, as Spark SQL,
  on Managed Spark: the query is sent inline, which only BigQuery runs, or as
  the `path` of its file, which the deployer uploads to the pipeline's source
  directory at that path.

  Every pipeline runs as its service account and writes its output artifacts to
  the pipeline's `outputArtifactStorage.gcs.uri`, or by default to the
  `outputs` directory next to the uploaded versions of the pipeline. The
  pipeline's triggers, which start runs on cron schedules, become
  `Pipeline.triggers`.

  Args:
    loaded_pipeline: The validated pipeline and environment model.
    uploaded_artifacts_by_model: Uploaded GCS artifacts keyed by data model ID;
      empty for a task pipeline.
    version_id: The deployment version identifier. Used to build the versioned
      `spec.sourceDirectory.gcs.uri` prefix; not sent as `Pipeline.version_id`
      because the Orchestration service rejects that top-level field.

  Returns:
    The compiled `Pipeline` resource and identity.

  Raises:
    errors.PipelineCompileError: If the uploaded artifacts for a data model do
      not match its configuration or are missing a GCS URI or CRC32C checksum, a
      data model's `project_directory` escapes `loaded_pipeline.base_dir`, or
      `loaded_pipeline.artifact_bucket` is not set.
  """
  _VerifyArtifactBucket(loaded_pipeline)
  return CompiledPipeline(
      parent=_BuildParentResourceName(loaded_pipeline),
      pipeline_id=loaded_pipeline.pipeline_id,
      body=_BuildPipelineBody(
          loaded_pipeline, uploaded_artifacts_by_model, version_id
      ),
      version_id=version_id,
  )


def _VerifyArtifactBucket(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
) -> None:
  """Verifies `loaded_pipeline.artifact_bucket` is set before compiling."""
  if not loaded_pipeline.artifact_bucket:
    raise errors.PipelineCompileError(
        "`LoadedPipeline.artifact_bucket` must be set to compile a pipeline."
    )


def _BuildParentResourceName(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
) -> str:
  """Returns the `projects/*/locations/*` parent of the pipeline."""
  return (
      f"projects/{loaded_pipeline.project}/locations/{loaded_pipeline.location}"
  )


def _BuildPipelineBody(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
    version_id: str,
) -> dict[str, Any]:
  """Returns the `Pipeline` fields that the pipeline YAML defines."""
  if loaded_pipeline.task is None:
    spec = {
        "dataPipeline": _BuildDataPipeline(
            loaded_pipeline, uploaded_artifacts_by_model
        ),
    }
  else:
    spec = {"task": _BuildTask(loaded_pipeline.task)}
  spec["sourceDirectory"] = _BuildSourceDirectory(loaded_pipeline, version_id)
  body: dict[str, Any] = {
      "spec": spec,
      "executionIdentity": _BuildExecutionIdentity(loaded_pipeline),
      "outputArtifactStorage": _BuildOutputArtifactStorage(loaded_pipeline),
  }
  if loaded_pipeline.intent_goal is not None:
    body["intent"] = {"goal": loaded_pipeline.intent_goal}
  if loaded_pipeline.labels:
    body["labels"] = dict(loaded_pipeline.labels)
  if loaded_pipeline.annotations:
    body["annotations"] = dict(loaded_pipeline.annotations)
  if loaded_pipeline.triggers:
    body["triggers"] = [
        _BuildPipelineTrigger(trigger) for trigger in loaded_pipeline.triggers
    ]
  if loaded_pipeline.sla_configs:
    body["slaConfigs"] = [
        _BuildSlaConfig(sla_config)
        for sla_config in loaded_pipeline.sla_configs
    ]
  return body


def _BuildSourceDirectory(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
    version_id: str,
) -> dict[str, Any]:
  """Returns the `SourceDirectory` where the pipeline's source files live."""
  source_prefix = gcs_client.BuildSourceDirectoryPrefix(
      loaded_pipeline.pipeline_id,
      version_id,
      loaded_pipeline.artifact_path_prefix,
  )
  source_uri = f"gs://{loaded_pipeline.artifact_bucket}/{source_prefix}"
  return {"gcs": {"uri": source_uri}}


def _BuildTask(task: pipeline_loader.PipelineTaskSpec) -> dict[str, Any]:
  """Returns the `Task` that runs `task`."""
  # The message of an engine selects that engine, even when the message is
  # empty; the task runs in the pipeline's location. Only Managed Spark has a
  # subnetwork.
  engine_config = {"subnetwork": task.subnetwork} if task.subnetwork else {}
  if isinstance(task, pipeline_loader.SqlTaskSpec):
    # The deployer uploads the query file at its `path` under the pipeline's
    # source directory.
    query = (
        {"path": task.query_file_path}
        if task.query_file_path is not None
        else {"inline": task.inline_query}
    )
    return {
        task.task_type: {
            "query": query,
            "engine": {task.engine: engine_config},
        },
    }
  # `PysparkTask` and `NotebookTask` have the same fields, and Managed Spark is
  # their only engine.
  return {
      task.task_type: {
          "mainFilePath": task.main_file_path,
          "engine": {"managedSpark": engine_config},
      },
  }


def _BuildDataPipeline(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
) -> dict[str, Any]:
  """Returns a `DataPipeline` with `DataModel` entries in declaration order."""
  data_models: list[dict[str, Any]] = []
  for data_model in loaded_pipeline.data_models:
    source_directory_path = _GetModelSourceDirectoryPath(
        data_model, loaded_pipeline.base_dir
    )
    if isinstance(data_model, pipeline_loader.DbtModelSpec):
      execution_archive = _GetExecutionArchive(
          data_model.id, uploaded_artifacts_by_model
      )
      data_models.append(
          _BuildDbtDataModel(
              data_model, execution_archive, source_directory_path
          )
      )
    else:
      execution_archive, env_archive = _GetSdpUploadedArtifacts(
          data_model, uploaded_artifacts_by_model
      )
      data_models.append(
          _BuildSdpDataModel(
              data_model,
              execution_archive,
              source_directory_path,
              env_archive,
          )
      )
  return {"dataModels": data_models}


def _GetModelSourceDirectoryPath(
    data_model: pipeline_loader.DataModelSpec,
    base_dir: pathlib.Path,
) -> str:
  """Returns `data_model.project_directory` as a POSIX path under `base_dir`."""
  try:
    rel = pathlib.Path(
        os.path.abspath(data_model.project_directory)
    ).relative_to(os.path.abspath(base_dir))
  except ValueError as e:
    raise errors.PipelineCompileError(
        f"Data model '{data_model.id}' project directory"
        f" '{data_model.project_directory}' escapes the pipeline directory"
        f" '{base_dir}'."
    ) from e
  return rel.as_posix()


def _BuildDbtDataModel(
    dbt_model: pipeline_loader.DbtModelSpec,
    execution_archive: gcs_client.UploadedArtifact,
    source_directory_path: str,
) -> dict[str, Any]:
  """Returns the `DataModel` that runs `dbt_model` from `execution_archive`."""
  return {
      "id": dbt_model.id,
      "sourceDirectoryPath": source_directory_path,
      "dbt": {
          # The packager stores the dbt project under this top-level directory
          # of the archive.
          "sourcePath": dbt.ARCHIVE_ROOT_DIR,
          "executionArchive": _BuildExecutionArchive(execution_archive),
          "managedRuntime": {"dbtVersion": dbt_model.dbt_version},
      },
  }


def _BuildSdpDataModel(
    sdp_model: pipeline_loader.SdpModelSpec,
    execution_archive: gcs_client.UploadedArtifact,
    source_directory_path: str,
    env_archive: gcs_client.UploadedArtifact | None = None,
) -> dict[str, Any]:
  """Returns the `DataModel` that runs `sdp_model` from `execution_archive`.

  Args:
    sdp_model: Validated SDP data model specification.
    execution_archive: Uploaded `sdp_bundle.zip` artifact for `sdp_model`.
    source_directory_path: Path to the model's project directory relative to
      `loaded_pipeline.base_dir`.
    env_archive: Uploaded Python environment `.tar.gz` artifact for `sdp_model`,
      or None when `sdp_model.python_environment` is not configured.

  Returns:
    The compiled `DataModel` dictionary for `sdp_model`.
  """
  sdp_data_model: dict[str, Any] = {
      # The packager writes the effective spec under this name at the root of
      # the bundle.
      "specPath": sdp.EFFECTIVE_SPEC_FILE_NAME,
      "executionArchive": _BuildExecutionArchive(execution_archive),
  }
  execution_config = _BuildSdpExecutionConfig(
      sdp_model.execution_config,
      env_archive.gcs_uri if env_archive is not None else None,
  )
  if execution_config:
    sdp_data_model["executionConfig"] = execution_config
  return {
      "id": sdp_model.id,
      "sourceDirectoryPath": source_directory_path,
      "sdp": sdp_data_model,
  }


def _BuildExecutionArchive(
    execution_archive: gcs_client.UploadedArtifact,
) -> dict[str, Any]:
  """Returns the `SourceArchive` that points at `execution_archive`."""
  return {
      "gcs": {
          "uri": execution_archive.gcs_uri,
          "crc32c": execution_archive.crc32c,
      },
  }


def _BuildSdpExecutionConfig(
    execution_config: pipeline_loader.SdpExecutionConfig,
    env_archive_uri: str | None = None,
) -> dict[str, Any]:
  """Returns the `SdpExecutionConfig` of a model; empty when nothing is set.

  Args:
    execution_config: Validated SDP execution configuration.
    env_archive_uri: GCS URI of the uploaded Python environment archive, or None
      when `pythonEnvironment` is not configured.

  Returns:
    The compiled `SdpExecutionConfig` dictionary, or `{}` when no fields are
    set.
  """
  config: dict[str, Any] = {}
  if execution_config.properties:
    config["properties"] = dict(execution_config.properties)
  if execution_config.jar_uris:
    config["jarUris"] = list(execution_config.jar_uris)
  # Keep user-configured `archiveUris` ahead of `#libs` so user archives take
  # precedence on `PYTHONPATH`.
  archive_uris = list(execution_config.archive_uris)
  if env_archive_uri is not None:
    archive_uris.append(f"{env_archive_uri}#{sdp.SDP_LIBS_EXTRACT_DIR}")
  if archive_uris:
    config["archiveUris"] = archive_uris
    # The Orchestration API requires `pythonVersion` whenever `archiveUris` is
    # non-empty (pinning Serverless Spark runtime 4.0 / Python 3.13).
    config["pythonVersion"] = sdp.SDP_DEFAULT_PYTHON_VERSION
  if execution_config.subnetwork:
    config["subnetwork"] = execution_config.subnetwork
  return config


def _GetSdpUploadedArtifacts(
    sdp_model: pipeline_loader.SdpModelSpec,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
) -> tuple[gcs_client.UploadedArtifact, gcs_client.UploadedArtifact | None]:
  """Returns the uploaded bundle and optional env archive for `sdp_model`.

  Args:
    sdp_model: Validated SDP data model specification.
    uploaded_artifacts_by_model: Uploaded GCS artifacts keyed by data model ID.

  Returns:
    A `(bundle_artifact, env_archive_artifact)` tuple, where
    `env_archive_artifact` is None when `sdp_model.python_environment` is None.

  Raises:
    errors.PipelineCompileError: If the uploaded artifacts for `sdp_model` do
      not match its configuration or are missing a GCS URI or CRC32C checksum.
  """
  if sdp_model.python_environment is None:
    return (
        _GetSdpBundleOnlyArtifact(sdp_model.id, uploaded_artifacts_by_model),
        None,
    )
  return _GetSdpBundleAndEnvArtifacts(sdp_model.id, uploaded_artifacts_by_model)


def _GetSdpBundleOnlyArtifact(
    model_id: str,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
) -> gcs_client.UploadedArtifact:
  """Returns the uploaded `sdp_bundle.zip` for an SDP model without Python env.

  Args:
    model_id: ID of the SDP data model.
    uploaded_artifacts_by_model: Uploaded GCS artifacts keyed by data model ID.

  Returns:
    The validated `sdp_bundle.zip` artifact for `model_id`.

  Raises:
    errors.PipelineCompileError: If `model_id` uploaded a Python environment
      archive, did not upload `sdp_bundle.zip` as its sole artifact, or the
      uploaded bundle is missing a GCS URI or CRC32C checksum.
  """
  uploaded_artifacts = uploaded_artifacts_by_model.get(model_id, ())
  for artifact in uploaded_artifacts:
    if sdp.IsPythonEnvironmentArchive(artifact.relative_path):
      raise errors.PipelineCompileError(
          f"Data model '{model_id}' uploaded a Python environment"
          f" archive '{artifact.relative_path}', but `pythonEnvironment`"
          " is not configured."
      )
  if len(uploaded_artifacts) != 1:
    raise errors.PipelineCompileError(
        f"Expected exactly one uploaded archive for data model '{model_id}',"
        f" got {len(uploaded_artifacts)}."
    )
  bundle_artifact = uploaded_artifacts[0]
  if bundle_artifact.relative_path != sdp.BUNDLE_ARCHIVE_NAME:
    raise errors.PipelineCompileError(
        "Unexpected uploaded artifact"
        f" '{bundle_artifact.relative_path}' for SDP data model"
        f" '{model_id}'; expected '{sdp.BUNDLE_ARCHIVE_NAME}'."
    )
  _VerifyUploadedArtifact(model_id, bundle_artifact)
  return bundle_artifact


def _GetSdpBundleAndEnvArtifacts(
    model_id: str,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
) -> tuple[gcs_client.UploadedArtifact, gcs_client.UploadedArtifact]:
  """Returns the uploaded bundle and Python env archive for an SDP model.

  Args:
    model_id: ID of the SDP data model.
    uploaded_artifacts_by_model: Uploaded GCS artifacts keyed by data model ID.

  Returns:
    A `(bundle_artifact, env_archive_artifact)` tuple for `model_id`.

  Raises:
    errors.PipelineCompileError: If `model_id` uploaded an unexpected artifact,
      did not upload 1 bundle and 1 Python environment archive, or either
      artifact is missing a GCS URI or CRC32C checksum.
  """
  uploaded_artifacts = uploaded_artifacts_by_model.get(model_id, ())
  bundle_artifacts: list[gcs_client.UploadedArtifact] = []
  env_artifacts: list[gcs_client.UploadedArtifact] = []
  for artifact in uploaded_artifacts:
    if artifact.relative_path == sdp.BUNDLE_ARCHIVE_NAME:
      bundle_artifacts.append(artifact)
    elif sdp.IsPythonEnvironmentArchive(artifact.relative_path):
      env_artifacts.append(artifact)
    else:
      raise errors.PipelineCompileError(
          f"Unexpected uploaded artifact '{artifact.relative_path}' for SDP"
          f" data model '{model_id}'."
      )
  if len(bundle_artifacts) != 1 or len(env_artifacts) != 1:
    raise errors.PipelineCompileError(
        f"Expected 1 '{sdp.BUNDLE_ARCHIVE_NAME}' and 1 Python environment"
        f" archive for SDP data model '{model_id}', got"
        f" {len(bundle_artifacts)} bundle(s) and {len(env_artifacts)}"
        " environment archive(s)."
    )
  _VerifyUploadedArtifact(model_id, bundle_artifacts[0])
  _VerifyUploadedArtifact(model_id, env_artifacts[0])
  return bundle_artifacts[0], env_artifacts[0]


def _VerifyUploadedArtifact(
    model_id: str,
    artifact: gcs_client.UploadedArtifact,
) -> None:
  """Verifies `artifact` has a non-empty GCS URI and CRC32C checksum."""
  if not isinstance(artifact.gcs_uri, str) or not artifact.gcs_uri.strip():
    raise errors.PipelineCompileError(
        f"Uploaded artifact '{artifact.relative_path}' for data model"
        f" '{model_id}' has an empty GCS URI."
    )
  if artifact.gcs_uri != artifact.gcs_uri.strip():
    raise errors.PipelineCompileError(
        f"Uploaded artifact '{artifact.relative_path}' for data model"
        f" '{model_id}' has a GCS URI with leading or trailing whitespace."
    )
  if not isinstance(artifact.crc32c, str) or not artifact.crc32c.strip():
    raise errors.PipelineCompileError(
        f"Cloud Storage reported no CRC32C checksum for {artifact.gcs_uri}."
    )


def _GetExecutionArchive(
    model_id: str,
    uploaded_artifacts_by_model: Mapping[
        str, Sequence[gcs_client.UploadedArtifact]
    ],
) -> gcs_client.UploadedArtifact:
  """Returns the single archive uploaded for the data model `model_id`.

  Args:
    model_id: ID of the dbt or SDP data model.
    uploaded_artifacts_by_model: Uploaded GCS artifacts keyed by data model ID.

  Returns:
    The uploaded archive of the data model, which has a CRC32C checksum.

  Raises:
    errors.PipelineCompileError: If the data model does not have exactly one
      uploaded archive, or Cloud Storage reported no CRC32C checksum for it.
  """
  uploaded_artifacts = uploaded_artifacts_by_model.get(model_id, ())
  if len(uploaded_artifacts) != 1:
    raise errors.PipelineCompileError(
        f"Expected exactly one uploaded archive for data model '{model_id}',"
        f" got {len(uploaded_artifacts)}."
    )
  execution_archive = uploaded_artifacts[0]
  # The Orchestration service requires the checksum to verify the archive.
  if not execution_archive.crc32c:
    raise errors.PipelineCompileError(
        "Cloud Storage reported no CRC32C checksum for"
        f" {execution_archive.gcs_uri}."
    )
  return execution_archive


def _BuildExecutionIdentity(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
) -> dict[str, Any]:
  """Returns the `ExecutionIdentity` that runs of the pipeline use."""
  return {"serviceAccount": {"email": loaded_pipeline.service_account}}


def _BuildOutputArtifactStorage(
    loaded_pipeline: pipeline_loader.LoadedPipeline,
) -> dict[str, Any]:
  """Returns the `ArtifactStorage` where runs of the pipeline write outputs."""
  if loaded_pipeline.output_artifact_storage_uri:
    return {"gcs": {"uri": loaded_pipeline.output_artifact_storage_uri}}
  output_prefix = gcs_client.BuildOutputArtifactPrefix(
      loaded_pipeline.pipeline_id, loaded_pipeline.artifact_path_prefix
  )
  # No trailing slash: the service appends subdirectories such as `/compile`
  # to the URI.
  output_uri = f"gs://{loaded_pipeline.artifact_bucket}/{output_prefix}"
  return {"gcs": {"uri": output_uri}}


def _BuildPipelineTrigger(
    trigger: pipeline_loader.PipelineTrigger,
) -> dict[str, Any]:
  """Returns the `PipelineTrigger` for `trigger`, without its unset fields."""
  inline_trigger: dict[str, Any] = {
      "eventSources": [
          {"cron": _BuildCronSource(cron_source)}
          for cron_source in trigger.cron_sources
      ],
  }
  if trigger.start_time is not None:
    inline_trigger["startTime"] = trigger.start_time
  if trigger.end_time is not None:
    inline_trigger["endTime"] = trigger.end_time
  pipeline_trigger: dict[str, Any] = {"inlineTrigger": inline_trigger}
  if trigger.activation_mode is not None:
    pipeline_trigger["activationMode"] = trigger.activation_mode
  return pipeline_trigger


def _BuildCronSource(cron_source: pipeline_loader.CronSource) -> dict[str, Any]:
  """Returns the `CronSource` for `cron_source`, without an unset time zone."""
  cron: dict[str, Any] = {"schedule": cron_source.schedule}
  if cron_source.time_zone is not None:
    cron["timeZone"] = cron_source.time_zone
  return cron


def _BuildSlaConfig(sla_config: pipeline_loader.SlaConfig) -> dict[str, Any]:
  """Returns the `SlaConfig` for `sla_config`, without unset fields."""
  return {
      "completionDeadline": _BuildCronSource(sla_config.completion_deadline),
      "targets": [
          {"dataAgent": target.data_agent} for target in sla_config.targets
      ],
  }
