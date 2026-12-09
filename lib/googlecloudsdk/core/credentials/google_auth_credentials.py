# -*- coding: utf-8 -*- #
# Copyright 2020 Google LLC. All Rights Reserved.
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
"""Customizations of google auth credentials for gcloud."""

# TODO(b/151628904): Add reauth to google-auth.

import json

from google.auth import _helpers
from google.auth import credentials as google_auth_credentials
from google.auth import exceptions as google_auth_exceptions
from google.auth import external_account_authorized_user as google_auth_external_account_authorized_user
from google.oauth2 import _client as google_auth_client
from google.oauth2 import credentials
from google.oauth2 import reauth as google_auth_reauth
from googlecloudsdk.core import context_aware
from googlecloudsdk.core import exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core.console import console_io
from googlecloudsdk.core.util import retry
from pyu2f import errors as pyu2f_errors
import six
from six.moves import http_client
from six.moves import urllib

GOOGLE_REVOKE_URI = 'https://oauth2.googleapis.com/revoke'


class Error(exceptions.Error):
  """Exceptions for the google_auth_credentials module."""


class ReauthRequiredError(Error, google_auth_exceptions.RefreshError):
  """Exceptions when reauth is required."""


class ContextAwareAccessDeniedError(Error, google_auth_exceptions.RefreshError):
  """Exceptions when access is denied."""

  def __init__(self):
    super(ContextAwareAccessDeniedError, self).__init__(
        context_aware.ContextAwareAccessError.Get()
    )


class TokenRevokeError(Error, google_auth_exceptions.GoogleAuthError):
  """Exceptions when revoking google auth user credentials fails."""


