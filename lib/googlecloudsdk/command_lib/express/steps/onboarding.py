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
"""Starter Tier project onboarding step for `gcloud alpha express`."""

from __future__ import annotations

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.cloudresourcemanager import projects_api
from googlecloudsdk.api_lib.onboarding import session_orchestration
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import project_tags
from googlecloudsdk.command_lib.express.steps import base as step_base
from googlecloudsdk.command_lib.onboarding import api_keys
from googlecloudsdk.command_lib.onboarding import exceptions as onboarding_exceptions
from googlecloudsdk.command_lib.onboarding import express as express_onboarding
from googlecloudsdk.command_lib.onboarding import user_inputs
from googlecloudsdk.command_lib.projects import util as projects_cmd_util
from googlecloudsdk.core import log


def _ResolveStringProjectId(raw_project: str) -> str:
  """Resolves a numeric project number to its string `projectId` if needed."""
  if not raw_project.isdigit():
    return raw_project
  project_ref = projects_cmd_util.ParseProject(raw_project)
  try:
    project_msg = projects_api.Get(
        project_ref, disable_api_enablement_check=True
    )
  except apitools_exceptions.Error as e:
    log.debug(
        'Unable to resolve string projectId for [%s]: %s', raw_project, e
    )
    return raw_project
  if project_msg and project_msg.projectId:
    return project_msg.projectId
  return raw_project


class OnboardingStep:
  """Resolves an existing configured project or provisions Starter Tier."""

  name = 'onboarding'

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns True; project resolution always runs."""
    del ctx
    return True

  def Run(self, ctx: context.InitContext) -> step_base.StepResult:
    """Reuses `cloud-express.yaml` project if present, else runs OaaS."""
    ef = ctx.LoadInitialMetadata()
    existing_project = ef.EffectiveProjectId()
    if existing_project:
      ctx.project_id = existing_project
      if ctx.region:
        ctx.cloud_region = ctx.region.strip().lower()
      else:
        ctx.cloud_region = project_tags.GetPreferredRegion(existing_project)
      log.status.Print(
          f'Using project [{existing_project}] from [{ef.path}].'
      )
      return step_base.StepResult(status=step_base.STATUS_DONE)

    with base.WithLegacyQuota():
      client = apis.GetClientInstance('useronboarding', 'v1alpha')
      messages = apis.GetMessagesModule('useronboarding', 'v1alpha')
      intent = messages.OnboardingIntent(
          xpId=express_onboarding.STARTER_TIER_XP_ID
      )
      try:
        session = session_orchestration.ResolveAndOrchestrateSession(
            intent=intent,
            client=client,
            messages=messages,
            auto_accept_tos_ids=ctx.auto_accept_tos_ids,
            selected_region_name=ctx.region,
            create_new_project=ctx.create_new_project,
        )
      except apitools_exceptions.HttpError as e:
        if express_onboarding.IsExperienceDisabledError(e):
          raise onboarding_exceptions.ExperienceDisabledError(
              express_onboarding.FEATURE_DISABLED_MESSAGE
          ) from e
        raise

      project_resource = express_onboarding.GetProject(session)
      if not project_resource:
        raise onboarding_exceptions.SessionProtocolError(
            'Session completed successfully, but no project was returned.'
        )

      raw_project = project_resource.removeprefix('projects/')
      project_id = _ResolveStringProjectId(raw_project)
      ctx.project_id = project_id

      session_region = (
          session.cloudRegion.name if session.cloudRegion else None
      )
      if session_region:
        ctx.cloud_region = session_region
      elif ctx.region:
        ctx.cloud_region = ctx.region.strip().lower()
      else:
        ctx.cloud_region = project_tags.GetPreferredRegion(project_id)

      log.status.Print(
          f'Project ready: {user_inputs.FormatProject(session.project)}.'
      )
      api_keys.PrintMapsDemoApiKeys(f'projects/{project_id}')
      return step_base.StepResult(status=step_base.STATUS_DONE)
