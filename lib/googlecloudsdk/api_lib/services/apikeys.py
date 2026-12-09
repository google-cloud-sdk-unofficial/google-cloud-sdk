# -*- coding: utf-8 -*- #
# Copyright 2020 Google Inc. All Rights Reserved.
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
"""API Keys API helper functions."""


import functools
import re

from apitools.base.py import exceptions as apitools_exceptions
from apitools.base.py import list_pager
from googlecloudsdk.api_lib.services import exceptions
from googlecloudsdk.api_lib.services import services_util
from googlecloudsdk.api_lib.util import apis as core_apis
from googlecloudsdk.api_lib.util import exceptions as api_lib_exceptions
from googlecloudsdk.calliope import base as calliope_base

_PROJECT_RESOURCE = 'projects/%s'
_PARENT_RESOURCE = 'projects/%s/locations/global'
_API_NAME = 'apikeys'
_KEY_STRING_SUFFIX_RE = re.compile(r'/keyStrings/[^/]+$')

_RELEASE_TRACK_TO_API_VERSION = {
    calliope_base.ReleaseTrack.ALPHA: 'v2',
    calliope_base.ReleaseTrack.BETA: 'v2',
    calliope_base.ReleaseTrack.GA: 'v2'
}


def ListKeys(
    project,
    show_deleted=None,
    page_size=None,
    limit=None,
    release_track=calliope_base.ReleaseTrack.GA,
):
  """List API Keys for a given project.

  Args:
    project: The project for which to list keys.
    show_deleted: Includes deleted keys in the list.
    page_size: The page size to list.
    limit: The max number of metrics to return.
    release_track: The release track of the command.

  Raises:
    exceptions.PermissionDeniedException: when listing keys fails.

  Returns:
    The list of keys
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE

  request = messages.ApikeysProjectsLocationsKeysListRequest(
      parent=GetParentResourceName(project), showDeleted=show_deleted
  )
  return list_pager.YieldFromList(
      client.projects_locations_keys,
      request,
      limit=limit,
      batch_size_attribute='pageSize',
      batch_size=page_size,
      field='keys',
  )


def GetKeyString(name, release_track=calliope_base.ReleaseTrack.GA):
  """Get the key string of an API key.

  Args:
    name: The resource name of the API key.
    release_track: The release track of the command.

  Returns:
    The key string of the API key.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  request = messages.ApikeysProjectsLocationsKeysGetKeyStringRequest(name=name)
  return client.projects_locations_keys.GetKeyString(request).keyString


def GetClientInstance(release_track=calliope_base.ReleaseTrack.GA):
  """Returns an API client for ApiKeys."""
  api_version = _RELEASE_TRACK_TO_API_VERSION.get(release_track)
  return core_apis.GetClientInstance(_API_NAME, api_version)


def GetMessagesModule(release_track=calliope_base.ReleaseTrack.GA):
  """Returns the messages module for ApiKeys."""
  api_version = _RELEASE_TRACK_TO_API_VERSION.get(release_track)
  return core_apis.GetMessagesModule(_API_NAME, api_version)


def GetOperation(name, release_track=calliope_base.ReleaseTrack.GA):
  """Make API call to get an operation.

  Args:
    name: The name of the operation.
    release_track: The release track of the command.

  Raises:
    exceptions.OperationErrorException: when the getting operation API fails.
    apitools_exceptions.HttpError: Another miscellaneous error with the service.

  Returns:
    The result of the operation
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  request = messages.ApikeysOperationsGetRequest(name=name)
  try:
    return client.operations.Get(request)
  except (
      apitools_exceptions.HttpForbiddenError,
      apitools_exceptions.HttpNotFoundError,
  ) as e:
    exceptions.ReraiseError(e, exceptions.OperationErrorException)


class KeyStringSelectionError(exceptions.OperationErrorException):
  """The V3 key does not have a single active, non-expired key string.

  Attributes:
    key_name: Full V3 Key resource name.
    total_count: Total number of key strings on the key.
    active_count: Number of active, non-expired key strings on the key.
  """

  def __init__(self, key_name, total_count, active_count):
    self.key_name = key_name
    self.total_count = total_count
    self.active_count = active_count
    if total_count == 0:
      message = f'Key [{key_name}] has no key strings.'
    else:
      message = (
          f'Key [{key_name}] has {active_count} active key strings'
          ' (expected 1).'
      )
    super().__init__(message)


def WaitForOperation(op, release_track=calliope_base.ReleaseTrack.GA):
  """Polls an incomplete Operation to completion and raises on backend error.

  Args:
    op: The Operation message returned by a mutating API call.
    release_track: The release track of the command.

  Returns:
    The completed Operation message.

  Raises:
    exceptions.OperationErrorException: When polling fails or the completed
      operation contains an error.
  """
  if not op.done:
    op = services_util.WaitOperation(
        op.name,
        functools.partial(GetOperation, release_track=release_track),
    )
  if op.error:
    msg = (
        f'The operation [{op.name}] resulted in a failure: {op.error.message}'
    )
    details = api_lib_exceptions.FormatStatusDetails(op.error)
    if details:
      msg = f'{msg}\n{details}'
    raise exceptions.OperationErrorException(msg)
  return op


def ListKeyStrings(
    parent_key_name,
    page_size=None,
    limit=None,
    release_track=calliope_base.ReleaseTrack.ALPHA,
):
  """Lists KeyString sub-resources under a V3 parent Key.

  Args:
    parent_key_name: Full V3 Key resource name.
    page_size: The page size to list.
    limit: The max number of key strings to return.
    release_track: The release track of the command.

  Returns:
    An iterator over matching KeyString messages.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  request = messages.ApikeysProjectsLocationsKeysKeyStringsListRequest(
      parent=parent_key_name
  )
  return list_pager.YieldFromList(
      client.projects_locations_keys_keyStrings,
      request,
      limit=limit,
      batch_size_attribute='pageSize',
      batch_size=page_size,
      field='keyStrings',
  )


