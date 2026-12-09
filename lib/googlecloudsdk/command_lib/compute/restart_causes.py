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
"""Classifies Compute Engine audit events into restart causes."""

from __future__ import annotations

import typing

from googlecloudsdk.command_lib.compute import audit_log_events

# Cause names. Values are stable tokens suitable for --format=json consumers.
HOST_ERROR = 'host_error'
MAINTENANCE = 'maintenance'
PREEMPTION = 'preemption'
MAX_RUN_DURATION = 'max_run_duration'
LOCAL_SSD_RECOVERY = 'local_ssd_recovery'
GUEST_OS = 'guest_os'
MIG_AUTOHEALER = 'mig_autohealer'
MIG = 'mig'
INSTANCE_SCHEDULE = 'instance_schedule'
GKE = 'gke'
STONITH = 'stonith'
BILLING_ENFORCEMENT = 'billing_enforcement'
PLATFORM = 'platform'
USER = 'user'

CONFIDENCE_EXACT = 'exact'
CONFIDENCE_INFERRED = 'inferred'

# MIG repair operations that recreate or restart the VM (the autohealer).
_MIG_REPAIR_EVENTS = frozenset({
    'repair.recreateInstance',
    'repair.repairInstance',
    'repair.restartInstance',
})

# Admin Activity methods (after EventName) that stop, start or recycle a VM;
# the MIG repairs that recreate or restart the VM are logged under Admin
# Activity as well.
LIFECYCLE_METHODS = (
    frozenset({
        'stop',
        'start',
        'reset',
        'suspend',
        'resume',
        'delete',
        'simulateMaintenanceEvent',
    })
    | _MIG_REPAIR_EVENTS
)

# System Event methods (after EventName) that are not restarts.
IGNORED_SYSTEM_EVENTS = frozenset({
    # Maintenance notices.
    'upcomingMaintenance',
    'rescheduledMaintenance',
    'cancelledMaintenance',
    # Serial port sessions.
    'serialPortConnected',
    'serialPortDisconnected',
    # Live migration; the guest does not reboot.
    'migrateOnHostMaintenance',
    # Guest extensions.
    'applyVmExtensions',
    'installVmExtensions',
    'removeVmExtensions',
    # MIG repairs that do not restart the VM.
    'repair.abandonInstance',
    'repair.createInstanceWithoutRetries',
    'repair.deleteInstance',
    'repair.refreshInstance',
    'repair.updateStoppedInstance',
    'repair.updateSuspendedInstance',
})

_DOCS = 'https://cloud.google.com/'
_REBOOTS_DOC = _DOCS + 'compute/docs/troubleshooting/troubleshooting-reboots'
_MIG_AUTOHEALING_DOC = (
    _DOCS + 'compute/docs/instance-groups/autohealing-instances-in-migs'
)

# Every cause has an entry; all targets are verified devsite sources.
DOC_URLS = {
    HOST_ERROR: _REBOOTS_DOC,
    MAINTENANCE: _DOCS + 'compute/docs/instances/host-maintenance-overview',
    PREEMPTION: _DOCS + 'compute/docs/instances/spot',
    MAX_RUN_DURATION: _DOCS + 'compute/docs/instances/limit-vm-runtime',
    LOCAL_SSD_RECOVERY: _DOCS + 'compute/docs/disks/local-ssd',
    GUEST_OS: _REBOOTS_DOC,
    MIG_AUTOHEALER: _MIG_AUTOHEALING_DOC,
    MIG: _MIG_AUTOHEALING_DOC,
    INSTANCE_SCHEDULE: (
        _DOCS + 'compute/docs/instances/schedule-instance-start-stop'
    ),
    GKE: _DOCS + 'kubernetes-engine/docs/how-to/node-auto-repair',
    STONITH: _REBOOTS_DOC,
    BILLING_ENFORCEMENT: _REBOOTS_DOC,
    PLATFORM: _REBOOTS_DOC,
    USER: _REBOOTS_DOC,
}

