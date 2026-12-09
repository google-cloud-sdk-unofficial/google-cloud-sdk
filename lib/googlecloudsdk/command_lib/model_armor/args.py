# -*- coding: utf-8 -*- #
# Copyright 2025 Google LLC. All Rights Reserved.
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
"""Shared resource arguments and flags."""


from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base


def AddFullUri(parser, positional=False, help_text=None, **kwargs):
  """Add full uri argument to the parser."""

  parser.add_argument(
      _ArgOrFlag('full-uri', positional), help=(help_text), **kwargs
  )


def AddFloorSettingEnforcement(parser, positional=False, **kwargs):
  """Enable or disable the floor setting enforcement."""

  parser.add_argument(
      _ArgOrFlag('enable-floor-setting-enforcement', positional),
      help=(
          'Enable or disable the floor setting enforcement. Set the value to'
          ' "TRUE" to enable the floor setting enforcement, "FALSE" to'
          ' disable it.'
      ),
      **kwargs
  )


def AddMaliciousUriFilterSettingsEnforcement(parser):
  """Add malicious uri filter settings enforcement argument to the parser."""
  group = parser.add_group(mutex=True, help='Malicious uri filter settings.')
  group.add_argument(
      _ArgOrFlag('malicious-uri-filter-settings-enforcement', False),
      metavar='MALICIOUS_URI_FILTER_SETTINGS_ENFORCEMENT',
      help='Malicious URI filter settings.',
  )


def AddPIJBFilterSettingsGroup(parser):
  """Add flags for specifying pi and jailbreak filter settings."""
  group = parser.add_group(
      mutex=False, help='PI and jailbreak filter settings.'
  )
  group.add_argument(
      _ArgOrFlag('pi-and-jailbreak-filter-settings-enforcement', False),
      metavar='PI_AND_JAILBREAK_FILTER_SETTINGS_ENFORCEMENT',
      help=(
          'The pi and jailbreak filter settings enforcement. The value can be'
          ' either "enable" or "disable".'
      ),
  )
  group.add_argument(
      _ArgOrFlag('pi-and-jailbreak-filter-settings-confidence-level', False),
      metavar='PI_AND_JAILBREAK_FILTER_SETTINGS_CONFIDENCE_LEVEL',
      help=(
          'The pi and jailbreak filter settings confidence level. The value can'
          ' be either "high", "medium-and-above" or "low-and-above"'
      ),
  )


def AddCsamFilterSettingsGroup(parser):
  """Add flags for specifying CSAM filter settings."""
  group = parser.add_group(
      mutex=False, help='Child sexual abuse material (CSAM) filter settings.'
  )
  base.ChoiceArgument(
      _ArgOrFlag('csam-filter-settings-enforcement', False),
      metavar='CSAM_FILTER_SETTINGS_ENFORCEMENT',
      choices={
          'enabled': (
              'Enables CSAM detection filtering for user prompts and model'
              ' responses.'
          ),
          'disabled': (
              'Disables CSAM detection filtering for user prompts and model'
              ' responses.'
          ),
      },
      help_str='Specifies whether the CSAM filter is enabled or disabled.',
  ).AddToParser(group)
  base.ChoiceArgument(
      _ArgOrFlag('csam-filter-settings-confidence-level', False),
      metavar='CSAM_FILTER_SETTINGS_CONFIDENCE_LEVEL',
      choices={
          'low-and-above': 'Highest chance of a false positive.',
          'medium-and-above': 'Some chance of false positives.',
          'high': 'Low chance of false positives.',
      },
      help_str=(
          'Confidence level for this CSAM filter. This field is used to'
          ' determine the threshold for the filter. If detection confidence is'
          ' greater than or equal to the specified level, a positive match is'
          ' reported. Confidence level will only be used if the filter is'
          ' enabled.'
      ),
  ).AddToParser(group)


