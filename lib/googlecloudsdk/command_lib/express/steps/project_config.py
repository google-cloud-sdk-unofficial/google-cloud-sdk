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
"""Default gcloud project configuration step for `gcloud alpha express`."""

from __future__ import annotations

from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express.steps import base as step_base
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core.console import console_io


class ProjectConfigStep:
  """Persists `core/project` according to `--[no-]set-default-project`."""

  name = 'project_config'

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns True when `core/project` should be updated to `ctx.project_id`."""
    if not ctx.project_id:
      return False
    current_project = properties.VALUES.core.project.Get()
    if current_project == ctx.project_id:
      return False
    if ctx.set_default_project is not None:
      return ctx.set_default_project
    return bool(console_io.CanPrompt() or not current_project)

  def Run(self, ctx: context.InitContext) -> step_base.StepResult:
    """Persists `ctx.project_id` to `core/project`."""
    current_project = properties.VALUES.core.project.Get()
    if (
        ctx.set_default_project is None
        and current_project
        and current_project != ctx.project_id
        and not console_io.PromptContinue(
            message=(
                f'Current default project is [{current_project}].'
                f' Switch default project to [{ctx.project_id}]?'
            ),
            default=True,
        )
    ):
      return step_base.StepResult(status=step_base.STATUS_SKIPPED)
    properties.PersistProperty(properties.VALUES.core.project, ctx.project_id)
    properties.VALUES.core.project.Set(ctx.project_id)
    log.status.Print(f'Updated property [core/project] to [{ctx.project_id}].')
    return step_base.StepResult(status=step_base.STATUS_DONE)