# Fixed advice per cause; HOST_ERROR, MAINTENANCE and USER are refined in
# Recommend.
_RECOMMENDATIONS = {
    HOST_ERROR: (
        'Host errors are Google-side; the VM restarted automatically. For '
        'stateful workloads use a MIG or failover.'
    ),
    MAINTENANCE: (
        'Host maintenance is Google-side; review the maintenance policy and '
        'any maintenance windows for this VM.'
    ),
    PREEMPTION: (
        'Spot and preemptible VMs can be stopped at any time; use standard '
        'VMs or a MIG for workloads that cannot tolerate preemption.'
    ),
    MAX_RUN_DURATION: (
        'The VM reached its configured max run duration or termination time; '
        'adjust the limit if the stop was unintended.'
    ),
    LOCAL_SSD_RECOVERY: (
        'The host entered Local SSD data recovery; the VM restarts when the '
        'recovery completes.'
    ),
    GUEST_OS: (
        'The guest OS initiated the shutdown; check in-guest logs and '
        'watchdogs.'
    ),
    MIG_AUTOHEALER: (
        'The MIG autohealer recreated the VM after a failed health check; '
        'review the health check and the application it probes.'
    ),
    MIG: (
        'A managed instance group operation (resize, update or recreate) '
        'acted on the VM; review the group configuration and recent changes.'
    ),
    INSTANCE_SCHEDULE: (
        'An instance schedule stopped or started the VM; review the attached '
        'instance schedule resource policy.'
    ),
    GKE: (
        'GKE node auto-repair or an upgrade recreated the node; review the '
        'node pool repair and upgrade settings.'
    ),
    STONITH: (
        'A cluster fencing agent (fence_gce) reset the VM; check the cluster '
        'manager logs for the fencing decision.'
    ),
    BILLING_ENFORCEMENT: (
        'Google Cloud enforcement stopped the VM; check the project billing '
        'status and any policy notifications.'
    ),
    PLATFORM: (
        'Google systems acted on the VM; the status message on the event says '
        'why, see the restart troubleshooting guide.'
    ),
}

_VERSION_PREFIXES = ('v1.', 'beta.', 'alpha.')
_INSTANCES_PREFIX = 'compute.instances.'

_COMPUTE_SYSTEM_SA_SUFFIX = '@compute-system.iam.gserviceaccount.com'
_GKE_ROBOT_SA_SUFFIX = '@container-engine-robot.iam.gserviceaccount.com'
_CLOUD_SERVICES_SA_SUFFIX = '@cloudservices.gserviceaccount.com'
_CLUSTER_MANAGER_PRINCIPAL = 'cloud-cluster-manager@prod.google.com'
_SYSTEM_PRINCIPAL = 'system@google.com'
_FENCE_GCE_MARKER = 'fence_gce'

_HOST_ERROR_EVENTS = frozenset({'hostError', 'automaticRestart'})
_MAINTENANCE_EVENTS = frozenset({
    'terminateOnHostMaintenance',
    'instanceManagerHaltForRestart',
})
_MAX_RUN_DURATION_EVENTS = frozenset({'deferredStop', 'deferredDelete'})


class RestartFinding(typing.NamedTuple):
  """One classified stop, reset, restart or termination of an instance.

  Attributes:
    timestamp: LogEntry.timestamp of the audit entry, RFC3339.
    event: Normalized method name, e.g. 'stop', 'hostError',
      'repair.recreateInstance' (see EventName).
    cause: One of the cause constants in this module.
    principal: protoPayload.authenticationInfo.principalEmail, or None for
      Google-initiated System Events.
    user_agent: protoPayload.requestMetadata.callerSuppliedUserAgent, or None.
    status_message: protoPayload.status.message, e.g. 'Instance terminated by
      Compute Engine.', or None.
    confidence: CONFIDENCE_EXACT or CONFIDENCE_INFERRED.
    insert_id: LogEntry.insertId, to look the entry up in Logs Explorer.
    doc_url: Public documentation page for the cause.
    recommendation: One sentence telling the user what to do about the cause.
  """

  timestamp: str
  event: str
  cause: str
  principal: str | None
  user_agent: str | None
  status_message: str | None
  confidence: str
  insert_id: str
  doc_url: str
  recommendation: str


