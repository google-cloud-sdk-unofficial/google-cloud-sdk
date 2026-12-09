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
"""Loads a Serverless Orchestration pipeline YAML and its environment settings.

The pipeline YAML mirrors the Orchestration API's `Pipeline`, and its `spec`
defines exactly one kind of pipeline (`PipelineSpec.pipeline_type`):

- `dataPipeline`: data models under `spec.dataPipeline.dataModels`, mirroring
  `PipelineSpec.data_pipeline` -> `DataPipeline.data_models`. Each entry is a
  `DataModel`: an `id` and exactly one of:

  - `sdp`: a Spark Declarative Pipelines project (`SdpModelSpec`).
  - `dbt`: a dbt project (`DbtModelSpec`).

- `task`: a single task, mirroring `PipelineSpec.task` (`Task`): exactly one
  of:

  - `pyspark` (`PysparkTask`) or `notebook` (`NotebookTask`) (`TaskSpec`),
    whose `mainFilePath` names a file in the directory of the pipeline YAML.
  - `sql` (`SqlTask`) (`SqlTaskSpec`), whose `query` is given `inline` or as
    the `path` of a file in the directory of the pipeline YAML. It runs on
    BigQuery, or its query file runs as Spark SQL on Managed Spark.

The pipeline's execution identity comes from `deployment.yaml`
(`service_account`) or the pipeline's `executionIdentity.serviceAccount.email`
(`Pipeline.execution_identity`).

`triggers` mirrors `Pipeline.triggers`: each entry is a `PipelineTrigger` whose
`inlineTrigger` starts runs on the cron schedules of its `eventSources`.

`slaConfigs` mirrors `Pipeline.sla_configs`: each entry pairs a
`completionDeadline`
cron deadline (`CronSource`) with one or more `targets` (`SlaTarget`).
"""

import argparse
from collections.abc import Iterator, Mapping, Sequence
import contextlib
import dataclasses
import datetime
import functools
import os
import pathlib
import re
import types
from typing import Any, TypeAlias

from googlecloudsdk.api_lib.storage import storage_util
from googlecloudsdk.command_lib.orchestration_pipelines import deployment_model
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import errors
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import models as packager_models
from googlecloudsdk.command_lib.orchestration_pipelines.tools import yaml_processor
from googlecloudsdk.command_lib.projects import util as projects_util
from googlecloudsdk.core import exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import yaml
from googlecloudsdk.core.util import files

ORCHESTRATION_SERVICE_RUNNER = "orchestration_service"
DEFAULT_PIPELINE_FILE_NAME = "pipeline.yaml"
SDP_MODEL_TYPE = "sdp"
DBT_MODEL_TYPE = "dbt"
PYSPARK_TASK_TYPE = "pyspark"
NOTEBOOK_TASK_TYPE = "notebook"
SQL_TASK_TYPE = "sql"