# In gcloud, Credentials should be used for user account credentials.
# Do not use its parent class credentials.Credentials because it
# does not support reauth.
class Credentials(credentials.Credentials):
  """Extends user credentials of the google auth library for reauth.

  reauth is not supported by the google auth library. However, gcloud supports
  reauth. This class is to override the refresh method to handle reauth.
  """

  def __init__(self, *args, **kwargs):
    if 'rapt_token' in kwargs:
      self._rapt_token = kwargs['rapt_token']
      del kwargs['rapt_token']
    else:
      self._rapt_token = None
    super(Credentials, self).__init__(*args, **kwargs)

  def __setstate__(self, d):
    super(Credentials, self).__setstate__(d)
    self._rapt_token = d.get('_rapt_token')

  @property
  def rapt_token(self):
    """Reauth proof token."""
    return self._rapt_token

  def refresh(self, request):
    """Refreshes the access token and handles reauth request when it is asked.

    Args:
      request: google.auth.transport.Request, a callable used to make HTTP
        requests.
    """
    try:
      return self._Refresh(request)
    except ReauthRequiredError:
      if not console_io.CanPrompt():
        raise google_auth_exceptions.ReauthFailError(
            'cannot prompt during non-interactive execution.'
        )

      log.debug('using google-auth reauth')

      try:
        from pyu2f.convenience import customauthenticator  # pylint: disable=g-import-not-at-top

        # pyu2f has a hardcoded 5s timeout for the users to touch the security
        # key. Here we extend it to 15s.
        customauthenticator.U2F_SIGNATURE_TIMEOUT_SECONDS = 15
        self._rapt_token = google_auth_reauth.get_rapt_token(
            request,
            self._client_id,
            self._client_secret,
            self._refresh_token,
            self._token_uri,
            list(self.scopes or []),
        )

      except pyu2f_errors.OsHidError as e:
        # The device does not have a security key attached.
        # Sometimes manually re-authenticating gets around this.
        raise google_auth_exceptions.ReauthFailError(
            'A security key reauthentication challenge was issued but no key'
            ' was found. Try manually reauthenticating.'
        ) from e

      except KeyError:
        # context: b/328663283
        # pyu2f lib doesn't handle the timeout well. When timeout happens, the
        # key challenge pair is ('', ''), which doesn't exist in the client
        # data map and causes a key error, see
        # https://github.com/google/pyu2f/blob/master/pyu2f/convenience/customauthenticator.py#L108
        raise google_auth_exceptions.RefreshError(
            'Failed to obtain reauth rapt token. Did you touch the security '
            'key within the 15 second timeout window?'
        )

    self._Refresh(request)

  def _Refresh(self, request):
    if (self._refresh_token is None or self._token_uri is None or
        self._client_id is None or self._client_secret is None):
      raise google_auth_exceptions.RefreshError(
          'The credentials do not contain the necessary fields need to '
          'refresh the access token. You must specify refresh_token, '
          'token_uri, client_id, and client_secret.')
    rapt_token = getattr(self, '_rapt_token', None)
    access_token, refresh_token, expiry, grant_response = _RefreshGrant(
        request, self._token_uri, self._refresh_token, self._client_id,
        self._client_secret, self._scopes, rapt_token)

    self.token = access_token
    self.expiry = expiry
    self._refresh_token = refresh_token
    self._id_token = grant_response.get('id_token')
    # id_token in oauth2client creds is decoded and it uses id_tokenb64 to
    # store the encoded copy. id_token in google-auth creds is encoded.
    # Here, we add id_tokenb64 to google-auth creds for consistency.
    self.id_tokenb64 = grant_response.get('id_token')

    if self._scopes and 'scope' in grant_response:
      requested_scopes = frozenset(self._scopes)
      granted_scopes = frozenset(grant_response['scope'].split())
      scopes_requested_but_not_granted = requested_scopes - granted_scopes
      if scopes_requested_but_not_granted:
        raise google_auth_exceptions.RefreshError(
            'Not all requested scopes were granted by the '
            'authorization server, missing scopes {}.'.format(
                ', '.join(scopes_requested_but_not_granted)))

  def revoke(self, request):
    default_universe = properties.VALUES.core.universe_domain.default
    if (
        not properties.IsDefaultUniverse()
        or self.universe_domain != default_universe
    ):
      raise TokenRevokeError(
          'unsupported_universe',
          'Revoking user credentials against the default OAuth2 revoke endpoint'
          ' is only supported in the default universe domain.',
      )
    query_params = {'token': self.refresh_token or self.token}
    token_revoke_uri = _helpers.update_query(GOOGLE_REVOKE_URI, query_params)
    headers = {
        'content-type': google_auth_client._URLENCODED_CONTENT_TYPE,  # pylint: disable=protected-access
    }
    response = request(token_revoke_uri, headers=headers, method='POST')
    if response.status != http_client.OK:
      response_data = six.ensure_text(response.data)
      response_json = json.loads(response_data)
      error = response_json.get('error')
      error_description = response_json.get('error_description')
      raise TokenRevokeError(error, error_description)

  @classmethod
  def FromGoogleAuthUserCredentials(cls, creds):
    """Creates an object from creds of google.oauth2.credentials.Credentials.

    Args:
      creds: Union[
          google.oauth2.credentials.Credentials,
          google.auth.external_account_authorized_user.Credentials
      ], The input credentials.
    Returns:
      Credentials of Credentials.
    """
    if isinstance(creds, credentials.Credentials):
      res = cls(
          creds.token,
          refresh_token=creds.refresh_token,
          id_token=creds.id_token,
          token_uri=creds.token_uri,
          client_id=creds.client_id,
          client_secret=creds.client_secret,
          scopes=creds.scopes,
          quota_project_id=creds.quota_project_id,
          universe_domain=creds.universe_domain,
      )
      res.expiry = creds.expiry
      return res

    if isinstance(creds,
                  google_auth_external_account_authorized_user.Credentials):
      return cls(
          creds.token,
          expiry=creds.expiry,
          refresh_token=creds.refresh_token,
          token_uri=creds.token_url,
          client_id=creds.client_id,
          client_secret=creds.client_secret,
          scopes=creds.scopes,
          quota_project_id=creds.quota_project_id,
          universe_domain=creds.universe_domain,
      )

    raise exceptions.InvalidCredentials('Invalid Credentials')


