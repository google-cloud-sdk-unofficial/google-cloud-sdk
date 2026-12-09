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
"""Hooks for Filestore volume pool declarative commands."""

from __future__ import annotations

import argparse
from typing import Any

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.command_lib.filestore import util as filestore_util
from googlecloudsdk.core import properties

# Parser for --active-volume-iops. The backend ignores values below 1 instead
# of rejecting them, so reject them client-side. YAML type hooks pass their
# arguments as strings, so the bound is set here instead of in the YAML spec.
ACTIVE_VOLUME_IOPS_TYPE = arg_parsers.BoundedInt(lower_bound=1)


def FormatDuration(seconds: int | float | None) -> str | None:
  """Formats a duration in seconds as a protobuf JSON Duration string.

  Args:
    seconds: The duration in seconds, or None if it is unset.

  Returns:
    The duration with an 's' suffix, for example '3600s' or '1.5s', or None if
    seconds is None.
  """
  if seconds is None:
    return None
  return f'{seconds}s'


def SetListVolumePoolsParent(
    ref: Any, args: argparse.Namespace, req: Any
) -> Any:
  """Sets the parent of a ListVolumePools request.

  The parent is the --location location, or '-' to list volume pools in all
  locations when --location is omitted or empty.

  Args:
    ref: The project resource reference. Unused.
    args: The parsed command line arguments.
    req: The ListVolumePools request message.

  Returns:
    The request message with its parent set.

  Raises:
    properties.RequiredPropertyError: If the core/project property is unset.
  """
  del ref
  project = properties.VALUES.core.project.Get(required=True)
  location = args.location or filestore_util.LOCATION_WILDCARD
  req.parent = filestore_util.PARENT_TEMPLATE.format(project, location)
  return req
