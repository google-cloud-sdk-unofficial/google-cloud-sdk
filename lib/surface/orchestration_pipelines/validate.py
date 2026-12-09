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
"""Command to validate orchestration pipeline configurations."""

import argparse
from collections.abc import Mapping
import pathlib
from typing import Any

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base as calliope_base
from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.orchestration_pipelines import deployment_model
from googlecloudsdk.command_lib.orchestration_pipelines import gcp_deployer
from googlecloudsdk.command_lib.orchestration_pipelines.handlers import registry
from googlecloudsdk.command_lib.orchestration_pipelines.serverless_orchestration import validator as serverless_validator
from googlecloudsdk.command_lib.orchestration_pipelines.tools import gcs_utils
from googlecloudsdk.command_lib.orchestration_pipelines.tools import yaml_processor
from googlecloudsdk.core import exceptions as core_exceptions


def _validate_artifact_bucket(env, _, pipeline_models):
  """Validates that the GCS bucket for the environment exists and is accessible."""
  if not (
      env
      and env.artifact_storage
      and env.artifact_storage.bucket
      and pipeline_models
  ):
    return

  gcs_utils.ValidateBucketExistsAndHasPermissions(env.artifact_storage.bucket)


DEPLOYMENT_FILE_NAME = "deployment.yaml"
_L1_VALIDATION_TIP = (
    "Tip: If you encounter this error, please ensure you have updated to the"
    " latest version of the Google Cloud CLI (gcloud), as older"
    " installations may lack support for newly introduced pipeline fields."
    " You can verify your available components and versions by running"
    " `gcloud version` in your terminal."
)


