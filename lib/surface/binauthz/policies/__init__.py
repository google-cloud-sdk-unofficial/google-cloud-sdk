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
"""Manage Binary Authorization policies."""

from googlecloudsdk.calliope import base
from surface.binauthz.policies import _init_extensions as extensions


@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
# TODO(b/587013460): Remove @base.Hidden once v2alpha prod backend
# (b/580962147), design review / surface_specs, and E2E CUJ tests are ready.
@base.Hidden
class PoliciesAlpha(extensions.PoliciesAlpha):
  """Manage Binary Authorization policies.

  Policies define the security and compliance criteria that software artifacts
  must satisfy, expressed using Common Expression Language (CEL).
  """
