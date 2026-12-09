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
"""The command group for Filestore volumes in volume pools."""

from googlecloudsdk.calliope import base


@base.RegionalEndpointsSupported
@base.Hidden
@base.ReleaseTracks(base.ReleaseTrack.BETA)
@base.UniverseCompatible
class Volumes(base.Group):
  """Create and manage Filestore volumes in a volume pool.

  A volume is an independently quota-managed NFS export with its own IP ACLs.
  Volumes move through the `HOT`, `WARM`, and `COLD` states: `HOT` volumes
  can be mounted, `WARM` volumes keep their data on hot storage but cannot be
  mounted, and `COLD` volumes are frozen and must be unfrozen before use.
  """
