# -*- coding: utf-8 -*- #
# Copyright 2026 Google LLC. All Rights Reserved.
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
"""Utilities for bucket detection and capabilities."""

import functools

from googlecloudsdk.api_lib.storage import errors as cloud_api_errors
from googlecloudsdk.api_lib.storage.gcs_json import client as gcs_json_client
from googlecloudsdk.command_lib.storage import storage_url
from googlecloudsdk.core import log
from googlecloudsdk.core import properties

_GCS_ZONAL_BUCKET_LOCATION_TYPE = 'zone'
_GCS_REGIONAL_BUCKET_LOCATION_TYPE = 'region'
_RAPID_CACHE_ULTRA_TYPE = 'rapid-cache-ultra'
_RAPID_STORAGE_CLASS = 'RAPID'


@functools.lru_cache(maxsize=128)
def _get_storage_layout_cached(
    *, provider: storage_url.ProviderPrefix, bucket_name: str
):
  if not bucket_name or provider != storage_url.ProviderPrefix.GCS:
    return None
  api_client = gcs_json_client.JsonClient()
  return api_client.get_storage_layout(bucket_name)


def _get_storage_layout(
    *, provider: storage_url.ProviderPrefix, bucket_name: str
):
  """Returns the storage layout for the given bucket, or None if unavailable."""
  try:
    return _get_storage_layout_cached(
        provider=provider, bucket_name=bucket_name
    )
  except cloud_api_errors.CloudApiError as e:
    status_code = getattr(e, 'status_code', None)
    if status_code in (401, 403, 404):
      log.debug(
          'Failed to get storage layout for bucket %s: %s', bucket_name, e
      )
      # If the bucket does not exist, we can assume it is not eligible for bidi
      # streaming. If the user does not have permission to check the bucket
      # layout, we will default to not using the bidi streaming client.
      return None
    raise


def _is_rcu_enabled_regional_layout(storage_layout) -> bool:
  """Returns true if the storage layout is an RCU-enabled regional bucket."""
  if storage_layout is None:
    return False
  rapid_cache_info = getattr(storage_layout, 'rapidCacheInfo', None)
  return (
      storage_layout.locationType == _GCS_REGIONAL_BUCKET_LOCATION_TYPE
      and rapid_cache_info is not None
      and getattr(rapid_cache_info, 'cacheType', None)
      == _RAPID_CACHE_ULTRA_TYPE
  )


def is_zonal_bucket(
    *,
    provider: storage_url.ProviderPrefix,
    bucket_name: str | None,
) -> bool:
  """Returns true if the bucket is a GCS zonal bucket."""
  storage_layout = _get_storage_layout(
      provider=provider, bucket_name=bucket_name
  )
  return (
      storage_layout is not None
      and storage_layout.locationType == _GCS_ZONAL_BUCKET_LOCATION_TYPE
  )


def is_rcu_enabled_regional_bucket(
    *,
    provider: storage_url.ProviderPrefix,
    bucket_name: str | None,
) -> bool:
  """Returns true if the bucket is an RCU-enabled regional bucket."""
  storage_layout = _get_storage_layout(
      provider=provider, bucket_name=bucket_name
  )
  return _is_rcu_enabled_regional_layout(storage_layout)


def is_bidi_download_eligible(
    *,
    provider: storage_url.ProviderPrefix,
    bucket_name: str | None,
) -> bool:
  """Returns true if downloads from the bucket are eligible for bidi streaming."""
  if not properties.VALUES.storage.enable_grpc_bidi_streaming.GetBool():
    return False
  storage_layout = _get_storage_layout(
      provider=provider, bucket_name=bucket_name
  )
  if storage_layout is None:
    return False
  if storage_layout.locationType == _GCS_ZONAL_BUCKET_LOCATION_TYPE:
    return True
  return (
      properties.VALUES.storage.enable_rcu_bidi_streaming.GetBool()
      and _is_rcu_enabled_regional_layout(storage_layout)
  )


def is_bidi_upload_eligible(
    *,
    provider: storage_url.ProviderPrefix,
    bucket_name: str | None,
    destination_storage_class: str | None = None,
) -> bool:
  """Returns true if uploads to the bucket are eligible for bidi streaming."""
  if not properties.VALUES.storage.enable_grpc_bidi_streaming.GetBool():
    return False
  storage_layout = _get_storage_layout(
      provider=provider, bucket_name=bucket_name
  )
  if storage_layout is None:
    return False
  if storage_layout.locationType == _GCS_ZONAL_BUCKET_LOCATION_TYPE:
    return True
  return bool(
      properties.VALUES.storage.enable_rcu_bidi_streaming.GetBool()
      and _is_rcu_enabled_regional_layout(storage_layout)
      and destination_storage_class
      and destination_storage_class.upper() == _RAPID_STORAGE_CLASS
  )
