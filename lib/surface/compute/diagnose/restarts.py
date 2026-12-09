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
"""List and classify the stops, resets and terminations of a VM."""

from __future__ import annotations

from collections.abc import Iterable
import datetime

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.compute import base_classes
from googlecloudsdk.api_lib.util import exceptions as api_exceptions
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import parser_arguments
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.compute import audit_log_events
from googlecloudsdk.command_lib.compute import restart_causes
from googlecloudsdk.command_lib.compute.instances import flags as instance_flags
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import log

_PERMISSION_DENIED_STATUS = 403
_SERVICE_DISABLED_MARKERS = ('SERVICE_DISABLED', 'accessNotConfigured')
# Service name, not an endpoint.
# gcloud-disable-gdu-domain
_LOGGING_SERVICE = 'logging.googleapis.com'
_LOGGING_VIEWER_ROLE = 'roles/logging.viewer'
# Largest unit first; _FormatDuration picks the first that divides exactly.
_DURATION_UNITS = ((86400, 'd'), (3600, 'h'), (60, 'm'))
# Principal column for System Events, which have no principalEmail.
_SYSTEM_PRINCIPAL_LABEL = 'Google'


def _FormatDuration(seconds: int) -> str:
  """Formats a number of seconds as the largest whole unit.

  Args:
    seconds: A non-negative duration in seconds, e.g. the parsed --freshness.

  Returns:
    The duration as days, hours, minutes or seconds with a one-letter suffix,
    using the largest unit that divides it exactly, e.g. 604800 -> '7d' and
    5400 -> '90m'.
  """
  for unit_seconds, suffix in _DURATION_UNITS:
    if seconds % unit_seconds == 0:
      return '{}{}'.format(seconds // unit_seconds, suffix)
  return '{}s'.format(seconds)


def _Distinct(values: Iterable[str]) -> list[str]:
  """Removes duplicates while keeping the first occurrence of each value.

  Args:
    values: Strings, possibly repeated.

  Returns:
    The distinct values in first-seen order.
  """
  return list(dict.fromkeys(values))


def _TranslateLoggingError(
    error: apitools_exceptions.HttpError, project: str
) -> core_exceptions.Error:
  """Maps an HttpError from Cloud Logging to an actionable user error.

  Args:
    error: The HttpError raised while reading Cloud Logging entries.
    project: Project ID whose logs were queried.

  Returns:
    A core_exceptions.Error naming the project: with the command that enables
    the Logging API when it is disabled, the role to grant when permission was
    denied, or the API's own error message otherwise.
  """
  raw_body = error.content or ''
  body = (
      raw_body.decode('utf-8', 'replace')
      if isinstance(raw_body, bytes)
      else raw_body
  )
  if any(marker in body for marker in _SERVICE_DISABLED_MARKERS):
    return core_exceptions.Error(
        'Cloud Logging API is not enabled in project {project}. Run: gcloud '
        'services enable {service} --project={project}'.format(
            project=project, service=_LOGGING_SERVICE
        )
    )
  if error.status_code == _PERMISSION_DENIED_STATUS:
    return core_exceptions.Error(
        'Reading audit logs for project {project} was denied. Grant {role} '
        '(permission logging.logEntries.list) on the project to the active '
        'account and retry.'.format(project=project, role=_LOGGING_VIEWER_ROLE)
    )
  return core_exceptions.Error(
      'Reading audit logs for project {} failed: {}'.format(
          project, api_exceptions.HttpException(error)
      )
  )


@base.RegionalEndpointsSupported
@base.DefaultUniverseOnly
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class Restarts(base.Command):
  """List the stops, resets and terminations of a VM with their causes.

  {command} reads the System Event and Admin Activity audit logs of a Compute
  Engine virtual machine instance from Cloud Logging and lists every stop,
  reset, restart and termination in the lookback window, labeled with its
  cause, the principal that triggered it, a confidence and a documentation
  link, followed by one recommendation per cause.
  """

  detailed_help = {
      'DESCRIPTION': (
          """\
          *{command}* reads the System Event and Admin Activity audit logs of
          a Compute Engine virtual machine instance from Cloud Logging and
          lists every stop, reset, restart and termination in the lookback
          window. Each event is labeled with its cause (host error, host
          maintenance, preemption, max run duration, instance schedule,
          managed instance group, GKE, user or service account, guest OS), the
          principal that triggered it, a confidence and a documentation link,
          followed by one recommendation per cause.

          The command is read-only. It requires the `logging.logEntries.list`
          permission (for example `roles/logging.viewer`) on the project.
          """
      ),
      'EXAMPLES': (
          """\
          To list the stops, resets and terminations of an instance named
          'my-vm' in zone 'us-central1-a' over the default window of the last
          7 days, run:

            $ {command} my-vm --zone=us-central1-a

          To list the events of the last 30 days as JSON, including the user
          agent, insert ID and confidence of each event, run:

            $ {command} my-vm --zone=us-central1-a --freshness=30d --format=json
          """
      ),
  }

  @classmethod
  def Args(cls, parser: parser_arguments.ArgumentInterceptor) -> None:
    """Registers the instance argument and the --freshness flag.

    Args:
      parser: The argparse parser of this command.
    """
    instance_flags.INSTANCE_ARG.AddArgument(parser)
    parser.add_argument(
        '--freshness',
        type=arg_parsers.Duration(lower_bound='1m', upper_bound='400d'),
        default='7d',
        help=(
            'Return events that are not older than this value. See $ gcloud '
            'topic datetimes for information on duration formats. The maximum '
            'is 400 days, the retention period of Admin Activity and System '
            'Event audit logs. At most {} audit log entries are read, newest '
            'first; a warning names the oldest entry read when that limit is '
            'reached.'.format(audit_log_events.DEFAULT_LIMIT)
        ),
    )

  def Run(
      self, args: parser_extensions.Namespace
  ) -> list[dict[str, str | None]]:
    """Reads and classifies the audit log events of the instance.

    Args:
      args: The parsed command line: instance_name, zone and freshness.

    Returns:
      One dict per restart_causes.RestartFinding, oldest first; an empty list
      when the window holds no stop, reset, restart or termination.

    Raises:
      core_exceptions.Error: If Cloud Logging could not be read, with the
        remediation from _TranslateLoggingError.
    """
    # Compute v1: the instance resource and its scheduling enums are GA.
    holder = base_classes.ComputeApiHolder(base.ReleaseTrack.GA)
    client = holder.client

    instance_ref = instance_flags.INSTANCE_ARG.ResolveAsResource(
        args,
        holder.resources,
        scope_lister=instance_flags.GetInstanceZoneScopeLister(client),
    )

    instance = client.MakeRequests([(
        client.apitools_client.instances,
        'Get',
        client.messages.ComputeInstancesGetRequest(
            instance=instance_ref.Name(),
            project=instance_ref.project,
            zone=instance_ref.zone,
        ),
    )])[0]

    scheduling = instance.scheduling
    automatic_restart = scheduling.automaticRestart if scheduling else None
    # Recommend compares the API enum name, 'TERMINATE' or 'MIGRATE'.
    on_host_maintenance = (
        scheduling.onHostMaintenance.name
        if scheduling and scheduling.onHostMaintenance
        else None
    )

    start_time = datetime.datetime.now(
        datetime.timezone.utc
    ) - datetime.timedelta(seconds=args.freshness)
    try:
      events = audit_log_events.FetchInstanceAuditEvents(
          instance_ref.project, str(instance.id), start_time
      )
    except apitools_exceptions.HttpError as error:
      raise _TranslateLoggingError(error, instance_ref.project) from error

    if len(events) >= audit_log_events.DEFAULT_LIMIT:
      log.warning(
          'Only the newest {} audit log entries were read; events before {} '
          'were not scanned. Use a shorter --freshness to narrow the window.'
          .format(audit_log_events.DEFAULT_LIMIT, events[0].timestamp)
      )

    findings = restart_causes.ClassifyEvents(
        events, automatic_restart, on_host_maintenance
    )
    return [finding._asdict() for finding in findings]

  def Display(
      self,
      args: parser_extensions.Namespace,
      resources: list[dict[str, str | None]],
  ) -> None:
    """Prints the findings as text with the recommendations and doc links.

    Calliope calls this only when --format is not given; with a format the
    dicts returned by Run are printed by the resource printer instead.

    Args:
      args: The parsed command line.
      resources: The dicts returned by Run; every RestartFinding field is a key.
    """
    if not resources:
      log.out.Print(
          'No stop, restart or termination events for {} in the last {}.'
          .format(args.instance_name, _FormatDuration(args.freshness))
      )
      return
    for row in resources:
      line = '{}  {:<28} {:<20} {}'.format(
          row['timestamp'],
          row['event'],
          row['cause'],
          row['principal'] or _SYSTEM_PRINCIPAL_LABEL,
      )
      if row['status_message']:
        line = '{}  {}'.format(line, row['status_message'])
      log.out.Print(line)
    log.out.Print('')
    log.out.Print('Recommendations:')
    for recommendation in _Distinct(row['recommendation'] for row in resources):
      log.out.Print('  - {}'.format(recommendation))
    log.out.Print('Docs:')
    for doc_url in _Distinct(row['doc_url'] for row in resources):
      log.out.Print('  {}'.format(doc_url))
