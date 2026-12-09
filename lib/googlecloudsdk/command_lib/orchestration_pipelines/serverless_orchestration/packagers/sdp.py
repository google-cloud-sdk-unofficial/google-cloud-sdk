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
"""Packages a Spark Declarative Pipelines (SDP) data model for deployment."""

import ast
from collections.abc import Mapping, Sequence
import glob
import gzip
import os
import pathlib
import re
import subprocess
import tarfile
import tempfile
import types
from typing import Any
import zipfile

from googlecloudsdk.api_lib.storage import storage_util
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import errors
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import pipeline_loader
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration.packagers import models
from googlecloudsdk.core import yaml
from googlecloudsdk.core.util import hashing

BUNDLE_ARCHIVE_NAME = pipeline_loader.SDP_BUNDLE_ARCHIVE_NAME
EFFECTIVE_SPEC_FILE_NAME = "spark-pipeline.yml"
SDP_DEFAULT_PYTHON_VERSION = "3.13"
SDP_LIBS_EXTRACT_DIR = pipeline_loader.SDP_LIBS_EXTRACT_DIR
# Serverless Spark 4.0 runs Debian 13 (glibc 2.41); target x86_64 manylinux
# wheels so environments built on macOS/Windows/ARM64 execute on Linux workers.
SDP_PYTHON_PLATFORM = "x86_64-manylinux_2_36"

_ENV_ARCHIVE_RE = pipeline_loader.SDP_ENV_ARCHIVE_RE
_UV_PIP_INSTALL_TIMEOUT_SECONDS = 300
_WRAPPED_ENV_BUILD_ERRORS = (
    OSError,
    subprocess.SubprocessError,
    tarfile.TarError,
)

# Fixed tar entry metadata so the archive bytes only depend on file contents.
_TAR_MTIME = 1767225600  # 2026-01-01T00:00:00Z
_TAR_FILE_MODE = 0o644
_TAR_DIR_MODE = 0o755

# Top-level keys accepted by `pyspark.pipelines.cli.unpack_pipeline_spec`.
_ALLOWED_SPEC_FIELDS = frozenset({
    "name",
    "storage",
    "catalog",
    "database",
    "schema",
    "configuration",
    "libraries",
})
_OPTIONAL_STRING_SPEC_FIELDS = ("name", "catalog", "database", "schema")

_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_ZIP_CREATE_SYSTEM_UNIX = 3
_ZIP_FILE_EXTERNAL_ATTR = 0o100644 << 16
_ZIP_DIR_EXTERNAL_ATTR = (0o040755 << 16) | 0x10

