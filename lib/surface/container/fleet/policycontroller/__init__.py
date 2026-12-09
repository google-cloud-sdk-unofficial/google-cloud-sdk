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
"""Command group for Policy Controller Feature."""


from googlecloudsdk.calliope import base


@base.ReleaseTracks(
    base.ReleaseTrack.ALPHA, base.ReleaseTrack.BETA, base.ReleaseTrack.GA
)
@base.DefaultUniverseOnly
class Policycontroller(base.Group):
  """Manage Policy Controller Feature.

  (DEPRECATED) Policy Controller is deprecated as of November 12, 2026, and
  reaches end of support on December 31, 2027. Starting January 31, 2027, you
  can't enable Policy Controller in fleet host projects that don't already have
  Policy Controller enabled. Google Kubernetes Engine (GKE) blocks upgrades to
  version 1.39 and later for clusters that have Policy Controller installed, and
  clusters that run GKE version 1.39 and later don't support Policy Controller.

  To keep enforcing admission policies, migrate to Kubernetes
  ValidatingAdmissionPolicies, Pod Security Admission, or self-managed Open
  Policy Agent (OPA) Gatekeeper. For migration steps, see
  https://cloud.google.com/kubernetes-engine/docs/deprecations/policy-controller.
  For more information, see
  https://cloud.google.com/kubernetes-engine/docs/deprecations.
  """

  category = base.COMPUTE_CATEGORY