def BuildKeyRestrictionsV3(
    messages,
    allowed_referrers=None,
    allowed_ips=None,
    allowed_bundle_ids=None,
    allowed_applications=None,
    api_targets=None,
):
  """Builds a V3 Restrictions message from explicit restriction values.

  Args:
    messages: The apikeys messages module.
    allowed_referrers: Optional sequence of allowed browser referrer patterns.
    allowed_ips: Optional sequence of allowed server IP addresses or CIDRs.
    allowed_bundle_ids: Optional sequence of allowed iOS bundle IDs.
    allowed_applications: Optional sequence of AndroidApplication messages.
    api_targets: Optional sequence of ApiTarget messages.

  Returns:
    A populated Restrictions message, or None if no restrictions are set.
  """
  restrictions = messages.Restrictions()
  has_restriction = False
  if allowed_referrers:
    restrictions.browserKeyRestrictions = messages.BrowserKeyRestrictions(
        allowedReferrers=list(allowed_referrers)
    )
    has_restriction = True
  if allowed_ips:
    restrictions.serverKeyRestrictions = messages.ServerKeyRestrictions(
        allowedIps=list(allowed_ips)
    )
    has_restriction = True
  if allowed_bundle_ids:
    restrictions.iosKeyRestrictions = messages.IosKeyRestrictions(
        allowedBundleIds=list(allowed_bundle_ids)
    )
    has_restriction = True
  if allowed_applications:
    restrictions.androidKeyRestrictions = messages.AndroidKeyRestrictions(
        allowedApplications=list(allowed_applications)
    )
    has_restriction = True
  if api_targets:
    restrictions.apiTargets = list(api_targets)
    has_restriction = True
  return restrictions if has_restriction else None


def CreateKeyV3(
    project,
    display_name=None,
    key_id=None,
    annotations=None,
    restrictions=None,
    service_account_email=None,
    release_track=calliope_base.ReleaseTrack.ALPHA,
):
  """Starts creation of a V3 API key container.

  Args:
    project: Project ID or number owning the key.
    display_name: Optional human-readable display name for the key.
    key_id: Optional user-specified ID for the key.
    annotations: Optional Key.AnnotationsValue message.
    restrictions: Optional Restrictions message.
    service_account_email: Optional service account email bound to the key.
    release_track: The release track of the command.

  Returns:
    The Operation message returned by Keys.Create.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  key_proto = messages.Key(
      displayName=display_name,
      annotations=annotations,
      restrictions=restrictions,
      serviceAccountEmail=service_account_email,
  )
  request = messages.ApikeysProjectsLocationsKeysCreateRequest(
      parent=GetParentResourceName(project),
      key=key_proto,
      keyId=key_id,
  )
  return client.projects_locations_keys.Create(request)


def CreateKeyString(
    parent_key_name,
    key_string_id=None,
    description=None,
    expire_time=None,
    release_track=calliope_base.ReleaseTrack.ALPHA,
):
  """Starts creation of a V3 KeyString sub-resource under a parent key.

  Args:
    parent_key_name: Full V3 Key resource name.
    key_string_id: Optional user-specified ID for the key string.
    description: Optional description for the key string.
    expire_time: Optional RFC3339 expiration timestamp string.
    release_track: The release track of the command.

  Returns:
    The Operation message returned by KeyStrings.Create.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  key_string_proto = messages.KeyString(
      description=description,
      expireTime=expire_time,
  )
  request = messages.ApikeysProjectsLocationsKeysKeyStringsCreateRequest(
      parent=parent_key_name,
      keyString=key_string_proto,
      keyStringId=key_string_id,
  )
  return client.projects_locations_keys_keyStrings.Create(request)


