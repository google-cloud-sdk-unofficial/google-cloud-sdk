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
"""Command to generate a new Audit Report."""


from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.audit_manager import audit_reports
from googlecloudsdk.api_lib.audit_manager import constants
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.audit_manager import exception_utils
from googlecloudsdk.command_lib.audit_manager import flags
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import properties


_DETAILED_HELP = {
    'DESCRIPTION': 'Generate a new Audit Report.',
    'EXAMPLES': (
        """ \
        To generate an Audit Report in the `us-central1` region,
        for a project with ID `123` against the compliance framework `organizations/456/locations/global/frameworks/builtin-nist-800-53-revision5` in `odf` format and store it in `gs://testbucketauditmanager` bucket, run:

          $ {command} --project=123 --location=us-central1 --compliance-framework=organizations/456/locations/global/frameworks/builtin-nist-800-53-revision5 --report-format=odf --gcs-uri=gs://testbucketauditmanager

        To generate the same Audit Report and also export it in `pdf` format, run:

          $ {command} --project=123 --location=us-central1 --compliance-framework=organizations/456/locations/global/frameworks/builtin-nist-800-53-revision5 --report-format=odf --report-export-formats=pdf --gcs-uri=gs://testbucketauditmanager

        If the compliance framework is parameterized, to generate the same Audit Report while overriding cloud control parameters defined in the file `overrides.json`, run:

          $ {command} --project=123 --location=us-central1 --compliance-framework=organizations/456/locations/global/frameworks/builtin-nist-800-53-revision5 --report-format=odf --gcs-uri=gs://testbucketauditmanager --parameter-overrides=overrides.json
        """
    ),
}


@base.UniverseCompatible
@base.ReleaseTracks(base.ReleaseTrack.GA)
class Generate(base.CreateCommand):
  """Generate Audit Report."""

  detailed_help = _DETAILED_HELP
  api_version = constants.ApiVersion.V1

  @staticmethod
  def Args(parser):
    flags.AddProjectOrFolderOrOrganizationFlags(
        parser, 'for which to generate audit report'
    )
    flags.AddLocationFlag(parser, 'the report should be generated')
    flags.AddComplianceFrameworkFlag(parser)
    flags.AddReportFormatFlag(parser)
    flags.AddReportExportFormatsFlag(parser)
    flags.AddDestinationFlags(parser)
    flags.AddParameterOverridesFlag(parser)
    parser.display_info.AddFormat(properties.VALUES.core.default_format.Get())

  def Run(self, args):
    """Run the generate command."""
    is_parent_folder = args.folder is not None
    is_parent_organization = args.organization is not None

    if is_parent_folder:
      scope = 'folders/{folder}'.format(folder=args.folder)
    elif is_parent_organization:
      scope = 'organizations/{organization}'.format(
          organization=args.organization
      )
    else:
      scope = 'projects/{project}'.format(project=args.project)

    scope += '/locations/{location}'.format(location=args.location)

    client = audit_reports.AuditReportsClient(api_version=self.api_version)

    try:
      return client.Generate(
          scope,
          args.compliance_framework,
          report_format=args.report_format,
          gcs_uri=args.gcs_uri,
          is_parent_folder=is_parent_folder,
          is_parent_organization=is_parent_organization,
          parameter_overrides=args.parameter_overrides,
          report_export_formats=args.report_export_formats,
      )

    except apitools_exceptions.HttpError as error:
      exc = exception_utils.AuditManagerError(error)

      if exc.has_error_info(exception_utils.ERROR_REASON_NOT_ENROLLED):
        exc.suggested_command_purpose = 'enroll the resource'
        exc.suggested_command = (
            f'{flags.GetCommandPrefix(args.command_path)} enrollments add'
            f' {flags.GetProjectOrFolderOrOrganizationParam(args)}'
            f' {flags.GetEligibleGcsBucketParam(args)}'
        )
      elif exc.has_error_info(exception_utils.ERROR_REASON_PERMISSION_DENIED):
        role = 'roles/auditmanager.auditor'
        user = properties.VALUES.core.account.Get()
        exc.suggested_command_purpose = 'grant permission'
        if is_parent_folder:
          command_prefix = (
              'gcloud resource-manager folders add-iam-policy-binding'
          )
        elif is_parent_organization:
          command_prefix = (
              'gcloud organizations add-iam-policy-binding'
          )
        else:
          command_prefix = 'gcloud projects add-iam-policy-binding'
        exc.suggested_command = (
            f'{command_prefix}'
            f' {args.folder if is_parent_folder else args.organization if is_parent_organization else args.project}'
            f' --member=user:{user} --role {role}'
        )

      core_exceptions.reraise(exc)


@base.UniverseCompatible
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class GenerateAlpha(Generate):
  """Generate Audit Report."""

  api_version = constants.ApiVersion.V1_ALPHA
