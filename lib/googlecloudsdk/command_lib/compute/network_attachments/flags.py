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
"""Flags and helpers for the compute network-attachments commands."""


import types

from apitools.base.protorpclite import messages as protorpc_messages
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import parser_arguments
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.compute import completers as compute_completers
from googlecloudsdk.command_lib.compute import flags as compute_flags
from googlecloudsdk.command_lib.util.apis import arg_utils

DEFAULT_LIST_FORMAT = """\
    table(
      name,
      region.basename(),
      connection_preference
    )"""


class NetworkAttachmentsCompleter(compute_completers.ListCommandCompleter):

  def __init__(self, **kwargs):
    super(NetworkAttachmentsCompleter, self).__init__(
        collection='compute.networkAttachments',
        list_command='compute network-attachments list --uri',
        **kwargs)


def AddDescription(parser):
  """Add support for --description flag."""
  parser.add_argument(
      '--description',
      default=None,
      help='An optional, textual description for the network attachment.')


def AddConnectionPreference(parser):
  """Add support for --connection-preference flag."""
  parser.add_argument(
      '--connection-preference',
      choices=['ACCEPT_AUTOMATIC', 'ACCEPT_MANUAL'],
      type=lambda x: x.replace('-', '_').upper(),
      default='ACCEPT_AUTOMATIC',
      help="""\
      The connection preference of network attachment.
      The value can be set to ACCEPT_AUTOMATIC or ACCEPT_MANUAL.
      An ACCEPT_AUTOMATIC network attachment is one that
      always accepts the connection from producer NIC.
      An ACCEPT_MANUAL network attachment is one that
      requires an explicit addition of the producer project id
      or project number to the producer accept list.
      """)


def AddConnectionPreferenceForUpdate(
    parser: parser_arguments.ArgumentInterceptor,
) -> None:
  """Adds the --connection-preference flag for update."""
  parser.add_argument(
      '--connection-preference',
      choices=('ACCEPT_AUTOMATIC', 'ACCEPT_MANUAL'),
      type=arg_utils.ChoiceToEnumName,
      default=None,
      help="""\
      Connection preference of the network attachment. Changing connection
      preference from ACCEPT_MANUAL to ACCEPT_AUTOMATIC is not supported. An
      ACCEPT_AUTOMATIC network attachment is one that always accepts the
      connection from producer NIC. An ACCEPT_MANUAL network attachment is one
      that requires an explicit addition of the producer project id or project
      number to the producer accept list.
      """,
  )


def GetConnectionPreference(
    args: parser_extensions.Namespace, messages: types.ModuleType
) -> protorpc_messages.Enum:
  """Returns the enum value for --connection-preference.

  Args:
    args: The parsed command-line arguments.
    messages: The Compute API messages module.

  Returns:
    The ConnectionPreferenceValueValuesEnum value for --connection-preference.
  """
  enum_cls = messages.NetworkAttachment.ConnectionPreferenceValueValuesEnum
  return enum_cls.lookup_by_name(args.connection_preference)


def AddProducerRejectList(parser, help_text=None):
  """Add support for --producer-reject-list flag."""
  parser.add_argument(
      '--producer-reject-list',
      type=arg_parsers.ArgList(),
      metavar='REJECT_LIST',
      default=None,
      help=help_text
      or """\
      Projects that are not allowed to connect to this network attachment.
      """,
  )


def AddProducerAcceptList(parser):
  """Add support for --producer-accept-list flag."""
  parser.add_argument(
      '--producer-accept-list',
      type=arg_parsers.ArgList(),
      metavar='ACCEPT_LIST',
      default=None,
      help="""\
      Projects that are allowed to connect to this network attachment.
      """)


def NetworkAttachmentArgument(required=True, plural=False):
  return compute_flags.ResourceArgument(
      resource_name='network attachment',
      completer=NetworkAttachmentsCompleter,
      plural=plural,
      required=required,
      regional_collection='compute.networkAttachments',
      region_explanation=compute_flags.REGION_PROPERTY_EXPLANATION)