@calliope_base.DefaultUniverseOnly
@calliope_base.ReleaseTracks(calliope_base.ReleaseTrack.BETA)
class Validate(calliope_base.Command):
  """Validate orchestration pipeline configurations against schemas."""

  @classmethod
  def Args(cls, parser):
    parser.add_argument(
        "--environment",
        help="The target environment of the pipeline, as defined in"
        " deployment.yaml.",
    )
    parser.add_argument(
        "--pipeline-paths",
        metavar="PATH",
        type=arg_parsers.ArgList(),
        help="The list of relative pipeline YAML file paths to validate.",
    )

    parser.add_argument(
        "--mode",
        choices=["syntax-only", "full"],
        default="full",
        help=(
            "The validation mode to use. 'syntax-only' checks the syntax"
            " and type correctness of the pipeline YAML files. 'full' performs"
            " 'syntax-only' validation and adds semantic checks for referenced"
            " resources such as Cloud project, Composer environment, and"
            " other resources in both deployment and pipeline YAML files."
            " Default mode is 'full'."
        ),
    )
    yaml_processor.add_substitution_flags(parser)

  def Run(self, args: argparse.Namespace) -> Mapping[str, Any] | None:
    if serverless_validator.IsServerlessOrchestrationValidation(args):
      return serverless_validator.Validate(args)

    work_dir = pathlib.Path.cwd()

    # 1. Collect all variables from substitutions file and environment variables
    external_vars = yaml_processor.collect_external_vars(
        args=args, bundle_path=work_dir
    )

    # 2. Setup validation contexts based on provided arguments.
    # Each context contains an environment, combined variables, pipeline paths,
    # and resources specific to that context.
    validation_contexts = []
    error_environments = {}
    if args.environment:
      deployment_path = work_dir / DEPLOYMENT_FILE_NAME
      _, combined_variables, environment = yaml_processor.parse_deployment(
          str(deployment_path), args.environment, external_vars
      )
      pipeline_paths_in_deployment = (
          [p.source for p in environment.pipelines]
          if getattr(environment, "pipelines", None)
          else []
      )

      # Check if all the pipeline paths specified in the command are a
      # subset of the pipelines in the deployment environment. If not, raise
      # an error.
      if not args.pipeline_paths:
        pipeline_paths = pipeline_paths_in_deployment
      else:
        pipeline_paths = args.pipeline_paths
        for pipeline_path in pipeline_paths:
          if pipeline_path not in pipeline_paths_in_deployment:
            raise calliope_exceptions.BadArgumentException(
                "--pipeline-paths",
                f"Pipeline path '{pipeline_path}' not found in deployment "
                f"environment '{args.environment}'."
            )
      validation_contexts.append({
          "env": environment,
          "combined_vars": combined_variables,
          "pipeline_paths": pipeline_paths,
          "resources": environment.resources if environment else [],
          "name": args.environment,
      })
    elif args.pipeline_paths:
      # Validating pipelines without an explicit environment context.
      validation_contexts.append({
          "env": None,
          "combined_vars": external_vars,
          "pipeline_paths": args.pipeline_paths,
          "resources": [],
          "name": "provided pipelines",
      })
    else:
      all_environments_dict, error_environments = (
          yaml_processor.load_all_environments(
              work_dir / DEPLOYMENT_FILE_NAME,
              external_vars,
          )
      )
      if not all_environments_dict:
        print("No environments found in deployment.yaml.")
        return

      for env_name, env in all_environments_dict.items():
        yaml_processor.validate_environment(env, env_name)
        combined_variables = {
            "project": env.project,
            "region": env.region,
            **(env.variables if env.variables else {}),
        }
        pipeline_paths = (
            [p.source for p in env.pipelines]
            if getattr(env, "pipelines", None)
            else []
        )
        validation_contexts.append({
            "env": env,
            "combined_vars": combined_variables,
            "pipeline_paths": pipeline_paths,
            "resources": env.resources if env else [],
            "name": env_name,
        })

    if not validation_contexts:
      print("No pipelines or environments to validate.")
      return

    # 3. Perform L1 syntax validation for each context.
    try:
      for context in validation_contexts:
        env = context["env"]
        combined_vars = context["combined_vars"]
        pipeline_paths = context["pipeline_paths"]
        resources = context["resources"]
        env_name = context["name"]
        has_environment = env is not None
        pipeline_models = []

        captured_vars = set()
        if env:
          for r in env.resources:
            if isinstance(r, deployment_model.ResourceModel):
              for c in r.capture:
                captured_vars.add(c.variable)

        if pipeline_paths:
          pipeline_models = yaml_processor.validate_pipeline_l1(
              work_dir,
              pipeline_paths,
              combined_vars,
              allowed_missing=captured_vars,
          )
        context["pipeline_models"] = pipeline_models

        if has_environment:
          for resource in resources:
            if resource.type == "resourceProfile":
              continue
            handler = registry.GetHandler(resource, env)
            gcp_deployer.validate_gcp_resource_l1(handler)

        if has_environment:
          print(
              "Successfully finished syntax validation for pipelines and"
              f" resources in deployment environment '{env_name}'."
          )
        elif args.pipeline_paths:
          print(
              "Successfully finished syntax validation for all provided"
              " pipelines."
          )
    except Exception as e:
      msg = f"{e}\n\n{_L1_VALIDATION_TIP}"
      try:
        new_exc = type(e)(msg)
      except TypeError:
        new_exc = core_exceptions.Error(msg)
      if hasattr(e, "exit_code"):
        new_exc.exit_code = e.exit_code
      raise new_exc from e

    if error_environments:
      print("Errors found while parsing deployment file:")
      for env, e in error_environments.items():
        print(f"  Environment '{env}': {e}")

    if args.mode == "syntax-only":
      return

    # 4. Perform L2 semantic validation for each context.
    for context in validation_contexts:
      env = context["env"]
      pipeline_models = context["pipeline_models"]
      resources = context["resources"]
      env_name = context["name"]
      combined_vars = context["combined_vars"]
      has_environment = env is not None

      _validate_artifact_bucket(env, env_name, pipeline_models)

      if pipeline_models:
        yaml_processor.validate_pipeline_l2(
            work_dir,
            pipeline_models,
            env,
        )

      if has_environment:
        for resource in resources:
          if resource.type == "resourceProfile":
            continue
          handler = registry.GetHandler(resource, env)
          gcp_deployer.validate_gcp_resource_l2(handler, combined_vars)

      if has_environment:
        print(
            "Successfully finished full validation for all pipelines and"
            f" resources in deployment environment '{env_name}'."
        )
      elif args.pipeline_paths:
        print(
            "Successfully finished full validation for all provided pipelines."
        )
