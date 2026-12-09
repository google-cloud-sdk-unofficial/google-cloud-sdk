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
"""Step protocol and pipeline runner for `gcloud alpha express`."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import dataclasses
import sys
from typing import Protocol

from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import exceptions
from googlecloudsdk.command_lib.express import telemetry
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import log

STATUS_DONE = 'DONE'
STATUS_SKIPPED = 'SKIPPED'
STATUS_NEEDS_USER = 'NEEDS_USER'


@dataclasses.dataclass(frozen=True)
class StepResult:
  """Result returned by a single `Step.Run` execution."""

  status: str
  resources: Mapping[str, str] = dataclasses.field(default_factory=dict)
  message: str | None = None
  error: Exception | None = None


class Step(Protocol):
  """Pluggable pipeline step interface."""

  name: str

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns whether this step should execute for `ctx`."""

  def Run(self, ctx: context.InitContext) -> StepResult:
    """Executes the step, mutating `ctx` as appropriate."""


def RunPipeline(
    steps: Sequence[Step],
    ctx: context.InitContext,
    *,
    flush_fn: Callable[[context.InitContext], None] | None = None,
) -> None:
  """Runs `steps` in sequence and flushes partial metadata on interruption.

  Args:
    steps: Ordered pipeline steps to evaluate.
    ctx: Shared mutable `InitContext`.
    flush_fn: Optional callback invoked in a `finally` block when
      `ctx.metadata_flushed` is still False and at least `ctx.project_id` or
      `ctx.resolved_resources` has been populated before an error or interrupt.
  """
  ctx.LoadInitialMetadata()
  try:
    for step in steps:
      if not step.IsApplicable(ctx):
        telemetry.RecordStep(step.name, STATUS_SKIPPED)
        continue
      result = step.Run(ctx)
      if result.resources:
        ctx.resolved_resources.update(result.resources)
      telemetry.RecordStep(step.name, result.status)
      if result.status == STATUS_NEEDS_USER:
        if result.error is not None:
          raise result.error
        raise exceptions.NeedsUserActionError(
            result.message or f'Step [{step.name}] requires user action.'
        )
  finally:
    if (
        flush_fn is not None
        and not ctx.metadata_flushed
        and (ctx.project_id or ctx.resolved_resources)
    ):
      in_flight_exc = sys.exc_info()[1] is not None
      try:
        flush_fn(ctx)
      except (core_exceptions.Error, OSError) as e:
        if not in_flight_exc:
          raise
        log.debug('Failed to flush partial cloud-express.yaml state: %s', e)