def EventName(method_name: str) -> str:
  """Normalizes an audit log methodName to its instance-level event name.

  Args:
    method_name: protoPayload.methodName, e.g. 'v1.compute.instances.stop',
      'compute.instances.hostError' or
      'beta.compute.instances.repair.recreateInstance'.

  Returns:
    The method name with one leading 'v1.', 'beta.' or 'alpha.' and then one
    leading 'compute.instances.' removed, e.g. 'stop', 'hostError',
    'repair.recreateInstance'. Names without those prefixes are returned as is.
  """
  name = method_name
  for prefix in _VERSION_PREFIXES:
    if name.startswith(prefix):
      name = name[len(prefix) :]
      break
  if name.startswith(_INSTANCES_PREFIX):
    name = name[len(_INSTANCES_PREFIX) :]
  return name


def ClassifyCause(
    event: str,
    log_type: str,
    principal: str | None,
    user_agent: str | None,
) -> tuple[str, str]:
  """Maps one event to a (cause, confidence) pair.

  Rules are evaluated in order; the first match wins. A MIG repair event that
  recreates or restarts the VM is the autohealer in either log; otherwise
  System Event entries are classified by the event name and Admin Activity
  entries by the caller.

  Args:
    event: Normalized event name (see EventName).
    log_type: audit_log_events.LOG_TYPE_SYSTEM_EVENT or
      audit_log_events.LOG_TYPE_ACTIVITY; any other value is treated as an Admin
      Activity entry.
    principal: Caller email, or None.
    user_agent: Caller-supplied user agent, or None.

  Returns:
    A (cause, confidence) tuple of constants from this module.
  """
  if event in _MIG_REPAIR_EVENTS:
    return MIG_AUTOHEALER, CONFIDENCE_EXACT

  if log_type == audit_log_events.LOG_TYPE_SYSTEM_EVENT:
    if event in _HOST_ERROR_EVENTS:
      return HOST_ERROR, CONFIDENCE_EXACT
    if event in _MAINTENANCE_EVENTS:
      return MAINTENANCE, CONFIDENCE_EXACT
    if event == 'preempted':
      return PREEMPTION, CONFIDENCE_EXACT
    if event in _MAX_RUN_DURATION_EVENTS:
      return MAX_RUN_DURATION, CONFIDENCE_EXACT
    if event.startswith('localSsdRecovery'):
      return LOCAL_SSD_RECOVERY, CONFIDENCE_EXACT
    if event == 'guestTerminate':
      return GUEST_OS, CONFIDENCE_EXACT
    if event.lower().endswith('scheduledvms'):
      return INSTANCE_SCHEDULE, CONFIDENCE_EXACT
    return PLATFORM, CONFIDENCE_EXACT

  email = principal or ''
  if email.endswith(_COMPUTE_SYSTEM_SA_SUFFIX):
    return INSTANCE_SCHEDULE, CONFIDENCE_EXACT
  if email.endswith(_GKE_ROBOT_SA_SUFFIX):
    return GKE, CONFIDENCE_EXACT
  if email.endswith(_CLOUD_SERVICES_SA_SUFFIX):
    return MIG, CONFIDENCE_INFERRED
  if email == _CLUSTER_MANAGER_PRINCIPAL:
    return BILLING_ENFORCEMENT, CONFIDENCE_EXACT
  if user_agent and _FENCE_GCE_MARKER in user_agent:
    return STONITH, CONFIDENCE_EXACT
  if email == _SYSTEM_PRINCIPAL:
    return PLATFORM, CONFIDENCE_INFERRED
  return USER, CONFIDENCE_EXACT