_SECRET_MANAGER_RE = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(projects/[^/\s'\"]+(?:/locations/[^/\s'\"]+)?/secrets/|secretManager:)",
    re.IGNORECASE,
)

_IGNORED_GLOB_DIR_NAMES = frozenset({
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
})
_IGNORED_GLOB_FILE_NAMES = frozenset({".DS_Store"})
_IGNORED_GLOB_SUFFIXES = frozenset({".pyc", ".pyo"})
_ALLOWED_LIBRARY_SUFFIXES = frozenset({".py", ".sql"})

_HARD_BLOCKED_SPARK_PROPERTIES = frozenset({
    "spark.master",
    "spark.submit.deployMode",
    "spark.jars.ivy",
    "spark.executor.extraClassPath",
    "spark.driver.extraClassPath",
    "spark.pyspark.python",
    "spark.pyspark.driver.python",
    "spark.driver.extraLibraryPath",
    "spark.executor.extraLibraryPath",
})
_DEDICATED_FIELD_SPARK_PROPERTIES = types.MappingProxyType({
    "spark.jars": "`executionConfig.jarUris`",
    "spark.archives": "`executionConfig.archiveUris`",
})
_LAUNCH_TIME_SPARK_PROPERTIES = frozenset({
    "spark.jars.packages",
    "spark.files",
    "spark.driver.memory",
    "spark.driver.cores",
    "spark.executor.memory",
    "spark.executor.cores",
    "spark.executor.instances",
})
_ENV_SPARK_PROPERTY_PREFIXES = (
    "spark.dataproc.driverEnv.",
    "spark.executorEnv.",
)
_ENV_VAR_NAME_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")
_LAUNCH_TIME_SPARK_PREFIXES = (
    "spark.dynamicAllocation.",
    *_ENV_SPARK_PROPERTY_PREFIXES,
)
_RESERVED_ENV_VARS = frozenset({
    "PYSPARK_PYTHON",
    "PYSPARK_DRIVER_PYTHON",
    "PYTHONHOME",
    "SPARK_HOME",
    "JAVA_HOME",
    "SPARK_CONF_DIR",
    "HADOOP_CONF_DIR",
    "YARN_CONF_DIR",
    "SPARK_EXTRA_CLASSPATH",
    "SPARK_CLASSPATH",
    "SPARK_DIST_CLASSPATH",
    "SPARK_DRIVER_CLASSPATH",
    "SPARK_DRIVER_URI",
    "SPARK_EXECUTOR_CLASSPATH",
    "SPARK_EXECUTOR_URI",
})

_ASCII_HWS = " \t"
_INLINE_COMMENT_RE = re.compile(r"[ \t]+#.*")
_LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")
_DISALLOWED_INLINE_LINEBREAKS = frozenset(
    "\r\n\x00\x0b\x0c\x1c\x1d\x1e\x1f\x85\u2028\u2029"
)
_DISALLOWED_REQ_PREFIXES = ("-", "file:", "git+", "hg+", "svn+", "bzr+")
_DISALLOWED_REQ_SUBSTRINGS = ("/", "\\", "@", "://", "#", "${")
_INLINE_PIP_OPTION_RE = re.compile(r"\s--?[A-Za-z]")
_REQUIREMENT_NAME_SPLIT_RE = re.compile(r"[\s\[=<>!~;(]")
_LOCAL_PACKAGE_SUFFIXES = (
    ".whl",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tar.xz",
    ".tar.zst",
    ".zip",
    ".egg",
)


class SdpPackager:
  """Validates and packages an `SdpModelSpec` into deterministic archives."""

  def __init__(self, subprocess_mod: Any = subprocess):
    """Initializes the SDP packager.

    Args:
      subprocess_mod: Module or runner providing `run` for `uv` commands.
    """
    self._subprocess_mod = subprocess_mod

  def Package(
      self,
      model: pipeline_loader.SdpModelSpec,
      context: models.PackagingContext,
  ) -> models.PackagedArtifact:
    """Validates `model` and stages its `sdp_bundle.zip` and Python env archive.

    Args:
      model: Validated SDP model specification from `pipeline_loader`.
      context: Pipeline-level packaging context providing `staging_dir` and
        resolved `template_variables`.

    Returns:
      A `PackagedArtifact` containing `sdp_bundle.zip`, plus the relocatable
      `environment-<md5>-python<ver>.tar.gz` archive when
      `model.python_environment` is set.

    Raises:
      errors.PackagingError: If the staging directory, the SDP spec, Spark
        properties, Secret Manager references, library files, or the optional
        Python environment fail validation or packaging.
    """
    source_description = f"Data model '{model.id}'"
    model_staging_dir = context.staging_dir / model.id
    try:
      model_staging_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
      raise errors.PackagingError(
          f"{source_description}: failed to create staging directory"
          f" '{model_staging_dir}': {e}"
      ) from e

    effective_spec, library_files, requirements = _ValidateAndPrepareSpec(
        model, context.template_variables, source_description
    )
    bundle_staged_file = _CreateSdpBundleZip(
        model,
        model_staging_dir,
        effective_spec,
        library_files,
        source_description,
    )
    if model.python_environment is None:
      return models.PackagedArtifact(
          model_id=model.id, files=(bundle_staged_file,)
      )
    env_staged_file = self._BuildPythonEnvironmentArchive(
        model_staging_dir,
        source_description,
        requirements_path=model.python_environment.requirements_path,
        inline_requirements=requirements,
    )
    return models.PackagedArtifact(
        model_id=model.id, files=(bundle_staged_file, env_staged_file)
    )

  def Validate(
      self,
      model: pipeline_loader.SdpModelSpec,
      template_variables: models.TemplateVariables | None = None,
  ) -> None:
    """Validates `model` and its `spark-pipeline.yml` without creating a zip.

    Args:
      model: The SDP data model to validate.
      template_variables: Optional template variables that resolve `{{ }}` tags
        in `spark-pipeline.yml`, or None when no template variables are
        supplied.

    Raises:
      errors.PackagingError: If the spec, Spark properties, Python
        environment, libraries, or Python source files are invalid.
    """
    _ValidateAndPrepareSpec(
        model, template_variables or {}, f"Data model '{model.id}'"
    )

  def _BuildPythonEnvironmentArchive(
      self,
      model_staging_dir: pathlib.Path,
      source_description: str,
      *,
      requirements_path: pathlib.Path | None,
      inline_requirements: Sequence[str],
  ) -> models.StagedFile:
    """Builds and hashes the relocatable Python environment `.tar.gz`.

    Args:
      model_staging_dir: Staging directory for the SDP model.
      source_description: Human-readable model description for error messages.
      requirements_path: Local `requirements.txt` path, or None when
        `inline_requirements` are used instead.
      inline_requirements: Validated, normalized inline requirement specifiers
        used when `requirements_path` is None.

    Returns:
      A `StagedFile` referencing the built environment `.tar.gz` and its SHA-256
      digest.

    Raises:
      errors.PackagingError: If building or hashing the environment archive
        fails.
    """
    temp_reqs_path: pathlib.Path | None = None
    try:
      if requirements_path is not None:
        req_bytes = requirements_path.read_bytes()
        reqs_hash = hashing.get_md5(req_bytes).hexdigest()
        reqs_path = requirements_path
      else:
        req_bytes = "\n".join(inline_requirements).encode("utf-8")
        reqs_hash = hashing.get_md5(req_bytes).hexdigest()
        temp_reqs_path = model_staging_dir / f"requirements-{reqs_hash}.txt"
        temp_reqs_path.write_bytes(req_bytes)
        reqs_path = temp_reqs_path
      env_pack_file = (
          f"environment-{reqs_hash}-python{SDP_DEFAULT_PYTHON_VERSION}.tar.gz"
      )
      env_pack_path = model_staging_dir / env_pack_file
      with tempfile.TemporaryDirectory(
          dir=model_staging_dir, prefix="env_build_"
      ) as build_dir:
        build_root = pathlib.Path(build_dir)
        site_packages_dir = (
            build_root
            / "lib"
            / f"python{SDP_DEFAULT_PYTHON_VERSION}"
            / "site-packages"
        )
        site_packages_dir.mkdir(parents=True, exist_ok=True)
        self._subprocess_mod.run(
            [
                "uv",
                "pip",
                "install",
                "--target",
                str(site_packages_dir),
                "-r",
                str(reqs_path),
                "--python-version",
                SDP_DEFAULT_PYTHON_VERSION,
                "--python-platform",
                SDP_PYTHON_PLATFORM,
                "--only-binary=:all:",
                "--link-mode=copy",
                "--no-cache",
            ],
            check=True,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=_UV_PIP_INSTALL_TIMEOUT_SECONDS,
        )
        _WriteDeterministicTarGzArchive(build_root, env_pack_path)
      sha256 = models.ComputeSha256(env_pack_path)
    except _WRAPPED_ENV_BUILD_ERRORS as e:
      detail = _FormatEnvBuildErrorDetail(e)
      raise errors.PackagingError(
          f"{source_description}: failed to build Python environment"
          f" archive: {detail}"
      ) from e
    finally:
      if temp_reqs_path is not None:
        temp_reqs_path.unlink(missing_ok=True)

    return models.StagedFile(
        local_path=env_pack_path,
        relative_path=env_pack_file,
        sha256=sha256,
    )


def IsPythonEnvironmentArchive(relative_path: str) -> bool:
  """Returns True if `relative_path` names a packaged Python env archive."""
  return bool(_ENV_ARCHIVE_RE.fullmatch(relative_path))


def CollectSourceFiles(
    model: pipeline_loader.SdpModelSpec,
    template_variables: models.TemplateVariables,
) -> list[pathlib.Path]:
  """Returns `model.spec_path`, library files, and optional requirements.

  Args:
    model: Validated SDP model specification whose source files are collected.
    template_variables: Pipeline template variables used to resolve `{{ }}` tags
      in `model.spec_path`.

  Returns:
    List of local source file paths consisting of `model.spec_path`, all
    resolved library files in sorted POSIX relative path order, and
    `model.python_environment.requirements_path` when configured.

  Raises:
    errors.PackagingError: If `model.spec_path` cannot be loaded or resolved, or
      if `libraries` validation fails.
  """
  source_description = f"Data model '{model.id}'"
  effective_spec = _LoadRawSdpSpec(
      model, template_variables, source_description
  )
  library_files = _ResolveAndValidateLibraries(
      effective_spec,
      model.project_directory,
      source_description,
      verify_python_syntax=False,
  )
  source_files = [model.spec_path, *library_files]
  if (
      model.python_environment is not None
      and model.python_environment.requirements_path is not None
  ):
    source_files.append(model.python_environment.requirements_path)
  return source_files


def _WriteDeterministicTarGzArchive(
    build_root: pathlib.Path, archive_path: pathlib.Path
) -> None:
  """Writes a reproducible `.tar.gz` archive of `build_root`."""
  relative_paths: list[pathlib.Path] = []
  for child in build_root.rglob("*"):
    relative = child.relative_to(build_root)
    if child.is_symlink() or models.HasSymlinkAncestor(build_root, relative):
      continue
    if child.is_file() or child.is_dir():
      relative_paths.append(relative)
  relative_paths.sort(key=lambda path: path.as_posix())

  with (
      archive_path.open("wb") as raw_stream,
      gzip.GzipFile(
          filename="", mode="wb", fileobj=raw_stream, mtime=0
      ) as gzip_stream,
      tarfile.open(fileobj=gzip_stream, mode="w") as tar,
  ):
    for relative in relative_paths:
      tar.add(
          str(build_root / relative),
          arcname=relative.as_posix(),
          recursive=False,
          filter=_NormalizeTarInfo,
      )


def _NormalizeTarInfo(tarinfo: tarfile.TarInfo) -> tarfile.TarInfo:
  """Fixes the entry metadata so the archive is reproducible."""
  tarinfo.mtime = _TAR_MTIME
  tarinfo.uid = 0
  tarinfo.gid = 0
  tarinfo.uname = ""
  tarinfo.gname = ""
  tarinfo.mode = _TAR_DIR_MODE if tarinfo.isdir() else _TAR_FILE_MODE
  return tarinfo


def _FormatEnvBuildErrorDetail(error: Exception) -> str:
  """Formats `error` for `PackagingError` with `uv` and `stderr` details."""
  if isinstance(error, FileNotFoundError) and error.filename in (None, "uv"):
    return (
        "`uv` must be installed and available on PATH to package"
        f" `sdp.pythonEnvironment` ({error})"
    )
  if isinstance(error, subprocess.TimeoutExpired):
    stderr = error.stderr
    if isinstance(stderr, bytes):
      stderr = stderr.decode("utf-8", errors="replace")
    if isinstance(stderr, str) and stderr.strip():
      return (
          f"`uv pip install` timed out after {error.timeout}s: {stderr.strip()}"
      )
    return f"`uv pip install` timed out after {error.timeout}s."
  if isinstance(error, subprocess.CalledProcessError):
    stderr = error.stderr
    if isinstance(stderr, bytes):
      stderr = stderr.decode("utf-8", errors="replace")
    if isinstance(stderr, str) and stderr.strip():
      return f"{error}: {stderr.strip()}"
  return str(error)


def _ValidateAndPrepareSpec(
    model: pipeline_loader.SdpModelSpec,
    template_variables: models.TemplateVariables,
    source_description: str,
) -> tuple[Mapping[str, Any], Sequence[pathlib.Path], Sequence[str]]:
  """Validates `model`, its spec, Python env, Spark properties, and libraries."""
  effective_spec, spec_configuration = _LoadAndMergeEffectiveSpec(
      model, template_variables, source_description
  )
  requirements: list[str] = []
  if model.python_environment is not None:
    requirements = _LoadPythonRequirements(
        model.python_environment,
        model.project_directory,
        source_description,
    )
  _VerifyNoSecretManagerReferences(
      model, effective_spec, requirements, source_description
  )
  _ValidatePythonRequirements(requirements, source_description)
  _VerifySparkProperties(
      spec_configuration,
      model.execution_config.properties,
      source_description,
  )
  library_files = _ResolveAndValidateLibraries(
      effective_spec, model.project_directory, source_description
  )
  return effective_spec, library_files, requirements


def _LoadAndMergeEffectiveSpec(
    model: pipeline_loader.SdpModelSpec,
    template_variables: models.TemplateVariables,
    source_description: str,
) -> tuple[dict[str, Any], dict[str, str]]:
  """Loads the SDP spec from `specPath` and validates its fields."""
  effective_spec = _LoadRawSdpSpec(
      model, template_variables, source_description
  )
  _VerifyAllowedSpecFields(effective_spec, source_description)
  _VerifyOptionalSpecStringFields(effective_spec, source_description)
  if "name" not in effective_spec:
    effective_spec["name"] = model.id

  configuration = _NormalizeSpecConfiguration(
      effective_spec, source_description
  )
  _VerifyDatabaseAndSchemaCompatible(effective_spec, source_description)
  effective_spec["storage"] = _VerifyStorageUri(
      effective_spec.get("storage"), source_description
  )
  return effective_spec, configuration


def _LoadRawSdpSpec(
    model: pipeline_loader.SdpModelSpec,
    template_variables: models.TemplateVariables,
    source_description: str,
) -> dict[str, Any]:
  """Loads `model.spec_path` with its `{{ variable }}` template tags resolved.

  The spec goes through the same path as `pipeline.yaml`: the tags are masked
  before the YAML is parsed and resolved afterwards, so a variable value cannot
  add structure to the spec. A value that is exactly one tag takes the
  variable's value, with its type; tags inside a longer string or a mapping key
  are rendered as text.

  Args:
    model: The SDP data model whose `spec_path` to load.
    template_variables: The pipeline's template variables.
    source_description: Describes the data model for error messages.

  Returns:
    The resolved spec mapping.

  Raises:
    errors.PackagingError: If the spec cannot be loaded, a tag cannot be
      resolved, or two keys of a mapping resolve to the same key.
  """
  if model.spec_path.is_symlink() or not model.spec_path.is_file():
    raise errors.PackagingError(
        f"{source_description}: `specPath` '{model.spec_path}' must be an"
        " existing regular file."
    )
  try:
    raw_spec = pipeline_loader.LoadRawYamlMapping(model.spec_path)
    resolved_spec = pipeline_loader.ResolveTemplateTags(
        raw_spec,
        template_variables,
        f"{source_description} spec '{model.spec_path}'",
    )
  except errors.PipelineLoadError as e:
    raise errors.PackagingError(f"{source_description}: {e}") from e
  return dict(resolved_spec)


def _VerifyAllowedSpecFields(
    effective_spec: Mapping[Any, Any], source_description: str
) -> None:
  """Verifies `effective_spec` only defines supported top-level keys."""
  # `pyspark.pipelines.cli` rejects unknown top-level keys, so fail at deploy
  # time rather than on the cluster. Sort with `key=str` because YAML 1.1
  # parses unquoted keys such as `on:` as booleans.
  unknown_keys = sorted(set(effective_spec) - _ALLOWED_SPEC_FIELDS, key=str)
  if unknown_keys:
    raise errors.PackagingError(
        f"{source_description}: unsupported `spark-pipeline.yml` field(s)"
        f" {[str(key) for key in unknown_keys]}; allowed:"
        f" {sorted(_ALLOWED_SPEC_FIELDS)}."
    )


def _VerifyOptionalSpecStringFields(
    effective_spec: Mapping[str, Any], source_description: str
) -> None:
  """Verifies optional string fields in `effective_spec` when present."""
  for field in _OPTIONAL_STRING_SPEC_FIELDS:
    if field not in effective_spec:
      continue
    value = effective_spec[field]
    if not isinstance(value, str) or not value.strip():
      raise errors.PackagingError(
          f"{source_description}: `{field}` in `spark-pipeline.yml` must be a"
          " non-empty string."
      )


def _NormalizeSpecConfiguration(
    effective_spec: dict[str, Any], source_description: str
) -> dict[str, str]:
  """Validates and stringifies `configuration` in `effective_spec`."""
  raw_configuration = effective_spec.get("configuration")
  if raw_configuration is None:
    effective_spec.pop("configuration", None)
    return {}
  if not isinstance(raw_configuration, Mapping):
    raise errors.PackagingError(
        f"{source_description}: `configuration` in `spark-pipeline.yml` must"
        " be a mapping."
    )
  configuration: dict[str, str] = {}
  for key, value in raw_configuration.items():
    if not isinstance(key, str) or not key.strip():
      raise errors.PackagingError(
          f"{source_description}: `configuration` keys in `spark-pipeline.yml`"
          " must be non-empty strings."
      )
    if value is None:
      raise errors.PackagingError(
          f"{source_description}: `configuration.{key}` in"
          " `spark-pipeline.yml` must not be empty."
      )
    if not isinstance(value, (str, int, float, bool)):
      raise errors.PackagingError(
          f"{source_description}: `configuration.{key}` in"
          " `spark-pipeline.yml` must be a scalar value."
      )
    configuration[key] = _StringifyConfigValue(value)
  if configuration:
    effective_spec["configuration"] = configuration
  else:
    effective_spec.pop("configuration", None)
  return configuration


def _StringifyConfigValue(value: str | int | float | bool) -> str:
  """Renders a scalar configuration value the way Spark expects it."""
  if isinstance(value, bool):
    return str(value).lower()
  return str(value)


def _VerifyDatabaseAndSchemaCompatible(
    effective_spec: Mapping[str, Any], source_description: str
) -> None:
  """Verifies `database` and `schema` in `effective_spec` do not conflict."""
  has_database = effective_spec.get("database") is not None
  has_schema = effective_spec.get("schema") is not None
  if (
      has_database
      and has_schema
      and effective_spec["database"] != effective_spec["schema"]
  ):
    raise errors.PackagingError(
        f"{source_description}: conflicting `database`"
        f" ('{effective_spec['database']}') and `schema`"
        f" ('{effective_spec['schema']}') in `spark-pipeline.yml`."
    )


def _VerifyStorageUri(storage: Any, source_description: str) -> str:
  """Verifies `storage` is a `gs://` bucket or object URI; returns it stripped.

  Bucket and object names are checked with `storage_util`, which applies the
  Cloud Storage naming rules.

  Args:
    storage: The `storage` value of `spark-pipeline.yml`.
    source_description: Describes the data model for error messages.

  Returns:
    The stripped URI.

  Raises:
    errors.PackagingError: If `storage` is not a string or not a valid `gs://`
      URI.
  """
  storage_uri = storage.strip() if isinstance(storage, str) else ""
  try:
    object_ref = storage_util.ObjectReference.FromUrl(
        storage_uri, allow_empty_object=True
    )
    storage_util.ValidateBucketUrl(object_ref.bucket)
  except ValueError as e:
    raise errors.PackagingError(
        f"{source_description}: `spark-pipeline.yml` must set `storage` to a"
        f" valid `gs://` URI (got '{storage}'): {e}"
    ) from e
  return storage_uri


def _LoadPythonRequirements(
    python_env: pipeline_loader.SdpPythonEnvironment,
    project_directory: pathlib.Path,
    source_description: str,
) -> list[str]:
  """Extracts active non-comment requirement specifiers from `python_env`."""
  has_path = python_env.requirements_path is not None
  has_inline = bool(python_env.requirements)
  if has_path == has_inline:
    raise errors.PackagingError(
        f"{source_description}: `pythonEnvironment` must specify exactly one of"
        " `requirementsPath` or `requirements`."
    )
  if python_env.requirements_path is not None:
    return _LoadRequirementsFile(
        python_env.requirements_path, project_directory, source_description
    )
  return _LoadInlineRequirements(python_env.requirements, source_description)


def _LoadRequirementsFile(
    requirements_path: pathlib.Path,
    project_directory: pathlib.Path,
    source_description: str,
) -> list[str]:
  """Reads and extracts active requirement lines from `requirements_path`."""
  try:
    if _HasSymlinkInRequirementsPath(requirements_path, project_directory):
      raise errors.PackagingError(
          f"{source_description}: `requirementsPath` '{requirements_path}' must"
          " not be a symlink or inside a symlinked directory."
      )
    if not requirements_path.exists():
      raise errors.PackagingError(
          f"{source_description}: `requirementsPath` '{requirements_path}' does"
          " not exist."
      )
    if not requirements_path.is_file():
      raise errors.PackagingError(
          f"{source_description}: `requirementsPath` '{requirements_path}' is"
          " not a regular file."
      )
    raw_text = requirements_path.read_text(encoding="utf-8-sig")
  except (OSError, UnicodeDecodeError) as e:
    raise errors.PackagingError(
        f"{source_description}: failed to read `requirementsPath`"
        f" '{requirements_path}': {e}"
    ) from e

  if "\x00" in raw_text:
    raise errors.PackagingError(
        f"{source_description}: `requirementsPath` '{requirements_path}' must"
        " not contain NUL bytes."
    )
  active_requirements = [
      spec
      for raw_line in _LINE_SPLIT_RE.split(raw_text)
      if (spec := _StripRequirementComment(raw_line))
  ]
  if not active_requirements:
    raise errors.PackagingError(
        f"{source_description}: `requirementsPath` '{requirements_path}' must"
        " contain at least one requirement."
    )
  return active_requirements


def _StripRequirementComment(raw_line: str) -> str:
  """Strips ASCII horizontal whitespace and pip-style `#` comments."""
  stripped = raw_line.strip(_ASCII_HWS)
  if not stripped or stripped.startswith("#"):
    return ""
  return _INLINE_COMMENT_RE.split(stripped, maxsplit=1)[0].strip(_ASCII_HWS)


def _HasSymlinkInRequirementsPath(
    requirements_path: pathlib.Path, project_directory: pathlib.Path
) -> bool:
  """Returns True if `requirements_path` is or traverses a symlink."""
  if requirements_path.is_symlink():
    return True
  shared_prefix_len = 0
  for req_part, proj_part in zip(
      requirements_path.parts, project_directory.parts, strict=False
  ):
    if req_part != proj_part:
      break
    shared_prefix_len += 1
  if ".." in requirements_path.parts[shared_prefix_len:]:
    return True
  req_abs = pathlib.Path(os.path.abspath(requirements_path))
  proj_abs = pathlib.Path(os.path.abspath(project_directory))
  try:
    common = pathlib.Path(os.path.commonpath((req_abs, proj_abs)))
  except ValueError:
    common = pathlib.Path(req_abs.anchor)
  return common.is_symlink() or models.HasSymlinkAncestor(
      common, req_abs.relative_to(common)
  )


def _LoadInlineRequirements(
    requirements: Sequence[str], source_description: str
) -> list[str]:
  """Extracts active requirement specifiers from inline `requirements`."""
  active_requirements: list[str] = []
  for item in requirements:
    if any(ch in _DISALLOWED_INLINE_LINEBREAKS for ch in item):
      raise errors.PackagingError(
          f"{source_description}: `pythonEnvironment.requirements` entry"
          f" '{item}' must be a single-line requirement specifier."
      )
    active_spec = _StripRequirementComment(item)
    if not active_spec:
      raise errors.PackagingError(
          f"{source_description}: `pythonEnvironment.requirements` entries must"
          " not be empty or comments."
      )
    active_requirements.append(active_spec)
  return active_requirements


def _ValidatePythonRequirements(
    requirements: Sequence[str], source_description: str
) -> None:
  """Verifies every active requirement is a PyPI package specifier."""
  for spec in requirements:
    if not _IsSupportedPyPiRequirement(spec):
      raise errors.PackagingError(
          f"{source_description}: unsupported requirement '{spec}'; only PyPI"
          " package requirement specifiers are supported (pip options, local"
          " paths, and URL/VCS references are not allowed)."
      )


def _IsSupportedPyPiRequirement(spec: str) -> bool:
  """Returns True if `spec` is not a pip option, path, archive, or URL/VCS."""
  if (
      not spec
      or spec.lower().startswith(_DISALLOWED_REQ_PREFIXES)
      or any(sub in spec for sub in _DISALLOWED_REQ_SUBSTRINGS)
      or any(ch != "\t" and (ord(ch) < 32 or ord(ch) >= 127) for ch in spec)
  ):
    return False
  req_part = spec.partition(";")[0].strip(_ASCII_HWS)
  if not req_part or _INLINE_PIP_OPTION_RE.search(spec):
    return False
  package_name = _REQUIREMENT_NAME_SPLIT_RE.split(req_part, maxsplit=1)[
      0
  ].lower()
  if not package_name or package_name in (".", ".."):
    return False
  return not package_name.endswith(_LOCAL_PACKAGE_SUFFIXES)


def _VerifyNoSecretManagerReferences(
    model: pipeline_loader.SdpModelSpec,
    effective_spec: Mapping[str, Any],
    requirements: Sequence[str],
    source_description: str,
) -> None:
  """Rejects Secret Manager resource strings in `model` and its spec."""
  values_to_scan: list[str] = []
  _CollectStrings(model.execution_config.subnetwork, values_to_scan)
  _CollectStrings(model.execution_config.properties, values_to_scan)
  _CollectStrings(effective_spec, values_to_scan)
  _CollectStrings(model.execution_config.jar_uris, values_to_scan)
  _CollectStrings(model.execution_config.archive_uris, values_to_scan)
  _CollectStrings(requirements, values_to_scan)
  for val in values_to_scan:
    if _SECRET_MANAGER_RE.search(val.strip()):
      raise errors.PackagingError(
          f"{source_description}: Secret Manager references ('{val}') are not"
          " supported in SDP."
      )


def _CollectStrings(value: Any, out: list[str]) -> None:
  """Recursively appends string keys and values from `value` into `out`."""
  if isinstance(value, str):
    out.append(value)
  elif isinstance(value, Mapping):
    for k, v in value.items():
      _CollectStrings(k, out)
      _CollectStrings(v, out)
  elif isinstance(value, Sequence) and not isinstance(
      value, (bytes, bytearray)
  ):
    for item in value:
      _CollectStrings(item, out)


def _VerifySparkProperties(
    spec_configuration: Mapping[str, str],
    serverless_properties: Mapping[str, str],
    source_description: str,
) -> None:
  """Enforces the two-tier Spark property blocklist across spec and batch."""
  _VerifySpecSparkConfiguration(spec_configuration, source_description)
  _VerifyServerlessSparkProperties(serverless_properties, source_description)


def _VerifySpecSparkConfiguration(
    spec_configuration: Mapping[str, str],
    source_description: str,
) -> None:
  """Verifies `spark-pipeline.yml` `configuration` Spark properties."""
  for key in spec_configuration:
    lookup_key = key.strip().removeprefix("spark:")
    _VerifyCommonSparkPropertyRestrictions(
        lookup_key,
        key,
        "`spark-pipeline.yml` `configuration`",
        source_description,
    )
    if lookup_key in _LAUNCH_TIME_SPARK_PROPERTIES or lookup_key.startswith(
        _LAUNCH_TIME_SPARK_PREFIXES
    ):
      raise errors.PackagingError(
          f"{source_description}: launch-time Spark property `{key}` in"
          " `spark-pipeline.yml` `configuration` has no effect after JVM"
          " startup; move it to `executionConfig.properties`."
      )


def _VerifyServerlessSparkProperties(
    serverless_properties: Mapping[str, str],
    source_description: str,
) -> None:
  """Verifies `executionConfig.properties` Spark properties."""
  for key, value in serverless_properties.items():
    if not key:
      raise errors.PackagingError(
          f"{source_description}: `executionConfig.properties` keys must be"
          " non-empty strings."
      )
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in key):
      raise errors.PackagingError(
          f"{source_description}: `executionConfig.properties` key '{key}' must"
          " not contain whitespace or control characters."
      )
    if ":" in key:
      raise errors.PackagingError(
          f"{source_description}: `executionConfig.properties` key '{key}' must"
          " not contain ':' (Dataproc Serverless namespaces properties"
          " automatically)."
      )
    if "\x00" in value:
      raise errors.PackagingError(
          f"{source_description}: `executionConfig.properties` value for"
          f" '{key}' must be a string without NUL characters."
      )
    _VerifyCommonSparkPropertyRestrictions(
        key,
        key,
        "`executionConfig.properties`",
        source_description,
    )
    if key.startswith(_ENV_SPARK_PROPERTY_PREFIXES) and (
        "\n" in value or "\r" in value
    ):
      raise errors.PackagingError(
          f"{source_description}: `executionConfig.properties` value for"
          f" '{key}' must not contain newline characters."
      )


