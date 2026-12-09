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
"""Active credential verification step for `gcloud alpha express`."""

from __future__ import annotations

from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express.steps import base as step_base
from googlecloudsdk.core import properties
from googlecloudsdk.core.credentials import exceptions as creds_exceptions
from googlecloudsdk.core.credentials import store as c_store


def _RerunInstruction(ctx: context.InitContext) -> str:
  """Returns the retry suffix referencing the active command path if known."""
  command_path = ctx.command_path
  if not command_path:
    command_name = properties.VALUES.metrics.command_name.Get()
    if command_name:
      command_path = command_name.replace('.', ' ')
  if command_path:
    return f'then rerun `{command_path}`.'
  return 'then rerun the command.'


class CredentialsStep:
  """Verifies that gcloud can authenticate using its standard auth semantics."""

  name = 'credentials'

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns True; credential verification always runs."""
    del ctx
    return True

  def Run(self, ctx: context.InitContext) -> step_base.StepResult:
    """Skips when credentials are disabled, else loads via `c_store`."""
    if properties.VALUES.auth.disable_credentials.GetBool():
      return step_base.StepResult(status=step_base.STATUS_DONE)

    try:
      creds = c_store.LoadIfEnabled()
    except creds_exceptions.NoActiveAccountException:
      return step_base.StepResult(
          status=step_base.STATUS_NEEDS_USER,
          message=(
              'No active account is set. Run `gcloud auth login`,'
              f' {_RerunInstruction(ctx)}'
          ),
      )
    except creds_exceptions.Error:
      creds = None

    if creds is None:
      account = properties.VALUES.core.account.Get()
      if account:
        detail = f'No valid credentials found for [{account}].'
      else:
        detail = 'No valid credentials found.'
      return step_base.StepResult(
          status=step_base.STATUS_NEEDS_USER,
          message=f'{detail} Run `gcloud auth login`, {_RerunInstruction(ctx)}',
      )

    return step_base.StepResult(status=step_base.STATUS_DONE)
