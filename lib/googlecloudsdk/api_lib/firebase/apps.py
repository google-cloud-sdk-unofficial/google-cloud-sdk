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
"""API client helper for Firebase Apps management."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from apitools.base.py import encoding
from apitools.base.py import exceptions as apitools_exceptions
from apitools.base.py import list_pager
from googlecloudsdk.api_lib.firebase import exceptions as firebase_exceptions
from googlecloudsdk.api_lib.firebase import projects
from googlecloudsdk.api_lib.firebase import util as firebase_util
from googlecloudsdk.api_lib.util import waiter
from googlecloudsdk.generated_clients.apis.firebase.v1beta1 import firebase_v1beta1_messages as firebase_messages

VALID_PLATFORMS = ('android', 'ios', 'web')
EXPRESS_LABEL_PREFIX = 'express.cloud/'
PRESERVED_EXPRESS_LABEL_KEYS = frozenset({
    'express.cloud/icon-color',
    'express.cloud/icon-template',
})

_MAX_WAIT_MS = 300000
_WAIT_POLL_INTERVAL_MS = 2000
_PAGE_SIZE = 100


class FirebaseAppsOperationPoller(waiter.OperationPoller):
  """Poller for Firebase long running operations."""

  def __init__(self, client, messages):
    """Initializes the operation poller."""
    self.client = client
    self.messages = messages

  def IsDone(self, operation):
    """Returns True when `operation` has completed."""
    return operation.done

  def Poll(self, operation_ref):
    """Fetches the latest status of `operation_ref`."""
    request = self.messages.FirebaseOperationsGetRequest(name=operation_ref)
    return self.client.operations.Get(request)

  def GetResult(self, operation):
    """Extracts the completed operation response or raises `FirebaseError`."""
    if operation.error:
      raise firebase_exceptions.FirebaseError(
          f'Operation failed: {operation.error.message}'
      )
    if operation.response:
      return encoding.MessageToPyValue(operation.response)
    return {}


def ExtractWebAppLabels(
    web_app: firebase_messages.WebApp | None,
) -> dict[str, str]:
  """Extracts `WebApp.labels` as a plain `dict[str, str]`.

  Args:
    web_app: The `WebApp` message to inspect, or `None`.

  Returns:
    A dictionary of label keys to values, or `{}` if `web_app` is `None` or has
    no labels.
  """
  labels_msg = web_app.labels if web_app is not None else None
  additional_props = (
      labels_msg.additionalProperties if labels_msg is not None else None
  )
  if not additional_props:
    return {}
  return {
      prop.key: prop.value
      for prop in additional_props
      if prop.key is not None and prop.value is not None
  }


def _InferPlatformFromAppId(app_id):
  """Infers the platform ('android', 'ios', or 'web') from a Firebase App ID."""
  if not app_id:
    return None
  parts = app_id.split(':')
  if len(parts) >= 3 and parts[2].lower() in VALID_PLATFORMS:
    return parts[2].lower()
  return None


def _FormatApp(app, platform):
  """Formats an app message into a dictionary for display."""
  namespace = getattr(app, 'bundleId', None) or getattr(
      app, 'packageName', None
  )
  return {
      'displayName': app.displayName,
      'appId': app.appId,
      'platform': platform.upper(),
      'namespace': namespace,
      'appStoreId': getattr(app, 'appStoreId', None),
      'urls': ', '.join(app.appUrls) if getattr(app, 'appUrls', None) else None,
  }


class AppsClient:
  """Client for Firebase Apps management API."""

  def __init__(
      self,
      client=None,
      messages=None,
      quota_project: str | None = None,
  ):
    """Initializes the Firebase Apps management API client.

    Args:
      client: base_api.BaseApiClient, Optional Apitools client instance. If not
        provided, a client instance for v1beta1 is used.
      messages: module, Optional Apitools messages module. If not provided,
        messages module for v1beta1 is used.
      quota_project: Optional project ID to scope `X-Goog-User-Project` quota
        against when creating a default client.
    """
    self.client = client or firebase_util.GetClientInstance(
        api_version='v1beta1', quota_project=quota_project
    )
    self.messages = messages or firebase_util.GetMessagesModule(
        api_version='v1beta1'
    )

  def ListApps(self, project_id, platform=None):
    """List registered Firebase apps in a project.

    Args:
      project_id: str, Google Cloud project ID.
      platform: str, Optional platform to filter by ('ios', 'android', 'web').

    Returns:
      list of dicts containing app details.
    """
    projects.EnsureFirebaseAdded(
        project_id, client=self.client, messages=self.messages
    )
    parent = firebase_util.GetProjectRef(project_id).RelativeName()
    filter_platform = platform.lower() if platform else None
    listed = []

    platform_handlers = [
        (
            'ios',
            self.client.projects_iosApps,
            self.messages.FirebaseProjectsIosAppsListRequest,
        ),
        (
            'android',
            self.client.projects_androidApps,
            self.messages.FirebaseProjectsAndroidAppsListRequest,
        ),
        (
            'web',
            self.client.projects_webApps,
            self.messages.FirebaseProjectsWebAppsListRequest,
        ),
    ]

    for plat_name, service, request_cls in platform_handlers:
      if filter_platform and filter_platform != plat_name:
        continue
      try:
        req = request_cls(parent=parent)
        res = service.List(req)
        if res.apps:
          listed.extend([_FormatApp(app, plat_name) for app in res.apps])
      except apitools_exceptions.HttpError as e:
        firebase_util.HandleHttpError(e)

    return listed

  def CreateApp(
      self,
      project_id,
      platform,
      display_name=None,
      package_name=None,
      bundle_id=None,
      app_store_id=None,
  ):
    """Create a new Firebase app.

    Args:
      project_id: str, Google Cloud project ID.
      platform: str, Platform ('android', 'ios', 'web').
      display_name: str, Optional display name for the app.
      package_name: str, Package name for Android apps.
      bundle_id: str, Bundle ID for iOS apps.
      app_store_id: str, Optional App Store ID for iOS apps.

    Returns:
      dict with created app details.
    """
    platform_lower = platform.lower()
    if platform_lower not in VALID_PLATFORMS:
      raise firebase_exceptions.InvalidAppTypeError(
          f'Unsupported platform: {platform}'
      )

    projects.EnsureFirebaseAdded(
        project_id, client=self.client, messages=self.messages
    )
    parent = firebase_util.GetProjectRef(project_id).RelativeName()

    try:
      if platform_lower == 'android':
        req = self.messages.FirebaseProjectsAndroidAppsCreateRequest(
            parent=parent,
            androidApp=self.messages.AndroidApp(
                displayName=display_name, packageName=package_name
            ),
        )
        op = self.client.projects_androidApps.Create(req)
      elif platform_lower == 'ios':
        req = self.messages.FirebaseProjectsIosAppsCreateRequest(
            parent=parent,
            iosApp=self.messages.IosApp(
                displayName=display_name,
                bundleId=bundle_id,
                appStoreId=app_store_id,
            ),
        )
        op = self.client.projects_iosApps.Create(req)
      else:
        op = self._StartWebAppCreate(parent, display_name)
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)

    return self._WaitForAppCreation(op.name)

  def _StartWebAppCreate(
      self, parent: str, display_name: str | None
  ) -> firebase_messages.Operation:
    """Starts creating a web app and returns the long-running operation."""
    return self.client.projects_webApps.Create(
        self.messages.FirebaseProjectsWebAppsCreateRequest(
            parent=parent,
            webApp=self.messages.WebApp(displayName=display_name),
        )
    )

  def _WaitForAppCreation(self, operation_name: str) -> dict[str, Any]:
    """Waits for an app creation operation and returns the app as a dict."""
    poller = FirebaseAppsOperationPoller(self.client, self.messages)
    wait_message = (
        f'Waiting for app creation operation [{operation_name}] to complete...'
    )
    result = waiter.WaitFor(
        poller,
        operation_name,
        wait_message,
        max_wait_ms=_MAX_WAIT_MS,
        sleep_ms=_WAIT_POLL_INTERVAL_MS,
    )
    return result or {}

  def ListWebApps(self, project_id: str) -> list[firebase_messages.WebApp]:
    """Lists the Firebase web apps in `project_id` without provisioning Firebase.

    Args:
      project_id: Google Cloud project ID.

    Returns:
      List of `WebApp` messages across all result pages.

    Raises:
      firebase_exceptions.HttpException: If the request fails.
    """
    parent = firebase_util.GetProjectRef(project_id).RelativeName()
    request = self.messages.FirebaseProjectsWebAppsListRequest(parent=parent)
    try:
      return list(
          list_pager.YieldFromList(
              self.client.projects_webApps,
              request,
              field='apps',
              batch_size=_PAGE_SIZE,
              batch_size_attribute='pageSize',
          )
      )
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)

  def GetWebApp(self, name: str) -> firebase_messages.WebApp:
    """Gets a Firebase `WebApp` message by resource name.

    Args:
      name: Relative resource name (`projects/<project>/webApps/<appId>`).

    Returns:
      The `WebApp` message for `name`.

    Raises:
      firebase_exceptions.HttpException: If the request fails.
    """
    try:
      return self.client.projects_webApps.Get(
          self.messages.FirebaseProjectsWebAppsGetRequest(name=name)
      )
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)

  def CreateWebApp(
      self, project_id: str, display_name: str
  ) -> firebase_messages.WebApp:
    """Creates a Firebase web app and waits for the operation to finish.

    Unlike `CreateApp`, callers that need Firebase provisioned on `project_id`
    should invoke `projects.EnsureFirebaseAdded` first.

    Args:
      project_id: Google Cloud project ID.
      display_name: Display name for the new web app.

    Returns:
      The created `WebApp` message.

    Raises:
      firebase_exceptions.HttpException: If the create request fails.
      firebase_exceptions.FirebaseError: If the create operation fails.
    """
    parent = firebase_util.GetProjectRef(project_id).RelativeName()
    try:
      op = self._StartWebAppCreate(parent, display_name)
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)
    result = self._WaitForAppCreation(op.name)
    return encoding.DictToMessage(result, self.messages.WebApp)

  def UpdateWebApp(
      self,
      name: str,
      *,
      display_name: str | None = None,
      labels: Mapping[str, str] | None = None,
  ) -> firebase_messages.WebApp:
    """Patches `displayName` and/or `labels` on a Firebase web app.

    Args:
      name: Relative resource name (`projects/<project>/webApps/<appId>`).
      display_name: Optional updated display name.
      labels: Optional replacement label map for `WebApp.labels`.

    Returns:
      The updated `WebApp` message.

    Raises:
      ValueError: If neither `display_name` nor `labels` is provided.
      firebase_exceptions.HttpException: If the patch request fails.
    """
    web_app = self.messages.WebApp()
    update_mask: list[str] = []
    if display_name is not None:
      web_app.displayName = display_name
      update_mask.append('displayName')
    if labels is not None:
      labels_cls = self.messages.WebApp.LabelsValue
      prop_cls = labels_cls.AdditionalProperty
      web_app.labels = labels_cls(
          additionalProperties=[
              prop_cls(key=k, value=v) for k, v in sorted(labels.items())
          ]
      )
      update_mask.append('labels')
    if not update_mask:
      raise ValueError('UpdateWebApp requires at least one field to update.')
    try:
      return self.client.projects_webApps.Patch(
          self.messages.FirebaseProjectsWebAppsPatchRequest(
              name=name,
              updateMask=','.join(update_mask),
              webApp=web_app,
          )
      )
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)

  def PatchWebAppLabels(
      self,
      name: str,
      express_labels: Mapping[str, str],
      *,
      existing_web_app: firebase_messages.WebApp | None = None,
      display_name: str | None = None,
      preserved_express_keys: Collection[str] = PRESERVED_EXPRESS_LABEL_KEYS,
  ) -> firebase_messages.WebApp:
    """Synchronizes CLI-managed `express.cloud/*` labels on `name`.

    Reads `existing_web_app` (or fetches `name` via `GetWebApp`), preserves all
    non-`express.cloud/` labels as well as console-managed visual keys in
    `preserved_express_keys` (`express.cloud/icon-color`,
    `express.cloud/icon-template`), and replaces CLI-managed `express.cloud/*`
    keys with `express_labels`. Skips the `Patch` RPC if neither `labels` nor
    `displayName` changed.

    Args:
      name: Relative resource name (`projects/<project>/webApps/<appId>`).
      express_labels: Desired CLI-managed `express.cloud/*` labels.
      existing_web_app: Optional pre-fetched `WebApp` message to avoid a second
        `GetWebApp` RPC.
      display_name: Optional `displayName` to update in the same `Patch` call if
        different from the current `WebApp.displayName`.
      preserved_express_keys: `express.cloud/*` label keys owned by the Cloud
        Express console that must not be cleared when syncing CLI labels.

    Returns:
      The up-to-date `WebApp` message.

    Raises:
      firebase_exceptions.HttpException: If reading or patching the app fails.
    """
    preserved_set = set(preserved_express_keys)
    current = (
        existing_web_app
        if existing_web_app is not None
        else self.GetWebApp(name)
    )
    current_labels = ExtractWebAppLabels(current)
    merged_labels = {
        key: val
        for key, val in current_labels.items()
        if not key.startswith(EXPRESS_LABEL_PREFIX) or key in preserved_set
    }
    merged_labels.update(express_labels)

    new_display = (
        display_name
        if display_name is not None and display_name != current.displayName
        else None
    )
    new_labels = merged_labels if merged_labels != current_labels else None
    # Skip the PATCH RPC when neither display_name nor labels actually changed,
    # avoiding a redundant write (and an empty updateMask).
    if new_display is None and new_labels is None:
      return current
    return self.UpdateWebApp(
        name, display_name=new_display, labels=new_labels
    )

  def GetSdkConfig(self, app_id, project_id=None):
    """Get the SDK configuration for a Firebase app.

    Args:
      app_id: str, Firebase App ID (e.g. '1:123:web:abc').
      project_id: str, Optional Google Cloud project ID. Defaults to wildcard
        '-' when omitted.

    Returns:
      dict containing the SDK configuration.
    """
    platform_lower = _InferPlatformFromAppId(app_id)
    if not platform_lower or platform_lower not in VALID_PLATFORMS:
      raise firebase_exceptions.InvalidAppTypeError(
          'Could not determine valid platform (android, ios, or web) from App'
          f' ID [{app_id}].'
      )

    parent = (
        firebase_util.GetProjectRef(project_id).RelativeName()
        if project_id
        else 'projects/-'
    )
    platform_handlers = {
        'android': (
            'androidApps',
            self.client.projects_androidApps,
            self.messages.FirebaseProjectsAndroidAppsGetConfigRequest,
        ),
        'ios': (
            'iosApps',
            self.client.projects_iosApps,
            self.messages.FirebaseProjectsIosAppsGetConfigRequest,
        ),
        'web': (
            'webApps',
            self.client.projects_webApps,
            self.messages.FirebaseProjectsWebAppsGetConfigRequest,
        ),
    }
    collection, service, request_cls = platform_handlers[platform_lower]

    try:
      req = request_cls(name=f'{parent}/{collection}/{app_id}/config')
      config = service.GetConfig(req)
    except apitools_exceptions.HttpError as e:
      firebase_util.HandleHttpError(e)

    result = encoding.MessageToPyValue(config)
    if getattr(config, 'configFileContents', None) is not None:
      result['configFileContents'] = config.configFileContents.decode('utf-8')
    return result