def GetKeyStringSecret(
    key_string_name, release_track=calliope_base.ReleaseTrack.ALPHA
):
  """Fetches the plaintext secret for a V3 KeyString resource.

  Args:
    key_string_name: Full V3 KeyString resource name.
    release_track: The release track of the command.

  Returns:
    The plaintext key string secret.

  Raises:
    exceptions.OperationErrorException: When the response is missing or
      contains an empty secret.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  secret_response = client.projects_locations_keys_keyStrings.GetSecret(
      messages.ApikeysProjectsLocationsKeysKeyStringsGetSecretRequest(
          name=key_string_name
      )
  )
  if not secret_response or not secret_response.secret:
    raise exceptions.OperationErrorException(
        f'Key string [{key_string_name}] returned an empty secret.'
    )
  return secret_response.secret


def GetKeyStringV3(key_name, release_track=calliope_base.ReleaseTrack.ALPHA):
  """Fetches the single active key string secret for a V3 API key.

  Args:
    key_name: Full V3 Key resource name.
    release_track: The release track of the command.

  Returns:
    The plaintext secret of the single active, non-expired key string.

  Raises:
    KeyStringSelectionError: When the key does not have exactly one active,
      non-expired key string.
    exceptions.OperationErrorException: When fetching the secret returns an
      empty value.
  """
  messages = GetClientInstance(release_track).MESSAGES_MODULE
  key_strings = list(ListKeyStrings(key_name, release_track=release_track))
  active_state = messages.KeyString.KeyStringStateValueValuesEnum.ACTIVE
  active_key_strings = [
      key_string
      for key_string in key_strings
      if key_string.keyStringState == active_state and not key_string.expired
  ]
  if len(active_key_strings) != 1:
    raise KeyStringSelectionError(
        key_name,
        total_count=len(key_strings),
        active_count=len(active_key_strings),
    )
  return GetKeyStringSecret(
      active_key_strings[0].name, release_track=release_track
  )


def LookupSecret(secret, release_track=calliope_base.ReleaseTrack.ALPHA):
  """Looks up the V3 KeyString and project for a plaintext API key secret.

  Args:
    secret: Plaintext API key string secret to look up.
    release_track: The release track of the command.

  Returns:
    The LookupSecretResponse message returned by Keys.LookupSecret.
  """
  client = GetClientInstance(release_track)
  messages = client.MESSAGES_MODULE
  return client.keys.LookupSecret(
      messages.ApikeysKeysLookupSecretRequest(secret=secret)
  )


def ResolveKeyNameFromSecretV3(
    secret, release_track=calliope_base.ReleaseTrack.ALPHA
):
  """Resolves a plaintext secret to its parent V3 Key resource name.

  Args:
    secret: Plaintext API key string secret to look up.
    release_track: The release track of the command.

  Returns:
    The parent V3 Key resource name.

  Raises:
    exceptions.OperationErrorException: When the secret cannot be resolved to
      an active or soft-deleted key.
  """
  response = LookupSecret(secret, release_track=release_track)
  if not response or not response.keyString:
    raise exceptions.OperationErrorException(
        'The specified key string secret could not be resolved to an active'
        ' or soft-deleted key.'
    )
  return _KEY_STRING_SUFFIX_RE.sub('', response.keyString)


def _ResolveMessageClass(messages, candidates):
  """Safely resolves the first matching message class from a messages module."""
  for candidate in candidates:
    if hasattr(messages, candidate):
      return getattr(messages, candidate)
  raise AttributeError(
      f'None of the candidate message classes {candidates} found in messages'
      ' module.'
  )


def GetAllowedAndroidApplications(args, messages):
  """Create list of allowed android applications."""
  allowed_applications = []
  entries = getattr(args, 'allowed_application', []) or []
  if not entries:
    return allowed_applications
  app_cls = _ResolveMessageClass(
      messages,
      [
          'V2AndroidApplication',
          'AndroidApplication',
          'V3AndroidApplication',
      ],
  )
  for application in entries:
    android_application = app_cls(
        sha1Fingerprint=application['sha1_fingerprint'],
        packageName=application['package_name'],
    )
    allowed_applications.append(android_application)
  return allowed_applications


def GetApiTargets(args, messages):
  """Create list of target apis."""
  api_targets = []
  entries = getattr(args, 'api_target', []) or []
  if not entries:
    return api_targets
  target_cls = _ResolveMessageClass(
      messages,
      [
          'V2ApiTarget',
          'ApiTarget',
          'V3ApiTarget',
      ],
  )
  for api_target in entries:
    api_targets.append(
        target_cls(
            service=api_target.get('service'),
            methods=api_target.get('methods', []),
        )
    )
  return api_targets


def GetAnnotations(args, messages):
  """Create list of annotations."""
  annotations = getattr(args, 'annotations', {})
  if not annotations:
    return None

  key_cls = _ResolveMessageClass(
      messages,
      [
          'V2Key',
          'Key',
          'V3Key',
      ],
  )

  additional_property_messages = []
  for key, value in annotations.items():
    additional_property_messages.append(
        key_cls.AnnotationsValue.AdditionalProperty(key=key, value=value)
    )

  annotation_value_message = key_cls.AnnotationsValue(
      additionalProperties=additional_property_messages
  )

  return annotation_value_message


def GetParentResourceName(project):
  return _PARENT_RESOURCE % (project)
