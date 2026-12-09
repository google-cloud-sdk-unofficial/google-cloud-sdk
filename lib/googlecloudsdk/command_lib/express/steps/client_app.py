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
"""Firedata `WebApp` creation, linking, and label sync step for Express."""

from __future__ import annotations

import os
from typing import Any

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.cloudresourcemanager import projects_api
from googlecloudsdk.api_lib.firebase import apps as firebase_apps
from googlecloudsdk.api_lib.firebase import projects as firebase_projects
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.express import context
from googlecloudsdk.command_lib.express import exceptions
from googlecloudsdk.command_lib.express import metadata
from googlecloudsdk.command_lib.express import project_tags
from googlecloudsdk.command_lib.express.steps import base as step_base
from googlecloudsdk.command_lib.projects import util as projects_cmd_util
from googlecloudsdk.command_lib.util.args import labels_util
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources

CONSOLE_BASE_URL = 'https://express.cloud.google.com/apps'
PROJECT_LABEL_KEY = 'goog-uses-cloud-express'
PROJECT_LABEL_VALUE_TRUE = 'true'
PROJECT_LABEL_VALUE_FALSE = 'false'
_WEB_APPS_COLLECTION = 'firebase.projects.webApps'
_FIREBASE_API_VERSION = 'v1beta1'
_EXPRESS_APP_NAMESPACE_PREFIX = 'express'


def _DefaultAppName(ef: metadata.ExpressFile) -> str:
  """Derives a default human-readable app name from `ef.path`'s directory."""
  parent_dir = os.path.dirname(os.path.abspath(ef.path))
  basename = os.path.basename(parent_dir).strip()
  return basename or 'app'


def _ParseWebAppRef(web_app: str, project_id: str) -> resources.Resource:
  """Parses a Firebase web app ID or resource name and verifies `project_id`."""
  ref = resources.REGISTRY.Parse(
      web_app,
      params={'projectsId': project_id},
      collection=_WEB_APPS_COLLECTION,
      api_version=_FIREBASE_API_VERSION,
  )
  if (
      ref.projectsId != project_id
      and ref.projectsId.isdigit() == project_id.isdigit()
  ):
    raise exceptions.ExpressError(
        f'Firebase web app [{ref.Name()}] belongs to project'
        f' [{ref.projectsId}], not [{project_id}]. Specify a web app in'
        f' [{project_id}].'
    )
  return ref


def _DescribeWebApps(apps: list[Any]) -> str:
  """Formats `WebApp` candidates for conflict/ambiguity error messages."""
  return ', '.join(f'[{app.appId}] ({app.displayName})' for app in apps)


def _ProvisionProjectAndWebApp(
    apps_client: firebase_apps.AppsClient,
    project_id: str,
    display_name: str,
    app_slug: str,
) -> Any:
  """Adds Firebase to `project_id` and returns the provisioned `WebApp`."""
  app_namespace = (
      f'{_EXPRESS_APP_NAMESPACE_PREFIX}.{app_slug.replace("-", "_")}'
  )
  firebase_projects.EnsureFirebaseAdded(
      project_id,
      client=apps_client.client,
      messages=apps_client.messages,
      app_namespace=app_namespace,
      display_name=display_name,
  )
  matches = [
      app
      for app in apps_client.ListWebApps(project_id)
      if app.displayName == display_name
  ]
  if len(matches) > 1:
    raise exceptions.ExpressError(
        f'Multiple Firebase web apps in [{project_id}] match'
        f' [{display_name}]: {_DescribeWebApps(matches)}. Re-run with'
        ' `--web-app=<APP_ID>` to select one explicitly.'
    )
  if matches:
    return matches[0]
  return apps_client.CreateWebApp(project_id, display_name)


def _ExtractProjectLabels(project_msg: Any) -> dict[str, str]:
  """Extracts `Project.labels` into a plain `dict[str, str]`."""
  labels_msg = project_msg.labels if project_msg is not None else None
  props = labels_msg.additionalProperties if labels_msg is not None else None
  if not props:
    return {}
  return {
      prop.key: prop.value
      for prop in props
      if prop.key is not None and prop.value is not None
  }


