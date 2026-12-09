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
"""Pipeline steps for `gcloud alpha express` commands."""

from __future__ import annotations

from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import metadata as express_metadata
from googlecloudsdk.command_lib.express.steps import base as step_base


ValidateInitFlags = context.ValidateInitFlags


def ProjectSetupSteps() -> tuple[step_base.Step, ...]:
  """Returns the project-only steps used by `express projects create`."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express.steps import credentials
  from googlecloudsdk.command_lib.express.steps import metadata as metadata_step
  from googlecloudsdk.command_lib.express.steps import onboarding
  from googlecloudsdk.command_lib.express.steps import project_config
  # pylint: enable=g-import-not-at-top

  return (
      credentials.CredentialsStep(),
      onboarding.OnboardingStep(),
      project_config.ProjectConfigStep(),
      metadata_step.MetadataStep(),
  )


def InitSteps() -> tuple[step_base.Step, ...]:
  """Returns the full app + project steps used by `express init`."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express.steps import client_app
  from googlecloudsdk.command_lib.express.steps import credentials
  from googlecloudsdk.command_lib.express.steps import metadata as metadata_step
  from googlecloudsdk.command_lib.express.steps import onboarding
  from googlecloudsdk.command_lib.express.steps import project_config
  # pylint: enable=g-import-not-at-top

  return (
      credentials.CredentialsStep(),
      onboarding.OnboardingStep(),
      project_config.ProjectConfigStep(),
      client_app.ClientAppStep(),
      metadata_step.MetadataStep(),
  )


def RunProjectOnboarding(
    ctx: context.InitContext,
) -> dict[str, express_metadata.FieldValue | None]:
  """Runs the project-only onboarding pipeline (`express projects create`)."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express.steps import metadata as metadata_step
  # pylint: enable=g-import-not-at-top

  step_base.RunPipeline(
      ProjectSetupSteps(),
      ctx,
      flush_fn=metadata_step.FlushPartialMetadata,
  )
  return ctx.ToResultDict()


def RunExpressInit(
    ctx: context.InitContext,
) -> dict[str, express_metadata.FieldValue | None]:
  """Runs the full Express app + project pipeline (`express init`)."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express.steps import metadata as metadata_step
  # pylint: enable=g-import-not-at-top

  ValidateInitFlags(ctx)
  step_base.RunPipeline(
      InitSteps(),
      ctx,
      flush_fn=metadata_step.FlushPartialMetadata,
  )
  return ctx.ToResultDict()
