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
"""Builds browser URLs for onboarding sessions."""

from __future__ import annotations

import os
import urllib.parse

from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core.credentials import creds as creds_creds
from googlecloudsdk.core.credentials import exceptions as creds_exceptions
from googlecloudsdk.core.credentials import gce as creds_gce
from googlecloudsdk.core.credentials import store as creds_store
from googlecloudsdk.core.util import encoding
from googlecloudsdk.core.util import files

_SESSION_NAME_PREFIX = 'sessions/'
_DIRECT_START_BASE_URL = (
    'https://console.cloud.google.com/onboarding/ui/direct-start'
)
_ACCOUNT_CHOOSER_URL = 'https://accounts.google.com/AccountChooser'


def _HasAuthOverride() -> bool:
  """Returns True if active-account credentials are overridden or disabled."""
  return bool(
      properties.VALUES.auth.disable_credentials.GetBool()
      or encoding.GetEncodedValue(
          os.environ, creds_store.ACCESS_TOKEN_ENV_VAR_NAME
      )
      or properties.VALUES.auth.access_token_file.Get()
      or properties.VALUES.auth.credential_file_override.Get()
  )


def _GetGoogleUserAccount() -> str | None:
  """Returns the active gcloud account if it is a Google user account.

  Only default-universe accounts authorized via `gcloud auth login` can sign in
  to Cloud Console via `accounts.google.com`. Service accounts, GCE metadata
  credentials, external (workload or workforce identity federation) accounts,
  non-default-universe accounts, and overridden/disabled credentials return
  None. When service account impersonation is configured, API requests (and so
  the onboarding session) run as the impersonated service account, which cannot
  sign in to the browser, so None is returned as well.

  Returns:
    The `core/account` email if its credentials are Google user account
    credentials in the default universe without auth overrides or service
    account impersonation, otherwise None.
  """
  account = None
  try:
    # Check the overrides first, since `IsDefaultUniverse()` may query the GCE
    # metadata server.
    if (
        _HasAuthOverride()
        or properties.VALUES.auth.impersonate_service_account.Get()
        or not properties.IsDefaultUniverse()
    ):
      return None
    account = properties.VALUES.core.account.Get()
    if not account:
      return None
    credentials = creds_store.Load(account, prevent_refresh=True)
  except (
      creds_exceptions.Error,
      creds_creds.Error,
      creds_gce.Error,
      files.Error,
  ) as e:
    log.debug('Failed to load credentials for [%s]: %s', account, e)
    return None
  if (
      creds_creds.CredentialTypeGoogleAuth.FromCredentials(credentials)
      != creds_creds.CredentialTypeGoogleAuth.USER_ACCOUNT
  ):
    return None
  return account


def BuildBrowserOnboardingUrl(
    session_id: str,
    xp_id: str | None = None,
) -> str:
  """Builds the browser URL for an onboarding session.

  The destination is the Cloud Console direct-start page. If the active gcloud
  account is a Google user account, the destination is wrapped in a Google
  AccountChooser URL with that account as the email hint, so that Cloud Console
  opens under the same account as gcloud even when the browser is signed into
  multiple Google accounts. If the account is not signed in to the browser, the
  user is prompted to sign in to it. `faa=1` (force append authuser) makes the
  AccountChooser append the selected account's numeric `authuser` index to the
  destination URL, even for the browser's default account.

  Args:
    session_id: The session resource name (e.g. `sessions/<uuid>`) or raw
      session ID.
    xp_id: Optional experience ID (`xpid`) for the onboarding session.

  Returns:
    The formatted URL string.
  """
  raw_session_id = session_id.removeprefix(_SESSION_NAME_PREFIX)
  query_params: dict[str, str] = {'session_id': raw_session_id}
  if xp_id:
    query_params['xpid'] = xp_id
  direct_start_url = (
      f'{_DIRECT_START_BASE_URL}?{urllib.parse.urlencode(query_params)}'
  )
  account = _GetGoogleUserAccount()
  if not account:
    return direct_start_url
  account_chooser_params = {
      'Email': account,
      'faa': '1',
      'continue': direct_start_url,
  }
  return (
      f'{_ACCOUNT_CHOOSER_URL}?{urllib.parse.urlencode(account_chooser_params)}'
  )