def _RefreshGrant(request,
                  token_uri,
                  refresh_token,
                  client_id,
                  client_secret,
                  scopes=None,
                  rapt_token=None):
  """Prepares the request to send to auth server to refresh tokens."""
  body = [
      ('grant_type', google_auth_client._REFRESH_GRANT_TYPE),  # pylint: disable=protected-access
      ('client_id', client_id),
      ('client_secret', client_secret),
      ('refresh_token', refresh_token),
  ]
  if scopes:
    body.append(('scope', ' '.join(scopes)))
  if rapt_token:
    body.append(('rapt', rapt_token))
  response_data = _TokenEndpointRequestWithRetry(request, token_uri, body)

  try:
    access_token = response_data['access_token']
  except KeyError as caught_exc:
    new_exc = google_auth_exceptions.RefreshError(
        'No access token in response.', response_data)
    six.raise_from(new_exc, caught_exc)

  refresh_token = response_data.get('refresh_token', refresh_token)
  expiry = google_auth_client._parse_expiry(response_data)  # pylint: disable=protected-access

  return access_token, refresh_token, expiry, response_data


_NON_RETRYABLE_OAUTH_ERRORS = frozenset([
    'invalid_request',
    'invalid_client',
    'invalid_grant',
    'unauthorized_client',
    'unsupported_grant_type',
    'invalid_scope',
])


# HTTP client error statuses that are still worth retrying.
_RETRYABLE_CLIENT_ERROR_STATUSES = frozenset([408, 429])


def _GetErrorResponses(exc):
  """Yields the parsed response bodies attached to a google-auth error.

  google-auth attaches the token endpoint or API response to its errors as a
  later argument, either already parsed (`RefreshError(details, response_data)`
  from google.oauth2._client) or as raw text (`OAuthError(details,
  response_body)` from the STS client, `RefreshError(details, response_body)`
  from impersonated credentials).

  Args:
    exc: google.auth.exceptions.GoogleAuthError, the error to inspect.

  Yields:
    dict, Each response body that is a JSON object.
  """
  for response in exc.args[1:]:
    if isinstance(response, (six.text_type, six.binary_type)):
      try:
        response = json.loads(response)
      except ValueError:
        continue
    if isinstance(response, dict):
      yield response


def _IsNonRetryableErrorResponse(response):
  """Classifies an error response body.

  Args:
    response: dict, The parsed error response body.

  Returns:
    True if the response is a non-retryable rejection, False if it is a
    retryable error, or None if the response does not describe an error in a
    known format.
  """
  error = response.get('error')
  # OAuth 2.0 token endpoint format: {"error": "invalid_grant", ...}.
  if isinstance(error, six.string_types):
    return error in _NON_RETRYABLE_OAUTH_ERRORS
  # Google API format, for example the IAM credentials API used for service
  # account impersonation: {"error": {"code": 403, "status": ...}}.
  if isinstance(error, dict):
    code = error.get('code')
    if isinstance(code, bool) or not isinstance(code, six.integer_types):
      return False
    return 400 <= code < 500 and code not in _RETRYABLE_CLIENT_ERROR_STATUSES
  return None


def IsNonRetryableRefreshError(exc):
  """Returns True if retrying a failed token refresh cannot succeed.

  This is the case when the server rejected the refresh request itself:
  either an OAuth 2.0 token endpoint returned a standard RFC 6749 client error
  such as `invalid_grant` (for example, an expired or revoked refresh token),
  or a Google API used to obtain the token (such as the IAM credentials API
  for service account impersonation) returned an HTTP 4xx status other than
  408 or 429. The same request will be rejected the same way on every retry.

  Server errors, throttling, transport errors, local failures that do not
  reach a server (such as a missing credential source file), and errors that
  can be resolved without new credentials (reauth, context aware access) are
  not considered non-retryable.

  google-auth does not mark these errors consistently: the STS client and
  impersonated credentials raise errors without a retryable flag for every
  non-200 response, including 5xx. The response body is therefore used
  instead of `retryable` alone.

  Args:
    exc: Exception, the error raised while refreshing credentials.

  Returns:
    bool, True if the refresh failure is non-retryable.
  """
  if isinstance(exc, (ReauthRequiredError, ContextAwareAccessDeniedError)):
    return False
  if not isinstance(
      exc,
      (google_auth_exceptions.RefreshError, google_auth_exceptions.OAuthError),
  ):
    return False
  if exc.retryable:
    return False
  for response in _GetErrorResponses(exc):
    verdict = _IsNonRetryableErrorResponse(response)
    if verdict is not None:
      return verdict
  # Fall back to the error message when no response body could be parsed.
  message = six.text_type(exc.args[0]) if exc.args else ''
  return any(code in message for code in _NON_RETRYABLE_OAUTH_ERRORS)


