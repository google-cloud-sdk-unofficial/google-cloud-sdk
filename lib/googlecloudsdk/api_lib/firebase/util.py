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
"""Common utility functions for the firebase command group."""

from __future__ import annotations

import contextlib
import json
from typing import NoReturn

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.firebase import exceptions
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import base
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources


API_NAME = 'firebase'
DEFAULT_API_VERSION = 'v1beta1'
VERSION_MAP = {
    base.ReleaseTrack.ALPHA: 'v1alpha',
    base.ReleaseTrack.BETA: 'v1beta1',
}

RULES_API_NAME = 'firebaserules'
RULES_DEFAULT_API_VERSION = 'v1'

SQL_API_NAME = 'firebasedataconnect'
SQL_DEFAULT_API_VERSION = 'v1'

CLOUD_SQL_API_NAME = 'sql'
CLOUD_SQL_DEFAULT_API_VERSION = 'v1beta4'

IDENTITY_TOOLKIT_API_NAME = 'identitytoolkit'
IDENTITY_TOOLKIT_DEFAULT_API_VERSION = 'v2'


def GetApiVersion(release_track=base.ReleaseTrack.BETA):
  """Returns the API version for the given release track."""
  return VERSION_MAP.get(release_track, DEFAULT_API_VERSION)


def _ResolveApiVersion(api_version=None, release_track=None):
  """Resolves the API version."""
  if api_version is None and release_track is not None:
    return GetApiVersion(release_track)
  elif api_version is None:
    return DEFAULT_API_VERSION
  return api_version


@contextlib.contextmanager
def WithProjectQuota(project_id=None):
  """Scopes `X-Goog-User-Project` to `project_id` unless overridden by user.

  Firebase APIs reject gcloud's shared legacy quota project for user
  credentials and require `X-Goog-User-Project: <project_id>`, even inside
  command groups (such as `gcloud alpha express`) whose `Filter` called
  `base.DisableUserProjectQuota()`. Explicit user overrides
  (`--billing-project`, `CLOUDSDK_BILLING_QUOTA_PROJECT`, or
  `billing/quota_project`) are preserved.

  Args:
    project_id: str | None, Target Google Cloud project ID for quota billing, or
      `None` to leave invocation properties unchanged.

  Yields:
    None.
  """
  if not project_id:
    yield
    return
  properties.VALUES.PushInvocationValues()
  try:
    properties.VALUES.SetInvocationValue(
        properties.VALUES.core.project, project_id, None
    )
    if not properties.VALUES.billing.quota_project.IsExplicitlySet():
      properties.VALUES.SetInvocationValue(
          properties.VALUES.billing.quota_project,
          properties.constants.billing.CURRENT_PROJECT,
          None,
      )
    yield
  finally:
    properties.VALUES.PopInvocationValues()


def GetClientInstance(
    api_version=None,
    release_track=None,
    no_http=False,
    quota_project=None,
):
  """Returns a client instance for the Firebase Management API."""
  version = _ResolveApiVersion(api_version, release_track)
  with WithProjectQuota(quota_project):
    return apis.GetClientInstance(API_NAME, version, no_http=no_http)


def GetMessagesModule(api_version=None, release_track=None):
  """Returns the message module for the Firebase Management API."""
  version = _ResolveApiVersion(api_version, release_track)
  return apis.GetMessagesModule(API_NAME, version)



def GetRulesClientInstance(api_version=RULES_DEFAULT_API_VERSION,
                           no_http=False):
  """Returns a client instance for the Firebase Security Rules API."""
  return apis.GetClientInstance(RULES_API_NAME, api_version, no_http=no_http)


def GetRulesMessagesModule(api_version=RULES_DEFAULT_API_VERSION):
  """Returns the message module for the Firebase Security Rules API."""
  return apis.GetMessagesModule(RULES_API_NAME, api_version)