def _VerifyCommonSparkPropertyRestrictions(
    lookup_key: str,
    raw_key: str,
    location: str,
    source_description: str,
) -> None:
  """Rejects dedicated-field, managed, or malformed env Spark properties."""
  if lookup_key in _DEDICATED_FIELD_SPARK_PROPERTIES:
    field_hint = _DEDICATED_FIELD_SPARK_PROPERTIES[lookup_key]
    raise errors.PackagingError(
        f"{source_description}: `{raw_key}` is not allowed in {location}; use"
        f" {field_hint} on the dataModel instead."
    )
  _VerifyEnvSparkPropertyKey(lookup_key, raw_key, location, source_description)
  if _IsManagedSparkProperty(lookup_key):
    raise errors.PackagingError(
        f"{source_description}: Spark property `{raw_key}` in {location} is"
        " managed by Serverless Spark and cannot be overridden."
    )


def _VerifyEnvSparkPropertyKey(
    lookup_key: str,
    raw_key: str,
    location: str,
    source_description: str,
) -> None:
  """Verifies `spark.dataproc.driverEnv.*` / `spark.executorEnv.*` env names."""
  for prefix in _ENV_SPARK_PROPERTY_PREFIXES:
    if lookup_key.startswith(prefix) and not _ENV_VAR_NAME_RE.fullmatch(
        lookup_key[len(prefix) :]
    ):
      raise errors.PackagingError(
          f"{source_description}: {location} key '{raw_key}' must specify a"
          f" valid environment variable name after '{prefix}'."
      )