def _ShouldRetryServerInternalError(exc_type, exc_value, exc_traceback, state):
  """Whether to retry the request when receive errors.

  Do not retry reauth-related errors, context aware access errors, or
  non-retryable OAuth client errors (such as invalid_grant).
  Retrying won't help in those situations.

  Args:
    exc_type: type of the raised exception.
    exc_value: the instance of the raise the exception.
    exc_traceback: Traceback, traceback encapsulating  the call stack at the the
      point where the exception occurred.
    state: RetryerState, state of the retryer.

  Returns:
    True if exception and is not due to reauth-related errors, context-aware
    access restriction, or non-retryable OAuth errors.
  """
  del exc_traceback, state
  if exc_type in (ReauthRequiredError, ContextAwareAccessDeniedError):
    return False
  if isinstance(exc_value, google_auth_exceptions.RefreshError):
    return exc_value.retryable
  return True


@retry.RetryOnException(
    max_retrials=1, should_retry_if=_ShouldRetryServerInternalError)
def _TokenEndpointRequestWithRetry(request, token_uri, body):
  """Makes a request to the OAuth 2.0 authorization server's token endpoint.

  Args:
      request: google.auth.transport.Request, A callable used to make HTTP
        requests.
      token_uri: str, The OAuth 2.0 authorizations server's token endpoint URI.
      body: {str: str}, The parameters to send in the request body.

  Returns:
      The JSON-decoded response data.
  """
  body = urllib.parse.urlencode(body)
  headers = {
      'content-type': google_auth_client._URLENCODED_CONTENT_TYPE,  # pylint: disable=protected-access
  }

  response = request(method='POST', url=token_uri, headers=headers, body=body)

  response_body = six.ensure_text(response.data)

  if response.status != http_client.OK:
    _HandleErrorResponse(response_body)

  response_data = json.loads(response_body)

  return response_data


def _HandleErrorResponse(response_body):
  """"Translates an error response into an exception.

  Args:
      response_body: str, The decoded response data.

  Raises:
      google.auth.exceptions.RefreshError: If the token endpoint returned
          an server internal error.
      ContextAwareAccessDeniedError: if the error was due to a context aware
          access restriction.
      ReauthRequiredError: If reauth is required.
  """
  error_data = json.loads(response_body)

  error_code = error_data.get('error')
  error_subtype = error_data.get('error_subtype')
  # From google_auth_reauth._REAUTH_NEEDED_ERROR_ types
  if error_code == 'invalid_grant' and (
      error_subtype == 'invalid_rapt' or
      error_subtype == 'rapt_required'):
    raise ReauthRequiredError('reauth is required.')
  retryable = error_code not in _NON_RETRYABLE_OAUTH_ERRORS
  try:
    google_auth_client._handle_error_response(error_data, retryable)  # pylint: disable=protected-access
  except google_auth_exceptions.RefreshError as e:
    if context_aware.IsContextAwareAccessDeniedError(e):
      raise ContextAwareAccessDeniedError()
    raise


class AccessTokenCredentials(google_auth_credentials.Credentials):
  """A credential represented by an access token."""

  def __init__(self, token):
    super(AccessTokenCredentials, self).__init__()
    self.token = token

  @property
  def expired(self):
    return False

  def refresh(self, request):
    del request  # Unused
    pass
