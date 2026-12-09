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
"""Diagnose SSH access issues for a Compute Engine VM without connecting."""

from collections.abc import Callable, Sequence
import types
import typing

from apitools.base.py import exceptions as apitools_exceptions
from googlecloudsdk.api_lib.compute import base_classes
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.compute import iap_tunnel
from googlecloudsdk.command_lib.compute import ssh_troubleshooter
from googlecloudsdk.command_lib.compute import ssh_troubleshooter_utils
from googlecloudsdk.command_lib.compute import ssh_utils
from googlecloudsdk.command_lib.compute import user_permission_troubleshooter
from googlecloudsdk.command_lib.compute import vm_boot_troubleshooter
from googlecloudsdk.command_lib.compute import vm_status_troubleshooter
from googlecloudsdk.command_lib.compute import vpc_troubleshooter
from googlecloudsdk.command_lib.compute.instances import flags as instance_flags
from googlecloudsdk.command_lib.util.ssh import ssh
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import log

_API_COMPUTE_CLIENT_NAME = 'compute'
_API_CLIENT_VERSION_V1 = 'v1'
_LINUX_SERIAL_PORT = 1


class _Result(typing.TypedDict):
  """One diagnostic finding as returned by Run().

  Attributes:
    check: Name of the diagnostic check category (for example,
      'user_permission', 'vpc', 'vm_status', or 'boot').
    cause: Cause identifier reported by the troubleshooter.
    message: Human-readable finding text with surrounding whitespace stripped.
  """

  check: str
  cause: str
  message: str


class SshDiagnosticError(core_exceptions.Error):
  """Exception raised when SSH diagnostics cannot be run on an instance."""


def _ToResult(
    check: str,
    finding: ssh_troubleshooter.Finding | vm_boot_troubleshooter.BootFinding,
) -> _Result:
  """Converts a troubleshooter finding namedtuple into a result dictionary.

  Args:
    check: Non-empty name of the diagnostic check category (for example,
      'user_permission', 'vpc', 'vm_status', or 'boot').
    finding: A Finding or BootFinding namedtuple with 'cause' and 'message'
      string fields.

  Returns:
    _Result with the check name, the finding's cause, and its message (with
    leading and trailing whitespace stripped).
  """
  # Return dicts so --format=json/yaml/table work; Calliope renders namedtuples
  # as arrays.
  return {
      'check': check,
      'cause': finding.cause,
      'message': finding.message.strip(),
  }


def _CollectFindings(
    check: str,
    run_check: Callable[
        [],
        Sequence[
            ssh_troubleshooter.Finding | vm_boot_troubleshooter.BootFinding
        ],
    ],
) -> list[_Result]:
  """Runs one check and converts its findings; an API error skips that check.

  Args:
    check: Non-empty name of the diagnostic check category (for example,
      'user_permission', 'vpc', 'vm_status', or 'boot').
    run_check: Zero-argument callable that runs the check and returns a sequence
      of Finding or BootFinding namedtuples.

  Returns:
    list[_Result], converted findings for the check, or an empty list if the
    check raised an HttpError.
  """
  try:
    findings = run_check()
  except apitools_exceptions.HttpError as err:
    log.warning(
        'The %s check could not run (%s); the other checks still run.',
        check,
        err,
    )
    return []
  return [_ToResult(check, finding) for finding in findings]


def _GetSerialConsoleLog(
    client,
    messages: types.ModuleType,
    instance_name: str,
    project_name: str,
    zone: str,
) -> str:
  """Fetches serial port 1 output, returning '' on error or empty output.

  Args:
    client: The Compute Engine v1 apitools client.
    messages: The Compute Engine v1 apitools messages module.
    instance_name: Non-empty name of the VM instance.
    project_name: Non-empty project ID containing the instance.
    zone: Non-empty zone name of the VM instance.

  Returns:
    str, the serial port 1 log text, or '' when serial console output is
    unavailable or empty.
  """
  try:
    sc_log = ssh_troubleshooter_utils.GetSerialConsoleLog(
        client,
        messages,
        instance_name,
        project_name,
        zone,
        port=_LINUX_SERIAL_PORT,
    )
  except apitools_exceptions.HttpError as err:
    log.warning(
        'Serial port output for [%s] is unavailable (%s); boot check is '
        'skipped.',
        instance_name,
        err,
    )
    return ''
  if not sc_log:
    log.warning(
        'Serial port output for [%s] is unavailable (empty); boot check is '
        'skipped.',
        instance_name,
    )
    return ''
  return sc_log


