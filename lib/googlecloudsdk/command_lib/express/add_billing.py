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
"""Implementation of `gcloud alpha express projects add-billing`."""

from __future__ import annotations

import re
import urllib.parse

from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.command_lib.express import exceptions
from googlecloudsdk.command_lib.express import metadata
from googlecloudsdk.command_lib.express import project_tags
from googlecloudsdk.command_lib.express import telemetry
from googlecloudsdk.command_lib.onboarding import browser
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core.console import console_io

_DEFAULT_WELCOME_BASE_URL = 'https://console.cloud.google.com/welcome'
_EXPRESS_CONSOLE_APPS_BASE_URL = 'https://express.cloud.google.com/apps'
_UPGRADE_BILLING_DL_ACTION = 'UpgradeBilling'
_CLIENT_APP_PROJECT_RE = re.compile(
    r'^projects/(?P<project>[^/]+)/webApps/[^/]+$'
)
_ALLOWED_NETLOC_RE = re.compile(
    r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*cloud\.google\.com',
    re.IGNORECASE,
)

STANDARD_PROJECT_MESSAGE = 'This project is already a standard project.'

_OPENED_MESSAGE = (
    'Your browser has been opened to upgrade your project and add billing:\n'
    '{url}\n'
    'If your browser did not open, copy and paste the URL above into your'
    ' browser.'
)
_NOT_OPENED_MESSAGE = (
    'Open the following URL in a browser to upgrade your project and add'
    ' billing:\n{url}'
)


def _MatchingFirebaseAppId(
    express_file: metadata.ExpressFile,
    project_id: str,
) -> str | None:
  """Returns `firebase_app_id` if `clientApp` belongs to `project_id`."""
  client_app = express_file.client_app
  if not client_app:
    return None
  match = _CLIENT_APP_PROJECT_RE.match(client_app)
  if not match or match.group('project') != project_id:
    log.warning(
        'Ignoring `clientApp` [%s] because it does not belong to project [%s].',
        client_app,
        project_id,
    )
    return None
  return express_file.firebase_app_id


def ResolveProjectAndAppId(
    directory: str | None = None,
    cwd: str | None = None,
    project: str | None = None,
) -> tuple[str, str | None]:
  """Resolves `(project_id, app_id)` for `projects add-billing`.

  Checks explicit `--project`, then `cloud-express.yaml`, then `core/project`.

  Args:
    directory: Explicit directory containing `cloud-express.yaml` (without
      walking parent directories), or `None` to walk upward from `cwd`.
    cwd: Starting directory when `directory` is `None`, or `None` to use the
      current working directory.
    project: Explicit `--project` flag value, which takes precedence over
      `cloud-express.yaml` and `core/project` when provided.

  Returns:
    A `(project_id, app_id)` tuple where `app_id` is the Firebase web app ID
    from `cloud-express.yaml` when resolved from `cloud-express.yaml` and
    `clientApp` belongs to `project_id`, or `None` otherwise.

  Raises:
    calliope_exceptions.InvalidArgumentException: If `project` is explicitly
      provided as empty or whitespace.
    exceptions.ProjectNotFoundError: If neither `--project`,
      `cloud-express.yaml`, nor the active `core/project` property provides a
      project ID.
  """
  if project is not None:
    explicit_project = project.strip()
    if not explicit_project:
      raise calliope_exceptions.InvalidArgumentException(
          '--project', 'Project ID must not be empty.'
      )
    return explicit_project, None

  express_file = metadata.LoadNearest(directory=directory, cwd=cwd)
  if express_file is not None:
    file_project = express_file.EffectiveProjectId()
    if file_project:
      return file_project, _MatchingFirebaseAppId(express_file, file_project)

  configured_project = properties.VALUES.core.project.Get()
  if configured_project:
    return configured_project, None

  raise exceptions.ProjectNotFoundError(
      'No Google Cloud project found. Pass `--project=PROJECT_ID`, run'
      ' `gcloud alpha express init` first, or set a default project with'
      ' `gcloud config set project PROJECT_ID`.'
  )


