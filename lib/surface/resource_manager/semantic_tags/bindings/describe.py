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
"""Describe command for Resource Manager Semantic Tag Bindings."""

from googlecloudsdk.api_lib.resource_manager import semantic_tags
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.resource_manager import endpoint_utils as endpoints
from googlecloudsdk.command_lib.resource_manager.semantic_tags import flags
from googlecloudsdk.command_lib.resource_manager.semantic_tags import utils


@base.DefaultUniverseOnly
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class Describe(base.DescribeCommand):
  r"""Describe a Semantic Tag Binding.

  `{command}` describes a Semantic Tag Binding by its full resource name or
  binding ID.

  ## EXAMPLES

  To describe a Semantic Tag Binding by its full resource name, run:

    $ {command} \
        projects/acme-sec-prod/locations/us-central1/semanticTagBindings/stb-bk3v7q2m6x4t5p2c6r5n7w

  To describe a Semantic Tag Binding by its short ID under `organizations/1001`
  in `us-central1`, run:

    $ {command} stb-bk3v7q2m6x4t5p2c6r5n7w \
        --parent=organizations/1001 --location=us-central1
  """

  @staticmethod
  def Args(parser):
    flags.AddBindingNameArgToParser(
        parser,
        help_text=(
            'Resource name or short ID of the Semantic Tag Binding to describe.'
        ),
    )
    flags.AddLocationArgToParser(parser, required=False, default='global')
    flags.AddBindingParentArgToParser(parser)

  def Run(self, args):
    full_name, _, location, _ = utils.ParseSemanticTagBindingName(args)

    with endpoints.CrmEndpointOverrides(location):
      return semantic_tags.GetSemanticTagBinding(name=full_name)
