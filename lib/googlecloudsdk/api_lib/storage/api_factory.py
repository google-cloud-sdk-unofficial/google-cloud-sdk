# -*- coding: utf-8 -*- #
# Copyright 2020 Google Inc. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Returns correct API client instance for user command."""

# TODO(b/275749579): Rename this module.


import threading

from googlecloudsdk.api_lib.storage.gcs_grpc import client as gcs_grpc_client
from googlecloudsdk.api_lib.storage.gcs_json import client as gcs_json_client
from googlecloudsdk.api_lib.storage.gcs_xml import client as gcs_xml_client
from googlecloudsdk.api_lib.storage.s3_xml import client as s3_xml_client
from googlecloudsdk.command_lib.storage import errors
from googlecloudsdk.command_lib.storage import storage_url
from googlecloudsdk.core import log
from googlecloudsdk.core import properties


_INVALID_PROVIDER_PREFIX_MESSAGE = (
    'Invalid provider. Valid provider prefixes: {}'.format(
        ', '.join(
            sorted([scheme.value for scheme in storage_url.VALID_CLOUD_SCHEMES])
        )
    )
)

# Module variable for holding one API instance per thread per (provider + bidi
# streaming mode).
_cloud_api_thread_local_storage = None


def _validate_bidi_streaming_provider(provider, use_bidi_streaming):
  """Raises an error if bidi streaming is requested for a non-GCS provider."""
  if use_bidi_streaming and provider != storage_url.ProviderPrefix.GCS:
    raise errors.Error('Bidi streaming is only supported for GCS.')


def _get_api_class(provider, use_bidi_streaming=False):
  """Returns a CloudApi subclass corresponding to the requested provider.

  Args:
    provider (storage_url.ProviderPrefix): Cloud provider prefix.
    use_bidi_streaming (bool): Whether to use the gRPC bidi streaming client.

  Returns:
    An appropriate CloudApi subclass.

  Raises:
    Error: If provider is not a cloud scheme in storage_url.ProviderPrefix, or
      if use_bidi_streaming is True for a non-GCS provider.
  """
  _validate_bidi_streaming_provider(provider, use_bidi_streaming)
  if provider == storage_url.ProviderPrefix.GCS:

    if use_bidi_streaming:
      log.debug('Using gRPC Bidi Streaming client.')
      # pylint: disable=g-import-not-at-top
      from googlecloudsdk.api_lib.storage.gcs_grpc_bidi_streaming import client as grpc_bidi_streaming_client

      return grpc_bidi_streaming_client.GcsGrpcBidiStreamingClient

    # Enabling gRPC basis both properties for the time being.
    # StoragePreferredAPI property will be removed as part of
    # adding gRPC support at the end before releasing.
    # TODO(b/324352239)
    if properties.VALUES.storage.use_grpc_if_available.GetBool() or (
        properties.VALUES.storage.preferred_api.Get()
        == (
            properties.VALUES.storage.StoragePreferredApi.GRPC_WITH_JSON_FALLBACK.value
        )
    ):
      log.debug('Using gRPC client with JSON Fallback.')
      return gcs_grpc_client.GrpcClientWithJsonFallback
    if (
        properties.VALUES.storage.gs_xml_access_key_id.Get()
        and properties.VALUES.storage.gs_xml_secret_access_key.Get()
    ):
      return gcs_xml_client.XmlClient
    return gcs_json_client.JsonClient
  elif provider == storage_url.ProviderPrefix.S3:
    # TODO(b/275749579): Change this after the refactor is done.
    return s3_xml_client.S3XmlClient
  else:
    raise errors.Error(_INVALID_PROVIDER_PREFIX_MESSAGE)


def _get_thread_local_storage_key(provider, use_bidi_streaming=False):
  """Returns the thread local storage key for the given provider and client."""
  if use_bidi_streaming:
    return f'{provider.value}_bidi'
  return f'{provider.value}'


def get_api(provider, use_bidi_streaming=False):
  """Returns thread local API instance based on provider and bidi streaming.

  Uses thread local storage to make sure only one instance of an API exists
  per thread per provider + bidi streaming mode.

  Args:
    provider (storage_url.ProviderPrefix): Cloud provider prefix.
    use_bidi_streaming (bool): Whether to use the gRPC bidi streaming client.
      Currently only supported for GCS.

  Returns:
    CloudApi client object for the arguments.

  Raises:
    Error: If provider is not a cloud scheme in storage_url.ProviderPrefix, or
      if use_bidi_streaming is True for a non-GCS provider.
  """
  global _cloud_api_thread_local_storage

  use_bidi = bool(use_bidi_streaming)
  _validate_bidi_streaming_provider(provider, use_bidi)

  if properties.VALUES.storage.use_threading_local.GetBool():
    if not _cloud_api_thread_local_storage:
      _cloud_api_thread_local_storage = threading.local()

    api_client = getattr(
        _cloud_api_thread_local_storage,
        _get_thread_local_storage_key(provider, use_bidi),
        None,
    )
    if api_client:
      return api_client

  api_class = _get_api_class(provider, use_bidi)
  api_client = api_class()

  if properties.VALUES.storage.use_threading_local.GetBool():
    setattr(
        _cloud_api_thread_local_storage,
        _get_thread_local_storage_key(provider, use_bidi),
        api_client,
    )

  return api_client


def get_capabilities(provider, use_bidi_streaming=False):
  """Gets the capabilities of a cloud provider.

  Args:
    provider (storage_url.ProviderPrefix): Cloud provider prefix.
    use_bidi_streaming (bool): Whether to use the gRPC bidi streaming client.
      Currently only supported for GCS.

  Returns:
    The CloudApi.capabilities attribute for the requested provider.

  Raises:
    Error: If provider is not a cloud scheme in storage_url.ProviderPrefix.
  """
  api_class = _get_api_class(provider, bool(use_bidi_streaming))
  return api_class.capabilities


def clear_thread_local_instances():
  """Closes and removes all thread-local API client instances."""
  if _cloud_api_thread_local_storage:
    for key, client in list(_cloud_api_thread_local_storage.__dict__.items()):
      if hasattr(client, 'close'):
        try:
          client.close()
        except Exception as e:  # pylint: disable=broad-except
          log.debug('Failed to close client %s: %r', key, e)
    _cloud_api_thread_local_storage.__dict__.clear()