_SPEC_KEY = "spec"
_DATA_PIPELINE_KEY = "dataPipeline"
_DATA_MODELS_KEY = "dataModels"
_DATA_MODELS_PATH = f"{_SPEC_KEY}.{_DATA_PIPELINE_KEY}.{_DATA_MODELS_KEY}"
_TASK_KEY = "task"
_TASK_PATH = f"{_SPEC_KEY}.{_TASK_KEY}"
_SOURCE_DIRECTORY_KEY = "sourceDirectory"
_MAIN_FILE_PATH_KEY = "mainFilePath"
_ENGINE_KEY = "engine"
_MANAGED_SPARK_KEY = "managedSpark"
_BIGQUERY_KEY = "bigquery"
_QUERY_KEY = "query"
_INLINE_QUERY_KEY = "inline"
_QUERY_PATH_KEY = "path"
_EXECUTION_IDENTITY_KEY = "executionIdentity"
_SERVICE_ACCOUNT_EMAIL_PATH = f"{_EXECUTION_IDENTITY_KEY}.serviceAccount.email"
_TRIGGERS_KEY = "triggers"
_SLA_CONFIGS_KEY = "slaConfigs"
_OPEN_TAG_MASK = "__OPEN_TAG__"
_CLOSE_TAG_MASK = "__CLOSE_TAG__"
# `re.DOTALL` lets a tag span lines, e.g. an escaped `\n` in a quoted scalar.
_TEMPLATE_TAG_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_MASKED_TAG_RE = re.compile(
    rf"{re.escape(_OPEN_TAG_MASK)}(.*?){re.escape(_CLOSE_TAG_MASK)}",
    re.DOTALL,
)
# Names of template variables. Matched with `fullmatch`.
_IDENTIFIER_RE = re.compile(r"[A-Za-z0-9_]+")
# Variables that `yaml_processor.collect_external_vars` always adds for Cloud
# Composer bundles: a lazily computed Git commit SHA and the bundle directory
# name. They are not template variables of `pipeline.yaml`.
_COMPOSER_BUNDLE_VARIABLES = ("COMMIT_SHA", "BUNDLE_ID")
_SUBSTITUTION_VARIABLE_LABEL = "Substitution variable"
_DEPLOYMENT_VARIABLE_LABEL = "`deployment.yaml` variable"
# YAML scalars, which template variables and string mappings can hold.
_SCALAR_TYPES = (str, int, float, bool)
_ScalarValue: TypeAlias = str | int | float | bool
# The Orchestration API format of pipeline IDs. Matched with `fullmatch`.
_PIPELINE_ID_RE = re.compile(r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?")
_PIPELINE_ID_RULE = (
    "must be 1-63 characters of lowercase letters, digits, or `-`, start with a"
    " letter, and end with a letter or digit"
)
# Data model IDs use the 1-63 `[a-z0-9_-]` characters accepted by the
# Orchestration API, and also must start with `[a-z0-9]` because they become
# Cloud Storage prefixes and archive filenames (`dbt_<id>.tar.gz`). Matched
# with `fullmatch`.
_MODEL_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
_MODEL_ID_RULE = (
    "must be 1-63 characters of lowercase letters, digits, `_`, or `-`, and"
    " start with a letter or digit"
)
_SDP_SPEC_CANDIDATES = ("spark-pipeline.yml", "spark-pipeline.yaml")
# The arms of the `pipeline_type` oneof of `PipelineSpec` that `spec` can set.
_PIPELINE_TYPE_KEYS = (_DATA_PIPELINE_KEY, _TASK_KEY)
# Keys supported under `spec` (`PipelineSpec`: the arms of its `pipeline_type`
# oneof; `source_directory`, which deploy sets, is rejected with its own
# error), `spec.dataPipeline` (`DataPipeline`), a `dataModels` entry
# (`DataModel`: `id` plus the `model_type` oneof), its `sdp` (`SdpDataModel`
# fields the CLI reads from `pipeline.yaml`) and `sdp.executionConfig`
# (`SdpExecutionConfig`); any other key is rejected rather than silently
# ignored.
_SUPPORTED_SPEC_KEYS = _PIPELINE_TYPE_KEYS
_SUPPORTED_DATA_PIPELINE_KEYS = (_DATA_MODELS_KEY,)
_SUPPORTED_DATA_MODEL_KEYS = ("id", SDP_MODEL_TYPE, DBT_MODEL_TYPE)
_SUPPORTED_SDP_KEYS = ("specPath", "executionConfig", "pythonEnvironment")
_SUBNETWORK_KEY = "subnetwork"
_SUPPORTED_EXECUTION_CONFIG_KEYS = (
    "jarUris",
    "archiveUris",
    _SUBNETWORK_KEY,
    "properties",
)
_SUPPORTED_SDP_PYTHON_ENV_KEYS = ("requirementsPath", "requirements")
_SUPPORTED_ARCHIVE_SUFFIXES = (".jar", ".tar", ".tar.gz", ".tgz", ".zip")
_ARCHIVE_ALIAS_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_RESERVED_ARCHIVE_ALIASES = frozenset({
    "dataproc-container-env.sh",
    "empty.jar",
})
SDP_BUNDLE_ARCHIVE_NAME = "sdp_bundle.zip"
SDP_LIBS_EXTRACT_DIR = "libs"
SDP_ENV_ARCHIVE_RE = re.compile(
    r"\Aenvironment-[0-9a-f]{32}-python[0-9]+\.[0-9]+\.tar\.gz\Z"
)
_MAX_ARCHIVE_URI_BYTES = 1024
_DISALLOWED_URI_METACHARS = frozenset(",?;&$'\"`()*!<>|\\[]^{}")
# The arms of the `task_type` oneof of `Task` that run a main file on Managed
# Spark, and the file type that each runs, which Managed Spark recognizes by
# its extension: a PySpark batch runs a `.py` file and a notebook task a
# Jupyter notebook.
_MAIN_FILE_SUFFIX_BY_TASK_TYPE = types.MappingProxyType({
    PYSPARK_TASK_TYPE: ".py",
    NOTEBOOK_TASK_TYPE: ".ipynb",
})
# The arms of the `task_type` oneof of `Task` that the CLI supports; the
# Orchestration service doesn't run `ai` tasks yet.
_TASK_TYPE_KEYS = (*_MAIN_FILE_SUFFIX_BY_TASK_TYPE, SQL_TASK_TYPE)
# The arms of its engine's oneof (`PysparkTaskEngine`, `NotebookTaskEngine`,
# `SqlTaskEngine`) that each task type can set: the engines that the
# Orchestration service runs it on. A `sql` task runs on BigQuery or, as Spark
# SQL, on Managed Spark.
_ENGINE_KEYS_BY_TASK_TYPE = types.MappingProxyType({
    PYSPARK_TASK_TYPE: (_MANAGED_SPARK_KEY,),
    NOTEBOOK_TASK_TYPE: (_MANAGED_SPARK_KEY,),
    SQL_TASK_TYPE: (_BIGQUERY_KEY, _MANAGED_SPARK_KEY),
})
# Keys supported under `spec.task` (`Task`), in a `pyspark` (`PysparkTask`) or
# `notebook` (`NotebookTask`), in a `sql` (`SqlTask`), in its `query`
# (`SqlQuery`: the arms of its `query` oneof), and in the engine that a task
# sets (`ManagedSparkEngine`, `BigQueryEngine`, whose `location` the
# Orchestration service doesn't support yet: tasks run in the pipeline's
# location).
_SUPPORTED_TASK_KEYS = _TASK_TYPE_KEYS
_SUPPORTED_FILE_TASK_KEYS = (_MAIN_FILE_PATH_KEY, _ENGINE_KEY)
_SUPPORTED_SQL_TASK_KEYS = (_QUERY_KEY, _ENGINE_KEY)
_SQL_QUERY_KEYS = (_INLINE_QUERY_KEY, _QUERY_PATH_KEY)
_SUPPORTED_SQL_QUERY_KEYS = _SQL_QUERY_KEYS
_SUPPORTED_ENGINE_CONFIG_KEYS_BY_ENGINE = types.MappingProxyType({
    _MANAGED_SPARK_KEY: (_SUBNETWORK_KEY,),
    _BIGQUERY_KEY: (),
})
# The size in bytes (1 MiB) of the largest query that a `sql` task can run on
# BigQuery, which is BigQuery's maximum query length: the Orchestration service
# doesn't read a larger query file when a run starts. It doesn't read the query
# file of a task on Managed Spark, which reads the file itself.
_MAX_SQL_QUERY_BYTES = 1024 * 1024
# The size in bytes of the largest inline query of a `sql` task. Unlike a query
# file, the Orchestration service stores an inline query in the pipeline, which
# it limits to 1,000,000 bytes; this leaves 50,000 bytes for the rest of the
# pipeline. A larger pipeline fails to deploy, with an internal error.
_MAX_INLINE_SQL_QUERY_BYTES = 950_000
# `ExecutionIdentity` (the `end_user` arm of its oneof is output-only) and
# `ServiceAccountIdentity`.
_SUPPORTED_EXECUTION_IDENTITY_KEYS = ("serviceAccount",)
_SUPPORTED_SERVICE_ACCOUNT_IDENTITY_KEYS = ("email",)
# Matches the Orchestration API's subnetwork resource name format.
# Matched with `fullmatch`.
_SUBNETWORK_NAME_RE = re.compile(
    r"projects/[^/\s]+/regions/[^/\s]+/subnetworks/[^/\s]+"
)
_RESOURCE_SEGMENT_RE = re.compile(r"[^/\s?#\\]+")

# A `gs://<bucket>[/<path>]` URI without whitespace or empty path segments;
# `storage_util` checks the bucket name. Matched with `fullmatch`.
_GCS_URI_RE = re.compile(r"gs://(?P<bucket>[^/\s]+)(?:/[^/\s]+)*")
# Keys supported at the top level of `pipeline.yaml`, in `defaults`, in
# `outputArtifactStorage` and its `gcs`, and in a data model's `dbt` and its
# `dbt.managedRuntime`; any other key is rejected rather than silently ignored.
# For example, dbt `command`, `select` and `vars` are not supported: the
# Orchestration service always runs `dbt build` on the whole dbt project.
_SUPPORTED_PIPELINE_KEYS = (
    "pipelineId",
    "runner",
    "description",
    "intent",
    "labels",
    "annotations",
    "defaults",
    _EXECUTION_IDENTITY_KEY,
    "outputArtifactStorage",
    _SPEC_KEY,
    _TRIGGERS_KEY,
    _SLA_CONFIGS_KEY,
)
_SUPPORTED_INTENT_KEYS = ("goal",)
_SUPPORTED_DEFAULTS_KEYS = ("projectId", "location")
_SUPPORTED_OUTPUT_ARTIFACT_STORAGE_KEYS = ("gcs",)
_SUPPORTED_GCS_STORAGE_KEYS = ("uri",)
_SUPPORTED_DBT_KEYS = ("sourcePath", "managedRuntime", "targetConfig")
_SUPPORTED_MANAGED_RUNTIME_KEYS = ("dbtVersion",)
# Keys supported in a `triggers` entry (`PipelineTrigger`, whose
# `trigger_binding` oneof only has `inline_trigger`), its `inlineTrigger`
# (`TriggerSpec`), an `eventSources` entry (`EventSource`, whose `source` oneof
# only has `cron`) and its `cron` (`CronSource`).
_SUPPORTED_TRIGGER_KEYS = ("inlineTrigger", "activationMode")
_SUPPORTED_INLINE_TRIGGER_KEYS = ("eventSources", "startTime", "endTime")
_SUPPORTED_EVENT_SOURCE_KEYS = ("cron",)
_SUPPORTED_CRON_SOURCE_KEYS = ("schedule", "timeZone")
_SUPPORTED_SLA_CONFIG_KEYS = ("completionDeadline", "targets")
_SUPPORTED_SLA_TARGET_KEYS = ("dataAgent",)
_MAX_SLA_CONFIGS = 10
_MAX_SLA_TARGETS = 10
# Matches the Gemini Data Analytics DataAgent resource name format.
_DATA_AGENT_NAME_RE = re.compile(
    r"projects/[^/\s]+/locations/[^/\s]+/dataAgents/[^/\s]+"
)
# Values of `PipelineTrigger.activation_mode`, without the unspecified value,
# which the Orchestration service treats as `ACTIVE`.
_TRIGGER_ACTIVATION_MODES = ("ACTIVE", "SUSPENDED")
# An RFC 3339 timestamp with a time zone offset, the JSON form of a
# `google.protobuf.Timestamp`, e.g. `2026-12-01T09:30:00.5+05:30`. Matched with
# `fullmatch`.
_TIMESTAMP_RE = re.compile(
    r"(?P<date_time>[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]{1,9}))?"
    r"(?:[Zz]|(?P<offset_sign>[+-])"
    r"(?P<offset_hours>[01][0-9]|2[0-3]):(?P<offset_minutes>[0-5][0-9]))"
)
# Example of a valid timestamp, for error messages.
_TIMESTAMP_EXAMPLE = "2026-12-01T00:00:00Z"


@dataclasses.dataclass(frozen=True)
class DbtModelSpec:
  """Configuration of a dbt data model (`DataModel.dbt` in the API).

  Attributes:
    id: ID of the data model, unique within the pipeline (`DataModel.id`).
    project_directory: Absolute path of the dbt project directory.
    dbt_version: Version of the Google-managed dbt runtime, e.g. `1.9`.
    profile_config: Literal `targetConfig` values, rendered into
      `profiles.yml` when packaging; empty when `targetConfig` is not set.
  """

  id: str
  project_directory: pathlib.Path
  dbt_version: str
  profile_config: Mapping[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class SdpPythonEnvironment:
  """Custom Python package environment for an SDP data model.

  Attributes:
    requirements_path: Local path to a `requirements.txt` file under the
      pipeline directory, or None when `requirements` is used instead.
    requirements: Inline pip requirement specifiers, or empty when
      `requirements_path` is used instead.
  """

  requirements_path: pathlib.Path | None = None
  requirements: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class SdpExecutionConfig:
  """Settings for running an SDP data model (`SdpExecutionConfig` in the API).

  Attributes:
    jar_uris: `gs://` URIs of JARs added to the driver and executor classpath.
    subnetwork: Full resource name of the subnetwork the batch runs in, or None
      to use the default network.
    properties: Spark and Dataproc properties for the batch workload (without
      `:` namespace prefixes; Dataproc Serverless namespaces properties
      automatically). YAML scalars are converted to strings; version-like values
      must be quoted in `pipeline.yaml` (`"1.10"`), since `1.10` parses as the
      float `1.1`.
    archive_uris: `gs://` URIs of archives extracted into the driver and
      executor working directories, with optional `#<alias>` target names.
  """

  jar_uris: tuple[str, ...] = ()
  subnetwork: str | None = None
  properties: Mapping[str, str] = dataclasses.field(default_factory=dict)
  archive_uris: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class SdpModelSpec:
  """Configuration of an SDP data model (`DataModel.sdp` in the API).

  Attributes:
    id: ID of the data model, unique within the pipeline (`DataModel.id`).
    project_directory: Directory containing `spec_path`, against which the
      `spark-pipeline.yml` libraries are resolved.
    spec_path: Resolved local path of the `spark-pipeline.yml`.
    execution_config: Serverless Spark execution settings.
    python_environment: Custom Python package environment built and staged as a
      relocatable archive, or None to use only the base runtime packages.
  """

  id: str
  project_directory: pathlib.Path
  spec_path: pathlib.Path
  execution_config: SdpExecutionConfig = dataclasses.field(
      default_factory=SdpExecutionConfig
  )
  python_environment: SdpPythonEnvironment | None = None


DataModelSpec: TypeAlias = DbtModelSpec | SdpModelSpec


@dataclasses.dataclass(frozen=True)
class CronSource:
  """A cron schedule that fires a trigger (`CronSource` in the API).

  Attributes:
    schedule: Cron expression in Unix format with 5 fields, e.g. `0 6 * * *`.
    time_zone: IANA time zone in which `schedule` is evaluated, e.g.
      `America/New_York`, or None for the service default, `UTC`.
  """

  schedule: str
  time_zone: str | None = None


@dataclasses.dataclass(frozen=True)
class PipelineTrigger:
  """A trigger that starts runs of the pipeline (`PipelineTrigger` in the API).

  Only inline triggers exist, so the fields of `PipelineTrigger.inline_trigger`
  (`TriggerSpec`) are fields of this class.

  Attributes:
    cron_sources: The `cron` of each of the trigger's `eventSources`.
    start_time: UTC time before which the trigger does not fire, formatted like
      the API's timestamps (e.g. `2026-12-01T00:00:00Z`), or None.
    end_time: UTC time from which the trigger does not fire, formatted like
      `start_time`, or None.
    activation_mode: `ACTIVE` or `SUSPENDED`, or None for the service default,
      `ACTIVE`.
  """

  cron_sources: tuple[CronSource, ...]
  start_time: str | None = None
  end_time: str | None = None
  activation_mode: str | None = None


@dataclasses.dataclass(frozen=True)
class SlaTarget:
  """Notification target for an SLA breach (`SlaTarget` in the API).

  Attributes:
    data_agent: Resource name of the Gemini Data Analytics data agent.
  """

  data_agent: str


@dataclasses.dataclass(frozen=True)
class SlaConfig:
  """SLA condition and breach notification targets (`SlaConfig` in the API).

  Attributes:
    completion_deadline: Wall-clock deadline schedule (`CronSource` in the API).
    targets: Breach notification targets, in declaration order.
  """

  completion_deadline: CronSource
  targets: tuple[SlaTarget, ...]


@dataclasses.dataclass(frozen=True)
class TaskSpec:
  """Configuration of a task that runs a file (`PipelineSpec.task`).

  The task is a `pyspark` (`PysparkTask`) or `notebook` (`NotebookTask`) task,
  which runs on Managed Spark, the only engine of these task types.

  Attributes:
    task_type: `PYSPARK_TASK_TYPE` or `NOTEBOOK_TASK_TYPE`: the arm of the API's
      `Task.task_type` oneof that the task sets.
    main_file: Resolved absolute local path of the file that the task runs.
    main_file_path: Path of `main_file` relative to the directory of the
      pipeline YAML, with `/` separators, e.g. `jobs/compact_events.py`. It is
      normalized from the YAML's `mainFilePath`: `.` and `..` segments and
      symlinked directories are resolved. The file is uploaded at this path
      under the pipeline's source directory, so it is also the task's
      `mainFilePath` in the API.
    subnetwork: Full resource name of the subnetwork the task runs in, or None
      when unset.
  """

  task_type: str
  main_file: pathlib.Path
  main_file_path: str
  subnetwork: str | None = None


@dataclasses.dataclass(frozen=True)
class SqlTaskSpec:
  """Configuration of a task that runs a SQL query (`PipelineSpec.task.sql`).

  The query runs in the pipeline's location: the Orchestration service doesn't
  support another location for SQL tasks yet. It runs as a BigQuery job or, as
  Spark SQL, on Managed Spark. The query is either inline or in a file: exactly
  one of `inline_query` and `query_file_path` is set. Managed Spark only runs a
  query file.

  Attributes:
    inline_query: Text of the query (`SqlQuery.inline`), or None when the query
      is in a file.
    query_file_path: Path of the file that holds the query, relative to the
      directory of the pipeline YAML (`LoadedPipeline.base_dir`), with `/`
      separators, e.g. `sql/purge_sessions.sql`, or None for an inline query. It
      is normalized from the YAML's `query.path` like `TaskSpec.main_file_path`.
      The file is uploaded at this path under the pipeline's source directory,
      so it is also the query's `path` in the API.
    engine: `bigquery` or `managedSpark`: the arm of the API's
      `SqlTaskEngine.engine` oneof that the task sets.
    subnetwork: Full resource name of the subnetwork the task runs in on Managed
      Spark, or None when unset. BigQuery has no subnetwork.
    task_type: `SQL_TASK_TYPE`: the arm of the API's `Task.task_type` oneof that
      the task sets.
  """

  inline_query: str | None = None
  query_file_path: str | None = None
  _: dataclasses.KW_ONLY
  engine: str
  subnetwork: str | None = None
  task_type: str = dataclasses.field(default=SQL_TASK_TYPE, init=False)

  def __post_init__(self) -> None:
    """Verifies that the query and the engine of the task are consistent.

    Raises:
      ValueError: If both or neither of `inline_query` and `query_file_path`
        are set, or `engine` is not an engine of `sql` tasks, or `inline_query`
        is set on Managed Spark, or `subnetwork` is set on BigQuery.
    """
    if (self.inline_query is None) == (self.query_file_path is None):
      raise ValueError(
          "Exactly one of `inline_query` and `query_file_path` must be set."
      )
    engines = _ENGINE_KEYS_BY_TASK_TYPE[SQL_TASK_TYPE]
    if self.engine not in engines:
      raise ValueError(
          f"`engine` must be one of {_FormatKeys(engines)} (got"
          f" '{self.engine}')."
      )
    if self.engine == _MANAGED_SPARK_KEY and self.inline_query is not None:
      raise ValueError(
          "`inline_query` must not be set on Managed Spark, which only runs a"
          " query file."
      )
    if self.engine == _BIGQUERY_KEY and self.subnetwork is not None:
      raise ValueError("`subnetwork` must not be set on BigQuery.")


# The configuration of the single task of a pipeline (`PipelineSpec.task`).
PipelineTaskSpec: TypeAlias = TaskSpec | SqlTaskSpec


@dataclasses.dataclass(frozen=True)
class LoadedPipeline:
  """Validated pipeline configuration and target environment settings.

  Attributes:
    pipeline_id: The `pipelineId` of the pipeline YAML.
    project: Project to deploy to: `deployment.yaml` `project`,
      `defaults.projectId`, or the `core/project` property.
    location: Region to deploy to: `deployment.yaml` `region` or
      `defaults.location`.
    target: The deployment environment (`--environment`), or `default`; also the
      dbt target name.
    service_account: Email of the service account the pipeline runs as.
    artifact_bucket: Bucket name without `gs://`, from `deployment.yaml`
      `artifact_storage` or the `dcs-artifacts-<projectNumber>-<location>`
      default, or None when loaded with `resolve_default_artifact_bucket=False`
      and `deployment.yaml` omits `artifact_storage`.
    base_dir: Directory containing the pipeline YAML.
    data_models: Validated `dbt` and `sdp` entries of
      `spec.dataPipeline.dataModels`, in declaration order; empty for a task
      pipeline.
    artifact_path_prefix: `artifact_storage.path_prefix` of `deployment.yaml`;
      empty when not set.
    output_artifact_storage_uri: Normalized `outputArtifactStorage.gcs.uri` of
      the pipeline YAML, or None when `outputArtifactStorage` is not set; runs
      then write their outputs to `pipelines/<pipeline_id>/outputs` under
      `artifact_bucket` and `artifact_path_prefix`.
    template_variables: The variables that resolved the `{{ }}` tags of the
      pipeline YAML, for rendering the files of its data models the same way
      (see `ResolveTemplateTags`).
    triggers: Validated `triggers` of the pipeline YAML, in order; empty when
      `triggers` is not set.
    sla_configs: Validated `slaConfigs` of the pipeline YAML, in order; empty
      when `slaConfigs` is not set.
    task: Validated `spec.task`: a `TaskSpec` for a `pyspark` or `notebook`
      task, a `SqlTaskSpec` for a `sql` task, or None for a data pipeline.
    intent_goal: Natural-language `intent.goal` of the pipeline YAML, or None
      when `intent` is not set.
    labels: Validated `labels` map of the pipeline YAML; empty when `labels` is
      not set.
    annotations: Validated `annotations` map of the pipeline YAML; empty when
      `annotations` is not set.
    pipeline_file_path: Path to the pipeline YAML file, or None when omitted in
      synthetic test fixtures.
    deployment_file_path: Path to `deployment.yaml`, or None when not used.
    dbt_models: Validated `dbt` entries of `data_models`, in declaration order;
      empty for a task pipeline.
    sdp_models: Validated `sdp` entries of `data_models`, in declaration order;
      empty for a task pipeline.
  """

  pipeline_id: str
  project: str
  location: str
  target: str
  service_account: str
  artifact_bucket: str | None
  base_dir: pathlib.Path
  data_models: tuple[DataModelSpec, ...] = ()
  artifact_path_prefix: str = ""
  output_artifact_storage_uri: str | None = None
  template_variables: Mapping[str, _ScalarValue] = dataclasses.field(
      default_factory=dict
  )
  triggers: tuple[PipelineTrigger, ...] = ()
  sla_configs: tuple[SlaConfig, ...] = ()
  task: PipelineTaskSpec | None = None
  intent_goal: str | None = None
  labels: Mapping[str, str] = dataclasses.field(default_factory=dict)
  annotations: Mapping[str, str] = dataclasses.field(default_factory=dict)
  pipeline_file_path: pathlib.Path | None = None
  deployment_file_path: pathlib.Path | None = None

  @property
  def dbt_models(self) -> tuple[DbtModelSpec, ...]:
    """Validated `dbt` entries of `data_models`, in declaration order."""
    return tuple(
        model for model in self.data_models if isinstance(model, DbtModelSpec)
    )

  @property
  def sdp_models(self) -> tuple[SdpModelSpec, ...]:
    """Validated `sdp` entries of `data_models`, in declaration order."""
    return tuple(
        model for model in self.data_models if isinstance(model, SdpModelSpec)
    )


@dataclasses.dataclass(frozen=True)
class ResolvedPipeline:
  """Selected pipeline YAML file and its parsed contents.

  Attributes:
    pipeline_file_path: Path to the selected pipeline YAML file.
    raw_pipeline_yaml: Parsed pipeline YAML mapping with `{{ }}` tags masked.
    deployment_file_path: Path to `deployment.yaml`, or None when standalone
      `./pipeline.yaml` was used.
  """

  pipeline_file_path: pathlib.Path
  raw_pipeline_yaml: Mapping[str, Any]
  deployment_file_path: pathlib.Path | None


@dataclasses.dataclass(frozen=True)
class DefaultArtifactBucket:
  """Resolved default Cloud Storage artifact bucket and its owning project.

  Attributes:
    bucket: Default `dcs-artifacts-<projectNumber>-<location>` bucket name
      without `gs://`.
    project_number: Numeric project number owning `bucket`.
  """

  bucket: str
  project_number: str


@dataclasses.dataclass(frozen=True)
class _ResolvedPipelineYaml:
  """A pipeline YAML with its template tags resolved.

  Attributes:
    pipeline_yaml: The pipeline YAML mapping, with its `{{ }}` tags resolved.
    environment: The `deployment.yaml` environment, or None without
      `deployment.yaml`.
    template_variables: The variables that resolved the tags.
  """

  pipeline_yaml: Mapping[str, Any]
  environment: deployment_model.EnvironmentModel | None
  template_variables: Mapping[str, _ScalarValue]


def LoadRawYamlMapping(file_path: pathlib.Path) -> Mapping[str, Any]:
  """Loads a YAML mapping, masking `{{ }}` template tags before parsing.

  Args:
    file_path: Path to the YAML file to read.

  Returns:
    The parsed top-level YAML mapping.

  Raises:
    errors.PipelineLoadError: If the file cannot be read, is not valid YAML, or
      does not parse to a mapping.
  """
  try:
    file_content = files.ReadFileContents(str(file_path))
  except (files.Error, ValueError) as e:
    raise errors.PipelineLoadError(f"Failed to load '{file_path}': {e}") from e
  # Unquoted `{{ var }}` template tags parse as nested YAML flow mappings
  # (`{"var": None}`), so mask `{{` and `}}` before parsing.
  file_content = _TEMPLATE_TAG_RE.sub(
      f"{_OPEN_TAG_MASK}\\1{_CLOSE_TAG_MASK}", file_content
  )
  try:
    yaml_mapping = yaml_processor.safe_load_yaml(file_content)
  except yaml.Error as e:
    raise errors.PipelineLoadError(f"Failed to load '{file_path}': {e}") from e
  if not isinstance(yaml_mapping, Mapping):
    raise errors.PipelineLoadError(f"Expected a YAML mapping in '{file_path}'.")
  return yaml_mapping


def GetPipelineFilePaths(
    environment_name: str | None = None,
) -> list[pathlib.Path]:
  """Returns the `pipelines[].source` paths or `[./pipeline.yaml]`.

  Args:
    environment_name: The target deployment environment (`--environment`), or
      None when omitted.

  Returns:
    The candidate pipeline YAML file paths for the deployment.

  Raises:
    errors.PipelineLoadError: If `deployment.yaml` is invalid.
  """
  _, pipeline_file_paths = _GetDeploymentAndPipelineFilePaths(environment_name)
  return list(pipeline_file_paths) or [_GetDefaultPipelineFilePath()]


def GetPipelineFilePathsFromDeploymentFile(
    deployment_file_path: pathlib.Path,
    environment_name: str,
) -> Sequence[pathlib.Path]:
  """Returns resolved `pipelines[].source` paths of `environment_name`.

  Args:
    deployment_file_path: Path to `deployment.yaml`.
    environment_name: The target deployment environment (`--environment`).

  Returns:
    The `pipelines[].source` paths of `environment_name` resolved relative to
    `deployment_file_path.parent`, or an empty sequence when `pipelines` is
    omitted.

  Raises:
    errors.PipelineLoadError: If `deployment_file_path` is invalid, does not
      define `environment_name`, or `environment_name` or its `pipelines` list
      is invalid.
  """
  deployment_yaml = LoadRawYamlMapping(deployment_file_path)
  environments = deployment_yaml.get(yaml_processor.ENVIRONMENTS_KEY)
  if (
      not isinstance(environments, Mapping)
      or environment_name not in environments
  ):
    raise errors.PipelineLoadError(
        f"Environment '{environment_name}' not found in"
        f" '{deployment_file_path}'."
    )
  validated_environment_name = _GetValidatedEnvironmentName(
      environment_name, deployment_file_path
  )
  return _GetPipelineFilePathsFromEnvironmentConfig(
      deployment_file_path,
      validated_environment_name,
      environments[validated_environment_name],
  )


def GetPipelineFilePathsByEnvironment(
    deployment_file_path: pathlib.Path,
) -> Mapping[str, Sequence[pathlib.Path]]:
  """Returns `pipelines[].source` paths keyed by declared environment name.

  Args:
    deployment_file_path: Path to `deployment.yaml`.

  Returns:
    Mapping from each declared environment name to its resolved
    `pipelines[].source` paths (empty sequence when `pipelines` is omitted), in
    declaration order, or an empty mapping if `environments` is absent or not a
    mapping.

  Raises:
    errors.PipelineLoadError: If `deployment_file_path` cannot be loaded as a
      YAML mapping, or an environment name or its `pipelines` list is invalid.
  """
  deployment_yaml = LoadRawYamlMapping(deployment_file_path)
  environments = deployment_yaml.get(yaml_processor.ENVIRONMENTS_KEY)
  if not isinstance(environments, Mapping):
    return {}
  pipeline_paths_by_environment: dict[str, tuple[pathlib.Path, ...]] = {}
  for environment_name, environment_config in environments.items():
    validated_environment_name = _GetValidatedEnvironmentName(
        environment_name, deployment_file_path
    )
    pipeline_paths_by_environment[validated_environment_name] = (
        _GetPipelineFilePathsFromEnvironmentConfig(
            deployment_file_path,
            validated_environment_name,
            environment_config,
        )
    )
  return pipeline_paths_by_environment


def HasStandaloneDefaultPipelineFile() -> bool:
  """Returns True if `./pipeline.yaml` exists without `./deployment.yaml`."""
  working_directory = pathlib.Path.cwd()
  return (
      not (working_directory / yaml_processor.DEPLOYMENT_FILE_NAME).is_file()
      and (working_directory / DEFAULT_PIPELINE_FILE_NAME).is_file()
  )


def VerifyAllPipelinesShareSameRunnerField(
    runner_fields: Sequence[Any],
) -> None:
  """Verifies no other `runner` field is mixed with `orchestration_service`.

  Args:
    runner_fields: Inspected `runner` field values from candidate pipeline
      YAMLs.

  Raises:
    errors.PipelineLoadError: If `orchestration_service` is mixed with another
      `runner` value.
  """
  if ORCHESTRATION_SERVICE_RUNNER in runner_fields and any(
      runner_field != ORCHESTRATION_SERVICE_RUNNER
      for runner_field in runner_fields
  ):
    raise errors.PipelineLoadError(
        "Cannot mix `runner: orchestration_service` with other runners."
    )


def CollectExternalVariables(args: argparse.Namespace) -> Mapping[str, Any]:
  """Collects the external variables of the command.

  These are `_DEPLOY_VAR_*` environment variables, `--substitutions-file` and
  `--substitutions`, in increasing precedence, plus the Cloud Composer bundle
  variables (`_COMPOSER_BUNDLE_VARIABLES`) that `yaml_processor` always adds.

  Args:
    args: The parsed command-line arguments.

  Returns:
    The external variables keyed by name, with values as parsed.

  Raises:
    errors.PipelineLoadError: If the substitutions file cannot be loaded.
  """
  try:
    return yaml_processor.collect_external_vars(
        args=args,
        # Only the Cloud Composer bundle variables, which are not template
        # variables of `pipeline.yaml`, depend on the bundle path.
        bundle_path=pathlib.Path.cwd(),
        enforce_clean=False,
        bundle_name=None,
    )
  except exceptions.Error as e:
    raise errors.PipelineLoadError(
        f"Failed to load substitution variables: {e}"
    ) from e


def NormalizePath(path: pathlib.Path) -> pathlib.Path:
  """Collapses `.` and `..` segments so equivalent spellings compare equal."""
  # Lexical only: symlinks are kept so paths stay as written in the YAML.
  return pathlib.Path(os.path.normpath(path))


def GetDefaultArtifactBucket(
    project: str, location: str
) -> DefaultArtifactBucket:
  """Returns the default `dcs-artifacts-<projectNumber>-<location>` bucket.

  Args:
    project: The pipeline's project ID or numeric project number.
    location: The pipeline's location.

  Returns:
    The default artifact bucket name (without `gs://`) and owning numeric
    project number.

  Raises:
    errors.PipelineLoadError: If the project number cannot be resolved.
  """
  project_number = _GetProjectNumber(project)
  return DefaultArtifactBucket(
      bucket=f"dcs-artifacts-{project_number}-{location}",
      project_number=project_number,
  )


def GetPipeline(args: argparse.Namespace) -> ResolvedPipeline:
  """Finds and parses the pipeline YAML selected by `args`.

  When `./deployment.yaml` is present for `--environment`, selects the matching
  `pipelines[].source` entry (or `./pipeline.yaml` if `pipelines` is empty).
  When `./deployment.yaml` is absent, uses `--pipeline` or `./pipeline.yaml`.

  Args:
    args: The parsed command-line arguments.

  Returns:
    The resolved pipeline path, parsed YAML mapping, and `deployment.yaml` path.

  Raises:
    errors.PipelineLoadError: If a YAML file is unreadable or malformed.
    errors.AmbiguousPipelineError: If `deployment.yaml` lists multiple pipelines
      and `--pipeline` is omitted.
  """
  deployment_file_path, pipeline_file_paths = (
      _GetDeploymentAndPipelineFilePaths(args.environment)
  )
  pipeline_file_path = _SelectPipelineFilePath(
      args, deployment_file_path, pipeline_file_paths
  )
  return ResolvedPipeline(
      pipeline_file_path=pipeline_file_path,
      raw_pipeline_yaml=LoadRawYamlMapping(pipeline_file_path),
      deployment_file_path=deployment_file_path,
  )


def LoadPipeline(args: argparse.Namespace) -> LoadedPipeline:
  """Loads and validates the pipeline YAML selected by `args`.

  Args:
    args: The parsed command-line arguments.

  Returns:
    The validated pipeline model merged with its target environment.

  Raises:
    errors.PipelineLoadError: If the pipeline or environment config is invalid.
    errors.AmbiguousPipelineError: If `deployment.yaml` lists multiple pipelines
      and `--pipeline` is omitted.
  """
  resolved_pipeline = GetPipeline(args)
  return _LoadResolvedPipeline(
      resolved_pipeline,
      environment_name=args.environment,
      external_variables=CollectExternalVariables(args),
      resolve_default_artifact_bucket=True,
  )


def LoadPipelineFile(
    pipeline_file_path: pathlib.Path,
    *,
    environment_name: str | None = None,
    deployment_file_path: pathlib.Path | None = None,
    external_variables: Mapping[str, Any] | None = None,
    resolve_default_artifact_bucket: bool = True,
) -> LoadedPipeline:
  """Loads and validates `pipeline_file_path` with optional environment config.

  Args:
    pipeline_file_path: Path to the pipeline YAML file to load.
    environment_name: Target environment name (`--environment` or an environment
      from `deployment.yaml`), or None when validating standalone.
    deployment_file_path: Path to `deployment.yaml`, or None when not used.
    external_variables: External substitution variables from
      `CollectExternalVariables`, or None when none are supplied.
    resolve_default_artifact_bucket: When False and `deployment.yaml` does not
      set `artifact_storage`, skips resolving the default artifact bucket via
      Cloud Resource Manager and leaves `LoadedPipeline.artifact_bucket` as
      None.

  Returns:
    The validated pipeline model merged with its target environment.

  Raises:
    errors.PipelineLoadError: If the pipeline or environment config is invalid.
  """
  if deployment_file_path is not None and not environment_name:
    raise errors.PipelineLoadError(
        "Environment name is required when loading with `deployment.yaml`."
    )
  resolved_pipeline = ResolvedPipeline(
      pipeline_file_path=pipeline_file_path,
      raw_pipeline_yaml=LoadRawYamlMapping(pipeline_file_path),
      deployment_file_path=deployment_file_path,
  )
  return _LoadResolvedPipeline(
      resolved_pipeline,
      environment_name=environment_name,
      external_variables=external_variables or {},
      resolve_default_artifact_bucket=resolve_default_artifact_bucket,
  )


def _LoadResolvedPipeline(
    resolved_pipeline: ResolvedPipeline,
    *,
    environment_name: str | None,
    external_variables: Mapping[str, Any],
    resolve_default_artifact_bucket: bool,
) -> LoadedPipeline:
  """Validates `resolved_pipeline` and returns the loaded pipeline model."""
  resolved_yaml = _ResolvePipelineYaml(
      resolved_pipeline, environment_name, external_variables
  )
  raw_pipeline_yaml = resolved_yaml.pipeline_yaml
  environment = resolved_yaml.environment
  pipeline_file_path = resolved_pipeline.pipeline_file_path
  source_description = f"Pipeline '{pipeline_file_path}'"
  _VerifyTopLevelPipelineFields(raw_pipeline_yaml, source_description)
  pipeline_id = _GetPipelineId(raw_pipeline_yaml, source_description)
  intent_goal = _GetIntentGoalFromPipelineYaml(
      raw_pipeline_yaml, source_description
  )
  labels = _GetStringDictFromMapping(
      raw_pipeline_yaml, "labels", source_description
  )
  annotations = _GetStringDictFromMapping(
      raw_pipeline_yaml, "annotations", source_description
  )
  defaults = _GetDefaultsFromPipelineYaml(raw_pipeline_yaml, source_description)
  output_artifact_storage_uri = _GetOutputArtifactStorageUri(
      raw_pipeline_yaml, source_description
  )
  triggers = _GetTriggersFromPipelineYaml(raw_pipeline_yaml, source_description)
  sla_configs = _GetSlaConfigsFromPipelineYaml(
      raw_pipeline_yaml, source_description
  )
  project = _GetProjectId(environment, defaults, source_description)
  location = _GetLocation(environment, defaults, source_description)
  base_directory = pipeline_file_path.parent
  task, data_models = _GetPipelineSpecFromPipelineYaml(
      raw_pipeline_yaml, base_directory, project, location
  )
  service_account = _GetServiceAccountEmail(
      environment, raw_pipeline_yaml, source_description
  )
  artifact_bucket, artifact_path_prefix = _GetArtifactBucketAndPathPrefix(
      environment,
      project,
      location,
      resolve_default_bucket=resolve_default_artifact_bucket,
  )
  return LoadedPipeline(
      pipeline_id=pipeline_id,
      project=project,
      location=location,
      target=environment_name or "default",
      service_account=service_account,
      artifact_bucket=artifact_bucket,
      base_dir=base_directory,
      data_models=data_models,
      artifact_path_prefix=artifact_path_prefix,
      output_artifact_storage_uri=output_artifact_storage_uri,
      template_variables=resolved_yaml.template_variables,
      triggers=triggers,
      sla_configs=sla_configs,
      task=task,
      intent_goal=intent_goal,
      labels=labels,
      annotations=annotations,
      pipeline_file_path=pipeline_file_path,
      deployment_file_path=resolved_pipeline.deployment_file_path,
  )


def _GetDeploymentAndPipelineFilePaths(
    environment_name: str | None,
) -> tuple[pathlib.Path | None, Sequence[pathlib.Path]]:
  """Returns the deployment and pipeline file paths for `environment_name`."""
  deployment_file_path = _GetDeploymentFilePath(environment_name)
  if deployment_file_path is None or not environment_name:
    return None, ()
  return (
      deployment_file_path,
      GetPipelineFilePathsFromDeploymentFile(
          deployment_file_path, environment_name
      ),
  )


def _GetDeploymentFilePath(
    environment_name: str | None,
) -> pathlib.Path | None:
  """Returns `./deployment.yaml` when present and `environment_name` is set."""
  if not environment_name:
    return None
  deployment_file_path = (
      pathlib.Path.cwd() / yaml_processor.DEPLOYMENT_FILE_NAME
  )
  if deployment_file_path.is_file():
    return deployment_file_path
  return None


def _GetValidatedEnvironmentName(
    environment_name: Any, deployment_file_path: pathlib.Path
) -> str:
  """Returns `environment_name`, verifying it is a non-empty literal string."""
  if not isinstance(environment_name, str) or not environment_name.strip():
    raise errors.PipelineLoadError(
        f"Environment name '{environment_name}' in '{deployment_file_path}'"
        " must be a non-empty string; quote names that YAML parses as other"
        " types, such as `on` or `123`."
    )
  if (
      _OPEN_TAG_MASK in environment_name
      or _CLOSE_TAG_MASK in environment_name
      or "{{" in environment_name
      or "}}" in environment_name
  ):
    raise errors.PipelineLoadError(
        f"Environment name '{_UnmaskTemplateTags(environment_name)}' in"
        f" '{deployment_file_path}' cannot contain template variables"
        " (`{{ }}`)."
    )
  return environment_name


def _GetPipelineFilePathsFromEnvironmentConfig(
    deployment_file_path: pathlib.Path,
    environment_name: str,
    environment_config: Any,
) -> tuple[pathlib.Path, ...]:
  """Returns resolved `pipelines[].source` paths from `environment_config`."""
  if not isinstance(environment_config, Mapping):
    raise errors.PipelineLoadError(
        f"Environment '{environment_name}' in '{deployment_file_path}' must be"
        " a mapping."
    )
  location_description = (
      f"environment '{environment_name}' in '{deployment_file_path}'"
  )
  pipeline_entries = environment_config.get("pipelines")
  if pipeline_entries is None:
    return ()
  if not isinstance(pipeline_entries, list):
    raise errors.PipelineLoadError(
        f"`pipelines` of {location_description} must be a list."
    )
  resolved_paths: list[pathlib.Path] = []
  seen_paths: set[pathlib.Path] = set()
  for pipeline_entry in pipeline_entries:
    source_path = (
        deployment_file_path.parent
        / _GetPipelineFilePathFromPipelineEntry(
            pipeline_entry, location_description
        )
    )
    normalized_path = NormalizePath(source_path)
    if normalized_path in seen_paths:
      formatted_path = _FormatPathRelativeToDirectory(
          source_path, deployment_file_path.parent
      )
      raise errors.PipelineLoadError(
          f"Duplicate pipeline source '{formatted_path}' in environment"
          f" '{environment_name}' of '{deployment_file_path}'."
      )
    seen_paths.add(normalized_path)
    resolved_paths.append(source_path)
  return tuple(resolved_paths)


def _GetPipelineFilePathFromPipelineEntry(
    pipeline_entry: Any, location_description: str
) -> str:
  """Returns the non-blank `source` of one `pipelines` entry."""
  pipeline_file_path = (
      pipeline_entry.get("source")
      if isinstance(pipeline_entry, Mapping)
      else None
  )
  if not isinstance(pipeline_file_path, str) or not pipeline_file_path.strip():
    raise errors.PipelineLoadError(
        f"Every `pipelines` entry of {location_description} must set"
        " `source`."
    )
  if (
      _OPEN_TAG_MASK in pipeline_file_path
      or _CLOSE_TAG_MASK in pipeline_file_path
      or "{{" in pipeline_file_path
      or "}}" in pipeline_file_path
  ):
    raise errors.PipelineLoadError(
        f"`pipelines[].source` of {location_description} cannot contain"
        " template variables (`{{ }}`)."
    )
  return pipeline_file_path


def _FormatPathRelativeToDirectory(
    file_path: pathlib.Path, directory: pathlib.Path
) -> str:
  """Returns `file_path` relative to `directory`, else an absolute path."""
  try:
    return (
        pathlib.Path(os.path.abspath(file_path))
        .relative_to(os.path.abspath(directory))
        .as_posix()
    )
  except ValueError:
    return os.path.abspath(file_path)


def _GetDefaultPipelineFilePath() -> pathlib.Path:
  """Returns `./pipeline.yaml` in the working directory."""
  return pathlib.Path.cwd() / DEFAULT_PIPELINE_FILE_NAME


def _SelectPipelineFilePath(
    args: argparse.Namespace,
    deployment_file_path: pathlib.Path | None,
    pipeline_file_paths: Sequence[pathlib.Path],
) -> pathlib.Path:
  """Selects the single pipeline path to deploy, honoring `--pipeline`."""
  pipeline_arg = args.pipeline
  if deployment_file_path is None:
    if pipeline_arg:
      return pathlib.Path.cwd() / pipeline_arg
    return _GetDefaultPipelineFilePath()
  if pipeline_arg:
    selected_pipeline_file_path = NormalizePath(
        deployment_file_path.parent / pipeline_arg
    )
    listed_pipeline_file_paths = {
        NormalizePath(pipeline_file_path)
        for pipeline_file_path in pipeline_file_paths
    }
    if selected_pipeline_file_path not in listed_pipeline_file_paths:
      raise errors.PipelineLoadError(
          f"Pipeline '{pipeline_arg}' not found in"
          f" '{deployment_file_path}'."
      )
    return selected_pipeline_file_path
  if not pipeline_file_paths:
    return _GetDefaultPipelineFilePath()
  if len(pipeline_file_paths) > 1:
    raise errors.AmbiguousPipelineError(
        f"Environment '{args.environment}' in '{deployment_file_path}' lists"
        f" {len(pipeline_file_paths)} pipelines; pass `--pipeline=<source>` to"
        " deploy one of them."
    )
  return pipeline_file_paths[0]


def _ResolvePipelineYaml(
    resolved_pipeline: ResolvedPipeline,
    environment_name: str | None,
    external_variables: Mapping[str, Any],
) -> _ResolvedPipelineYaml:
  """Loads the target environment and resolves the pipeline's template tags.

  Args:
    resolved_pipeline: The selected pipeline YAML and `deployment.yaml` path.
    environment_name: The target environment (`--environment` or an environment
      from `deployment.yaml`), or None when omitted.
    external_variables: External substitution variables from
      `CollectExternalVariables`.

  Returns:
    The pipeline YAML with its `{{ }}` tags resolved, the `deployment.yaml`
    environment (None without `deployment.yaml`), and the template variables
    that resolved the tags.

  Raises:
    errors.PipelineLoadError: If a top-level key, `pipelineId` or `runner` is
      templated, a substitution variable or the environment is invalid, or a
      tag cannot be resolved.
  """
  source_description = f"Pipeline '{resolved_pipeline.pipeline_file_path}'"
  _VerifyLiteralTopLevelFields(
      resolved_pipeline.raw_pipeline_yaml, source_description
  )
  substitution_variables = _GetSubstitutionVariables(external_variables)
  environment = None
  if resolved_pipeline.deployment_file_path is not None:
    environment = _GetEnvironmentModelFromDeploymentFile(
        environment_name,
        resolved_pipeline.deployment_file_path,
        external_variables,
    )
  template_variables = _BuildTemplateVariablesMap(
      environment_name, environment, substitution_variables
  )
  return _ResolvedPipelineYaml(
      pipeline_yaml=ResolveTemplateTags(
          resolved_pipeline.raw_pipeline_yaml,
          template_variables,
          source_description,
      ),
      environment=environment,
      template_variables=template_variables,
  )


def _VerifyLiteralTopLevelFields(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> None:
  """Verifies that the top-level keys, `pipelineId` and `runner` are literals.

  `pipelineId` names the deployed pipeline, and `deploy` reads `runner` before
  template resolution to pick the deployment flow. A templated top-level key
  could resolve to either of them.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping, before template resolution.
    source_description: Describes the pipeline YAML for error messages.

  Raises:
    errors.PipelineLoadError: If a top-level key, `pipelineId` or `runner`
      contains a `{{ }}` tag.
  """
  for key in raw_pipeline_yaml:
    if ContainsMaskedTemplateTag(key):
      raise errors.PipelineLoadError(
          f"{source_description}: top-level key"
          f" '{_UnmaskTemplateTags(str(key))}' cannot contain template"
          " variables (`{{ }}`)."
      )
  for field_name in ("pipelineId", "runner"):
    if ContainsMaskedTemplateTag(raw_pipeline_yaml.get(field_name)):
      raise errors.PipelineLoadError(
          f"{source_description}: `{field_name}` cannot contain template"
          " variables (`{{ }}`)."
      )


def ContainsMaskedTemplateTag(value: Any) -> bool:
  """Returns True if any key or string in `value` holds a masked `{{ }}` tag."""
  if isinstance(value, str):
    return any(
        t in value for t in (_OPEN_TAG_MASK, _CLOSE_TAG_MASK, "{{", "}}")
    )
  if isinstance(value, Mapping):
    return any(
        ContainsMaskedTemplateTag(k) or ContainsMaskedTemplateTag(v)
        for k, v in value.items()
    )
  if isinstance(value, list):
    return any(ContainsMaskedTemplateTag(item) for item in value)
  return False


def _UnmaskTemplateTags(value: str) -> str:
  """Restores the `{{` and `}}` that `LoadRawYamlMapping` masked in `value`."""
  return value.replace(_OPEN_TAG_MASK, "{{").replace(_CLOSE_TAG_MASK, "}}")


def _GetSubstitutionVariables(
    external_variables: Mapping[str, Any],
) -> dict[str, _ScalarValue]:
  """Returns the user's substitution variables from `external_variables`.

  Args:
    external_variables: The variables from `CollectExternalVariables`.

  Returns:
    `external_variables` without the Cloud Composer bundle variables.

  Raises:
    errors.PipelineLoadError: If a substitution variable name is not a
      non-empty string, or a value is not a scalar.
  """
  return _GetScalarVariables(
      {
          key: value
          for key, value in external_variables.items()
          if key not in _COMPOSER_BUNDLE_VARIABLES
      },
      _SUBSTITUTION_VARIABLE_LABEL,
  )


def _GetScalarVariables(
    variables: Mapping[Any, Any], source_label: str
) -> dict[str, _ScalarValue]:
  """Returns `variables`, verifying that keys are strings and values scalars.

  Args:
    variables: The variables of one source, keyed by name.
    source_label: Names the source of `variables` in error messages.

  Returns:
    The variables, keyed by name.

  Raises:
    errors.PipelineLoadError: If a key is not a non-empty string (YAML parses
      unquoted keys such as `on`, `yes` or `123` as other types), or a value
      is not a str, int, float or bool.
  """
  scalar_variables: dict[str, _ScalarValue] = {}
  for key, value in variables.items():
    if not isinstance(key, str) or not key.strip():
      raise errors.PipelineLoadError(
          f"{source_label} name '{key}' must be a non-empty string; quote"
          " names that YAML parses as other types, such as `on` or `123`."
      )
    if not isinstance(value, _SCALAR_TYPES):
      raise errors.PipelineLoadError(
          f"{source_label} '{key}' must be a scalar value (str, int, float, or"
          " bool)."
      )
    scalar_variables[key] = value
  return scalar_variables


def _BuildTemplateVariablesMap(
    environment_name: str | None,
    environment: deployment_model.EnvironmentModel | None,
    substitution_variables: Mapping[str, _ScalarValue],
) -> dict[str, _ScalarValue]:
  """Builds the variables that resolve the template tags of `pipeline.yaml`.

  Substitution variables override `deployment.yaml` `variables`. Neither can
  set a built-in variable (`env`, `project`, `region`, `service_account`) to a
  different value; setting the same value is allowed, and the built-in keeps
  its string value.

  Args:
    environment_name: The target environment (`--environment`), or None.
    environment: The `deployment.yaml` environment, or None without one.
    substitution_variables: The validated substitution variables.

  Returns:
    The template variables keyed by name.

  Raises:
    errors.PipelineLoadError: If a `deployment.yaml` variable name is not a
      non-empty string or its value is not a scalar, or a variable sets a
      built-in variable to a different value.
  """
  builtin_variables = _GetBuiltinTemplateVariables(
      environment_name, environment
  )
  deployment_variables = _GetDeploymentVariables(environment)
  # `yaml_processor` resolves `deployment.yaml` with substitutions overriding
  # its `variables`, so only the effective variables can conflict.
  _VerifyNoBuiltinVariableConflict(
      builtin_variables,
      {
          key: value
          for key, value in deployment_variables.items()
          if key not in substitution_variables
      },
      _DEPLOYMENT_VARIABLE_LABEL,
  )
  _VerifyNoBuiltinVariableConflict(
      builtin_variables, substitution_variables, _SUBSTITUTION_VARIABLE_LABEL
  )
  return {**deployment_variables, **substitution_variables, **builtin_variables}


def _GetBuiltinTemplateVariables(
    environment_name: str | None,
    environment: deployment_model.EnvironmentModel | None,
) -> dict[str, str]:
  """Returns the built-in template variables of the target environment.

  `env` is the target environment name. `project`, `region` and
  `service_account` come from the `deployment.yaml` environment, which
  `yaml_processor` validated as non-empty strings.

  Args:
    environment_name: The target environment (`--environment`), or None.
    environment: The `deployment.yaml` environment, or None without one.

  Returns:
    The built-in variables that are set, keyed by name.
  """
  builtin_variables: dict[str, str] = {}
  if environment_name:
    builtin_variables["env"] = environment_name
  if environment is not None:
    builtin_variables["project"] = environment.project
    builtin_variables["region"] = environment.region
    if environment.service_account is not None:
      builtin_variables["service_account"] = environment.service_account
  return builtin_variables


def _GetDeploymentVariables(
    environment: deployment_model.EnvironmentModel | None,
) -> dict[str, _ScalarValue]:
  """Returns the validated `variables` of the `deployment.yaml` environment.

  Args:
    environment: The `deployment.yaml` environment, or None without one.

  Returns:
    The variables keyed by name; empty without `deployment.yaml` or
    `variables`.

  Raises:
    errors.PipelineLoadError: If a variable name is not a non-empty string, or
      a value is not a scalar.
  """
  if environment is None or not environment.variables:
    return {}
  return _GetScalarVariables(environment.variables, _DEPLOYMENT_VARIABLE_LABEL)


def _VerifyNoBuiltinVariableConflict(
    builtin_variables: Mapping[str, str],
    candidate_variables: Mapping[str, _ScalarValue],
    source_label: str,
) -> None:
  """Verifies that no variable sets a built-in variable to a different value.

  Args:
    builtin_variables: The built-in template variables.
    candidate_variables: The variables of another source.
    source_label: Names the source of `candidate_variables` in error messages.

  Raises:
    errors.PipelineLoadError: If a variable sets a built-in variable to a
      different value.
  """
  for key, value in candidate_variables.items():
    builtin_value = builtin_variables.get(key)
    if builtin_value is None:
      continue
    str_value = _ScalarToString(value)
    if str_value != builtin_value:
      raise errors.PipelineLoadError(
          f"{source_label} '{key}' ('{str_value}') conflicts with target"
          f" environment value '{builtin_value}'."
      )


def _ScalarToString(value: _ScalarValue) -> str:
  """Converts a YAML scalar to a string, formatting booleans in lowercase."""
  if isinstance(value, bool):
    return str(value).lower()
  return str(value)


def ResolveTemplateTags(
    value: Any,
    template_variables: Mapping[str, _ScalarValue],
    source_description: str,
) -> Any:
  """Returns `value` with its masked `{{ KEY }}` tags resolved, recursively.

  `value` comes from `LoadRawYamlMapping`, which masks the tags so that YAML
  parses them as plain text. Besides `pipeline.yaml`, this renders the files of
  its data models, such as `spark-pipeline.yml`, with
  `LoadedPipeline.template_variables`.

  Args:
    value: A parsed YAML value: a mapping, list, string or other scalar.
    template_variables: The variables that resolve the tags.
    source_description: Describes the YAML file for error messages.

  Returns:
    A copy of `value` whose strings and mapping keys have their tags resolved;
    other scalars are returned unchanged.

  Raises:
    errors.PipelineLoadError: If a tag cannot be resolved, or two keys of a
      mapping resolve to the same key.
  """
  if isinstance(value, str):
    return _ResolveMaskedTemplateString(
        value, template_variables, source_description
    )
  if isinstance(value, Mapping):
    return _ResolveMaskedTemplateMapping(
        value, template_variables, source_description
    )
  if isinstance(value, list):
    return [
        ResolveTemplateTags(item, template_variables, source_description)
        for item in value
    ]
  return value


def _ResolveMaskedTemplateMapping(
    mapping: Mapping[Any, Any],
    template_variables: Mapping[str, _ScalarValue],
    source_description: str,
) -> dict[Any, Any]:
  """Returns `mapping` with the tags in its keys and values resolved.

  Args:
    mapping: A parsed YAML mapping.
    template_variables: The variables that resolve the tags.
    source_description: Describes the YAML file for error messages.

  Returns:
    The resolved mapping. String keys stay strings, even when a key is a single
    tag whose variable is a number or boolean.

  Raises:
    errors.PipelineLoadError: If a tag cannot be resolved, or two keys resolve
      to the same key.
  """
  resolved_mapping: dict[Any, Any] = {}
  for key, item_value in mapping.items():
    resolved_key = key
    if isinstance(key, str):
      resolved_key = _ScalarToString(
          _ResolveMaskedTemplateString(
              key, template_variables, source_description
          )
      )
    if resolved_key in resolved_mapping:
      raise errors.PipelineLoadError(
          f"Duplicate mapping key '{resolved_key}' after template variable"
          f" resolution in {source_description}."
      )
    resolved_mapping[resolved_key] = ResolveTemplateTags(
        item_value, template_variables, source_description
    )
  return resolved_mapping


def _ResolveMaskedTemplateString(
    value: str,
    template_variables: Mapping[str, _ScalarValue],
    source_description: str,
) -> _ScalarValue:
  """Returns `value` with its masked `{{ KEY }}` tags resolved.

  A value that is exactly one tag resolves to the variable's value and type,
  so `threads: {{ count }}` stays an int. Tags embedded in a longer string are
  replaced by the string form of their values, with booleans in lowercase as
  in YAML (`true`).

  Args:
    value: A string of the parsed YAML, with masked tags.
    template_variables: The variables that resolve the tags.
    source_description: Describes the YAML file for error messages.

  Returns:
    The resolved value.

  Raises:
    errors.PipelineLoadError: If `value` has an unmatched `{{` or `}}`, or a
      tag names an invalid or undefined variable.
  """
  _VerifyNoUnmatchedTemplateDelimiter(value, source_description)
  first_tag = _MASKED_TAG_RE.match(value)
  if first_tag is not None and first_tag.end() == len(value):
    return _LookupTemplateVariable(
        first_tag.group(1), template_variables, source_description
    )
  replacer = functools.partial(
      _ReplaceTemplateTagMatch, template_variables, source_description
  )
  return _MASKED_TAG_RE.sub(replacer, value)


def _VerifyNoUnmatchedTemplateDelimiter(
    value: str, source_description: str
) -> None:
  """Verifies that `value` has no `{{` or `}}` outside of a complete tag.

  `LoadRawYamlMapping` masks every `{{ ... }}` of the raw text, so a literal
  `{{` or `}}` left in `value` is unmatched, even inside a masked tag (e.g.
  `{{ a {{ b }}`). A `{{` and a `}}` of different scalars or comments, e.g.
  `a: "{{ x"  # y }}`, leave a lone mask in each parsed string instead.

  Args:
    value: A string of the parsed YAML, with masked tags.
    source_description: Describes the YAML file for error messages.

  Raises:
    errors.PipelineLoadError: If `value` has an unmatched `{{` or `}}`.
  """
  outside_tags = _MASKED_TAG_RE.sub("", value)
  if (
      "{{" in value
      or "}}" in value
      or _OPEN_TAG_MASK in outside_tags
      or _CLOSE_TAG_MASK in outside_tags
  ):
    raise errors.PipelineLoadError(
        f"Unmatched template tag delimiter in {source_description}:"
        f" '{_UnmaskTemplateTags(value)}'."
    )


def _ReplaceTemplateTagMatch(
    template_variables: Mapping[str, _ScalarValue],
    source_description: str,
    match: re.Match[str],
) -> str:
  """Returns the string value of the matched template variable."""
  return _ScalarToString(
      _LookupTemplateVariable(
          match.group(1), template_variables, source_description
      )
  )


def _LookupTemplateVariable(
    raw_name: str,
    template_variables: Mapping[str, _ScalarValue],
    source_description: str,
) -> _ScalarValue:
  """Returns the value of the template variable that a tag names.

  Args:
    raw_name: The text between the `{{` and `}}` of the tag.
    template_variables: The variables that resolve the tags.
    source_description: Describes the YAML file for error messages.

  Returns:
    The value of the variable.

  Raises:
    errors.PipelineLoadError: If the name does not match `_IDENTIFIER_RE`, is a
      Cloud Composer bundle variable, or names an undefined variable.
  """
  var_name = raw_name.strip()
  if not _IDENTIFIER_RE.fullmatch(var_name):
    raise errors.PipelineLoadError(
        f"Invalid template variable '{{{{ {var_name} }}}}' in"
        f" {source_description}; variable names must match"
        f" `{_IDENTIFIER_RE.pattern}`."
    )
  # `yaml_processor` always sets these for Cloud Composer bundles, so their
  # substitution values are dropped; they are rejected whatever their source.
  if var_name in _COMPOSER_BUNDLE_VARIABLES:
    raise errors.PipelineLoadError(
        f"Template variable '{{{{ {var_name} }}}}' in {source_description} is"
        " only set for Cloud Composer deployments; use a variable with another"
        " name."
    )
  try:
    return template_variables[var_name]
  except KeyError:
    raise errors.PipelineLoadError(
        f"Unresolved template variable '{{{{ {var_name} }}}}' in"
        f" {source_description}; define it in `deployment.yaml` `variables`"
        " or `--substitutions`."
    ) from None


def _GetTypedFieldFromMapping(
    mapping: Mapping[str, Any],
    key: str,
    expected_type: type[Any],
    source_description: str,
    default: Any = None,
) -> Any:
  """Returns `mapping.get(key, default)` checked against `expected_type`."""
  value = mapping.get(key)
  if value is None:
    return default
  if not isinstance(value, expected_type):
    raise errors.PipelineLoadError(
        f"{source_description}: `{key}` must be a {expected_type.__name__}."
    )
  return value


def _GetNonEmptyStringFromMapping(
    mapping: Mapping[str, Any],
    key: str,
    source_description: str,
    default: str | None = None,
) -> str:
  """Returns the non-empty string at `key`, or `default` when it is absent."""
  value = _GetTypedFieldFromMapping(
      mapping, key, str, source_description, default=default
  )
  if not value or not value.strip():
    raise errors.PipelineLoadError(
        f"{source_description} must specify `{key}`."
    )
  return value


def _GetOptionalNonEmptyStringFromMapping(
    mapping: Mapping[str, Any],
    key: str,
    source_description: str,
) -> str | None:
  """Returns the non-empty string at `key`, or None when `key` is absent."""
  if mapping.get(key) is None:
    return None
  return _GetNonEmptyStringFromMapping(mapping, key, source_description)


def _GetRequiredMappingFromMapping(
    mapping: Mapping[str, Any], key: str, source_description: str
) -> Mapping[str, Any]:
  """Returns the mapping at `key`, which must be present and non-null."""
  value = _GetTypedFieldFromMapping(mapping, key, Mapping, source_description)
  if value is None:
    raise errors.PipelineLoadError(f"{source_description} must define `{key}`.")
  return value


def _GetOneofKey(
    mapping: Mapping[str, Any],
    oneof_keys: Sequence[str],
    source_description: str,
) -> str:
  """Returns the one key of `oneof_keys` that `mapping` sets.

  `oneof_keys` are the arms of an API oneof. As for any field, a null value
  leaves its key unset.

  Args:
    mapping: The YAML mapping that sets one arm of the oneof.
    oneof_keys: The keys of the arms of the oneof.
    source_description: Describes `mapping` for error messages.

  Returns:
    The key of `oneof_keys` that `mapping` sets to a non-null value.

  Raises:
    errors.PipelineLoadError: If `mapping` sets none or more than one of
      `oneof_keys`.
  """
  set_keys = [key for key in oneof_keys if mapping.get(key) is not None]
  if len(set_keys) != 1:
    formatted_keys = " or ".join(f"`{key}`" for key in oneof_keys)
    # A oneof can have a single arm, such as the engine of a `pyspark` task.
    quantifier = "exactly one of " if len(oneof_keys) > 1 else ""
    raise errors.PipelineLoadError(
        f"{source_description} must define {quantifier}{formatted_keys}."
    )
  return set_keys[0]


def _GetStringDictFromMapping(
    mapping: Mapping[str, Any], key: str, source_description: str
) -> dict[str, str]:
  """Returns a validated `dict[str, str]` from `mapping[key]`.

  Scalar values are converted with `_ScalarToString`, so unquoted YAML numbers
  arrive already parsed: `1.10` becomes `"1.1"`. Values that must keep their
  spelling (versions, zero-padded IDs) have to be quoted in the YAML.

  Args:
    mapping: The YAML mapping holding `key`.
    key: The key of the string-to-scalar mapping; absent means empty.
    source_description: Describes `mapping` for error messages.

  Returns:
    The mapping with its values converted to strings.

  Raises:
    errors.PipelineLoadError: If `mapping[key]` is not a mapping, a key is not
      a non-empty string, or a value is null or not a scalar.
  """
  raw_dict = _GetTypedFieldFromMapping(
      mapping, key, Mapping, source_description, default={}
  )
  result: dict[str, str] = {}
  for dict_key, dict_value in raw_dict.items():
    if not isinstance(dict_key, str) or not dict_key.strip():
      raise errors.PipelineLoadError(
          f"{source_description}: `{key}` keys must be non-empty strings."
      )
    if dict_value is None:
      raise errors.PipelineLoadError(
          f"{source_description}: `{key}.{dict_key}` must not be empty."
      )
    if not isinstance(dict_value, _SCALAR_TYPES):
      raise errors.PipelineLoadError(
          f"{source_description}: `{key}.{dict_key}` must be a scalar value."
      )
    result[dict_key] = _ScalarToString(dict_value)
  return result


def _VerifyTopLevelPipelineFields(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> None:
  """Verifies the pipeline YAML's top-level keys, `runner` and `description`.

  `deploy` picks this loader from the `runner` of the `deployment.yaml`
  pipelines or of `./pipeline.yaml`, which need not be the file `--pipeline`
  selects. `runner` is therefore checked again here, first, so that a file for
  another runner reports the wrong runner rather than its other keys.
  `description` only documents the pipeline YAML: it is validated, but not
  sent to the Orchestration service.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Raises:
    errors.PipelineLoadError: If the pipeline YAML does not set
      `runner: orchestration_service`, sets an unsupported key, or sets
      `description` to anything but a non-empty string.
  """
  if raw_pipeline_yaml.get("runner") != ORCHESTRATION_SERVICE_RUNNER:
    raise errors.PipelineLoadError(
        f"{source_description} must set"
        f" `runner: {ORCHESTRATION_SERVICE_RUNNER}`."
    )
  _VerifyNoUnsupportedKeys(
      raw_pipeline_yaml, _SUPPORTED_PIPELINE_KEYS, source_description
  )
  _GetOptionalNonEmptyStringFromMapping(
      raw_pipeline_yaml, "description", source_description
  )


def _GetPipelineId(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> str:
  """Returns the validated `pipelineId` of the pipeline YAML.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The pipeline ID.

  Raises:
    errors.PipelineLoadError: If `pipelineId` is missing or does not satisfy
      `_PIPELINE_ID_RULE`.
  """
  pipeline_id = _GetNonEmptyStringFromMapping(
      raw_pipeline_yaml, "pipelineId", source_description
  )
  if not _PIPELINE_ID_RE.fullmatch(pipeline_id):
    raise errors.PipelineLoadError(
        f"{source_description}: `pipelineId` '{pipeline_id}'"
        f" {_PIPELINE_ID_RULE}."
    )
  return pipeline_id


def _GetIntentGoalFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> str | None:
  """Returns `intent.goal` of the YAML, or None when `intent` is unset."""
  intent = _GetTypedFieldFromMapping(
      raw_pipeline_yaml, "intent", Mapping, source_description
  )
  if intent is None:
    return None
  intent_description = f"{source_description} `intent`"
  _VerifyNoUnsupportedKeys(
      intent, _SUPPORTED_INTENT_KEYS, source_description, "intent"
  )
  return _GetNonEmptyStringFromMapping(intent, "goal", intent_description)


def _GetDefaultsFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> Mapping[str, Any]:
  """Returns the validated `defaults` mapping of the pipeline YAML.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The `defaults` mapping, or an empty mapping when it is absent or null.

  Raises:
    errors.PipelineLoadError: If `defaults` is not a mapping or sets a key
      other than `projectId` and `location`.
  """
  defaults = _GetTypedFieldFromMapping(
      raw_pipeline_yaml, "defaults", Mapping, source_description, default={}
  )
  _VerifyNoUnsupportedKeys(
      defaults, _SUPPORTED_DEFAULTS_KEYS, source_description, "defaults"
  )
  return defaults


def _GetOutputArtifactStorageUri(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> str | None:
  """Returns the validated `outputArtifactStorage.gcs.uri` of the pipeline.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The URI as normalized by `_NormalizeGcsUri`, or None when
    `outputArtifactStorage` is absent or null, in which case runs write their
    outputs to the default location next to the uploaded artifacts.

  Raises:
    errors.PipelineLoadError: If `outputArtifactStorage` or its `gcs` is not a
      mapping or has unsupported keys, `gcs.uri` is missing, or the URI is
      invalid.
  """
  storage = _GetTypedFieldFromMapping(
      raw_pipeline_yaml, "outputArtifactStorage", Mapping, source_description
  )
  if storage is None:
    return None
  _VerifyNoUnsupportedKeys(
      storage,
      _SUPPORTED_OUTPUT_ARTIFACT_STORAGE_KEYS,
      source_description,
      "outputArtifactStorage",
  )
  gcs_storage = _GetRequiredMappingFromMapping(
      storage, "gcs", f"{source_description} `outputArtifactStorage`"
  )
  _VerifyNoUnsupportedKeys(
      gcs_storage,
      _SUPPORTED_GCS_STORAGE_KEYS,
      source_description,
      "outputArtifactStorage.gcs",
  )
  raw_uri = _GetNonEmptyStringFromMapping(
      gcs_storage, "uri", f"{source_description} `outputArtifactStorage.gcs`"
  )
  return _NormalizeGcsUri(
      raw_uri, f"{source_description} `outputArtifactStorage.gcs.uri`"
  )


def _NormalizeGcsUri(raw_uri: str, field_description: str) -> str:
  """Returns `raw_uri` validated as a `gs://<bucket>[/<path>]` URI.

  Args:
    raw_uri: The URI from the pipeline YAML.
    field_description: Describes the field holding `raw_uri` for error
      messages.

  Returns:
    The URI without outer whitespace or trailing slashes.

  Raises:
    errors.PipelineLoadError: If the URI does not start with `gs://`, has an
      empty path segment or one with whitespace, or names an invalid bucket.
  """
  uri = raw_uri.strip().rstrip("/")
  error_message = (
      f"{field_description} '{raw_uri}' must be a valid"
      " `gs://<bucket>[/<path>]` Cloud Storage URI"
  )
  uri_match = _GCS_URI_RE.fullmatch(uri)
  if uri_match is None:
    raise errors.PipelineLoadError(f"{error_message}.")
  try:
    storage_util.ValidateBucketUrl(uri_match.group("bucket"))
  except storage_util.InvalidNameError as e:
    raise errors.PipelineLoadError(f"{error_message}: {e}") from e
  return uri


def _GetTriggersFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> tuple[PipelineTrigger, ...]:
  """Parses and validates the `triggers` of the pipeline YAML.

  Each entry mirrors the API's `PipelineTrigger`. The Orchestration service
  validates what follows its own rules: the cron syntax, the time zone names,
  the number of event sources and triggers, and that no two triggers are the
  same.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The triggers in `triggers` order; empty when `triggers` is absent or null.

  Raises:
    errors.PipelineLoadError: If `triggers` is not a list, or one of its
      entries is invalid.
  """
  raw_triggers = _GetMappingListFromMapping(
      raw_pipeline_yaml, _TRIGGERS_KEY, _TRIGGERS_KEY, source_description
  )
  return tuple(
      _GetPipelineTrigger(
          raw_trigger, f"{_TRIGGERS_KEY}[{index}]", source_description
      )
      for index, raw_trigger in enumerate(raw_triggers)
  )


def _GetMappingListFromMapping(
    mapping: Mapping[str, Any],
    key: str,
    field_path: str,
    source_description: str,
) -> list[Mapping[str, Any]]:
  """Returns the list of mappings at `key`.

  Args:
    mapping: The YAML mapping holding `key`.
    key: The key of the list.
    field_path: Path of the list in the pipeline YAML, e.g.
      `triggers[0].inlineTrigger.eventSources`, for error messages.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The list; empty when `key` is absent or null.

  Raises:
    errors.PipelineLoadError: If the value at `key` is not a list, or one of
      its entries is not a mapping.
  """
  entries = mapping.get(key)
  if entries is None:
    return []
  if not isinstance(entries, list):
    raise errors.PipelineLoadError(
        f"{source_description}: `{field_path}` must be a list."
    )
  for index, entry in enumerate(entries):
    if not isinstance(entry, Mapping):
      raise errors.PipelineLoadError(
          f"{source_description}: `{field_path}[{index}]` must be a mapping."
      )
  return entries


def _GetPipelineTrigger(
    raw_trigger: Mapping[str, Any], trigger_path: str, source_description: str
) -> PipelineTrigger:
  """Parses and validates a `triggers` entry.

  Args:
    raw_trigger: The `triggers` entry, a `PipelineTrigger`.
    trigger_path: Path of the entry in the pipeline YAML, e.g. `triggers[0]`.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The validated trigger.

  Raises:
    errors.PipelineLoadError: If the entry or its `inlineTrigger` sets an
      unsupported key, `inlineTrigger` is missing or not a mapping, or one of
      their fields is invalid.
  """
  _VerifyNoUnsupportedKeys(
      raw_trigger, _SUPPORTED_TRIGGER_KEYS, source_description, trigger_path
  )
  trigger_description = f"{source_description} `{trigger_path}`"
  inline_trigger = _GetRequiredMappingFromMapping(
      raw_trigger, "inlineTrigger", trigger_description
  )
  inline_trigger_path = f"{trigger_path}.inlineTrigger"
  _VerifyNoUnsupportedKeys(
      inline_trigger,
      _SUPPORTED_INLINE_TRIGGER_KEYS,
      source_description,
      inline_trigger_path,
  )
  inline_trigger_description = f"{source_description} `{inline_trigger_path}`"
  return PipelineTrigger(
      cron_sources=_GetCronSources(
          inline_trigger, inline_trigger_path, source_description
      ),
      start_time=_GetOptionalTimestampFromMapping(
          inline_trigger, "startTime", inline_trigger_description
      ),
      end_time=_GetOptionalTimestampFromMapping(
          inline_trigger, "endTime", inline_trigger_description
      ),
      activation_mode=_GetTriggerActivationMode(
          raw_trigger, trigger_description
      ),
  )


def _GetCronSources(
    inline_trigger: Mapping[str, Any],
    inline_trigger_path: str,
    source_description: str,
) -> tuple[CronSource, ...]:
  """Returns the validated `eventSources` of a trigger's `inlineTrigger`.

  Args:
    inline_trigger: The `inlineTrigger` mapping, a `TriggerSpec`.
    inline_trigger_path: Path of `inline_trigger` in the pipeline YAML, e.g.
      `triggers[0].inlineTrigger`.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The `cron` of each event source, in `eventSources` order.

  Raises:
    errors.PipelineLoadError: If `eventSources` is missing, empty or not a
      list, or one of its entries is invalid.
  """
  event_sources_path = f"{inline_trigger_path}.eventSources"
  raw_event_sources = _GetMappingListFromMapping(
      inline_trigger, "eventSources", event_sources_path, source_description
  )
  if not raw_event_sources:
    raise errors.PipelineLoadError(
        f"{source_description} `{inline_trigger_path}` must define"
        " `eventSources` with at least one entry."
    )
  return tuple(
      _GetCronSource(
          raw_event_source,
          f"{event_sources_path}[{index}]",
          source_description,
      )
      for index, raw_event_source in enumerate(raw_event_sources)
  )


def _GetCronSource(
    raw_event_source: Mapping[str, Any],
    event_source_path: str,
    source_description: str,
) -> CronSource:
  """Returns the validated `cron` of an `eventSources` entry.

  Args:
    raw_event_source: The `eventSources` entry, an `EventSource`.
    event_source_path: Path of the entry in the pipeline YAML, e.g.
      `triggers[0].inlineTrigger.eventSources[0]`.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The cron schedule of the entry.

  Raises:
    errors.PipelineLoadError: If the entry or its `cron` sets an unsupported
      key, `cron` is missing or not a mapping, `schedule` is not a non-empty
      string, or `timeZone` is set to anything but a non-empty string.
  """
  _VerifyNoUnsupportedKeys(
      raw_event_source,
      _SUPPORTED_EVENT_SOURCE_KEYS,
      source_description,
      event_source_path,
  )
  cron = _GetRequiredMappingFromMapping(
      raw_event_source, "cron", f"{source_description} `{event_source_path}`"
  )
  return _ParseCronSourceMapping(
      cron, f"{event_source_path}.cron", source_description
  )


def _ParseCronSourceMapping(
    raw_cron: Mapping[str, Any], cron_path: str, source_description: str
) -> CronSource:
  """Parses and validates a `CronSource` mapping (`schedule` and `timeZone`)."""
  _VerifyNoUnsupportedKeys(
      raw_cron, _SUPPORTED_CRON_SOURCE_KEYS, source_description, cron_path
  )
  cron_description = f"{source_description} `{cron_path}`"
  return CronSource(
      schedule=_GetNonEmptyStringFromMapping(
          raw_cron, "schedule", cron_description
      ),
      time_zone=_GetOptionalNonEmptyStringFromMapping(
          raw_cron, "timeZone", cron_description
      ),
  )


def _GetSlaConfigsFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> tuple[SlaConfig, ...]:
  """Parses and validates the `slaConfigs` entries of the pipeline YAML."""
  raw_sla_configs = _GetMappingListFromMapping(
      raw_pipeline_yaml, _SLA_CONFIGS_KEY, _SLA_CONFIGS_KEY, source_description
  )
  if len(raw_sla_configs) > _MAX_SLA_CONFIGS:
    raise errors.PipelineLoadError(
        f"{source_description}: `{_SLA_CONFIGS_KEY}` may contain at most"
        f" {_MAX_SLA_CONFIGS} entries (got {len(raw_sla_configs)})."
    )
  sla_configs: list[SlaConfig] = []
  seen_keys: set[tuple[tuple[str, str], frozenset[str]]] = set()
  for index, raw_sla_config in enumerate(raw_sla_configs):
    sla_config_path = f"{_SLA_CONFIGS_KEY}[{index}]"
    sla_config = _GetSlaConfig(
        raw_sla_config, sla_config_path, source_description
    )
    key = _SlaConfigKey(sla_config)
    if key in seen_keys:
      raise errors.PipelineLoadError(
          f"{source_description}: duplicate SLA configuration at"
          f" `{sla_config_path}`."
      )
    seen_keys.add(key)
    sla_configs.append(sla_config)
  return tuple(sla_configs)


def _GetSlaConfig(
    raw_sla_config: Mapping[str, Any],
    sla_config_path: str,
    source_description: str,
) -> SlaConfig:
  """Parses and validates a single `slaConfigs` entry."""
  _VerifyNoUnsupportedKeys(
      raw_sla_config,
      _SUPPORTED_SLA_CONFIG_KEYS,
      source_description,
      sla_config_path,
  )
  completion_deadline = _GetRequiredMappingFromMapping(
      raw_sla_config,
      "completionDeadline",
      f"{source_description} `{sla_config_path}`",
  )
  return SlaConfig(
      completion_deadline=_ParseCronSourceMapping(
          completion_deadline,
          f"{sla_config_path}.completionDeadline",
          source_description,
      ),
      targets=_GetSlaTargets(
          raw_sla_config, sla_config_path, source_description
      ),
  )


def _GetSlaTargets(
    raw_sla_config: Mapping[str, Any],
    sla_config_path: str,
    source_description: str,
) -> tuple[SlaTarget, ...]:
  """Parses and validates the `targets` list of an `slaConfigs` entry."""
  targets_path = f"{sla_config_path}.targets"
  raw_targets = _GetMappingListFromMapping(
      raw_sla_config, "targets", targets_path, source_description
  )
  if not raw_targets:
    raise errors.PipelineLoadError(
        f"{source_description} `{sla_config_path}` must define `targets` with"
        " at least one entry."
    )
  if len(raw_targets) > _MAX_SLA_TARGETS:
    raise errors.PipelineLoadError(
        f"{source_description}: `{targets_path}` may contain at most"
        f" {_MAX_SLA_TARGETS} entries (got {len(raw_targets)})."
    )
  targets: list[SlaTarget] = []
  seen_agents: set[str] = set()
  for index, raw_target in enumerate(raw_targets):
    target_path = f"{targets_path}[{index}]"
    target = _GetSlaTarget(raw_target, target_path, source_description)
    if target.data_agent in seen_agents:
      raise errors.PipelineLoadError(
          f"{source_description}: duplicate SLA target '{target.data_agent}'"
          f" at `{target_path}`."
      )
    seen_agents.add(target.data_agent)
    targets.append(target)
  return tuple(targets)


def _GetSlaTarget(
    raw_target: Mapping[str, Any], target_path: str, source_description: str
) -> SlaTarget:
  """Parses and validates a single `targets` entry."""
  _VerifyNoUnsupportedKeys(
      raw_target, _SUPPORTED_SLA_TARGET_KEYS, source_description, target_path
  )
  target_description = f"{source_description} `{target_path}`"
  data_agent = _GetNonEmptyStringFromMapping(
      raw_target, "dataAgent", target_description
  )
  if not _DATA_AGENT_NAME_RE.fullmatch(data_agent):
    raise errors.PipelineLoadError(
        f"{target_description}: `dataAgent` '{data_agent}' must match"
        " `projects/<project>/locations/<location>/dataAgents/<data_agent>`."
    )
  return SlaTarget(data_agent=data_agent)


def _SlaConfigKey(
    sla_config: SlaConfig,
) -> tuple[tuple[str, str], frozenset[str]]:
  """Returns a normalized deduplication key for `sla_config`."""
  normalized_schedule = " ".join(
      sla_config.completion_deadline.schedule.split()
  )
  normalized_tz = sla_config.completion_deadline.time_zone or "UTC"
  return (
      (normalized_schedule, normalized_tz),
      frozenset(target.data_agent for target in sla_config.targets),
  )


def _GetTriggerActivationMode(
    raw_trigger: Mapping[str, Any], trigger_description: str
) -> str | None:
  """Returns the validated `activationMode` of a `triggers` entry.

  Args:
    raw_trigger: The `triggers` entry.
    trigger_description: Describes the entry for error messages.

  Returns:
    `ACTIVE` or `SUSPENDED`, or None when `activationMode` is absent or null.

  Raises:
    errors.PipelineLoadError: If `activationMode` is set to any other value.
  """
  activation_mode = raw_trigger.get("activationMode")
  if activation_mode is None or activation_mode in _TRIGGER_ACTIVATION_MODES:
    return activation_mode
  raise errors.PipelineLoadError(
      f"{trigger_description}: `activationMode` must be one of"
      f" {_FormatKeys(_TRIGGER_ACTIVATION_MODES)} (got '{activation_mode}')."
  )


def _GetOptionalTimestampFromMapping(
    mapping: Mapping[str, Any], key: str, source_description: str
) -> str | None:
  """Returns the timestamp at `key` in UTC, formatted like the API's.

  Args:
    mapping: The YAML mapping holding `key`.
    key: The key of the timestamp.
    source_description: Describes `mapping` for error messages.

  Returns:
    The timestamp as normalized by `_NormalizeTimestamp`, or None when `key` is
    absent or null.

  Raises:
    errors.PipelineLoadError: If the value is not a valid timestamp with a time
      zone offset.
  """
  value = mapping.get(key)
  if value is None:
    return None
  timestamp = _NormalizeTimestamp(value)
  if timestamp is None:
    raise errors.PipelineLoadError(
        f"{source_description}: `{key}` must be an RFC 3339 timestamp with a"
        f" time zone offset, e.g. '{_TIMESTAMP_EXAMPLE}' (got '{value}')."
    )
  return timestamp


def _NormalizeTimestamp(value: Any) -> str | None:
  """Returns a timestamp of the pipeline YAML in UTC, formatted like the API's.

  The Orchestration service returns `google.protobuf.Timestamp` fields in this
  form, which lets `deploy` compare the triggers of the pipeline YAML with the
  deployed ones.

  Args:
    value: The timestamp, as accepted by `_ParseTimestamp`.

  Returns:
    The time in UTC with 0, 3, 6 or 9 fractional digits and a `Z` suffix, e.g.
    `2026-12-01T04:00:00.500Z`; or None if `value` is not a valid timestamp,
    or is out of range in UTC.
  """
  parsed_timestamp = _ParseTimestamp(value)
  if parsed_timestamp is None:
    return None
  local_time, nanos = parsed_timestamp
  try:
    utc_time = local_time.astimezone(datetime.timezone.utc)
  except OverflowError:
    return None
  seconds = utc_time.replace(tzinfo=None).isoformat()
  fraction = f"{nanos:09d}"
  while fraction.endswith("000"):
    fraction = fraction[:-3]
  return f"{seconds}.{fraction}Z" if fraction else f"{seconds}Z"


def _ParseTimestamp(value: Any) -> tuple[datetime.datetime, int] | None:
  """Parses a timestamp of the pipeline YAML.

  Args:
    value: An RFC 3339 string with a time zone offset, or a `datetime` that
      YAML parsed from an unquoted timestamp, which is in UTC when it has no
      offset.

  Returns:
    `(time, nanos)`: the time as an aware `datetime` without fractional
    seconds, and the fractional seconds in nanoseconds; or None if `value` is
    neither such a string nor a `datetime`, or names an invalid time, such as
    month 13.
  """
  if isinstance(value, datetime.datetime):
    if value.tzinfo is None:
      value = value.replace(tzinfo=datetime.timezone.utc)
    return value.replace(microsecond=0), value.microsecond * 1000
  timestamp_match = (
      _TIMESTAMP_RE.fullmatch(value.strip()) if isinstance(value, str) else None
  )
  if timestamp_match is None:
    return None
  try:
    local_time = datetime.datetime.strptime(
        timestamp_match.group("date_time").upper(), "%Y-%m-%dT%H:%M:%S"
    )
  except ValueError:
    return None
  offset = datetime.timedelta(
      hours=int(timestamp_match.group("offset_hours") or 0),
      minutes=int(timestamp_match.group("offset_minutes") or 0),
  )
  if timestamp_match.group("offset_sign") == "-":
    offset = -offset
  nanos = int((timestamp_match.group("fraction") or "").ljust(9, "0"))
  return local_time.replace(tzinfo=datetime.timezone(offset)), nanos


def _VerifyNoUnsupportedKeys(
    mapping: Mapping[Any, Any],
    supported_keys: Sequence[str],
    source_description: str,
    field_name: str | None = None,
) -> None:
  """Verifies that `mapping` sets no key outside `supported_keys`.

  Args:
    mapping: The YAML mapping to check: the pipeline YAML, a data model entry,
      or a field of one of them at `field_name`. Keys need not be strings (YAML
      parses an unquoted `on:` as the boolean `True`).
    supported_keys: The keys that `runner: orchestration_service` supports in
      `mapping`.
    source_description: Description of the owner of `mapping` for error
      messages.
    field_name: Path of `mapping` in its owner, or None if `mapping` is the
      owner itself.

  Raises:
    errors.PipelineLoadError: If `mapping` sets any other key.
  """
  unsupported_keys = [key for key in mapping if key not in supported_keys]
  if unsupported_keys:
    location = f" in `{field_name}`" if field_name else ""
    raise errors.PipelineLoadError(
        f"{source_description} specifies {_FormatKeys(unsupported_keys)}"
        f"{location}, which is not supported for"
        f" `runner: {ORCHESTRATION_SERVICE_RUNNER}` yet; supported keys:"
        f" {_FormatKeys(supported_keys) or 'none'}."
    )


def _FormatKeys(keys: Sequence[Any]) -> str:
  """Formats `keys` as a comma-separated list of code spans."""
  return ", ".join(f"`{key}`" for key in keys)


def _GetDbtProjectDirectory(
    dbt_config: Mapping[str, Any],
    base_directory: pathlib.Path,
    source_description: str,
) -> pathlib.Path:
  """Returns the validated dbt project directory resolved against base_directory."""
  project_directory = base_directory / _GetNonEmptyStringFromMapping(
      dbt_config, "sourcePath", f"{source_description} `dbt`"
  )
  _VerifyPathDoesNotTraverseOutsideBase(
      project_directory, base_directory, "sourcePath", source_description
  )
  if not project_directory.is_dir():
    raise errors.PipelineLoadError(
        f"{source_description}: dbt project directory '{project_directory}'"
        " does not exist."
    )
  return project_directory


def _GetPipelineSpecFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any],
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> tuple[PipelineTaskSpec | None, tuple[DataModelSpec, ...]]:
  """Parses and validates the task or the data models that `spec` defines.

  `spec` mirrors the API's `PipelineSpec`, whose `pipeline_type` oneof sets
  exactly one of `dataPipeline` or `task`.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    base_directory: Directory of the pipeline YAML; relative paths in it are
      resolved against this directory.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    `(task, data_models)`: `task` is None for a data pipeline, and
    `data_models` is empty for a task pipeline.

  Raises:
    errors.PipelineLoadError: If `spec` is missing or invalid, does not set
      exactly one of `dataPipeline` or `task`, or the one it sets is invalid.
  """
  spec = _GetSpecFromPipelineYaml(raw_pipeline_yaml)
  pipeline_type = _GetOneofKey(
      spec, _PIPELINE_TYPE_KEYS, f"Pipeline YAML `{_SPEC_KEY}`"
  )
  if pipeline_type == _TASK_KEY:
    return _GetTaskFromSpec(spec, base_directory, project, location), ()
  data_models = _GetDataModelsFromSpec(spec, base_directory, project, location)
  return None, data_models


def _GetSpecFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any],
) -> Mapping[str, Any]:
  """Returns the validated `spec` mapping of the pipeline YAML.

  `spec.sourceDirectory` is rejected with its own error: deploy sets it for a
  task pipeline, to the Cloud Storage directory that it uploads the task's
  files to.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.

  Returns:
    The `spec` mapping, which sets only supported keys.

  Raises:
    errors.PipelineLoadError: If `spec` is missing, is not a mapping, or sets
      `sourceDirectory` or another unsupported key.
  """
  if _SPEC_KEY not in raw_pipeline_yaml:
    raise errors.PipelineLoadError(
        f"Pipeline YAML must define `{_DATA_MODELS_PATH}` or `{_TASK_PATH}`."
    )
  spec = _GetRequiredMappingFromMapping(
      raw_pipeline_yaml, _SPEC_KEY, "Pipeline YAML"
  )
  if _SOURCE_DIRECTORY_KEY in spec:
    raise errors.PipelineLoadError(
        f"Pipeline YAML must not set `{_SPEC_KEY}.{_SOURCE_DIRECTORY_KEY}`:"
        " deploy sets it for a task pipeline, to the Cloud Storage directory"
        " that it uploads the task's files to."
    )
  _VerifyNoUnsupportedKeys(
      spec, _SUPPORTED_SPEC_KEYS, "Pipeline YAML", _SPEC_KEY
  )
  return spec


def _GetRawDataModelsFromSpec(spec: Mapping[str, Any]) -> Any:
  """Returns the unvalidated `spec.dataPipeline.dataModels` value.

  Walks `dataPipeline` (the API's `PipelineSpec.data_pipeline`) of a `spec`
  that sets it.

  Args:
    spec: The validated `spec` mapping of the pipeline YAML.

  Returns:
    The `dataModels` value, or None when `dataPipeline` does not define it.

  Raises:
    errors.PipelineLoadError: If `spec.dataPipeline` is not a mapping or has
      unsupported keys.
  """
  spec_description = f"Pipeline YAML `{_SPEC_KEY}`"
  data_pipeline = _GetRequiredMappingFromMapping(
      spec, _DATA_PIPELINE_KEY, spec_description
  )
  _VerifyNoUnsupportedKeys(
      data_pipeline,
      _SUPPORTED_DATA_PIPELINE_KEYS,
      "Pipeline YAML",
      f"{_SPEC_KEY}.{_DATA_PIPELINE_KEY}",
  )
  return data_pipeline.get(_DATA_MODELS_KEY)


def _GetDataModelsFromSpec(
    spec: Mapping[str, Any],
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> tuple[DataModelSpec, ...]:
  """Parses and validates `spec.dataPipeline.dataModels`.

  Each entry has an `id`, unique within the pipeline, and exactly one of `sdp`
  or `dbt`, holding the configuration of that kind of data model (the API's
  `DataModel`). Any number of dbt and SDP data models is supported in
  declaration order, provided each SDP data model resolves to a distinct
  `specPath`.

  Args:
    spec: The validated `spec` mapping of the pipeline YAML.
    base_directory: Directory of the pipeline YAML; relative paths in it are
      resolved against this directory.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    Validated data models in their `dataModels` declaration order.

  Raises:
    errors.PipelineLoadError: If `spec.dataPipeline.dataModels` or one of its
      entries is invalid, or if two SDP entries resolve to the same `specPath`.
  """
  validated_entries = _GetValidatedDataModelEntries(
      _GetDataModelEntriesFromSpec(spec)
  )
  return _ParseDataModelsInOrder(
      validated_entries, base_directory, project, location
  )


def _GetDataModelEntriesFromSpec(
    spec: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
  """Returns the entries of `spec.dataPipeline.dataModels`.

  Args:
    spec: The validated `spec` mapping of the pipeline YAML.

  Returns:
    The non-empty list of `dataModels` mappings.

  Raises:
    errors.PipelineLoadError: If `spec.dataPipeline` is invalid, `dataModels`
      is missing, empty or not a list, or one of its entries is not a mapping.
  """
  raw_data_models = _GetRawDataModelsFromSpec(spec)
  if raw_data_models is not None and not isinstance(raw_data_models, list):
    raise errors.PipelineLoadError(
        f"Pipeline YAML `{_DATA_MODELS_PATH}` must be a list."
    )
  if not raw_data_models:
    raise errors.PipelineLoadError(
        f"Pipeline YAML must define `{_DATA_MODELS_PATH}` with at least one"
        " entry."
    )
  if not all(isinstance(entry, Mapping) for entry in raw_data_models):
    raise errors.PipelineLoadError(
        f"Every entry in `{_DATA_MODELS_KEY}` must be a mapping."
    )
  return raw_data_models


def _GetValidatedDataModelEntries(
    entries: Sequence[Mapping[str, Any]],
) -> list[tuple[str, str, Mapping[str, Any]]]:
  """Returns validated `(id, type, config)` tuples for `dataModels` entries.

  Args:
    entries: The `dataModels` mappings.

  Returns:
    `(model_id, model_type, config)` tuples in `dataModels` declaration order,
    where `model_type` is `SDP_MODEL_TYPE` or `DBT_MODEL_TYPE` and `config` is
    the entry's `sdp` or `dbt` mapping.

  Raises:
    errors.PipelineLoadError: If an entry has an invalid or duplicate `id`,
      sets an unsupported key, or does not set exactly one of `sdp` and `dbt`.
  """
  validated_entries: list[tuple[str, str, Mapping[str, Any]]] = []
  seen_ids: set[str] = set()
  for entry in entries:
    model_id = _GetDataModelId(entry)
    source_description = f"Data model '{model_id}'"
    _VerifyNoUnsupportedKeys(
        entry, _SUPPORTED_DATA_MODEL_KEYS, source_description
    )
    if model_id in seen_ids:
      raise errors.PipelineLoadError(
          f"Duplicate data model ID '{model_id}' in `{_DATA_MODELS_PATH}`."
      )
    seen_ids.add(model_id)
    model_type = _GetDataModelType(entry, source_description)
    validated_entries.append((model_id, model_type, entry[model_type]))
  return validated_entries


def _ParseDataModelsInOrder(
    validated_entries: Sequence[tuple[str, str, Mapping[str, Any]]],
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> tuple[DataModelSpec, ...]:
  """Parses validated `dataModels` entries in declaration order.

  Args:
    validated_entries: `(model_id, model_type, config)` tuples in declaration
      order.
    base_directory: Directory of the pipeline YAML.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    `DataModelSpec` instances in `dataModels` declaration order.

  Raises:
    errors.PipelineLoadError: If a model config is invalid or two SDP entries
      resolve to the same `specPath`.
  """
  models: list[DataModelSpec] = []
  seen_sdp_spec_files: dict[tuple[int, int] | str, str] = {}
  for model_id, model_type, model_config in validated_entries:
    if model_type == DBT_MODEL_TYPE:
      models.append(
          _GetDbtModelSpecFromDbtConfig(model_id, model_config, base_directory)
      )
    else:
      sdp_model = _GetSdpModelSpecFromSdpConfig(
          model_id, model_config, base_directory, project, location
      )
      spec_file_key = _GetSdpSpecFileKey(sdp_model)
      first_model_id = seen_sdp_spec_files.get(spec_file_key)
      if first_model_id is not None:
        raise errors.PipelineLoadError(
            f"SDP dataModels '{first_model_id}' and '{sdp_model.id}' resolve to"
            f" the same specPath '{sdp_model.spec_path}'. Each SDP dataModel"
            " must use a distinct spec file."
        )
      seen_sdp_spec_files[spec_file_key] = sdp_model.id
      models.append(sdp_model)
  return tuple(models)


def _GetSdpSpecFileKey(sdp_model: SdpModelSpec) -> tuple[int, int] | str:
  """Returns a key that identifies the file at `sdp_model.spec_path`.

  Keys on `(st_dev, st_ino)` rather than the lexical `spec_path` so that
  symlinked parent directories and case-aliased paths on case-insensitive
  filesystems map to the same key. Filesystems such as FAT32, exFAT and some
  network mounts report `st_ino` as 0 for every file, so those fall back to the
  case-normalized real path.

  Args:
    sdp_model: The SDP data model whose spec file to identify.

  Returns:
    `(st_dev, st_ino)` of the spec file, or its case-normalized real path when
    the filesystem does not report inode numbers.

  Raises:
    errors.PipelineLoadError: If the spec file cannot be read.
  """
  try:
    spec_stat = sdp_model.spec_path.stat()
  except OSError as e:
    raise errors.PipelineLoadError(
        f"Data model '{sdp_model.id}': failed to read `specPath`"
        f" '{sdp_model.spec_path}': {e}"
    ) from e
  if spec_stat.st_ino:
    return (spec_stat.st_dev, spec_stat.st_ino)
  return os.path.normcase(os.path.realpath(sdp_model.spec_path))


def _GetDataModelId(entry: Mapping[str, Any]) -> str:
  """Returns the validated `id` of a `dataModels` entry.

  Args:
    entry: One `dataModels` mapping.

  Returns:
    The data model ID.

  Raises:
    errors.PipelineLoadError: If `id` is missing or does not satisfy
      `_MODEL_ID_RULE`.
  """
  model_id = _GetNonEmptyStringFromMapping(
      entry, "id", f"A `{_DATA_MODELS_KEY}` entry"
  )
  if not _MODEL_ID_RE.fullmatch(model_id):
    raise errors.PipelineLoadError(
        f"Data model id '{model_id}' {_MODEL_ID_RULE}."
    )
  return model_id


def _GetDataModelType(entry: Mapping[str, Any], source_description: str) -> str:
  """Returns the kind of a `dataModels` entry: the one of `sdp`/`dbt` it sets.

  Args:
    entry: One `dataModels` mapping.
    source_description: Describes the entry for error messages.

  Returns:
    `SDP_MODEL_TYPE` or `DBT_MODEL_TYPE`.

  Raises:
    errors.PipelineLoadError: If the entry sets neither or both of `sdp` and
      `dbt`, or the one it sets is not a mapping.
  """
  model_type = _GetOneofKey(
      entry, (SDP_MODEL_TYPE, DBT_MODEL_TYPE), source_description
  )
  if not isinstance(entry[model_type], Mapping):
    raise errors.PipelineLoadError(
        f"{source_description}: `{model_type}` must be a Mapping."
    )
  return model_type


def _GetDbtModelSpecFromDbtConfig(
    model_id: str,
    dbt_config: Mapping[str, Any],
    base_directory: pathlib.Path,
) -> DbtModelSpec:
  """Parses and validates the `dbt` mapping of a `dataModels` entry.

  Args:
    model_id: The validated `id` of the data model.
    dbt_config: The entry's `dbt` mapping.
    base_directory: Directory of the pipeline YAML, against which `sourcePath`
      is resolved.

  Returns:
    The dbt data model with ID `model_id`.

  Raises:
    errors.PipelineLoadError: If `dbt_config` sets an unsupported key, or its
      `sourcePath`, `managedRuntime` or `targetConfig` is invalid.
  """
  source_description = f"Data model '{model_id}'"
  _VerifyNoUnsupportedKeys(
      dbt_config, _SUPPORTED_DBT_KEYS, source_description, DBT_MODEL_TYPE
  )
  return DbtModelSpec(
      id=model_id,
      project_directory=_GetDbtProjectDirectory(
          dbt_config, base_directory, source_description
      ),
      dbt_version=_GetDbtVersionFromConfig(dbt_config, source_description),
      profile_config=dict(
          _GetTypedFieldFromMapping(
              dbt_config,
              "targetConfig",
              Mapping,
              f"{source_description} `dbt`",
              default={},
          )
      ),
  )


def _GetDbtVersionFromConfig(
    dbt_config: Mapping[str, Any], source_description: str
) -> str:
  """Returns the validated `managedRuntime.dbtVersion` of a dbt data model.

  Args:
    dbt_config: The `dbt` mapping of a `dataModels` entry.
    source_description: Describes the data model for error messages.

  Returns:
    The version of the Google-managed dbt runtime, e.g. `1.9`.

  Raises:
    errors.PipelineLoadError: If `managedRuntime` is missing, is not a mapping
      or sets an unsupported key, or `dbtVersion` is not a non-empty string.
  """
  managed_runtime = _GetRequiredMappingFromMapping(
      dbt_config, "managedRuntime", f"{source_description} `dbt`"
  )
  _VerifyNoUnsupportedKeys(
      managed_runtime,
      _SUPPORTED_MANAGED_RUNTIME_KEYS,
      source_description,
      "dbt.managedRuntime",
  )
  # Must be quoted in YAML: `dbtVersion: 1.10` would parse as the float 1.1.
  return _GetNonEmptyStringFromMapping(
      managed_runtime,
      "dbtVersion",
      f"{source_description} `dbt.managedRuntime`",
  )


def _GetSdpModelSpecFromSdpConfig(
    model_id: str,
    sdp_config: Mapping[str, Any],
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> SdpModelSpec:
  """Parses and validates the `sdp` mapping of a `dataModels` entry."""
  source_description = f"Data model '{model_id}'"
  _VerifyNoUnsupportedKeys(
      sdp_config, _SUPPORTED_SDP_KEYS, source_description, SDP_MODEL_TYPE
  )
  spec_path = _ResolveSdpSpecPath(
      sdp_config, base_directory, source_description
  )
  python_environment = _GetSdpPythonEnvironment(
      sdp_config, base_directory, source_description
  )
  return SdpModelSpec(
      id=model_id,
      project_directory=spec_path.parent,
      spec_path=spec_path,
      execution_config=_GetSdpExecutionConfigFromSdpConfig(
          sdp_config,
          source_description,
          project,
          location,
          has_python_environment=python_environment is not None,
      ),
      python_environment=python_environment,
  )


def _GetSdpPythonEnvironment(
    sdp_config: Mapping[str, Any],
    base_directory: pathlib.Path,
    source_description: str,
) -> SdpPythonEnvironment | None:
  """Parses and validates `pythonEnvironment` of an SDP data model.

  Args:
    sdp_config: The `sdp` mapping of a `dataModels` entry.
    base_directory: Directory of the pipeline YAML, against which
      `requirementsPath` is resolved.
    source_description: Describes the data model for error messages.

  Returns:
    The validated `SdpPythonEnvironment`, or None when `pythonEnvironment` is
    absent or null.

  Raises:
    errors.PipelineLoadError: If `pythonEnvironment` is not a mapping, sets an
      unsupported key, does not specify exactly one of `requirementsPath` or
      `requirements`, or has an invalid `requirementsPath` or `requirements`.
  """
  raw_environment = _GetTypedFieldFromMapping(
      sdp_config, "pythonEnvironment", Mapping, source_description
  )
  if raw_environment is None:
    return None
  environment_description = f"{source_description} `sdp.pythonEnvironment`"
  _VerifyNoUnsupportedKeys(
      raw_environment,
      _SUPPORTED_SDP_PYTHON_ENV_KEYS,
      source_description,
      "sdp.pythonEnvironment",
  )
  selected_key = _GetOneofKey(
      raw_environment, _SUPPORTED_SDP_PYTHON_ENV_KEYS, environment_description
  )
  if selected_key == "requirementsPath":
    trimmed_requirement_path = _GetNonEmptyStringFromMapping(
        raw_environment, "requirementsPath", environment_description
    ).strip()
    relative_requirement_path = _ValidateRelativeRequirementsPath(
        trimmed_requirement_path, base_directory, source_description
    )
    candidate = base_directory / relative_requirement_path
    if base_directory.is_symlink() or packager_models.HasSymlinkAncestor(
        base_directory, relative_requirement_path
    ):
      raise errors.PipelineLoadError(
          f"{source_description}: `pythonEnvironment.requirementsPath`"
          f" '{candidate}' must not be a symlink or inside a symlinked"
          " directory."
      )
    _ResolveLocalPathWithinBase(
        relative_requirement_path.as_posix(),
        base_directory,
        "pythonEnvironment.requirementsPath",
        source_description,
    )
    return SdpPythonEnvironment(requirements_path=candidate)
  return SdpPythonEnvironment(
      requirements=_GetSdpInlineRequirements(
          raw_environment, environment_description
      )
  )


def _ValidateRelativeRequirementsPath(
    raw_path: str, base_directory: pathlib.Path, source_description: str
) -> pathlib.Path:
  """Validates `raw_path` lexically as a relative POSIX path without `..`.

  Args:
    raw_path: The trimmed `requirementsPath` value from `pipeline.yaml`.
    base_directory: Directory of the pipeline YAML.
    source_description: Describes the data model for error messages.

  Returns:
    The normalized relative path under `base_directory`.

  Raises:
    errors.PipelineLoadError: If `raw_path` contains backslashes, is absolute or
      drive-qualified, or contains `..` path traversal.
  """
  if "\\" in raw_path:
    raise errors.PipelineLoadError(
        f"{source_description}: `pythonEnvironment.requirementsPath`"
        f" '{raw_path}' must use forward slashes (`/`), not backslashes"
        " (`\\`)."
    )
  posix_path = pathlib.PurePosixPath(raw_path)
  windows_path = pathlib.PureWindowsPath(posix_path.as_posix())
  if (
      os.path.isabs(raw_path)
      or posix_path.is_absolute()
      or bool(windows_path.drive)
  ):
    raise errors.PipelineLoadError(
        f"{source_description}: `pythonEnvironment.requirementsPath`"
        f" '{raw_path}' must be relative to the pipeline directory"
        f" '{base_directory}'."
    )
  if ".." in posix_path.parts:
    raise errors.PipelineLoadError(
        f"{source_description}: `pythonEnvironment.requirementsPath`"
        f" '{raw_path}' must not contain `..` path traversal."
    )
  return pathlib.Path(*posix_path.parts)


def _GetSdpInlineRequirements(
    raw_environment: Mapping[str, Any], environment_description: str
) -> tuple[str, ...]:
  """Returns structurally validated inline `requirements` entries.

  PyPI requirement specifier syntax is validated in `packagers/sdp.py`.

  Args:
    raw_environment: The `sdp.pythonEnvironment` mapping.
    environment_description: Describes `sdp.pythonEnvironment` for error
      messages.

  Returns:
    The whitespace-trimmed inline requirement strings.

  Raises:
    errors.PipelineLoadError: If `requirements` is not a non-empty list of
      non-empty strings.
  """
  raw_requirements = _GetTypedFieldFromMapping(
      raw_environment, "requirements", list, environment_description
  )
  if not raw_requirements:
    raise errors.PipelineLoadError(
        f"{environment_description}: `requirements` must not be empty."
    )
  cleaned_requirements: list[str] = []
  for item in raw_requirements:
    if not isinstance(item, str) or not item.strip():
      raise errors.PipelineLoadError(
          f"{environment_description}: `requirements` entries must be"
          " non-empty strings."
      )
    cleaned_requirements.append(item.strip(" \t"))
  return tuple(cleaned_requirements)


def _ResolveSdpSpecPath(
    sdp_config: Mapping[str, Any],
    base_directory: pathlib.Path,
    source_description: str,
) -> pathlib.Path:
  """Resolves `specPath`, or auto-discovers `spark-pipeline.yml`."""
  raw_spec_path = _GetTypedFieldFromMapping(
      sdp_config, "specPath", str, source_description
  )
  if raw_spec_path is None:
    return _AutoDiscoverSdpSpecPath(base_directory, source_description)
  if not raw_spec_path.strip():
    raise errors.PipelineLoadError(
        f"{source_description}: `specPath` must not be empty."
    )
  _ResolveLocalPathWithinBase(
      raw_spec_path, base_directory, "specPath", source_description
  )
  rel_path = pathlib.Path(
      os.path.abspath(base_directory / raw_spec_path)
  ).relative_to(os.path.abspath(base_directory))
  return base_directory / rel_path


def _AutoDiscoverSdpSpecPath(
    project_directory: pathlib.Path, source_description: str
) -> pathlib.Path:
  """Auto-discovers `spark-pipeline.yml` or `.yaml` in `project_directory`."""
  found: list[pathlib.Path] = []
  for name in _SDP_SPEC_CANDIDATES:
    candidate = project_directory / name
    if candidate.is_symlink():
      raise errors.PipelineLoadError(
          f"{source_description}: auto-discovered `{candidate.name}`"
          f" '{candidate}' is a symlink; set `specPath` to a regular file."
      )
    if candidate.is_file():
      found.append(candidate)
  candidate_names = " or ".join(f"`{name}`" for name in _SDP_SPEC_CANDIDATES)
  if len(found) > 1:
    found_names = " and ".join(f"`{path.name}`" for path in found)
    raise errors.PipelineLoadError(
        f"{source_description}: both {found_names} exist in"
        f" '{project_directory}'; specify `specPath` explicitly."
    )
  if len(found) == 1:
    return found[0]
  raise errors.PipelineLoadError(
      f"{source_description}: `specPath` was not specified and no"
      f" {candidate_names} was found in '{project_directory}'."
  )


def _ResolveLocalPathWithinBase(
    raw_path: str,
    base_directory: pathlib.Path,
    field_name: str,
    source_description: str,
) -> pathlib.Path:
  """Resolves `raw_path` under `base_directory`, rejecting symlinks/escapes.

  Applies to the individual files an SDP data model references (`specPath`),
  which are uploaded as-is, and to the files of a task (`mainFilePath`,
  `query.path`), which are uploaded as-is too.

  Args:
    raw_path: The path from `pipeline.yaml`, relative to `base_directory`.
    base_directory: The directory containing `pipeline.yaml`.
    field_name: The `pipeline.yaml` key holding `raw_path`, for error messages.
    source_description: Describes the data model or task for error messages.

  Returns:
    The resolved absolute path of the regular file.

  Raises:
    errors.PipelineLoadError: If the path escapes `base_directory`, is a
      symlink, does not exist, or is not a regular file.
  """
  candidate = base_directory / raw_path
  _VerifyPathDoesNotTraverseOutsideBase(
      candidate, base_directory, field_name, source_description
  )
  if candidate.is_symlink():
    raise errors.PipelineLoadError(
        f"{source_description}: `{field_name}` '{candidate}' must not be a"
        " symlink."
    )
  if not candidate.exists():
    raise errors.PipelineLoadError(
        f"{source_description}: `{field_name}` '{candidate}' does not exist."
    )
  if not candidate.is_file():
    raise errors.PipelineLoadError(
        f"{source_description}: `{field_name}` '{candidate}' is not a regular"
        " file."
    )
  return candidate.resolve()


def _VerifyPathDoesNotTraverseOutsideBase(
    target_path: pathlib.Path,
    base_directory: pathlib.Path,
    field_name: str,
    source_description: str,
) -> None:
  """Raises `PipelineLoadError` if a path escapes the pipeline directory."""
  try:
    target_path.resolve().relative_to(base_directory.resolve())
  except ValueError as e:
    raise errors.PipelineLoadError(
        f"{source_description}: `{field_name}` '{target_path}' escapes the"
        f" pipeline directory '{base_directory}'."
    ) from e


def _GetSdpExecutionConfigFromSdpConfig(
    sdp_config: Mapping[str, Any],
    source_description: str,
    project: str,
    location: str,
    *,
    has_python_environment: bool = False,
) -> SdpExecutionConfig:
  """Parses and validates `executionConfig` of an SDP data model."""
  raw_config = _GetTypedFieldFromMapping(
      sdp_config, "executionConfig", Mapping, source_description, default={}
  )
  config_description = f"{source_description} `executionConfig`"
  _VerifyNoUnsupportedKeys(
      raw_config,
      _SUPPORTED_EXECUTION_CONFIG_KEYS,
      source_description,
      "executionConfig",
  )
  return SdpExecutionConfig(
      jar_uris=_GetJarUris(raw_config, config_description),
      subnetwork=_GetOptionalSubnetworkFromMapping(
          raw_config, project, location, config_description
      ),
      properties=_GetSdpBatchProperties(raw_config, config_description),
      archive_uris=_GetArchiveUris(
          raw_config,
          config_description,
          has_python_environment=has_python_environment,
      ),
  )


def _GetJarUris(
    raw_config: Mapping[str, Any], config_description: str
) -> tuple[str, ...]:
  """Returns the validated, de-duplicated `gs://` URIs of `jarUris`."""
  raw_jar_uris = _GetTypedFieldFromMapping(
      raw_config, "jarUris", list, config_description, default=[]
  )
  jar_uris: list[str] = []
  for raw_jar_uri in raw_jar_uris:
    jar_uri = _GetJarUri(raw_jar_uri, config_description)
    if jar_uri in jar_uris:
      raise errors.PipelineLoadError(
          f"{config_description}: `jarUris` lists '{jar_uri}' more than once."
      )
    jar_uris.append(jar_uri)
  return tuple(jar_uris)


def _GetJarUri(raw_jar_uri: Any, config_description: str) -> str:
  """Returns `raw_jar_uri` validated as a `gs://<bucket>/<path>.jar` URI.

  Bucket and object names are checked by `storage_util`, which applies the
  Cloud Storage naming rules (3-63 characters without dots, up to 222 with).

  Args:
    raw_jar_uri: One `jarUris` list item from `pipeline.yaml`.
    config_description: Describes the `executionConfig` for error messages.

  Returns:
    The stripped URI.

  Raises:
    errors.PipelineLoadError: If the item is not a string, not a valid Cloud
      Storage object URI, or does not end in `.jar`.
  """
  jar_uri = raw_jar_uri.strip() if isinstance(raw_jar_uri, str) else ""
  error_message = (
      f"{config_description}: `jarUris` must list `gs://<bucket>/<path>.jar`"
      f" URIs (got '{raw_jar_uri}')"
  )
  try:
    object_ref = storage_util.ObjectReference.FromUrl(jar_uri)
  except ValueError as e:
    raise errors.PipelineLoadError(f"{error_message}: {e}") from e
  if not object_ref.name.endswith(".jar"):
    raise errors.PipelineLoadError(f"{error_message}.")
  return jar_uri


def _GetArchiveUris(
    raw_config: Mapping[str, Any],
    config_description: str,
    *,
    has_python_environment: bool = False,
) -> tuple[str, ...]:
  """Returns the validated, de-duplicated `gs://` URIs of `archiveUris`."""
  raw_uris = _GetTypedFieldFromMapping(
      raw_config, "archiveUris", list, config_description, default=[]
  )
  archive_uris: list[str] = []
  seen_basenames: set[str] = set()
  seen_target_names: set[str] = set()
  for raw_uri in raw_uris:
    uri, basename, target_name = _GetArchiveUri(
        raw_uri,
        config_description,
        has_python_environment=has_python_environment,
    )
    if uri in archive_uris:
      raise errors.PipelineLoadError(
          f"{config_description}: `archiveUris` lists '{uri}' more than once."
      )
    if basename in seen_basenames:
      raise errors.PipelineLoadError(
          f"{config_description}: `archiveUris` contains duplicate archive"
          f" file name '{basename}'."
      )
    if target_name in seen_target_names:
      raise errors.PipelineLoadError(
          f"{config_description}: `archiveUris` contains duplicate target"
          f" name '{target_name}'."
      )
    archive_uris.append(uri)
    seen_basenames.add(basename)
    seen_target_names.add(target_name)
  return tuple(archive_uris)


def _GetArchiveUri(
    raw_uri: Any,
    config_description: str,
    *,
    has_python_environment: bool = False,
) -> tuple[str, str, str]:
  """Validates one `archiveUris` entry; returns `(uri, basename, target_name)`.

  Args:
    raw_uri: One `archiveUris` list item from `pipeline.yaml`.
    config_description: Describes the `executionConfig` for error messages.
    has_python_environment: Whether the model sets `sdp.pythonEnvironment`, in
      which case target name `libs` is reserved.

  Returns:
    `(uri, basename, target_name)`, where `uri` is the stripped URI, `basename`
    is the Cloud Storage object file name, and `target_name` is the `#<alias>`
    fragment or `basename` when no alias is given.

  Raises:
    errors.PipelineLoadError: If `raw_uri` is not a valid Cloud Storage archive
      URI, has an invalid or reserved basename or alias, or conflicts with
      `sdp.pythonEnvironment`.
  """
  allowed_suffixes = _FormatKeys(_SUPPORTED_ARCHIVE_SUFFIXES)
  error_message = (
      f"{config_description}: `archiveUris` must list"
      f" `gs://<bucket>/<path>[#<alias>]` URIs ending in {allowed_suffixes}"
      f" (got '{raw_uri}')"
  )
  uri = _StripAndValidateArtifactUri(raw_uri, error_message)
  if len(uri.encode("utf-8")) > _MAX_ARCHIVE_URI_BYTES:
    raise errors.PipelineLoadError(
        f"{config_description}: `archiveUris` URI '{uri}' exceeds the maximum"
        f" length of {_MAX_ARCHIVE_URI_BYTES} bytes."
    )
  uri_part, sep, alias_part = uri.partition("#")
  basename = _GetValidatedGcsObjectBasename(uri_part, error_message)
  if _IsReservedArchiveName(basename):
    raise errors.PipelineLoadError(
        f"{config_description}: `archiveUris` archive name '{basename}' is"
        " reserved by Serverless Spark."
    )
  if sep:
    if not _ARCHIVE_ALIAS_RE.match(alias_part):
      raise errors.PipelineLoadError(
          f"{config_description}: `archiveUris` alias '{alias_part}' in"
          f" '{uri}' must be 1-128 characters of letters, digits, `.`, `_`,"
          " or `-`, starting with a letter or digit."
      )
    if _IsReservedArchiveName(alias_part):
      raise errors.PipelineLoadError(
          f"{config_description}: `archiveUris` alias '{alias_part}' in"
          f" '{uri}' is reserved by Serverless Spark."
      )
  target_name = alias_part if sep else basename
  if ":" in target_name:
    raise errors.PipelineLoadError(
        f"{config_description}: `archiveUris` target name '{target_name}' in"
        f" '{uri}' must not contain `:` (add a `#<alias>` fragment without"
        " `:`)."
    )
  if has_python_environment and target_name == SDP_LIBS_EXTRACT_DIR:
    raise errors.PipelineLoadError(
        f"{config_description}: `archiveUris` target name '{target_name}' in"
        f" '{uri}' is reserved for `sdp.pythonEnvironment`."
    )
  return uri, basename, target_name


def _StripAndValidateArtifactUri(raw_uri: Any, error_message: str) -> str:
  """Strips `raw_uri` and rejects empty strings or disallowed URI characters."""
  uri = raw_uri.strip() if isinstance(raw_uri, str) else ""
  if not uri:
    raise errors.PipelineLoadError(f"{error_message}.")
  if any(
      ord(char) <= 32
      or ord(char) == 127
      or char.isspace()
      or char in _DISALLOWED_URI_METACHARS
      for char in uri
  ):
    raise errors.PipelineLoadError(
        f"{error_message}: URI must not contain whitespace, `,`, `?`, or shell"
        " metacharacters."
    )
  return uri


def _IsReservedArchiveName(name: str) -> bool:
  """Returns True if `name` is reserved by Serverless Spark or SDP packaging."""
  return (
      name == SDP_BUNDLE_ARCHIVE_NAME
      or name in _RESERVED_ARCHIVE_ALIASES
      or bool(SDP_ENV_ARCHIVE_RE.match(name))
  )


def _GetValidatedGcsObjectBasename(uri_part: str, error_message: str) -> str:
  """Validates `uri_part` as a `gs://` object URI and returns its basename."""
  try:
    object_ref = storage_util.ObjectReference.FromUrl(uri_part)
  except ValueError as e:
    raise errors.PipelineLoadError(f"{error_message}: {e}") from e
  if "%" in object_ref.name:
    raise errors.PipelineLoadError(
        f"{error_message}: object path must not contain `%`."
    )
  segments = object_ref.name.split("/")
  if any(not segment or segment in (".", "..") for segment in segments):
    raise errors.PipelineLoadError(
        f"{error_message}: object path must not contain empty, `.`, or `..`"
        " segments."
    )
  basename = segments[-1]
  has_valid_stem = any(
      basename.endswith(suffix)
      and bool(basename[: -len(suffix)].strip("."))
      for suffix in _SUPPORTED_ARCHIVE_SUFFIXES
  )
  if not has_valid_stem:
    raise errors.PipelineLoadError(f"{error_message}.")
  return basename


def _GetSdpBatchProperties(
    raw_config: Mapping[str, Any], config_description: str
) -> dict[str, str]:
  """Returns normalized batch properties from `executionConfig`.

  Spark/Dataproc property syntax and restrictions are enforced in
  `packagers/sdp.py`.

  Args:
    raw_config: The `executionConfig` mapping.
    config_description: Describes the `executionConfig` for error messages.

  Returns:
    A mapping of trimmed property keys to string values.

  Raises:
    errors.PipelineLoadError: If `properties` is not a valid string-to-scalar
      mapping, a key contains newline characters, or a key is duplicated after
      trimming.
  """
  raw_properties = _GetStringDictFromMapping(
      raw_config, "properties", config_description
  )
  batch_properties: dict[str, str] = {}
  for raw_key, value in raw_properties.items():
    if "\r" in raw_key or "\n" in raw_key:
      raise errors.PipelineLoadError(
          f"{config_description}: `properties` keys must not contain newline"
          " characters."
      )
    key = raw_key.strip()
    if key in batch_properties:
      raise errors.PipelineLoadError(
          f"{config_description}: duplicate `properties` key '{key}'."
      )
    batch_properties[key] = value
  return batch_properties


def _GetOptionalSubnetworkFromMapping(
    mapping: Mapping[str, Any],
    project: str,
    location: str,
    mapping_description: str,
) -> str | None:
  """Returns optional `subnetwork` of `mapping` as a full resource name.

  The Orchestration API only accepts
  `projects/<project>/regions/<region>/subnetworks/<subnetwork>`. For parity
  with `gcloud dataproc batches submit --subnet`, which accepts a bare name, a
  bare name is expanded with the pipeline's project and location; any other
  partial path is rejected here instead of by the API.

  Args:
    mapping: Mapping holding an optional `subnetwork` field.
    project: The pipeline's project ID.
    location: The pipeline's location (Compute Engine region).
    mapping_description: Describes `mapping` for error messages.

  Returns:
    The fully qualified subnetwork resource name, or None when unset.

  Raises:
    errors.PipelineLoadError: If `subnetwork` is blank, not a string, or
      neither a bare name nor a full resource name.
  """
  subnetwork = _GetOptionalNonEmptyStringFromMapping(
      mapping, _SUBNETWORK_KEY, mapping_description
  )
  if subnetwork is None:
    return None
  # A bare name is assumed to live in the pipeline's own project; Shared VPC
  # subnetworks live in the host project and need the full resource name.
  resolved = (
      subnetwork
      if "/" in subnetwork
      else f"projects/{project}/regions/{location}/subnetworks/{subnetwork}"
  )
  if not _SUBNETWORK_NAME_RE.fullmatch(resolved):
    raise errors.PipelineLoadError(
        f"{mapping_description}: `{_SUBNETWORK_KEY}` '{subnetwork}' must be a"
        " subnetwork name in the pipeline's project and location, or a full"
        " resource name"
        " (`projects/<project>/regions/<region>/subnetworks/<subnetwork>`),"
        " which is required for Shared VPC subnetworks."
    )
  return resolved


def _GetTaskFromSpec(
    spec: Mapping[str, Any],
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> PipelineTaskSpec:
  """Parses and validates `spec.task`.

  `spec.task` mirrors the API's `Task`: it sets exactly one of `pyspark`
  (`PysparkTask`) or `notebook` (`NotebookTask`), each with a `mainFilePath`
  and an `engine` that sets `managedSpark`, or `sql` (`SqlTask`), with a
  `query` and an `engine` that sets `bigquery` or `managedSpark`. The other
  arms of `Task.task_type` are rejected.

  Args:
    spec: The validated `spec` mapping of the pipeline YAML, which sets `task`.
    base_directory: Directory of the pipeline YAML, against which `mainFilePath`
      and `query.path` are resolved.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    The validated task: a `SqlTaskSpec` for a `sql` task, else a `TaskSpec`.

  Raises:
    errors.PipelineLoadError: If `spec.task` is not a mapping, sets an
      unsupported key, or does not set exactly one of `pyspark`, `notebook`
      and `sql`, or if the task that it sets is invalid.
  """
  task = _GetRequiredMappingFromMapping(
      spec, _TASK_KEY, f"Pipeline YAML `{_SPEC_KEY}`"
  )
  _VerifyNoUnsupportedKeys(
      task, _SUPPORTED_TASK_KEYS, "Pipeline YAML", _TASK_PATH
  )
  task_type = _GetOneofKey(
      task, _TASK_TYPE_KEYS, f"Pipeline YAML `{_TASK_PATH}`"
  )
  task_field = f"{_TASK_PATH}.{task_type}"
  task_config = _GetRequiredMappingFromMapping(
      task, task_type, f"Pipeline YAML `{_TASK_PATH}`"
  )
  if task_type == SQL_TASK_TYPE:
    return _GetSqlTask(
        task_config, task_field, base_directory, project, location
    )
  return _GetFileTask(
      task_config, task_type, task_field, base_directory, project, location
  )


def _GetFileTask(
    task_config: Mapping[str, Any],
    task_type: str,
    task_field: str,
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> TaskSpec:
  """Parses and validates the `pyspark` or `notebook` task of `spec.task`.

  Args:
    task_config: The `pyspark` or `notebook` mapping of `spec.task`.
    task_type: `PYSPARK_TASK_TYPE` or `NOTEBOOK_TASK_TYPE`.
    task_field: Path of `task_config` in the pipeline YAML, for error messages.
    base_directory: Directory of the pipeline YAML.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    The validated task.

  Raises:
    errors.PipelineLoadError: If `task_config` sets an unsupported key, or its
      `engine` or `mainFilePath` is invalid.
  """
  _VerifyNoUnsupportedKeys(
      task_config, _SUPPORTED_FILE_TASK_KEYS, "Pipeline YAML", task_field
  )
  # Managed Spark is the only engine of a `pyspark` or `notebook` task.
  _, subnetwork = _GetTaskEngine(
      task_config, task_type, task_field, project, location
  )
  main_file = _ResolveTaskFile(
      task_config,
      _MAIN_FILE_PATH_KEY,
      f"Pipeline YAML `{task_field}`",
      base_directory,
      expected_suffix=_MAIN_FILE_SUFFIX_BY_TASK_TYPE[task_type],
  )
  return TaskSpec(
      task_type=task_type,
      main_file=main_file,
      main_file_path=_GetPathRelativeToBase(main_file, base_directory),
      subnetwork=subnetwork,
  )


def _GetSqlTask(
    task_config: Mapping[str, Any],
    task_field: str,
    base_directory: pathlib.Path,
    project: str,
    location: str,
) -> SqlTaskSpec:
  """Parses and validates the `sql` task of `spec.task`.

  The `query` of the task mirrors the API's `SqlQuery`: it sets exactly one of
  `inline`, the text of the query, or `path`, a file in the directory of the
  pipeline YAML that holds the query. The file is uploaded as-is: its `{{ }}`
  template tags are not resolved.

  The `engine` of the task sets `bigquery`, or `managedSpark` to run the query
  as Spark SQL. Managed Spark only runs a query file, so an inline query is
  rejected for it.

  A query that the Orchestration service can't store or that a run can't
  execute is rejected (see `_VerifyInlineSqlQuery` and `_VerifySqlQueryFile`).
  The service doesn't read a query file until a run starts, so a pipeline with
  a file that it can't run would deploy, and then every run of it would fail.
  Only BigQuery limits the size of a query file: the service doesn't read the
  query file of a task on Managed Spark, which reads the file itself.

  Args:
    task_config: The `sql` mapping of `spec.task`.
    task_field: Path of `task_config` in the pipeline YAML, for error messages.
    base_directory: Directory of the pipeline YAML, against which `query.path`
      is resolved.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    The validated task, with an inline query or a query file.

  Raises:
    errors.PipelineLoadError: If `task_config` or its `query` sets an
      unsupported key, or its `engine` or `query` is missing or invalid, or
      `query` does not set exactly one of `inline` and `path`, or `inline` is
      not a non-empty string or is set for Managed Spark, or `path` does not
      name a regular file in the directory of the pipeline YAML, or the service
      can't store the query or a run can't execute it.
  """
  _VerifyNoUnsupportedKeys(
      task_config, _SUPPORTED_SQL_TASK_KEYS, "Pipeline YAML", task_field
  )
  engine, subnetwork = _GetTaskEngine(
      task_config, SQL_TASK_TYPE, task_field, project, location
  )
  query = _GetRequiredMappingFromMapping(
      task_config, _QUERY_KEY, f"Pipeline YAML `{task_field}`"
  )
  query_field = f"{task_field}.{_QUERY_KEY}"
  _VerifyNoUnsupportedKeys(
      query, _SUPPORTED_SQL_QUERY_KEYS, "Pipeline YAML", query_field
  )
  query_description = f"Pipeline YAML `{query_field}`"
  query_source = _GetOneofKey(query, _SQL_QUERY_KEYS, query_description)
  if query_source == _INLINE_QUERY_KEY:
    if engine == _MANAGED_SPARK_KEY:
      raise errors.PipelineLoadError(
          f"{query_description}: `{_INLINE_QUERY_KEY}` is not supported with"
          f" the `{_MANAGED_SPARK_KEY}` engine, which only runs a query file."
          f" Put the query in a file and set `{_QUERY_PATH_KEY}` to it"
          " instead."
      )
    inline_query = _GetNonEmptyStringFromMapping(
        query, _INLINE_QUERY_KEY, query_description
    )
    _VerifyInlineSqlQuery(inline_query, query_description)
    # Only BigQuery, which has no subnetwork, runs an inline query.
    return SqlTaskSpec(inline_query=inline_query, engine=engine)
  query_file = _ResolveTaskFile(
      query, _QUERY_PATH_KEY, query_description, base_directory
  )
  _VerifySqlQueryFile(query_file, engine, query_description)
  return SqlTaskSpec(
      query_file_path=_GetPathRelativeToBase(query_file, base_directory),
      engine=engine,
      subnetwork=subnetwork,
  )


def _VerifyInlineSqlQuery(inline_query: str, source_description: str) -> None:
  """Verifies that a pipeline can store the inline query of a `sql` task.

  Args:
    inline_query: The non-blank `inline` text of the `query` of the task.
    source_description: Describes `query` for error messages.

  Raises:
    errors.PipelineLoadError: If the query cannot be encoded as UTF-8, which is
      how the API receives it, or if it is then larger than
      `_MAX_INLINE_SQL_QUERY_BYTES`.
  """
  try:
    query_size = len(inline_query.encode("utf-8"))
  except UnicodeEncodeError as e:
    raise errors.PipelineLoadError(
        f"{source_description}: `{_INLINE_QUERY_KEY}` is not valid UTF-8 text:"
        f" {e}."
    ) from e
  if query_size > _MAX_INLINE_SQL_QUERY_BYTES:
    raise errors.PipelineLoadError(
        f"{source_description}: `{_INLINE_QUERY_KEY}` is {query_size} bytes in"
        f" UTF-8, which is larger than the {_MAX_INLINE_SQL_QUERY_BYTES} bytes"
        " of the largest inline query. Put a larger query, of up to"
        f" {_MAX_SQL_QUERY_BYTES} bytes, in a file and set"
        f" `{_QUERY_PATH_KEY}` to it instead."
    )


def _VerifySqlQueryFile(
    query_file: pathlib.Path, engine: str, source_description: str
) -> None:
  """Verifies that a run can execute the query in the file of a `sql` task.

  The file must hold UTF-8 text that is not blank. On BigQuery, it must also be
  at most `_MAX_SQL_QUERY_BYTES`; Managed Spark has no such limit.

  Args:
    query_file: The resolved local file that the `path` of the `query` of the
      task names.
    engine: The engine of the task, `bigquery` or `managedSpark`.
    source_description: Describes `query` for error messages.

  Raises:
    errors.PipelineLoadError: If the file cannot be read, is larger than
      `_MAX_SQL_QUERY_BYTES` on BigQuery, is not UTF-8 text, or is empty or
      holds only whitespace.
  """
  has_query_text = False
  try:
    if (
        engine == _BIGQUERY_KEY
        and query_file.stat().st_size > _MAX_SQL_QUERY_BYTES
    ):
      raise errors.PipelineLoadError(
          f"{source_description}: `{_QUERY_PATH_KEY}` '{query_file}' is larger"
          f" than the {_MAX_SQL_QUERY_BYTES} bytes of the largest query that a"
          " `sql` task can run on BigQuery."
      )
    # Reads the file line by line rather than all at once: on Managed Spark, it
    # can have any size.
    with query_file.open(encoding="utf-8") as query_stream:
      for line in query_stream:
        has_query_text = has_query_text or not line.isspace()
  except OSError as e:
    raise errors.PipelineLoadError(
        f"{source_description}: failed to read `{_QUERY_PATH_KEY}`"
        f" '{query_file}': {e}"
    ) from e
  except UnicodeDecodeError as e:
    raise errors.PipelineLoadError(
        f"{source_description}: `{_QUERY_PATH_KEY}` '{query_file}' is not"
        f" UTF-8 text: {e}."
    ) from e
  if not has_query_text:
    raise errors.PipelineLoadError(
        f"{source_description}: `{_QUERY_PATH_KEY}` '{query_file}' holds no"
        " query: it is empty or only whitespace."
    )


def _GetTaskEngine(
    task_config: Mapping[str, Any],
    task_type: str,
    task_field: str,
    project: str,
    location: str,
) -> tuple[str, str | None]:
  """Validates the `engine` of a task and returns its engine and subnetwork.

  The `engine` of a task sets exactly one of the engines that its task type
  runs on: `managedSpark` for a `pyspark` or `notebook` task, and `bigquery` or
  `managedSpark` for a `sql` task. As for any oneof, a null engine is unset.

  Args:
    task_config: The `pyspark`, `notebook` or `sql` mapping of `spec.task`.
    task_type: The arm of `Task.task_type` that `task_config` is.
    task_field: Path of `task_config` in the pipeline YAML, for error messages.
    project: The pipeline's project ID.
    location: The pipeline's location.

  Returns:
    `(engine, subnetwork)`: `engine` is the engine that the task sets,
    `managedSpark` or `bigquery`, and `subnetwork` is the full resource name of
    the subnetwork that the task runs in on Managed Spark, or None when unset.

  Raises:
    errors.PipelineLoadError: If `engine` is missing, null or not a mapping,
      sets an unsupported key, or does not set exactly one engine, or if the
      engine that it sets is not a mapping, or sets an unsupported key or an
      invalid `subnetwork`.
  """
  engine_keys = _ENGINE_KEYS_BY_TASK_TYPE[task_type]
  engine_field = f"{task_field}.{_ENGINE_KEY}"
  engine = _GetRequiredMappingFromMapping(
      task_config, _ENGINE_KEY, f"Pipeline YAML `{task_field}`"
  )
  _VerifyNoUnsupportedKeys(engine, engine_keys, "Pipeline YAML", engine_field)
  engine_description = f"Pipeline YAML `{engine_field}`"
  if len(engine) == 1:
    (only_engine_key,) = engine
    if engine[only_engine_key] is None:
      # The only engine has an empty message, as in `managedSpark:`, which
      # YAML parses as null: it is unset.
      raise errors.PipelineLoadError(
          f"{engine_description}: write `{only_engine_key}: {{}}`, since YAML"
          f" parses an empty `{only_engine_key}:` as null."
      )
  engine_key = _GetOneofKey(engine, engine_keys, engine_description)
  engine_config = _GetRequiredMappingFromMapping(
      engine, engine_key, engine_description
  )
  engine_config_field = f"{engine_field}.{engine_key}"
  _VerifyNoUnsupportedKeys(
      engine_config,
      _SUPPORTED_ENGINE_CONFIG_KEYS_BY_ENGINE[engine_key],
      "Pipeline YAML",
      engine_config_field,
  )
  # Only `managedSpark` supports `subnetwork`: it is unset for `bigquery`.
  subnetwork = _GetOptionalSubnetworkFromMapping(
      engine_config,
      project,
      location,
      f"Pipeline YAML `{engine_config_field}`",
  )
  return engine_key, subnetwork


def _ResolveTaskFile(
    config: Mapping[str, Any],
    key: str,
    source_description: str,
    base_directory: pathlib.Path,
    expected_suffix: str | None = None,
) -> pathlib.Path:
  """Resolves the file path at `key` of a task to the local file it names.

  The API resolves the file paths of a task (`mainFilePath`, `query.path`)
  against `PipelineSpec.source_directory`, which deploy points at the `source`
  directory of the deployed version in Cloud Storage. Deploy uploads the file
  there, at the same path relative to the pipeline YAML's directory.

  Args:
    config: The mapping that holds `key`: the `pyspark` or `notebook` mapping of
      `spec.task`, or the `query` of its `sql`.
    key: The key of the file path in `config`: `mainFilePath` or `path`.
    source_description: Describes `config` for error messages.
    base_directory: Directory of the pipeline YAML.
    expected_suffix: The extension that the file must have, or None to accept
      any file.

  Returns:
    The resolved absolute path of the regular file.

  Raises:
    errors.PipelineLoadError: If the path is missing, empty or absolute,
      escapes `base_directory`, is a symlink, does not exist, is not a regular
      file, or does not have `expected_suffix`.
  """
  raw_file_path = _GetNonEmptyStringFromMapping(config, key, source_description)
  if os.path.isabs(raw_file_path):
    raise errors.PipelineLoadError(
        f"{source_description}: `{key}` '{raw_file_path}' must be relative to"
        f" the pipeline directory '{base_directory}'."
    )
  task_file = _ResolveLocalPathWithinBase(
      raw_file_path, base_directory, key, source_description
  )
  if expected_suffix is not None and task_file.suffix != expected_suffix:
    raise errors.PipelineLoadError(
        f"{source_description}: `{key}` '{raw_file_path}' must name a"
        f" `{expected_suffix}` file."
    )
  return task_file


def _GetPathRelativeToBase(
    resolved_path: pathlib.Path, base_directory: pathlib.Path
) -> str:
  """Returns `resolved_path` relative to `base_directory`, with `/` separators.

  Args:
    resolved_path: A resolved path under `base_directory`, as returned by
      `_ResolveLocalPathWithinBase`.
    base_directory: Directory of the pipeline YAML.
  """
  return resolved_path.relative_to(base_directory.resolve()).as_posix()


def LoadServerlessEnvironment(
    args: argparse.Namespace,
) -> deployment_model.EnvironmentModel:
  """Loads and validates `--environment` from `./deployment.yaml`."""
  deployment_path = pathlib.Path.cwd() / yaml_processor.DEPLOYMENT_FILE_NAME
  environment = _GetEnvironmentModelFromDeploymentFile(
      args.environment, deployment_path, CollectExternalVariables(args)
  )
  _VerifyResourceSegment(environment.project, "Project")
  _VerifyResourceSegment(environment.region, "Location")
  return environment


def _GetEnvironmentModelFromDeploymentFile(
    environment_name: str | None,
    deployment_file_path: pathlib.Path,
    external_variables: Mapping[str, Any],
) -> deployment_model.EnvironmentModel:
  """Loads the `--environment` environment of `deployment.yaml`.

  Args:
    environment_name: The target environment (`--environment`).
    deployment_file_path: Path to `deployment.yaml`.
    external_variables: The variables from `CollectExternalVariables`, which
      `yaml_processor` uses to resolve the `{{ }}` tags of `deployment.yaml`.

  Returns:
    The validated environment.

  Raises:
    errors.PipelineLoadError: If the environment is missing or invalid, or sets
      a Cloud Composer-only field.
  """
  _VerifyRawServerlessDeploymentEnvironment(
      deployment_file_path, environment_name
  )
  try:
    _, _, environment = yaml_processor.parse_deployment(
        str(deployment_file_path),
        environment_name,
        dict(external_variables),
    )
  # yaml_processor leaks these for malformed `variables` and `resources`.
  except (
      exceptions.Error,
      AttributeError,
      KeyError,
      TypeError,
      ValueError,
  ) as e:
    raise errors.PipelineLoadError(
        f"Failed to load environment '{environment_name}' from"
        f" '{deployment_file_path}': {e}"
    ) from e
  _VerifyServerlessEnvironment(
      environment, environment_name, deployment_file_path
  )
  return environment


def _VerifyRawServerlessDeploymentEnvironment(
    deployment_file_path: pathlib.Path,
    environment_name: str | None,
) -> None:
  """Rejects `secrets` and `resources` before `yaml_processor` parses the file.

  `yaml_processor.parse_deployment` calls Secret Manager over the network when
  `secrets` is configured, and `resources` is Cloud Composer-only, so reject
  both before parsing `deployment.yaml`.

  Args:
    deployment_file_path: Path to `deployment.yaml`.
    environment_name: Target environment name (`--environment`).

  Raises:
    errors.PipelineLoadError: If `deployment_file_path` cannot be loaded as a
      YAML mapping, or if the selected environment sets `secrets` or
      `resources`.
  """
  if environment_name is None:
    return
  raw_deployment = LoadRawYamlMapping(deployment_file_path)
  environments = raw_deployment.get(yaml_processor.ENVIRONMENTS_KEY)
  if not isinstance(environments, Mapping):
    return
  raw_environment = environments.get(environment_name)
  if not isinstance(raw_environment, Mapping):
    return
  for unsupported_field in ("secrets", "resources"):
    if raw_environment.get(unsupported_field) is not None:
      raise errors.PipelineLoadError(
          f"Environment '{environment_name}' in '{deployment_file_path}'"
          f" specifies `{unsupported_field}`, which is not supported for"
          f" `runner: {ORCHESTRATION_SERVICE_RUNNER}`."
      )


def _VerifyServerlessEnvironment(
    environment: deployment_model.EnvironmentModel,
    environment_name: str | None,
    deployment_file_path: pathlib.Path,
) -> None:
  """Verifies `environment` does not set Cloud Composer-only fields."""
  if environment.composer_environment is not None:
    raise errors.PipelineLoadError(
        f"Environment '{environment_name}' in '{deployment_file_path}'"
        " specifies `composer_environment`, which is not supported for"
        f" `runner: {ORCHESTRATION_SERVICE_RUNNER}`."
    )
  if environment.secrets:
    raise errors.PipelineLoadError(
        f"Environment '{environment_name}' in '{deployment_file_path}'"
        " specifies `secrets`, which is not supported for"
        f" `runner: {ORCHESTRATION_SERVICE_RUNNER}`."
    )
  if environment.resources:
    raise errors.PipelineLoadError(
        f"Environment '{environment_name}' in '{deployment_file_path}'"
        " specifies `resources`, which is not supported for"
        f" `runner: {ORCHESTRATION_SERVICE_RUNNER}`."
    )


def _GetProjectId(
    environment: deployment_model.EnvironmentModel | None,
    defaults: Mapping[str, Any],
    source_description: str,
) -> str:
  """Returns project from `deployment.yaml`, `defaults.projectId`, or gcloud."""
  environment_project = environment.project if environment else None
  default_project = _GetOptionalNonEmptyStringFromMapping(
      defaults, "projectId", f"{source_description} `defaults`"
  )
  _LogIgnoredPipelineValue(
      "defaults.projectId", default_project, environment_project
  )
  project = (
      environment_project
      or default_project
      or properties.VALUES.core.project.Get()
  )
  if not project or not project.strip():
    raise errors.PipelineLoadError(
        "Project must be set via `deployment.yaml` (`project`),"
        " `defaults.projectId` or `--project`."
    )
  _VerifyResourceSegment(project, "Project")
  return project


def _GetLocation(
    environment: deployment_model.EnvironmentModel | None,
    defaults: Mapping[str, Any],
    source_description: str,
) -> str:
  """Returns location from `deployment.yaml` `region` or `defaults.location`."""
  environment_location = environment.region if environment else None
  default_location = _GetOptionalNonEmptyStringFromMapping(
      defaults, "location", f"{source_description} `defaults`"
  )
  _LogIgnoredPipelineValue(
      "defaults.location", default_location, environment_location
  )
  location = environment_location or default_location
  if not location or not location.strip():
    raise errors.PipelineLoadError(
        "Location must be set via `deployment.yaml` (`region`) or"
        " `defaults.location`."
    )
  _VerifyResourceSegment(location, "Location")
  return location


def _VerifyResourceSegment(value: str, field_description: str) -> None:
  """Verifies a resource path segment has no path or URI delimiters."""
  if value in (".", "..") or not _RESOURCE_SEGMENT_RE.fullmatch(value):
    raise errors.PipelineLoadError(
        f"{field_description} {value!r} must be a single path segment without"
        " whitespace or path/URI delimiters ('/', '\\', '?', '#')."
    )


def _LogIgnoredPipelineValue(
    yaml_path: str,
    pipeline_value: str | None,
    environment_value: str | None,
) -> None:
  """Logs when `deployment.yaml` overrides a different `pipeline.yaml` value."""
  if (
      pipeline_value
      and environment_value
      and pipeline_value != environment_value
  ):
    log.info(
        "Using '%s' from `deployment.yaml`; `%s: %s` in `pipeline.yaml` is"
        " ignored.",
        environment_value,
        yaml_path,
        pipeline_value,
    )


def _GetServiceAccountEmail(
    environment: deployment_model.EnvironmentModel | None,
    raw_pipeline_yaml: Mapping[str, Any],
    source_description: str,
) -> str:
  """Returns the pipeline execution service account email.

  `deployment.yaml` `service_account` takes precedence over the pipeline's
  `executionIdentity.serviceAccount.email`. The Orchestration service
  rejects pipelines without an execution identity, so one of them is
  required.

  Args:
    environment: The `deployment.yaml` environment, or None without one.
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The service account email.

  Raises:
    errors.PipelineLoadError: If neither source sets a service account, or
      `executionIdentity` is malformed.
  """
  environment_service_account = (
      environment.service_account if environment else None
  )
  pipeline_service_account = _GetExecutionIdentityEmailFromPipelineYaml(
      raw_pipeline_yaml, source_description
  )
  _LogIgnoredPipelineValue(
      _SERVICE_ACCOUNT_EMAIL_PATH,
      pipeline_service_account,
      environment_service_account,
  )
  service_account = environment_service_account or pipeline_service_account
  if not service_account or not service_account.strip():
    raise errors.PipelineLoadError(
        "Service account must be set via `deployment.yaml`"
        f" (`service_account`) or `{_SERVICE_ACCOUNT_EMAIL_PATH}`; the"
        " Orchestration service runs the pipeline as this account."
    )
  return service_account


def _GetExecutionIdentityEmailFromPipelineYaml(
    raw_pipeline_yaml: Mapping[str, Any], source_description: str
) -> str | None:
  """Returns `executionIdentity.serviceAccount.email`, or None when unset.

  `executionIdentity` mirrors the API's `Pipeline.execution_identity`; only the
  `serviceAccount` arm of its `identity` oneof can be set by the CLI.

  Args:
    raw_pipeline_yaml: The pipeline YAML mapping.
    source_description: Describes the pipeline YAML for error messages.

  Returns:
    The non-empty email, or None when `executionIdentity` is absent or null.

  Raises:
    errors.PipelineLoadError: If `executionIdentity` is present but is not a
      mapping holding exactly `serviceAccount: {email: <non-empty string>}`.
  """
  execution_identity = _GetTypedFieldFromMapping(
      raw_pipeline_yaml, _EXECUTION_IDENTITY_KEY, Mapping, source_description
  )
  if execution_identity is None:
    return None
  identity_description = f"{source_description} `{_EXECUTION_IDENTITY_KEY}`"
  _VerifyNoUnsupportedKeys(
      execution_identity,
      _SUPPORTED_EXECUTION_IDENTITY_KEYS,
      source_description,
      _EXECUTION_IDENTITY_KEY,
  )
  service_account = _GetRequiredMappingFromMapping(
      execution_identity, "serviceAccount", identity_description
  )
  service_account_description = f"{identity_description} `serviceAccount`"
  _VerifyNoUnsupportedKeys(
      service_account,
      _SUPPORTED_SERVICE_ACCOUNT_IDENTITY_KEYS,
      source_description,
      f"{_EXECUTION_IDENTITY_KEY}.serviceAccount",
  )
  return _GetNonEmptyStringFromMapping(
      service_account, "email", service_account_description
  )


def _GetArtifactBucketAndPathPrefix(
    environment: deployment_model.EnvironmentModel | None,
    project: str,
    location: str,
    *,
    resolve_default_bucket: bool = True,
) -> tuple[str | None, str]:
  """Returns `(artifact_bucket, artifact_path_prefix)` for the deployment."""
  artifact_storage = environment.artifact_storage if environment else None
  if artifact_storage:
    return (
        _GetArtifactBucketName(artifact_storage.bucket),
        artifact_storage.path_prefix or "",
    )
  if not resolve_default_bucket:
    return None, ""
  return GetDefaultArtifactBucket(project, location).bucket, ""


def _GetArtifactBucketName(bucket: str) -> str:
  """Returns validated `artifact_storage.bucket` without outer whitespace.

  `yaml_processor` accepts `/` and invalid bucket names, while callers build
  `gs://<bucket>/<object>` URIs from it.

  Args:
    bucket: `artifact_storage.bucket` of `deployment.yaml`.

  Raises:
    errors.PipelineLoadError: If `bucket` contains `/` or is not a valid Cloud
      Storage bucket name.
  """
  bucket_name = bucket.strip()
  if "/" in bucket_name:
    raise errors.PipelineLoadError(
        f"`artifact_storage.bucket` '{bucket}' of `deployment.yaml` cannot"
        " contain `/`; set only the bucket name, e.g. 'my-bucket', and put"
        " object paths in `artifact_storage.path_prefix`."
    )
  try:
    storage_util.ValidateBucketUrl(bucket_name)
  except storage_util.InvalidBucketNameError as e:
    raise errors.PipelineLoadError(
        f"Invalid `artifact_storage.bucket` '{bucket}' in"
        f" `deployment.yaml`: {e}"
    ) from e
  return bucket_name


def GetUniverseDomain() -> str:
  """Returns normalized `core/universe_domain` (or its default when unset)."""
  domain = (
      (properties.VALUES.core.universe_domain.Get() or "").strip().strip(".")
  )
  return domain or properties.VALUES.core.universe_domain.default


@contextlib.contextmanager
def UseProjectForApiCalls(project: str) -> Iterator[None]:
  """Sets `core/project` to `project` inside the block, over `--project`."""
  # An invocation value outranks `--project`, whereas `Property.Set()` only
  # sets an environment variable. `billing/quota_project` is left as is: its
  # `CURRENT_PROJECT` default already makes `core/project` the quota project
  # for user credentials, and an explicit `--billing-project` still applies.
  properties.VALUES.PushInvocationValues()
  try:
    properties.VALUES.SetInvocationValue(
        properties.VALUES.core.project, project, None
    )
    yield
  finally:
    properties.VALUES.PopInvocationValues()


def _GetProjectNumber(project: str) -> str:
  """Returns the numeric project number for `project`."""
  if project.isdigit():
    return project
  try:
    project_number = projects_util.GetProjectNumber(project)
  except Exception as e:
    raise errors.PipelineLoadError(
        f"Failed to resolve project number for project '{project}': {e}"
    ) from e
  if not project_number:
    raise errors.PipelineLoadError(
        f"Failed to resolve project number for project '{project}'."
    )
  return str(project_number)