def Recommend(
    cause: str,
    automatic_restart: bool | None,
    on_host_maintenance: str | None,
    principal: str | None,
) -> str:
  """Returns one sentence of advice for a cause.

  Args:
    cause: One of the cause constants in this module.
    automatic_restart: The instance's scheduling.automaticRestart, or None if
      unknown.
    on_host_maintenance: The instance's scheduling.onHostMaintenance enum name
      ('MIGRATE' or 'TERMINATE'), or None if unknown.
    principal: Caller email, or None for Google-initiated System Events; named
      in the USER recommendation.

  Returns:
    A single sentence; the matching doc page is in DOC_URLS.

  Raises:
    KeyError: If cause is not a cause constant of this module.
  """
  if (
      cause == HOST_ERROR
      and automatic_restart is not None
      and not automatic_restart
  ):
    return 'Enable automatic restart so the VM returns after a host error.'
  if cause == MAINTENANCE and on_host_maintenance == 'TERMINATE':
    return (
        'Set on-host-maintenance to MIGRATE where the machine type supports '
        'live migration.'
    )
  if cause == USER:
    return (
        'The call came from {}; check that automation (schedules, scripts, '
        'service accounts) is intended.'.format(
            principal or 'an unknown principal'
        )
    )
  return _RECOMMENDATIONS[cause]


def _ClassifyEvent(
    audit_event: audit_log_events.AuditEvent,
    automatic_restart: bool | None,
    on_host_maintenance: str | None,
) -> RestartFinding | None:
  """Classifies one audit event, or drops it if it is not a lifecycle event.

  Args:
    audit_event: One System Event or Admin Activity audit log entry.
    automatic_restart: The instance's scheduling.automaticRestart, or None.
    on_host_maintenance: The instance's scheduling.onHostMaintenance enum name,
      or None.

  Returns:
    None for System Event entries whose event is in IGNORED_SYSTEM_EVENTS and
    for Admin Activity entries that are not the first entry of their operation
    (operation end entries) or whose event is not in LIFECYCLE_METHODS; the
    RestartFinding otherwise.
  """
  event = EventName(audit_event.method_name)
  if audit_event.log_type == audit_log_events.LOG_TYPE_SYSTEM_EVENT:
    if event in IGNORED_SYSTEM_EVENTS:
      return None
  elif not audit_event.operation_first or event not in LIFECYCLE_METHODS:
    return None
  cause, confidence = ClassifyCause(
      event,
      audit_event.log_type,
      audit_event.principal_email,
      audit_event.user_agent,
  )
  return RestartFinding(
      timestamp=audit_event.timestamp,
      event=event,
      cause=cause,
      principal=audit_event.principal_email,
      user_agent=audit_event.user_agent,
      status_message=audit_event.status_message,
      confidence=confidence,
      insert_id=audit_event.insert_id,
      doc_url=DOC_URLS[cause],
      recommendation=Recommend(
          cause,
          automatic_restart,
          on_host_maintenance,
          audit_event.principal_email,
      ),
  )


def ClassifyEvents(
    events: list[audit_log_events.AuditEvent],
    automatic_restart: bool | None,
    on_host_maintenance: str | None,
) -> list[RestartFinding]:
  """Turns audit events into restart findings, keeping the input order.

  Entries that are not lifecycle events (see _ClassifyEvent) are dropped.

  Args:
    events: AuditEvents, typically in ascending timestamp order.
    automatic_restart: The instance's scheduling.automaticRestart, or None.
    on_host_maintenance: The instance's scheduling.onHostMaintenance enum name,
      or None.

  Returns:
    One RestartFinding per kept event, in input order.
  """
  findings = (
      _ClassifyEvent(e, automatic_restart, on_host_maintenance) for e in events
  )
  return [finding for finding in findings if finding is not None]