def _BuildExpressBillingUpgradeUrl(app_id: str) -> str:
  """Builds the Cloud Express Console billing upgrade URL for `app_id`."""
  encoded_app_id = urllib.parse.quote(app_id, safe=':')
  params = urllib.parse.urlencode({'dlAction': _UPGRADE_BILLING_DL_ACTION})
  return (
      f'{_EXPRESS_CONSOLE_APPS_BASE_URL}/{encoded_app_id}/billing?{params}'
  )


def _BuildDefaultUpgradeUrl(project_id: str) -> str:
  """Builds the default Cloud Console upgrade URL for `project_id`."""
  params = urllib.parse.urlencode({
      'project': project_id,
      'utm_source': 'gcloud',
      'utm_campaign': 'cloud_express_add_billing',
  })
  return f'{_DEFAULT_WELCOME_BASE_URL}?{params}'


def IsAllowedUpgradeUrl(url: str) -> bool:
  """Returns whether `url` is safe to open automatically in a web browser."""
  try:
    parsed = urllib.parse.urlsplit(url)
  except ValueError:
    return False
  return parsed.scheme == 'https' and bool(
      _ALLOWED_NETLOC_RE.fullmatch(parsed.netloc)
  )


def RunAddBilling(
    *,
    directory: str | None = None,
    launch_browser: bool = True,
    cwd: str | None = None,
    server_url: str | None = None,
    project: str | None = None,
) -> dict[str, str | bool | None]:
  """Checks Starter Tier status and opens/prints the billing upgrade URL.

  Args:
    directory: Explicit directory containing `cloud-express.yaml`, or `None` to
      walk upward from `cwd`.
    launch_browser: Whether to attempt opening the URL in a web browser when
      interactive prompting is allowed.
    cwd: Starting directory when `directory` is `None`, or `None` to use the
      current working directory.
    server_url: Explicit server-provided upgrade URL, or `None` to build the
      default Cloud Console upgrade URL.
    project: Explicit `--project` flag value, overriding `cloud-express.yaml`
      and `core/project`.

  Returns:
    A dictionary with `projectId`, `upgradeUrl` (`None` when the project is
    already a standard project), and `browserLaunched`.

  Raises:
    calliope_exceptions.InvalidArgumentException: If `project` is explicitly
      provided as empty or whitespace.
    exceptions.ProjectNotFoundError: If neither `--project`,
      `cloud-express.yaml`, nor the active `core/project` property provides a
      project ID.
  """
  project_id, app_id = ResolveProjectAndAppId(
      directory=directory, cwd=cwd, project=project
  )
  if not project_tags.HasStarterTierTag(project_id):
    log.status.Print(STANDARD_PROJECT_MESSAGE)
    return {
        'projectId': project_id,
        'upgradeUrl': None,
        'browserLaunched': False,
    }

  if server_url:
    url = server_url
    telemetry.RecordAddBillingUrlSource(telemetry.URL_SOURCE_SERVER)
  else:
    if app_id:
      url = _BuildExpressBillingUpgradeUrl(app_id)
    else:
      url = _BuildDefaultUpgradeUrl(project_id)
    telemetry.RecordAddBillingUrlSource(telemetry.URL_SOURCE_DEFAULT)

  if not IsAllowedUpgradeUrl(url):
    log.warning(
        'Refusing to open untrusted upgrade URL in browser: [%s]', url
    )
    log.status.Print(_NOT_OPENED_MESSAGE.format(url=url))
    return {
        'projectId': project_id,
        'upgradeUrl': url,
        'browserLaunched': False,
    }

  should_attempt = launch_browser and console_io.CanPrompt()
  launched = browser.OpenUrl(
      url,
      opened_msg=_OPENED_MESSAGE,
      not_opened_msg=_NOT_OPENED_MESSAGE,
      attempt_launch_browser=should_attempt,
  )
  return {
      'projectId': project_id,
      'upgradeUrl': url,
      'browserLaunched': launched,
  }