def AddSDPFilterBasicConfigGroup(parser):
  """Add flags for specifying sdp filter settings."""
  group = parser.add_group(mutex=False, help='SDP filter settings.')
  group.add_argument(
      _ArgOrFlag('basic-config-filter-enforcement', False),
      metavar='BASIC_CONFIG_FILTER_ENFORCEMENT',
      help=(
          'The sdp filter settings enforcement. The value can be either'
          ' `ENABLED` or `DISABLED`.'
      ),
  )
  group.add_argument(
      _ArgOrFlag('advanced-config-inspect-template', False),
      metavar='ADVANCED_CONFIG_INSPECT_TEMPLATE',
      help=(
          'The sdp filter settings enforcement. The value has to be a valid'
          ' template name. e.g.'
          ' `projects/{project}/locations/{location}/inspectTemplates/{inspect_template}`'
      ),
  )
  group.add_argument(
      _ArgOrFlag('advanced-config-deidentify-template', False),
      metavar='ADVANCED_CONFIG_DEIDENTIFY_TEMPLATE',
      help=(
          'The sdp filter settings enforcement. The value has to be a valid'
          ' template name. e.g.'
          ' `projects/{project}/locations/{location}/deidentifyTemplates/{deidentify_template}`'
      ),
  )


def AddRaiFilterSettingsGroup(parser):
  """Add flags for specifying rai filter settings."""
  group = parser.add_group(mutex=True, help='RAI filter settings.')
  group.add_argument(
      _ArgOrFlag('rai-settings-filters', False),
      metavar='confidenceLevel=CONFIDENCELEVEL],[filterType=FILTERTYPE]',
      type=arg_parsers.ArgObject(repeated=True),
      action=arg_parsers.FlattenAction(),
      help=(
          'Set rai_settings_filters to new value. List of Responsible AI'
          ' filters enabled for floor setting'
      ),
  )
  group.add_argument(
      _ArgOrFlag('add-rai-settings-filters', False),
      metavar='confidenceLevel=CONFIDENCELEVEL],[filterType=FILTERTYPE]',
      type=arg_parsers.ArgObject(repeated=True),
      action=arg_parsers.FlattenAction(),
      help='Add rai filter settings.',
  )
  group.add_argument(
      _ArgOrFlag('remove-rai-settings-filters', False),
      metavar='confidenceLevel=CONFIDENCELEVEL],[filterType=FILTERTYPE]',
      type=arg_parsers.ArgObject(repeated=True),
      action=arg_parsers.FlattenAction(),
      help='Remove rai filter settings.',
  )
  group.add_argument(
      _ArgOrFlag('clear-rai-settings-filters', False),
      action='store_true',
      help='Clear all rai filter settings.',
  )


def AddIntegratedServices(parser):
  """Add flags for specifying integrated services."""
  group = parser.add_group(
      mutex=True,
      help=(
          'Manage integrated services to apply Model Armor floor settings.'
          ' Integrated services will have Model Armor sanitization enabled'
          ' project-wide.'
      ),
  )
  group.add_argument(
      _ArgOrFlag('add-integrated-services', False),
      metavar='INTEGRATED_SERVICE',
      type=arg_parsers.ArgList(),
      action=arg_parsers.FlattenAction(),
      help=(
          'Set the list of integrated services for the floor setting. This can'
          ' be used to enable project-wide Model Armor sanitization for the'
          ' respective services. This flag can be repeated to specify'
          ' multiple services, or a comma-separated list can be provided.'
      ),
  )
  group.add_argument(
      _ArgOrFlag('remove-integrated-services', False),
      metavar='INTEGRATED_SERVICE',
      type=arg_parsers.ArgList(),
      action=arg_parsers.FlattenAction(),
      help='Remove specified service(s) from the list of integrated services.'
           ' This flag can be repeated to specify multiple services, or a'
           ' comma-separated list can be provided.',
  )
  group.add_argument(
      _ArgOrFlag('clear-integrated-services', False),
      action='store_true',
      help='Clear all integrated services from the floor setting.',
  )


