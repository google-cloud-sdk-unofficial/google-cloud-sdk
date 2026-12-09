# -*- coding: utf-8 -*- #
# Copyright 2024 Google LLC. All Rights Reserved.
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
"""Flags and helpers for the Audit Manager related commands."""

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope.concepts import multitype
from googlecloudsdk.command_lib.audit_manager import parameter_overrides
from googlecloudsdk.command_lib.audit_manager import resource_args
from googlecloudsdk.command_lib.util.concepts import concept_parsers
from googlecloudsdk.command_lib.util.concepts import presentation_specs


_AUDIT_REPORT_FORMATS = ['odf']
_AUDIT_REPORT_EXPORT_FORMATS = ['pdf']
_AUDIT_SCOPE_REPORT_FORMATS = ['odf']


def GetProjectParam(args):
  return f'--project {args.project}'


def GetFolderParam(args):
  return f'--folder {args.folder}'


def GetOrganizationParam(args):
  return f'--organization {args.organization}'


def GetProjectOrFolderOrOrganizationParam(args):
  if args.organization is not None:
    return GetOrganizationParam(args)
  if args.folder is None:
    return GetProjectParam(args)
  return GetFolderParam(args)


def GetLocationParam(args):
  return f'--location {args.location}'


def GetEligibleGcsBucketParam(args):
  return f'--eligible-gcs-buckets "{args.gcs_uri}"'


def GetCommandPrefix(command_path):
  idx = command_path.index('audit-manager') + 1
  return ' '.join(command_path[:idx])


def AddDescribeOperationFlags(parser):
  spec = multitype.MultitypeResourceSpec(
      'operation',
      resource_args.GetOperationResourceSpecByFolder(),
      resource_args.GetOperationResourceSpecByOrganization(),
      resource_args.GetOperationResourceSpecByProject(),
      allow_inactive=True,
  )
  concept_parsers.ConceptParser([
      presentation_specs.MultitypeResourcePresentationSpec(
          'operation',
          spec,
          '',
          required=True,
      )
  ]).AddToParser(parser)


def AddProjectOrFolderFlags(parser, help_text, required=True):
  group = parser.add_mutually_exclusive_group(required=required)
  group.add_argument('--project', help='Project Id {}'.format(help_text))
  group.add_argument('--folder', help='Folder Id {}'.format(help_text))


def AddProjectOrFolderOrOrganizationFlags(parser, help_text, required=True):
  group = parser.add_mutually_exclusive_group(required=required)
  group.add_argument('--project', help='Project Id {}'.format(help_text))
  group.add_argument('--folder', help='Folder Id {}'.format(help_text))
  group.add_argument(
      '--organization', help='Organization Id {}'.format(help_text)
  )


def AddLocationFlag(parser, help_text, required=True):
  parser.add_argument(
      '--location',
      required=required,
      help='The location where {}.'.format(help_text),
  )


def AddComplianceFrameworkFlag(parser, required=True):
  parser.add_argument(
      '--compliance-framework',
      help=(
          'Compliance Framework against which the Report must be generated.'
          ' Eg: FEDRAMP_MODERATE'
      ),
      required=required,
  )


def AddReportFormatFlag(parser, required=True):
  parser.add_argument(
      '--report-format',
      required=required,
      choices=_AUDIT_REPORT_FORMATS,
      type=str.lower,
      help='The format in which the audit report should be created.',
  )


def AddReportExportFormatsFlag(parser, required=False):
  """Adds the report export formats flag to the given parser.

  Args:
    parser: An argparse.ArgumentParser-like object. It is mocked out in tests.
    required: bool, whether the flag is required. Default is False.
  """
  parser.add_argument(
      '--report-export-formats',
      required=required,
      metavar='REPORT_EXPORT_FORMAT',
      type=arg_parsers.ArgList(
          choices=_AUDIT_REPORT_EXPORT_FORMATS,
          element_type=str.lower,
      ),
      help=(
          'Additional formats in which to export the audit report, in addition'
          ' to the ODF report.'
      ),
  )


def AddScopeReportFormatFlag(parser, required=True):
  parser.add_argument(
      '--report-format',
      required=required,
      choices=_AUDIT_SCOPE_REPORT_FORMATS,
      type=str.lower,
      help='The format in which the audit scope report should be created.',
  )


def AddOutputDirectoryFormatFlag(parser, required=False):
  parser.add_argument(
      '--output-directory',
      required=required,
      help='The directory path where the scope report should be created .',
  )


def AddOutputFileNameFormatFlag(parser, required=True):
  parser.add_argument(
      '--output-file-name',
      required=required,
      help='The name by while scope report should be created .',
  )


def AddDestinationFlags(parser, required=True):
  group = parser.add_mutually_exclusive_group(required=required)
  group.add_argument(
      '--gcs-uri',
      help=(
          'Destination Cloud storage bucket where report and evidence must be'
          ' uploaded. The Cloud storage bucket provided here must be selected'
          ' among the buckets entered during the enrollment process.'
      ),
  )


def AddEligibleDestinationsFlags(parser, required=True):
  group = parser.add_group(required=required)
  group.add_argument(
      '--eligible-gcs-buckets',
      metavar='BUCKET URI',
      type=arg_parsers.ArgList(min_length=1),
      help=(
          'Eligible cloud storage buckets where report and evidence can be'
          ' uploaded.'
      ),
  )


def AddAuditScheduleIdFlag(parser, required=True):
  """Adds the audit schedule ID flag to the given parser.

  Args:
    parser: An argparse.ArgumentParser-like object. It is mocked out in tests.
    required: bool, whether the flag is required. Default is True.
  """
  parser.add_argument(
      '--audit-schedule-id',
      required=required,
      help='ID to use for the audit schedule.',
  )


def AddScheduleConfigFlags(parser):
  """Adds flags for configuring an audit schedule to the given parser.

  Args:
    parser: An argparse.ArgumentParser-like object. It is mocked out in tests.
  """
  parser.add_argument(
      '--start-time',
      required=True,
      help=(
          'Date and time when the first audit run is triggered in RFC 3339'
          ' format.'
      ),
  )
  parser.add_argument(
      '--end-time',
      required=False,
      help='Date and time that the schedule stops in RFC 3339 format.',
  )
  parser.add_argument(
      '--frequency',
      required=True,
      choices=['daily', 'weekly', 'monthly', 'quarterly', 'annually'],
      type=str.lower,
      help='Frequency of audit runs.',
  )
  parser.add_argument(
      '--time-zone',
      required=False,
      help=(
          'Time zone for the audit schedule in IANA format (e.g.'
          ' America/New_York).'
      ),
  )


def AddDisplayNameFlag(parser, required=False):
  """Adds the display name flag to the given parser.

  Args:
    parser: An argparse.ArgumentParser-like object. It is mocked out in tests.
    required: bool, whether the flag is required. Default is False.
  """
  parser.add_argument(
      '--display-name',
      required=required,
      help='Display name for the audit schedule.',
  )


def AddParameterOverridesFlag(parser, required=False):
  """Adds the parameter overrides flag to the given parser.

  Args:
    parser: An argparse.ArgumentParser-like object. It is mocked out in tests.
    required: bool, whether the flag is required. Default is False.
  """
  parser.add_argument(
      '--parameter-overrides',
      required=required,
      type=parameter_overrides.ParameterOverridesType(),
      help=(
          'Overrides for the parameters of parameterized cloud controls,'
          ' applied when the audit runs.'
      ),
  )