@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class Ssh(base_classes.BaseCommand):
  """Diagnose SSH access issues for a VM without connecting."""

  detailed_help = {
      'DESCRIPTION': """\
          *{command}* checks for common issues that prevent SSH access to a
          Compute Engine virtual machine instance: user permissions, VPC
          firewall rules, VM status, and boot errors, including a full boot
          disk, in the serial console output.

          Unlike `gcloud compute ssh --troubleshoot`, *{command}* does not
          connect to the instance, generate SSH keys, or prompt for user
          input. CPU utilization and the network connectivity test are not run
          here and remain in `gcloud compute ssh --troubleshoot`.

          This command supports Linux instances only.
          """,
      'EXAMPLES': """\
          To diagnose SSH access issues for an instance named `my-instance` in
          zone `us-central1-a`, run:

            $ {command} my-instance --zone=us-central1-a

          To view the diagnostic findings in JSON format, run:

            $ {command} my-instance --zone=us-central1-a --format=json

          To check IAP permissions and firewall rules as if connecting through
          Identity-Aware Proxy TCP forwarding, run:

            $ {command} my-instance --zone=us-central1-a --tunnel-through-iap
          """,
  }

  @classmethod
  def Args(cls, parser) -> None:
    """Registers flags and positional arguments for the command.

    Args:
      parser: The Calliope argument parser.
    """
    instance_flags.INSTANCE_ARG.AddArgument(parser)
    parser.add_argument(
        '--tunnel-through-iap',
        action='store_true',
        help=(
            'Check the IAP permission and firewall rule as if connecting '
            'through IAP; this is also assumed when the instance has no '
            'external IP address. Use `--no-tunnel-through-iap` to skip the '
            'IAP checks.'
        ),
    )

  def Run(self, args) -> list[_Result]:
    """Runs read-only SSH access diagnostics for the target instance.

    Args:
      args: Parsed command-line arguments from Calliope.

    Returns:
      list[_Result], diagnostic findings in check order, where each finding
      contains 'check', 'cause', and 'message'. Returns an empty list when no
      SSH issues are detected.

    Raises:
      SshDiagnosticError: If the instance cannot be fetched or is a Windows
        instance.
    """
    holder = base_classes.ComputeApiHolder(self.ReleaseTrack())
    instance_ref = instance_flags.INSTANCE_ARG.ResolveAsResource(
        args,
        holder.resources,
        scope_lister=instance_flags.GetInstanceZoneScopeLister(holder.client),
    )
    self.instance_name = instance_ref.Name()

    # The troubleshooters build compute v1 clients and compare instance.status
    # with v1 enums, so the instance must come from v1 as well.
    client = apis.GetClientInstance(
        _API_COMPUTE_CLIENT_NAME, _API_CLIENT_VERSION_V1
    )
    messages = apis.GetMessagesModule(
        _API_COMPUTE_CLIENT_NAME, _API_CLIENT_VERSION_V1
    )
    try:
      instance = client.instances.Get(
          messages.ComputeInstancesGetRequest(
              instance=self.instance_name,
              project=instance_ref.project,
              zone=instance_ref.zone,
          )
      )
    except apitools_exceptions.HttpError as err:
      raise SshDiagnosticError(
          f'Failed to get instance [{self.instance_name}]: {err}'
      ) from err

    if ssh.IsInstanceWindows(instance, messages):
      raise SshDiagnosticError(
          f'Instance [{self.instance_name}] is a Windows instance. '
          'This command supports Linux instances only.'
      )

    try:
      project = client.projects.Get(
          messages.ComputeProjectsGetRequest(project=instance_ref.project)
      )
    except apitools_exceptions.HttpError as err:
      log.warning(
          'Could not read project [%s] metadata (%s); OS Login state is taken '
          'from instance metadata only.',
          instance_ref.project,
          err,
      )
      project = messages.Project(name=instance_ref.project)

    # Same rule as `gcloud compute ssh`: an explicit flag wins; otherwise IAP is
    # assumed only when the instance has no external IP address.
    use_iap = (
        args.tunnel_through_iap
        if args.IsSpecified('tunnel_through_iap')
        else ssh_utils.GetExternalInterface(instance, no_raise=True) is None
    )
    # user_permission and vpc only test this for truthiness.
    iap_tunnel_args = iap_tunnel.SshTunnelArgs() if use_iap else None

    oslogin_enabled = bool(
        ssh.FeatureEnabledInMetadata(
            instance, project, ssh.OSLOGIN_ENABLE_METADATA_KEY
        )
    )

    zone = instance_ref.zone
    results: list[_Result] = []

    user_permission = (
        user_permission_troubleshooter.UserPermissionTroubleshooter(
            project, zone, instance, iap_tunnel_args
        )
    )
    results.extend(
        _CollectFindings(
            'user_permission',
            lambda: user_permission.FindUserPermissionIssues(oslogin_enabled),
        )
    )

    vpc = vpc_troubleshooter.VPCTroubleshooter(
        project, zone, instance, iap_tunnel_args
    )
    results.extend(_CollectFindings('vpc', vpc.FindVPCIssues))

    vm_status = vm_status_troubleshooter.VMStatusTroubleshooter(
        project, zone, instance
    )
    # A full disk is reported by the boot check, which reads only the last
    # boot and skips inotify watch errors. An empty log keeps vm_status from
    # reporting the same disk a second time.
    results.extend(
        _CollectFindings(
            'vm_status',
            lambda: vm_status.FindVMStatusIssues(check_cpu=False, sc_log=''),
        )
    )

    # The serial log only matters for the boot check, so it is read only when
    # the instance is running, as `gcloud compute diagnose boot` does.
    if instance.status == messages.Instance.StatusValueValuesEnum.RUNNING:
      sc_log = _GetSerialConsoleLog(
          client,
          messages,
          self.instance_name,
          instance_ref.project,
          instance_ref.zone,
      )
      if sc_log:
        boot = vm_boot_troubleshooter.VMBootTroubleshooter(
            project, zone, instance, is_windows=False
        )
        results.extend(
            _CollectFindings(
                'boot', lambda: boot.FindBootIssues(sc_log=sc_log)
            )
        )

    return results

  def Display(self, args, resources: Sequence[_Result]) -> None:
    """Prints diagnostic findings to standard output.

    Args:
      args: Parsed command-line arguments from Calliope (unused).
      resources: Sequence of findings returned by Run(); an empty sequence
        means no SSH issues were detected.
    """
    del args  # Unused.
    if not resources:
      log.out.Print(f'No SSH issues detected for [{self.instance_name}].')
      return

    for finding in resources:
      log.out.Print(f"{finding['check']}: {finding['cause']}")
      log.out.Print(finding['message'])
      log.out.Print()
