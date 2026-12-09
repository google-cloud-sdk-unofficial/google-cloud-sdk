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
"""Effective Resource Manager tag helpers for `gcloud alpha express`."""

from __future__ import annotations

from apitools.base.py import exceptions as apitools_exceptions
from apitools.base.py import list_pager
from googlecloudsdk.api_lib.resource_manager import tags
from googlecloudsdk.calliope import base
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.generated_clients.apis.cloudresourcemanager.v3 import cloudresourcemanager_v3_messages

STARTER_TIER_TAG_NAMESPACED_VALUE = 'google/system:managedBy/GCP-SaaS'
STARTER_TIER_TAG_VALUE_ID = 'tagValues/281477438271618'

_AI_BUILDER_PREFERRED_REGION_KEY = 'google/system:ai-builder-preferred-region'
_GCP_PREFERRED_REGION_KEY_SUFFIX = '/gcp-preferred-region'


def ListEffectiveTags(
    project_id: str,
) -> list[cloudresourcemanager_v3_messages.EffectiveTag]:
  """Lists effective Resource Manager tags on `project_id`."""
  universe_domain = properties.VALUES.core.universe_domain.Get()
  parent = f'//cloudresourcemanager.{universe_domain}/projects/{project_id}'
  messages = tags.TagMessages()
  request = messages.CloudresourcemanagerEffectiveTagsListRequest(parent=parent)

  prompt_prop = properties.VALUES.core.should_prompt_to_enable_api
  had_override = prompt_prop.IsExplicitlySet()
  prev_val = prompt_prop.Get()
  prompt_prop.Set(False)
  try:
    with base.WithLegacyQuota():
      service = tags.EffectiveTagsService(skip_activation_prompt=True)
      return list(
          list_pager.YieldFromList(
              service,
              request,
              batch_size_attribute='pageSize',
              field='effectiveTags',
          )
      )
  finally:
    if had_override:
      prompt_prop.Set(prev_val)
    else:
      prompt_prop.Set(None)


def HasStarterTierTag(project_id: str) -> bool:
  """Returns whether `project_id` carries the Starter Tier managed-by tag.

  Args:
    project_id: Google Cloud project ID to inspect.

  Returns:
    `True` if `project_id` carries the Starter Tier managed-by tag, or `False`
    if it does not (including when effective tags return HTTP 403 on a
    standard project with restricted IAM or a disabled API).

  Raises:
    apitools_exceptions.Error: If reading effective tags fails with a non-403
      API or transport error (such as HTTP 401, 404, or 5xx).
  """
  try:
    effective_tags = ListEffectiveTags(project_id)
  except apitools_exceptions.HttpError as e:
    if e.status_code == 403:
      log.debug(
          'Permission denied reading effective tags for project [%s];'
          ' treating as standard project: %s',
          project_id,
          e,
      )
      return False
    raise

  for tag in effective_tags:
    if (
        tag.namespacedTagValue == STARTER_TIER_TAG_NAMESPACED_VALUE
        or tag.tagValue == STARTER_TIER_TAG_VALUE_ID
    ):
      return True
  return False


def GetPreferredRegion(project_id: str) -> str | None:
  """Returns the preferred region tag value on `project_id`.

  Intentionally catches all `apitools_exceptions.Error` (unlike
  `HasStarterTierTag`) because preferred region is an optional best-effort
  default rather than a gating project classification.

  Args:
    project_id: Google Cloud project ID to inspect.

  Returns:
    The preferred region name, or `None` if no preferred-region tag is set on
    the project or effective tags cannot be read.
  """
  try:
    effective_tags = ListEffectiveTags(project_id)
  except apitools_exceptions.Error as e:
    log.debug(
        'Unable to read effective tags for project [%s]: %s', project_id, e
    )
    return None

  for tag in effective_tags:
    key = tag.namespacedTagKey or ''
    val = tag.namespacedTagValue or ''
    if key == _AI_BUILDER_PREFERRED_REGION_KEY or key.endswith(
        _GCP_PREFERRED_REGION_KEY_SUFFIX
    ):
      region = val.rsplit('/', 1)[-1].strip()
      if region:
        return region
  return None