def AddVertexAiFloorSetting(parser):
  """Add flags for specifying vertex ai floor setting."""
  group = parser.add_group(
      mutex=False, help='Options for Vertex AI sanitization.'
  )
  group.add_argument(
      '--enable-vertex-ai-cloud-logging',
      dest='enable_vertex_ai_cloud_logging',
      help=(
          'Enable Cloud Logging for Vertex AI sanitization to log Model'
          ' Armor sanitization results.'
      ),
      action=arg_parsers.StoreTrueFalseAction,
  )
  group.add_argument(
      _ArgOrFlag('vertex-ai-enforcement-type', False),
      dest='vertex_ai_enforcement_type',
      help=(
          'Specifies the enforcement mode for Vertex AI sanitization, such as'
          ' "INSPECT_ONLY" or "INSPECT_AND_BLOCK".'
          ' Default is "INSPECT_ONLY".'
      ),
  )


def AddGoogleMcpServerFloorSetting(parser) -> None:
  """Add flags for specifying Google MCP server floor setting."""
  group = parser.add_group(
      mutex=False, help='Options for Google MCP server sanitization.'
  )
  group.add_argument(
      '--enable-google-mcp-server-cloud-logging',
      dest='enable_google_mcp_server_cloud_logging',
      help=(
          'Enable Cloud Logging for Google MCP server sanitization to log'
          ' Model Armor sanitization results.'
      ),
      action=arg_parsers.StoreTrueFalseAction,
  )
  group.add_argument(
      _ArgOrFlag('google-mcp-server-enforcement-type', False),
      dest='google_mcp_server_enforcement_type',
      help=(
          'Specifies the enforcement mode for Google MCP server sanitization,'
          ' such as "INSPECT_ONLY" or "INSPECT_AND_BLOCK". Default is'
          ' "INSPECT_ONLY".'
      ),
  )


def AddGoogleMcpServerApiFlags(parser):
  """Add flags for Google MCP server APIs."""
  apis_group = parser.add_group(
      mutex=True,
      help=(
          'Manage list of MCP servers for which the Google MCP server floor'
          ' setting is applicable. Empty list indicates that the floor setting'
          ' is applicable to all Google MCP servers. APIs need to be valid MCP'
          ' resources, for example:'
          '`"bigquery.googleapis.com/mcp"`, `"run.googleapis.com/mcp"`'
      ),
  )
  apis_group.add_argument(
      _ArgOrFlag('google-mcp-server-apis', False),
      metavar='API',
      type=arg_parsers.ArgList(),
      action=arg_parsers.FlattenAction(),
      help=(
          'Replaces the current list of Google MCP server APIs with the'
          ' provided list.'
      ),
  )
  apis_group.add_argument(
      _ArgOrFlag('add-google-mcp-server-apis', False),
      metavar='API',
      type=arg_parsers.ArgList(),
      action=arg_parsers.FlattenAction(),
      help='Appends the given APIs to the list of Google MCP server APIs.',
  )
  apis_group.add_argument(
      _ArgOrFlag('remove-google-mcp-server-apis', False),
      metavar='API',
      type=arg_parsers.ArgList(),
      action=arg_parsers.FlattenAction(),
      help='Removes the given APIs from the list of Google MCP server APIs.',
  )
  apis_group.add_argument(
      _ArgOrFlag('clear-google-mcp-server-apis', False),
      action='store_true',
      help=(
          'Removes all APIs from the list of Google MCP server APIs. Empty'
          ' list indicates that the floor setting is applicable to all Google'
          ' MCP servers.'
      ),
  )


def AddMultiLanguageDetection(parser):
  """Add flags for specifying multi language detection."""
  group = parser.add_group(
      mutex=False, help='Multi language detection enablement.'
  )
  group.add_argument(
      '--enable-multi-language-detection',
      dest='enable_multi_language_detection',
      help=(
          'Enable multi-language detection for floor setting, allowing Model'
          ' Armor to process content in multiple languages.'
      ),
      action=arg_parsers.StoreTrueFalseAction,
  )


def _ArgOrFlag(name, positional):
  """Returns the argument name in resource argument format or flag format.

  Args:
      name (str): name of the argument
      positional (bool): whether the argument is positional

  Returns:
      arg (str): the argument or flag
  """
  if positional:
    return name.upper().replace('-', '_')
  return '--{}'.format(name)