def _IsManagedSparkProperty(key: str) -> bool:
  """Returns True if `key` is a Spark property managed by Serverless Spark."""
  if key in _HARD_BLOCKED_SPARK_PROPERTIES or key.startswith("spark.submit."):
    return True
  for prefix in _ENV_SPARK_PROPERTY_PREFIXES:
    if key.startswith(prefix):
      return key[len(prefix) :] in _RESERVED_ENV_VARS
  return False


def _ResolveAndValidateLibraries(
    effective_spec: dict[str, Any],
    project_directory: pathlib.Path,
    source_description: str,
    *,
    verify_python_syntax: bool = True,
) -> list[pathlib.Path]:
  """Resolves `libraries` globs in `effective_spec` and validates `.py`/`.sql`.

  Requires each entry to use the canonical `{"glob": {"include": <pattern>}}`
  shape accepted by `pyspark.pipelines.cli`, and matches files the way the
  runtime does (see `_NormalizeLibraryPattern`).

  Args:
    effective_spec: The merged spec mapping; mutated in place.
    project_directory: Directory that glob patterns are resolved against.
    source_description: Human-readable model description for error messages.
    verify_python_syntax: Whether to parse matched `.py` files with `ast.parse`.

  Returns:
    The sorted, de-duplicated list of matched library files.

  Raises:
    errors.PackagingError: If `libraries` is missing/empty, an entry has an
      unsupported shape, a pattern is empty, uses backslashes, is absolute,
      traverses upward, or is not a form the runtime accepts, matches no files,
      matches a symlink (or file under a symlinked directory) or a
      non-`.py`/`.sql` file, or a `.py` file has a syntax error.
  """
  raw_libraries = effective_spec.get("libraries")
  if not isinstance(raw_libraries, list) or not raw_libraries:
    raise errors.PackagingError(
        f"{source_description}: `spark-pipeline.yml` must define a non-empty"
        " `libraries` list."
    )
  resolved_project_dir = project_directory.resolve()
  matched_files: set[pathlib.Path] = set()
  canonical_libraries: list[dict[str, Any]] = []
  for entry in raw_libraries:
    pattern = _GetLibraryPattern(entry, source_description)
    canonical_libraries.append({"glob": {"include": pattern}})
    runtime_pattern = _NormalizeLibraryPattern(pattern, source_description)
    matches = [
        p
        for p in project_directory.glob(runtime_pattern)
        if (p.is_symlink() or p.is_file())
        and not _IsIgnoredGlobArtifact(p.relative_to(project_directory))
    ]
    if not matches:
      raise errors.PackagingError(
          f"{source_description}: `libraries` pattern '{pattern}' matched 0"
          f" files in '{project_directory}'."
      )
    for match_path in matches:
      _VerifyMatchedLibraryFile(
          match_path,
          pattern,
          project_directory,
          resolved_project_dir,
          source_description,
          verify_python_syntax=verify_python_syntax,
      )
      matched_files.add(match_path)
  effective_spec["libraries"] = canonical_libraries
  return sorted(
      matched_files,
      key=lambda p: p.relative_to(project_directory).as_posix(),
  )


