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
"""Utilities for Audit Manager API, Audit Report Endpoints."""

from apitools.base.py import encoding
from googlecloudsdk.api_lib.audit_manager import constants
from googlecloudsdk.api_lib.audit_manager import util


class AuditReportsClient(object):
  """Client for Audit Reports in Audit Manager API."""

  def __init__(
      self, api_version: constants.ApiVersion, client=None, messages=None
  ) -> None:
    self.client = client or util.GetClientInstance(api_version=api_version)
    self.messages = messages or util.GetMessagesModule(
        api_version=api_version,
        client=client,
    )

    report_format_enum = (
        self.messages.GenerateAuditReportRequest.ReportFormatValueValuesEnum
    )
    self.report_format_map = {'odf': report_format_enum.AUDIT_REPORT_FORMAT_ODF}

    report_export_format_enum = (
        self.messages.GenerateAuditReportRequest.ReportExportFormatsValueListEntryValuesEnum
    )
    self.report_export_format_map = {
        'pdf': report_export_format_enum.REPORT_EXPORT_FORMAT_PDF
    }

  def Generate(
      self,
      scope: str,
      compliance_framework: str,
      report_format: str,
      gcs_uri: str,
      is_parent_folder: bool,
      is_parent_organization: bool,
      parameter_overrides=None,
      report_export_formats: list[str] | None = None,
  ):
    """Generate an Audit Report.

    Args:
      scope: The scope for which to generate the report.
      compliance_framework: Compliance framework against which the Report must
        be generated.
      report_format: The format in which the audit report should be generated.
      gcs_uri: Destination Cloud storage bucket where report and evidence must
        be uploaded.
      is_parent_folder: Whether the parent is folder and not project.
      is_parent_organization: Whether the parent is organization and not
        project.
      parameter_overrides: Optional dict mapping cloud control resource names
        to `{"parameters": [...]}`, in the shape of the API's
        `parameterOverrides` map.
      report_export_formats: Optional list of additional export formats for the
        audit report (for example, `['pdf']`).

    Returns:
      Described audit operation resource.
    """
    if is_parent_folder and is_parent_organization:
      raise ValueError(
          'is_parent_folder and is_parent_organization are mutually exclusive.'
      )

    inner_req = self.messages.GenerateAuditReportRequest()
    inner_req.complianceFramework = compliance_framework
    inner_req.reportFormat = self.report_format_map[report_format.lower()]
    inner_req.gcsUri = gcs_uri
    if parameter_overrides is not None:
      inner_req.parameterOverrides = encoding.DictToMessage(
          parameter_overrides,
          self.messages.GenerateAuditReportRequest.ParameterOverridesValue,
      )
    if report_export_formats:
      inner_req.reportExportFormats = [
          self.report_export_format_map[fmt.lower()]
          for fmt in report_export_formats
      ]

    if is_parent_folder:
      service = self.client.folders_locations_auditReports
      req = (
          self.messages.AuditmanagerFoldersLocationsAuditReportsGenerateRequest()
      )
    elif is_parent_organization:
      service = self.client.organizations_locations_auditReports
      req = (
          self.messages.AuditmanagerOrganizationsLocationsAuditReportsGenerateRequest()
      )
    else:
      service = self.client.projects_locations_auditReports
      req = (
          self.messages.AuditmanagerProjectsLocationsAuditReportsGenerateRequest()
      )

    req.scope = scope
    req.generateAuditReportRequest = inner_req
    return service.Generate(req)
