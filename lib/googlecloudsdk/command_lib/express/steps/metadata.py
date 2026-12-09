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
"""Local `cloud-express.yaml` persistence step for `gcloud alpha express`."""

from __future__ import annotations

from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import telemetry
from googlecloudsdk.command_lib.express.steps import base as step_base
from googlecloudsdk.core import log
from googlecloudsdk.core.console import console_io


def _WriteExpressFile(ctx: context.InitContext, *, announce: bool) -> str:
  """Updates and saves `ctx.express_file`, recording `express_file` metrics.

  Args:
    ctx: Shared pipeline execution context.
    announce: Whether to print a status message when the file is created or
      updated.

  Returns:
    The `save_status` string returned by `ExpressFile.Save()`: one of
    `telemetry.FILE_CREATED` (`'created'`), `telemetry.FILE_UPDATED`
    (`'updated'`), or `telemetry.FILE_UNCHANGED` (`'unchanged'`).
  """
  ef = ctx.LoadInitialMetadata()
  ef.Update(
      app_slug=ctx.resolved_app_slug,
      display_name=ctx.resolved_display_name,
      project_id=ctx.project_id,
      client_app=ctx.client_app,
      fields=ctx.resolved_resources,
  )
  save_status = ef.Save()
  ctx.metadata_flushed = True
  telemetry.RecordExpressFile(save_status)
  if announce and save_status in (
      telemetry.FILE_CREATED,
      telemetry.FILE_UPDATED,
  ):
    verb = 'Created' if save_status == telemetry.FILE_CREATED else 'Updated'
    log.status.Print(f'{verb} [{ef.path}].')
  return save_status


def FlushPartialMetadata(ctx: context.InitContext) -> None:
  """Persists resolved `projectId`/resources without interactive prompts."""
  if ctx.write_metadata is not None and not ctx.write_metadata:
    return
  _WriteExpressFile(ctx, announce=False)


class MetadataStep:
  """Writes resolved project, app, and resource IDs to `cloud-express.yaml`."""

  name = 'metadata'

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns True when metadata writing is enabled and fields are ready."""
    if ctx.write_metadata is not None and not ctx.write_metadata:
      return False
    return bool(
        ctx.project_id
        or ctx.resolved_app_slug
        or ctx.resolved_display_name
        or ctx.client_app
        or ctx.resolved_resources
    )

  def Run(self, ctx: context.InitContext) -> step_base.StepResult:
    """Confirms path interactively when creating a file, then saves it."""
    ef = ctx.LoadInitialMetadata()
    if (
        ctx.write_metadata is None
        and not ef.exists_on_disk
        and ctx.directory is None
        and console_io.CanPrompt()
    ):
      confirmed = console_io.PromptContinue(
          message=f'Write Express configuration to [{ef.path}]?',
          default=True,
      )
      if not confirmed:
        ctx.metadata_flushed = True
        return step_base.StepResult(status=step_base.STATUS_SKIPPED)

    _WriteExpressFile(ctx, announce=True)
    return step_base.StepResult(status=step_base.STATUS_DONE)