def _GetLibraryPattern(entry: Any, source_description: str) -> str:
  """Returns the pattern from a `{glob: {include: <pattern>}}` entry."""
  pattern: Any = None
  if isinstance(entry, Mapping) and set(entry) == {"glob"}:
    glob_value = entry.get("glob")
    if isinstance(glob_value, Mapping) and set(glob_value) == {"include"}:
      pattern = glob_value.get("include")
  if not isinstance(pattern, str):
    raise errors.PackagingError(
        f"{source_description}: unsupported `libraries` entry '{entry}' in"
        " `spark-pipeline.yml`; expected `{glob: {include: <pattern>}}`."
    )
  pattern = pattern.strip()
  if not pattern:
    raise errors.PackagingError(
        f"{source_description}: `libraries` pattern must not be empty."
    )
  return pattern


def _NormalizeLibraryPattern(pattern: str, source_description: str) -> str:
  """Returns the pattern `pyspark.pipelines` globs with, or raises.

  Mirrors `pyspark.pipelines.cli.validate_patch_glob_pattern` (Spark 4.1): a
  pattern is either a literal file path (no wildcards) or a literal directory
  followed by `/**`, which the runtime rewrites to `<dir>/**/*`. Globbing the
  rewritten pattern also sidesteps the Python 3.13 change that made a trailing
  `**` match files, so the CLI matches the same files on every supported
  Python version.

  Args:
    pattern: The `libraries[].glob.include` pattern as written by the user.
    source_description: Human-readable model description for error messages.

  Returns:
    The relative pattern to pass to `pathlib.Path.glob`.

  Raises:
    errors.PackagingError: If the pattern uses backslashes, is absolute,
      traverses upward, or is not one of the two forms the runtime accepts.
  """
  if "\\" in pattern:
    raise errors.PackagingError(
        f"{source_description}: `libraries` pattern '{pattern}' must use"
        " forward slashes (`/`), not backslashes (`\\`)."
    )
  posix_path = pathlib.PurePosixPath(pattern)
  windows_path = pathlib.PureWindowsPath(posix_path.as_posix())
  if posix_path.is_absolute() or bool(windows_path.drive):
    raise errors.PackagingError(
        f"{source_description}: `libraries` pattern '{pattern}' must be"
        " relative to the directory of `spark-pipeline.yml`."
    )
  if ".." in posix_path.parts:
    raise errors.PackagingError(
        f"{source_description}: `libraries` pattern '{pattern}' must not"
        " contain `..` path traversal."
    )
  if posix_path.parts and not pattern.endswith("/"):
    relative_pattern = posix_path.as_posix()
    if not glob.has_magic(relative_pattern):
      return relative_pattern
    if relative_pattern.endswith("/**") and not glob.has_magic(
        relative_pattern[: -len("/**")]
    ):
      return relative_pattern + "/*"
  raise errors.PackagingError(
      f"{source_description}: `libraries` pattern '{pattern}' is not supported"
      " by `pyspark.pipelines`; use a file path or a directory followed by"
      " `/**` (for example `transformations/**`)."
  )


