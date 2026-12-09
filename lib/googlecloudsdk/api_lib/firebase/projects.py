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
"""Helper methods for interacting with Firebase Provisioning API."""

from __future__ import annotations

import types

from apitools.base.py import base_api
from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.firebase import util as firebase_util
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.api_lib.util import waiter
from googlecloudsdk.generated_clients.apis.firebase.v1beta1 import firebase_v1beta1_messages as firebase_messages

_API_NAME = 'firebase'
_API_VERSION = 'v1alpha'
_DEFAULT_APP_NAMESPACE_PREFIX = 'com.example'
_DEFAULT_LOCATION = 'us-west1'
_MAX_WAIT_MS = 300000
_WAIT_POLL_INTERVAL_MS = 2000


def GetClientInstance(no_http=False, quota_project: str | None = None):
  """Returns a client instance for the Firebase v1alpha API."""
  with firebase_util.WithProjectQuota(quota_project):
    return apis.GetClientInstance(_API_NAME, _API_VERSION, no_http=no_http)


def GetMessagesModule():
  """Returns the messages module for the Firebase v1alpha API."""
  return apis.GetMessagesModule(_API_NAME, _API_VERSION)


def ProvisionFirebaseApp(
    app_namespace,
    display_name=None,
    parent=None,
    client=None,
    quota_project: str | None = None,
):
  """Calls ProvisionFirebaseApp on the Firebase v1alpha API.

  Args:
    app_namespace: str, The web app identifier / app namespace.
    display_name: str, The display name for the new Project and/or Web App.
    parent: str, Parent resource string (e.g. 'projects/my-proj').
    client: apitools client instance, optional.
    quota_project: Optional project ID to bill user-project quota against when
      creating a default client.

  Returns:
    Operation message from the API.
  """
  client = client or GetClientInstance(quota_project=quota_project)
  messages = GetMessagesModule()

  effective_display_name = display_name or app_namespace

  request = messages.ProvisionFirebaseAppRequest(
      appNamespace=app_namespace,
      displayName=effective_display_name,
      location=_DEFAULT_LOCATION,
      parent=parent,
      # The Provisioning API requires a platform details field (oneof
      # platform_details) to be set, otherwise failing with
      # MISSING_PLATFORM_DETAILS. Since this command provisions a Firebase Web
      # App, webInput is required.
      webInput=messages.WebInput(),
  )

  return client.firebase.ProvisionFirebaseApp(request)


def _GetRequiredFirebaseProject(
    client: base_api.BaseApiClient,
    messages: types.ModuleType,
    name: str,
) -> firebase_messages.FirebaseProject:
  """Returns the FirebaseProject `name`, raising if it cannot be read."""
  try:
    return client.projects.Get(messages.FirebaseProjectsGetRequest(name=name))
  except apitools_exceptions.HttpError as e:
    firebase_util.HandleHttpError(e)


def GetFirebaseProject(
    project_id: str,
    client: base_api.BaseApiClient | None = None,
    messages: types.ModuleType | None = None,
) -> firebase_messages.FirebaseProject | None:
  """Returns the FirebaseProject for `project_id`, or `None` if unprovisioned.

  Args:
    project_id: Google Cloud project ID.
    client: Optional Apitools client instance. If omitted, a v1beta1 client
      scoped to `project_id` quota is created.
    messages: Optional Apitools messages module. Defaults to v1beta1.

  Returns:
    The `FirebaseProject` message, or `None` when Firebase has not been added
    to `project_id`.

  Raises:
    firebase_exceptions.HttpException: If reading the project fails for any
      reason other than HTTP 404.
  """
  client = client or firebase_util.GetClientInstance(
      api_version='v1beta1', quota_project=project_id
  )
  messages = messages or firebase_util.GetMessagesModule(api_version='v1beta1')
  name = firebase_util.GetProjectRef(project_id).RelativeName()
  try:
    return client.projects.Get(messages.FirebaseProjectsGetRequest(name=name))
  except apitools_exceptions.HttpNotFoundError:
    return None
  except apitools_exceptions.HttpError as e:
    firebase_util.HandleHttpError(e)


def EnsureFirebaseAdded(
    project_id: str,
    client: base_api.BaseApiClient | None = None,
    messages: types.ModuleType | None = None,
    app_namespace: str | None = None,
    display_name: str | None = None,
) -> firebase_messages.FirebaseProject:
  """Ensures Firebase resources and services are enabled in `project_id`.

  Checks whether the project is already an active Firebase project. If not,
  calls `ProvisionFirebaseApp` (which also creates an initial Firebase web app)
  and waits for the operation to complete.

  Args:
    project_id: Google Cloud project ID.
    client: Optional Apitools client instance. If not provided, a v1beta1 client
      scoped to `project_id` quota is used.
    messages: Optional Apitools messages module. Defaults to v1beta1.
    app_namespace: Optional app namespace for the initial web app created when
      provisioning Firebase. Defaults to `com.example.<project_id>` (with
      hyphens replaced by underscores).
    display_name: Optional display name for the initial web app created when
      provisioning Firebase. Defaults to `project_id`.

  Returns:
    FirebaseProject: The Firebase project resource.

  Raises:
    firebase_exceptions.HttpException: If an API request fails.
    waiter.OperationError: If the provisioning operation fails.
  """
  client = client or firebase_util.GetClientInstance(
      api_version='v1beta1', quota_project=project_id
  )
  messages = messages or firebase_util.GetMessagesModule(api_version='v1beta1')

  firebase_project = GetFirebaseProject(
      project_id, client=client, messages=messages
  )
  if firebase_project is not None:
    return firebase_project

  parent = firebase_util.GetProjectRef(project_id).RelativeName()

  # If not found, provision Firebase in the project using ProvisionFirebaseApp
  # (v1alpha) instead of AddFirebase (v1beta1). AddFirebase unconditionally
  # triggers firebaseApiEnabler.enableFirebaseApi(), which requires
  # serviceusage.services.enable and fails with HTTP 403 on Google-Hosted
  # Projects (GHPs). ProvisionFirebaseApp uses ProvisionFirebaseAppWorkflow,
  # which supports GHPs without requiring serviceusage.services.enable.
  effective_namespace = app_namespace or (
      f'{_DEFAULT_APP_NAMESPACE_PREFIX}.{project_id.replace("-", "_")}'
  )
  try:
    operation = ProvisionFirebaseApp(
        app_namespace=effective_namespace,
        display_name=display_name or project_id,
        parent=parent,
        quota_project=project_id,
    )
  except apitools_exceptions.HttpConflictError:
    # Another caller or concurrent request already initiated or completed
    # adding Firebase.
    return _GetRequiredFirebaseProject(client, messages, parent)
  except apitools_exceptions.HttpError as e:
    firebase_util.HandleHttpError(e)

  ops_client = GetClientInstance(quota_project=project_id)
  poller = waiter.CloudOperationPollerNoResources(
      ops_client.operations, get_name_func=lambda x: x
  )
  waiter.WaitFor(
      poller,
      operation.name,
      f'Adding Firebase to project [{project_id}]...',
      max_wait_ms=_MAX_WAIT_MS,
      sleep_ms=_WAIT_POLL_INTERVAL_MS,
  )
  return _GetRequiredFirebaseProject(client, messages, parent)