def _EnsureExpressProjectLabel(project_id: str) -> None:
  """Best-effort sets `goog-uses-cloud-express=true` on non-Starter projects.

  Starter Tier Google-Hosted Projects already carry the authoritative
  `google/system:managedBy/GCP-SaaS` tag (and GHP users do not hold
  `resourcemanager.projects.update`). On standard BYOP projects, respects
  owner opt-out (`goog-uses-cloud-express=false`) and warns with the manual
  command if updating project labels fails.

  Args:
    project_id: Target Google Cloud project ID.
  """
  try:
    if project_tags.HasStarterTierTag(project_id):
      return
  except apitools_exceptions.Error as e:
    log.debug(
        'Unable to check Starter Tier tag on [%s] before labeling: %s',
        project_id,
        e,
    )

  project_ref = projects_cmd_util.ParseProject(project_id)
  try:
    with base.WithLegacyQuota():
      project_msg = projects_api.Get(
          project_ref, disable_api_enablement_check=True
      )
      existing_labels = _ExtractProjectLabels(project_msg)
      current_marker = existing_labels.get(PROJECT_LABEL_KEY)
      if current_marker in (
          PROJECT_LABEL_VALUE_TRUE,
          PROJECT_LABEL_VALUE_FALSE,
      ):
        return
      diff = labels_util.Diff(
          additions={PROJECT_LABEL_KEY: PROJECT_LABEL_VALUE_TRUE}
      )
      projects_api.Update(project_ref, labels_diff=diff)
  except apitools_exceptions.Error as e:
    log.debug('Unable to set Express project label on [%s]: %s', project_id, e)
    log.warning(
        'The Express console might not list project [%s] until it has label'
        ' [%s=%s]. To add it, run:\n'
        '  $ gcloud alpha projects update %s --update-labels=%s=%s',
        project_id,
        PROJECT_LABEL_KEY,
        PROJECT_LABEL_VALUE_TRUE,
        project_id,
        PROJECT_LABEL_KEY,
        PROJECT_LABEL_VALUE_TRUE,
    )


def _BuildPreviewExpressFile(
    ef: metadata.ExpressFile,
    ctx: context.InitContext,
    *,
    app_slug: str,
    display_name: str,
    client_app: str,
    extra_resources: dict[str, metadata.FieldValue] | None = None,
) -> metadata.ExpressFile:
  """Builds an in-memory `ExpressFile` reflecting pending `ctx` updates."""
  preview = metadata.ExpressFile(ef.path)
  preview.Update(fields=ef.ToDict())
  merged_resources = dict(ctx.resolved_resources)
  if extra_resources:
    merged_resources.update(extra_resources)
  preview.Update(
      app_slug=app_slug,
      display_name=display_name,
      project_id=ctx.project_id,
      client_app=client_app,
      fields=merged_resources,
  )
  return preview


def _SyncExistingWebApp(
    apps_client: firebase_apps.AppsClient,
    ef: metadata.ExpressFile,
    ctx: context.InitContext,
    *,
    project_id: str,
    raw_web_app: str,
    default_name: str,
    explicit_link: bool,
) -> tuple[resources.Resource, str, str]:
  """Hydrates missing local fields and syncs `express.cloud/*` labels."""
  web_app_ref = _ParseWebAppRef(raw_web_app.strip(), project_id)
  if project_id.isdigit():
    web_app = apps_client.GetWebApp(
        f'projects/{project_id}/webApps/{web_app_ref.Name()}'
    )
    remote_project_id = getattr(web_app, 'projectId', None)
    if not remote_project_id or (
        not web_app_ref.projectsId.isdigit()
        and web_app_ref.projectsId != remote_project_id
    ):
      raise exceptions.ExpressError(
          f'Firebase web app [{web_app_ref.Name()}] belongs to project'
          f' [{remote_project_id or web_app_ref.projectsId}], not'
          f' [{project_id}]. Specify a web app in [{project_id}].'
      )
    project_id = remote_project_id
    ctx.project_id = remote_project_id
    web_app_ref = _ParseWebAppRef(web_app.name or web_app.appId, project_id)
  else:
    web_app = apps_client.GetWebApp(web_app_ref.RelativeName())
    remote_project_id = getattr(web_app, 'projectId', None)
    if (remote_project_id and remote_project_id != project_id) or (
        web_app_ref.projectsId != project_id and not remote_project_id
    ):
      raise exceptions.ExpressError(
          f'Firebase web app [{web_app_ref.Name()}] belongs to project'
          f' [{remote_project_id or web_app_ref.projectsId}], not'
          f' [{project_id}]. Specify a web app in [{project_id}].'
      )
    if web_app_ref.projectsId != project_id:
      web_app_ref = _ParseWebAppRef(web_app.name or web_app.appId, project_id)

  requested_name = (
      ctx.display_name.strip() if ctx.display_name is not None else None
  )
  remote_name = (web_app.displayName or '').strip() or None
  if explicit_link:
    display_name = (
        requested_name or remote_name or ef.display_name or default_name
    )
    patch_display_name = requested_name
  else:
    display_name = (
        requested_name or ef.display_name or remote_name or default_name
    )
    patch_display_name = display_name

  app_slug = ctx.app_slug or ef.app_slug or metadata.Slugify(display_name)
  hydrated = metadata.ParseExpressLabels(
      firebase_apps.ExtractWebAppLabels(web_app), project_id=project_id
  )
  hydrated_updates = {
      key: val
      for key, val in hydrated.items()
      if ef.GetField(key) is None and key not in ctx.resolved_resources
  }

  preview = _BuildPreviewExpressFile(
      ef,
      ctx,
      app_slug=app_slug,
      display_name=display_name,
      client_app=web_app_ref.RelativeName(),
      extra_resources=hydrated_updates,
  )
  apps_client.PatchWebAppLabels(
      web_app_ref.RelativeName(),
      preview.ToExpressLabels(),
      existing_web_app=web_app,
      display_name=patch_display_name,
  )
  ctx.resolved_resources.update(hydrated_updates)
  if explicit_link:
    log.status.Print(
        f'Linked Express app [{app_slug}] to Firebase web app'
        f' [{web_app_ref.Name()}] in project [{project_id}].'
    )
  else:
    log.status.Print(
        f'Synchronized Express app [{app_slug}] with Firebase web app'
        f' [{web_app_ref.Name()}].'
    )
  return web_app_ref, app_slug, display_name


