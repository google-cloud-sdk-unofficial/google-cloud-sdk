# -*- coding: utf-8 -*- #
# Copyright 2022 Google LLC. All Rights Reserved.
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
"""Cloud Workstations API utilities."""


from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import base

VERSION_MAP = {
    base.ReleaseTrack.ALPHA: 'v1beta',
    base.ReleaseTrack.BETA: 'v1beta',
    base.ReleaseTrack.GA: 'v1',
}


def GetClientInstance(
    release_track=base.ReleaseTrack.GA,
    location=None,
    redact_request_body_reason=None,
):
  """Returns the API client instance for Cloud Workstations.

  Args:
    release_track: The desired value of the enum
      googlecloudsdk.calliope.base.ReleaseTrack.
    location: Optional location for regional endpoint resolution.
    redact_request_body_reason: Optional str, reason to redact request bodies
      when --log-http is enabled.

  Returns:
    base_api.BaseApiClient: An instance of the Cloud Workstations client.
  """
  api_version = VERSION_MAP.get(release_track)
  return apis.GetClientInstance(
      'workstations',
      api_version,
      location=location,
      redact_request_body_reason=redact_request_body_reason,
  )


def GetMessagesModule(release_track=base.ReleaseTrack.GA):
  """Returns the messages module for Cloud Workstations.

  Args:
    release_track: The desired value of the enum
      googlecloudsdk.calliope.base.ReleaseTrack.

  Returns:
    base_api.BaseApiClient: An instance of the Cloud Workstations client.
  """
  api_version = VERSION_MAP.get(release_track)
  return apis.GetMessagesModule('workstations', api_version)