def _IsIgnoredGlobArtifact(relative_path: pathlib.Path) -> bool:
  """Returns True if `relative_path` is a bytecode/cache artifact."""
  if _IGNORED_GLOB_DIR_NAMES.intersection(relative_path.parts):
    return True
  if relative_path.name in _IGNORED_GLOB_FILE_NAMES:
    return True
  return relative_path.suffix in _IGNORED_GLOB_SUFFIXES


def _VerifyMatchedLibraryFile(
    match_path: pathlib.Path,
    pattern: str,
    project_directory: pathlib.Path,
    resolved_project_dir: pathlib.Path,
    source_description: str,
    *,
    verify_python_syntax: bool = True,
) -> None:
  """Validates a single library file matched by `pattern`."""
  relative_path = match_path.relative_to(project_directory)
  if match_path.is_symlink() or models.HasSymlinkAncestor(
      project_directory, relative_path
  ):
    raise errors.PackagingError(
        f"{source_description}: library file '{match_path}' must not be a"
        " symlink or inside a symlinked directory."
    )
  try:
    match_path.resolve().relative_to(resolved_project_dir)
  except ValueError as e:
    raise errors.PackagingError(
        f"{source_description}: library file '{match_path}' escapes"
        f" '{project_directory}'."
    ) from e
  if match_path.suffix not in _ALLOWED_LIBRARY_SUFFIXES:
    raise errors.PackagingError(
        f"{source_description}: library file '{match_path.name}' matched"
        f" by '{pattern}' has unsupported extension '{match_path.suffix}';"
        " only `.py` and `.sql` files are allowed in `libraries`."
    )
  if verify_python_syntax and match_path.suffix == ".py":
    _VerifyPythonSyntax(match_path, source_description)