def GetSqlClientInstance(api_version=SQL_DEFAULT_API_VERSION, no_http=False):
  """Returns a client instance for the Firebase SQL Connect API."""
  return apis.GetClientInstance(SQL_API_NAME, api_version, no_http=no_http)


def GetSqlMessagesModule(api_version=SQL_DEFAULT_API_VERSION):
  """Returns the message module for the Firebase SQL Connect API."""
  return apis.GetMessagesModule(SQL_API_NAME, api_version)


def GetCloudSqlClientInstance(
    api_version=CLOUD_SQL_DEFAULT_API_VERSION, no_http=False
):
  """Returns a client instance for the Cloud SQL Admin API."""
  return apis.GetClientInstance(
      CLOUD_SQL_API_NAME, api_version, no_http=no_http
  )


def GetCloudSqlMessagesModule(api_version=CLOUD_SQL_DEFAULT_API_VERSION):
  """Returns the message module for the Cloud SQL Admin API."""
  return apis.GetMessagesModule(CLOUD_SQL_API_NAME, api_version)


def GetCloudSqlClientClass(api_version=CLOUD_SQL_DEFAULT_API_VERSION):
  """Returns the client class for the Cloud SQL Admin API."""
  return apis.GetClientClass(CLOUD_SQL_API_NAME, api_version)


def GetIdentityToolkitClientInstance(
    api_version=IDENTITY_TOOLKIT_DEFAULT_API_VERSION, no_http=False
):
  """Returns a client instance for the Identity Toolkit API."""
  return apis.GetClientInstance(
      IDENTITY_TOOLKIT_API_NAME, api_version, no_http=no_http
  )


def GetIdentityToolkitMessagesModule(
    api_version=IDENTITY_TOOLKIT_DEFAULT_API_VERSION,
):
  """Returns the message module for the Identity Toolkit API."""
  return apis.GetMessagesModule(IDENTITY_TOOLKIT_API_NAME, api_version)


def GetIdentityToolkitClientClass(
    api_version=IDENTITY_TOOLKIT_DEFAULT_API_VERSION,
):
  """Returns the client class for the Identity Toolkit API."""
  return apis.GetClientClass(IDENTITY_TOOLKIT_API_NAME, api_version)


def GetClientClass(api_version=DEFAULT_API_VERSION):
  """Returns the client class for the Firebase Management API."""
  version = _ResolveApiVersion(api_version=api_version)
  return apis.GetClientClass(API_NAME, version)



def GetRulesClientClass(api_version=RULES_DEFAULT_API_VERSION):
  """Returns the client class for the Firebase Security Rules API."""
  return apis.GetClientClass(RULES_API_NAME, api_version)


def GetSqlClientClass(api_version=SQL_DEFAULT_API_VERSION):
  """Returns the client class for the Firebase SQL Connect API."""
  return apis.GetClientClass(SQL_API_NAME, api_version)


def GetProjectRef(project_id, api_version=None, release_track=None):
  """Returns a resource reference for a Firebase project."""
  version = _ResolveApiVersion(
      api_version=api_version, release_track=release_track
  )
  return resources.REGISTRY.Parse(
      project_id,
      collection='firebase.projects',
      api_version=version,
  )


def GetFormattedErrorMessage(error):
  """Parses and returns a formatted error message from an Apitools HttpError."""
  if not isinstance(error, apitools_exceptions.HttpError):
    return str(error)
  try:
    data = json.loads(error.content)
    if isinstance(data, dict):
      err_val = data.get('error')
      if isinstance(err_val, dict) and 'message' in err_val:
        return err_val['message']
  except (ValueError, TypeError, KeyError):
    pass
  return str(error)


def HandleHttpError(error) -> NoReturn:
  """Translates an Apitools HttpError to a user-facing Firebase HttpException."""
  if isinstance(error, exceptions.FirebaseError):
    raise error
  if isinstance(error, apitools_exceptions.HttpError):
    msg = GetFormattedErrorMessage(error)
    raise exceptions.HttpException(msg) from error
  raise error
