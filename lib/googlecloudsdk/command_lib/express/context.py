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
"""Shared execution context for `gcloud express` pipeline commands."""

from __future__ import annotations

import dataclasses

from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.express import metadata


@dataclasses.dataclass
class InitContext:
  """Mutable state passed through the `gcloud express` step pipeline.

  Attributes:
    command_path: Full CLI command path executing this pipeline, or `None` to
      derive dynamically from the active command at runtime.
    directory: Explicit `--directory` path for `cloud-express.yaml`, or `None`
      to search upward from `cwd`.
    auto_accept_tos_ids: Terms of Service IDs to accept without prompting.
    region: Requested Google Cloud region (`--region`), or `None`.
    set_default_project: Explicit `--[no-]set-default-project` preference, or
      `None` to use interactive/unset-property defaults.
    write_metadata: Explicit `--[no-]write-metadata` preference, or `None` to
      use default behavior (prompting interactively on new files without
      `--directory`).
    create_new_project: If True (default), declines existing BYOP projects
      during OaaS onboarding so a new Starter Tier project is provisioned.
    display_name: Raw `--display-name` CLI flag value, or `None`.
    app_slug: Raw `--app-slug` CLI flag value, or `None`.
    web_app: Input `--web-app` flag (short Firebase App ID or resource name) to
      link an existing Firebase web app, or `None`.
    cwd: Optional working directory override used during path discovery.
    project_id: Resolved Google Cloud project ID.
    cloud_region: Resolved preferred Google Cloud region for `project_id`.
    resolved_display_name: Validated human-readable app display name resolved
      by `ClientAppStep`.
    resolved_app_slug: Validated project-unique label-safe app slug resolved by
      `ClientAppStep`.
    client_app: Canonical Firedata `WebApp` resource name
      (`projects/<project>/webApps/<appId>`) resolved by `ClientAppStep`.
    express_file: Loaded or newly initialized `ExpressFile` instance.
    resolved_resources: Hydrated `CloudExpressYaml` resource/auth fields pending
      persistence to `express_file`.
    metadata_flushed: Whether `express_file` has already been written during
      this pipeline run.
  """

  command_path: str | None = None
  directory: str | None = None
  auto_accept_tos_ids: list[str] | None = None
  region: str | None = None
  set_default_project: bool | None = None
  write_metadata: bool | None = None
  create_new_project: bool = True
  display_name: str | None = None
  app_slug: str | None = None
  web_app: str | None = None
  cwd: str | None = None
  project_id: str | None = None
  cloud_region: str | None = None
  resolved_display_name: str | None = None
  resolved_app_slug: str | None = None
  client_app: str | None = None
  express_file: metadata.ExpressFile | None = None
  resolved_resources: dict[str, metadata.FieldValue] = dataclasses.field(
      default_factory=dict
  )
  metadata_flushed: bool = False

  def LoadInitialMetadata(self) -> metadata.ExpressFile:
    """Loads or initializes `self.express_file` if not already populated."""
    if self.express_file is None:
      self.express_file = metadata.ExpressFile.LoadOrCreate(
          directory=self.directory, cwd=self.cwd
      )
    return self.express_file

  def ToResultDict(self) -> dict[str, metadata.FieldValue | None]:
    """Formats the command result for structured (`--format=json`) output."""
    ef = self.express_file
    merged: dict[str, metadata.FieldValue] = {}
    if ef is not None:
      merged.update(ef.ToDict())
    for key, val in self.resolved_resources.items():
      if val is not None:
        merged[key] = list(val) if isinstance(val, list) else val
    for key, val in (
        ('projectId', self.project_id),
        ('appSlug', self.resolved_app_slug),
        ('displayName', self.resolved_display_name),
        ('clientApp', self.client_app),
    ):
      if val is not None:
        merged[key] = val

    result: dict[str, metadata.FieldValue | None] = {
        'expressFile': ef.path if ef and ef.exists_on_disk else None,
        'projectId': merged.pop('projectId', None),
        'firestoreDatabase': merged.pop('firestoreDatabase', None),
        'runService': merged.pop('runService', None),
    }
    result.update(merged)
    return result


def ValidateInitFlags(ctx: InitContext) -> None:
  """Validates `express init` flag inputs before running any pipeline steps."""
  if ctx.display_name is not None and not ctx.display_name.strip():
    raise calliope_exceptions.InvalidArgumentException(
        '--display-name', 'Display name must not be empty or whitespace.'
    )
  if ctx.web_app is not None and not ctx.web_app.strip():
    raise calliope_exceptions.InvalidArgumentException(
        '--web-app', 'Web app ID or resource name must not be empty.'
    )
  if ctx.app_slug is not None and not metadata.APP_SLUG_PATTERN.match(
      ctx.app_slug
  ):
    raise calliope_exceptions.InvalidArgumentException(
        '--app-slug',
        f'Invalid value `{ctx.app_slug}`. Expected at most'
        f' {metadata.MAX_SLUG_LENGTH} lowercase letters, digits, and hyphens,'
        ' starting with a letter and ending with a letter or digit.',
    )