def _VerifyPythonSyntax(
    file_path: pathlib.Path, source_description: str
) -> None:
  """Parses `file_path` with `ast.parse` to catch syntax errors pre-flight."""
  try:
    source_bytes = file_path.read_bytes()
  except OSError as e:
    raise errors.PackagingError(
        f"{source_description}: failed to read library file '{file_path}': {e}"
    ) from e
  try:
    ast.parse(source_bytes, filename=str(file_path))
  except (SyntaxError, ValueError, RecursionError) as e:
    raise errors.PackagingError(
        f"{source_description}: Python syntax error in '{file_path}': {e}"
    ) from e


def _CreateSdpBundleZip(
    model: pipeline_loader.SdpModelSpec,
    model_staging_dir: pathlib.Path,
    effective_spec: Mapping[str, Any],
    library_files: Sequence[pathlib.Path],
    source_description: str,
) -> models.StagedFile:
  """Writes the deterministic `sdp_bundle.zip` archive."""
  bundle_path = model_staging_dir / BUNDLE_ARCHIVE_NAME

  # `yaml.dump` uses YAML 1.2 while `pyspark.pipelines.cli` loads YAML 1.1;
  # quoting every scalar (all normalized spec scalars are `str`) keeps values
  # like `"no"`, `"on"`, or `"12:00"` from being coerced to `bool` or `int`.
  spec_bytes = yaml.dump(dict(effective_spec), default_style='"').encode(
      "utf-8"
  )
  entries: list[tuple[str, bytes]] = [(EFFECTIVE_SPEC_FILE_NAME, spec_bytes)]
  try:
    for file_path in library_files:
      rel_posix = file_path.relative_to(model.project_directory).as_posix()
      entries.append((rel_posix, file_path.read_bytes()))
    _WriteDeterministicZip(bundle_path, entries, source_description)
    sha256 = models.ComputeSha256(bundle_path)
  except OSError as e:
    raise errors.PackagingError(
        f"{source_description}: failed to package '{model.project_directory}'"
        f" into '{bundle_path}': {e}"
    ) from e
  # `relative_path` is relative to the model's prefix: the deployer uploads
  # every staged file under `<version_prefix>/<model>/`.
  return models.StagedFile(
      local_path=bundle_path,
      relative_path=BUNDLE_ARCHIVE_NAME,
      sha256=sha256,
  )


def _WriteDeterministicZip(
    zip_path: pathlib.Path,
    entries: Sequence[tuple[str, bytes]],
    source_description: str,
) -> None:
  """Writes `entries` and parent dirs into `zip_path` deterministically."""
  all_entries: dict[str, bytes] = {}
  for arcname, data in entries:
    if arcname in all_entries:
      raise errors.PackagingError(
          f"{source_description}: duplicate archive entry '{arcname}' in"
          f" `{BUNDLE_ARCHIVE_NAME}`."
      )
    all_entries[arcname] = data
    for parent in pathlib.PurePosixPath(arcname).parents:
      if parent != pathlib.PurePosixPath("."):
        all_entries.setdefault(f"{parent.as_posix()}/", b"")

  with zipfile.ZipFile(zip_path, mode="w") as zf:
    for arcname, data in sorted(all_entries.items()):
      info = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_TIMESTAMP)
      info.create_system = _ZIP_CREATE_SYSTEM_UNIX
      info.compress_type = zipfile.ZIP_STORED
      info.external_attr = (
          _ZIP_DIR_EXTERNAL_ATTR
          if arcname.endswith("/")
          else _ZIP_FILE_EXTERNAL_ATTR
      )
      zf.writestr(info, data)