def _CreateNewWebApp(
    apps_client: firebase_apps.AppsClient,
    ef: metadata.ExpressFile,
    ctx: context.InitContext,
    *,
    project_id: str,
    default_name: str,
) -> tuple[resources.Resource, str, str]:
  """Provisions Firebase if needed, creates a `WebApp`, and sets labels."""
  fb_project = firebase_projects.GetFirebaseProject(
      project_id,
      client=apps_client.client,
      messages=apps_client.messages,
  )
  existing_apps = (
      apps_client.ListWebApps(project_id) if fb_project is not None else []
  )
  taken_slugs = {
      metadata.Slugify(app.displayName)
      for app in existing_apps
      if app.displayName
  }
  requested_name = (
      ctx.display_name.strip() if ctx.display_name is not None else None
  )
  display_name = requested_name or ef.display_name or default_name
  if ctx.app_slug:
    if ctx.app_slug in taken_slugs:
      collisions = [
          app
          for app in existing_apps
          if app.displayName
          and metadata.Slugify(app.displayName) == ctx.app_slug
      ]
      raise exceptions.ExpressError(
          f'Another Firebase web app in [{project_id}] already uses slug'
          f' [{ctx.app_slug}]: {_DescribeWebApps(collisions)}. Choose a'
          ' different `--app-slug`, or pass `--web-app=<APP_ID>` to link'
          ' the existing app.'
      )
    app_slug = ctx.app_slug
  elif ef.app_slug and ef.app_slug not in taken_slugs:
    app_slug = ef.app_slug
  else:
    app_slug = metadata.GenerateAppSlug(display_name, taken_slugs)

  if fb_project is None:
    web_app = _ProvisionProjectAndWebApp(
        apps_client, project_id, display_name, app_slug
    )
  else:
    web_app = apps_client.CreateWebApp(project_id, display_name)

  remote_project_id = getattr(web_app, 'projectId', None)
  if project_id.isdigit() and remote_project_id:
    project_id = remote_project_id
    ctx.project_id = remote_project_id

  web_app_ref = _ParseWebAppRef(web_app.name or web_app.appId, project_id)
  ctx.resolved_app_slug = app_slug
  ctx.resolved_display_name = display_name
  ctx.client_app = web_app_ref.RelativeName()
  preview = _BuildPreviewExpressFile(
      ef,
      ctx,
      app_slug=app_slug,
      display_name=display_name,
      client_app=web_app_ref.RelativeName(),
  )
  apps_client.PatchWebAppLabels(
      web_app_ref.RelativeName(),
      preview.ToExpressLabels(),
      existing_web_app=web_app,
  )
  log.status.Print(
      f'Created Express app [{app_slug}] with Firebase web app'
      f' [{web_app_ref.Name()}] in project [{project_id}].'
  )
  return web_app_ref, app_slug, display_name


class ClientAppStep:
  """Creates, links, or synchronizes the Express app's Firedata `WebApp`."""

  name = 'client_app'

  def IsApplicable(self, ctx: context.InitContext) -> bool:
    """Returns True once `ctx.project_id` has been resolved."""
    return bool(ctx.project_id)

  def Run(self, ctx: context.InitContext) -> step_base.StepResult:
    """Ensures a Firedata `WebApp` exists and syncs `express.cloud/*` labels."""
    if not ctx.project_id:
      raise exceptions.ExpressError(
          'Cannot configure an Express client app before a project is resolved.'
      )
    context.ValidateInitFlags(ctx)
    project_id = ctx.project_id
    ef = ctx.LoadInitialMetadata()
    default_name = _DefaultAppName(ef)

    apps_client = firebase_apps.AppsClient(quota_project=project_id)
    if ctx.web_app is not None:
      web_app_ref, app_slug, display_name = _SyncExistingWebApp(
          apps_client,
          ef,
          ctx,
          project_id=project_id,
          raw_web_app=ctx.web_app,
          default_name=default_name,
          explicit_link=True,
      )
    elif ef.client_app:
      web_app_ref, app_slug, display_name = _SyncExistingWebApp(
          apps_client,
          ef,
          ctx,
          project_id=project_id,
          raw_web_app=ef.client_app,
          default_name=default_name,
          explicit_link=False,
      )
    else:
      web_app_ref, app_slug, display_name = _CreateNewWebApp(
          apps_client,
          ef,
          ctx,
          project_id=project_id,
          default_name=default_name,
      )

    ctx.resolved_app_slug = app_slug
    ctx.resolved_display_name = display_name
    ctx.client_app = web_app_ref.RelativeName()
    _EnsureExpressProjectLabel(ctx.project_id)
    if properties.IsDefaultUniverse():
      log.status.Print(
          f'Express console: {CONSOLE_BASE_URL}/{web_app_ref.Name()}'
      )
    return step_base.StepResult(status=step_base.STATUS_DONE)
