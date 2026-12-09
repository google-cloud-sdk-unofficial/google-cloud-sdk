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
"""Library to SSH into a Cloud Run Deployment."""

import argparse
from collections.abc import Sequence
import dataclasses
import json
import subprocess
from typing import Any

from googlecloudsdk.api_lib.run import constants
from googlecloudsdk.api_lib.run import execution
from googlecloudsdk.api_lib.run import k8s_object
from googlecloudsdk.command_lib.compute import iap_tunnel
from googlecloudsdk.command_lib.compute import ssh_utils
from googlecloudsdk.command_lib.run import exceptions
from googlecloudsdk.command_lib.util.ssh import ssh
from googlecloudsdk.core import execution_utils
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import requests as core_requests
from googlecloudsdk.core.console import console_io
from googlecloudsdk.core.util import platforms


def _GetProjectNumberFromWorkloadJson(
    workload_json: dict[str, Any],
) -> str:
  """Retrieves the project number from the workload JSON.

  Args:
    workload_json: dict, The JSON representation of the Cloud Run workload.

  Returns:
    str, The project number.

  Raises:
    exceptions.ConfigurationError: If the project number is not found in the
      workload JSON.
  """
  project_number = workload_json.get(constants.METADATA, {}).get(
      constants.NAMESPACE
  )
  if not project_number:
    raise exceptions.ConfigurationError("Project number not found in workload.")
  return project_number


def _ValidateSSHEnabled(workload_json: dict[str, Any]) -> None:
  """Validates that the workload has SSH enabled.

  Args:
    workload_json: dict, The JSON representation of the Cloud Run workload.

  Raises:
    exceptions.ConfigurationError: If the workload has SSH disabled.
  """
  ssh_enabled = (
      (workload_json.get(constants.METADATA) or {}).get(constants.ANNOTATIONS)
      or {}
  ).get(k8s_object.SSH_ENABLED_ANNOTATION)
  if ssh_enabled != "true":
    raise exceptions.ConfigurationError(
        "SSH is not enabled for this deployment. Use the --ssh flag to enable"
        " SSH for this deployment."
    )


def CreateSshTunnelArgs(
    track,
    project_number,
    project,
    deployment_name,
    workload_type,
    region,
    instance_id=None,
    container_id=None,
    iap_tunnel_url_override=None,
):
  """Construct an SshTunnelArgs from command line args and values.

  Args:
    track: ReleaseTrack, The currently running release track.
    project_number: str, the project number (string with digits).
    project: str, the project id.
    deployment_name: str, the name of the deployment. For services and worker
      pools this will be of the form {name}/revisions/{revision-id}, and for
      jobs {job-name}/executions/{execution-id}.
    workload_type: constants.WorkloadType, the type of the workload.
    region: str, the region of the deployment.
    instance_id: str, the instance id (optional).
    container_id: str, the container id (optional).
    iap_tunnel_url_override: str, the IAP tunnel URL override (optional).

  Returns:
    SshTunnelArgs.
  """

  cloud_run_args = {}
  cloud_run_args["deployment_name"] = deployment_name
  cloud_run_args["workload_type"] = workload_type
  cloud_run_args["project_number"] = project_number
  cloud_run_args["instance_id"] = instance_id
  cloud_run_args["container_id"] = container_id

  res = iap_tunnel.SshTunnelArgs()
  res.track = track.prefix
  res.cloud_run_args = cloud_run_args
  res.region = region
  res.project = project

  if iap_tunnel_url_override:
    res.pass_through_args.append(
        f"--iap-tunnel-url-override={iap_tunnel_url_override}"
    )

  return res


# Double quotes around the type hint are used to avoid circular dependency
@dataclasses.dataclass(frozen=True)
class SshCommandComponents:
  """The components of an SSH command."""

  env: "ssh.Environment"
  remote: "ssh.Remote"
  cert_file: str
  iap_tunnel_args: "iap_tunnel.SshTunnelArgs"
  options: dict[str, str]
  identity_file: str


class Ssh:
  """SSH into a Cloud Run Deployment."""

  def __init__(
      self, args: argparse.Namespace, workload_type: constants.WorkloadType
  ):
    """Initialize the SSH library."""
    if not properties.IsDefaultUniverse():
      raise exceptions.ConfigurationError(
          "Cloud Run SSH is only supported in the default universe domain."
      )
    self.deployment_name = args.deployment_name
    self.workload_type = workload_type
    self.project = args.project
    self.instance = getattr(args, "instance", None)
    self.container = getattr(args, "container", None)
    self.revision = getattr(args, "revision", None)
    self.execution = getattr(args, "execution", None)
    self.region = args.region
    self.release_track = args.release_track
    self.iap_tunnel_url_override = getattr(
        args, "iap_tunnel_url_override", None
    )

    workload_json = self._GetWorkloadJson()

    _ValidateSSHEnabled(workload_json)

    if self.workload_type in (
        constants.WorkloadType.SERVICE,
        constants.WorkloadType.WORKER_POOL,
    ):
      self.revision = self._GetOrValidateRevision(workload_json)
    elif self.workload_type == constants.WorkloadType.JOB:
      self.instance = self._ValidateJobExecution(workload_json)

    self.service_account = self._GetServiceAccountFromWorkloadJson(
        workload_json
    )
    self.project_number = _GetProjectNumberFromWorkloadJson(workload_json)

    if self.iap_tunnel_url_override is None:
      self.iap_tunnel_url_override = constants.SSH_URL_TEMPLATE.format(
          region=self.region
      )

  def _GetOrValidateRevision(self, workload_json):
    """Returns a valid revision or raises an error.

    Args:
      workload_json: dict, The JSON representation of the Cloud Run workload.

    Returns:
      str, The revision name.

    Raises:
      exceptions.NoActiveRevisionsError: If the service has no revisions
        serving traffic.
      exceptions.ArgumentError: If the revision is invalid, or if there is a
        traffic split and the user cannot be prompted to select a revision.
    """
    is_worker_pool = self.workload_type == constants.WorkloadType.WORKER_POOL
    split_key = (
        constants.INSTANCE_SPLITS if is_worker_pool else constants.TRAFFIC
    )
    traffic_targets = (workload_json.get(constants.STATUS) or {}).get(
        split_key
    ) or []
    serving_revisions = list(
        dict.fromkeys(
            t.get(constants.REVISION_NAME)
            for t in traffic_targets
            if t.get(constants.REVISION_NAME)
            and (t.get(constants.PERCENT) or 0) > 0
        )
    )
    active_revisions = list(
        dict.fromkeys(
            t.get(constants.REVISION_NAME)
            for t in traffic_targets
            if t.get(constants.REVISION_NAME)
            and ((t.get(constants.PERCENT) or 0) > 0 or t.get(constants.TAG))
        )
    )

    if not active_revisions:
      if is_worker_pool:
        raise exceptions.NoActiveRevisionsError(
            "No active revisions found for the worker pool."
        )
      raise exceptions.NoActiveRevisionsError(
          "No serving revisions found for the service."
      )

    if self.revision is not None:
      if self.revision in active_revisions:
        return self.revision
      if is_worker_pool:
        raise exceptions.ArgumentError(
            f"Revision {self.revision} is invalid, or it has no active instance"
            " split. Please specify one of the following revisions:"
            f" {active_revisions} using the --revision flag."
        )
      raise exceptions.ArgumentError(
          f"Revision {self.revision} is invalid, or it is not serving"
          " traffic. Please specify one of the following revisions:"
          f" {active_revisions} using the --revision flag."
      )

    if len(serving_revisions) == 1:
      return serving_revisions[0]

    # The user did not specify a revision, and there is a revision split.
    if len(active_revisions) > 1:
      split_desc = "an instance split" if is_worker_pool else "a traffic split"
      if not console_io.CanPrompt():
        raise exceptions.ArgumentError(
            f"There is {split_desc}. Please specify a revision from the"
            f" following list: {active_revisions} using the --revision flag."
        )

      idx = console_io.PromptChoice(
          active_revisions,
          message=(
              f"There is {split_desc}. Please specify which revision to SSH"
              " into:\n"
          ),
          cancel_option=True,
      )
      return active_revisions[idx]
    # The user did not specify a revision, and there is only one active
    # revision.
    return active_revisions[0]

  def _ValidateJobExecution(self, execution_json: dict[str, Any]) -> str:
    """Validates the job execution and returns the task index."""
    metadata = execution_json.get(constants.METADATA) or {}
    job_label = (metadata.get(constants.LABELS) or {}).get(execution.JOB_LABEL)
    if job_label and job_label != self.deployment_name:
      raise exceptions.ArgumentError(
          f"Execution {self.execution} does not belong to job"
          f" {self.deployment_name}."
      )

    status = execution_json.get(constants.STATUS) or {}
    if status.get(constants.COMPLETION_TIME) or any(
        c.get(constants.TYPE) == execution.COMPLETED_CONDITION
        and c.get(constants.STATUS) in ("True", "False")
        for c in status.get(constants.CONDITIONS) or []
    ):
      raise exceptions.ConfigurationError(
          f"Execution {self.execution} has already completed."
      )

    task_count = (execution_json.get(constants.SPEC) or {}).get(
        constants.TASK_COUNT
    ) or 1
    if self.instance is None:
      if task_count == 1:
        return constants.DEFAULT_TASK_INDEX
      raise exceptions.ArgumentError(
          f"Task index must be specified for execution {self.execution} because"
          f" it has {task_count} tasks. Set the --task flag"
          f" (0 to {task_count - 1})."
      )

    try:
      task_index = int(self.instance)
    except ValueError as e:
      raise exceptions.ArgumentError(
          f"Invalid task index: {self.instance}. Must be a non-negative"
          " integer."
      ) from e
    if task_index < 0 or task_index >= task_count:
      raise exceptions.ArgumentError(
          f"Task index {task_index} is out of range for execution"
          f" {self.execution} (task count: {task_count})."
      )
    return str(task_index)

  def _UseQualDomain(self) -> bool:
    """Returns whether to use the Qual domain override."""
    if self.iap_tunnel_url_override is None:
      return False
    return (
        "cloud-run-qual" in self.iap_tunnel_url_override
        or "tunnel-staging" in self.iap_tunnel_url_override
        or "tunnel-testing" in self.iap_tunnel_url_override
    )

  def _GetWorkloadJson(self):
    """Retrieves the JSON representation of the Cloud Run workload.

    Returns:
      dict, The JSON representation of the Cloud Run workload.

    Raises:
      exceptions.ConfigurationError: If the workload cannot be described or
        its description cannot be parsed.
    """
    command = execution_utils.ArgsForGcloud()

    track_prefix = (
        [self.release_track.prefix]
        if self.release_track and self.release_track.prefix
        else []
    )
    if self.workload_type == constants.WorkloadType.SERVICE:
      command.extend(
          track_prefix + ["run", "services", "describe", self.deployment_name]
      )
    elif self.workload_type == constants.WorkloadType.WORKER_POOL:
      command.extend(
          track_prefix
          + ["run", "worker-pools", "describe", self.deployment_name]
      )
    elif self.workload_type == constants.WorkloadType.JOB:
      command.extend(
          track_prefix
          + ["run", "jobs", "executions", "describe", self.execution]
      )
    elif self.workload_type == constants.WorkloadType.INSTANCE:
      command.extend(
          ["alpha", "run", "instances", "describe", self.deployment_name]
      )
    else:
      raise ValueError(f"Unsupported workload type: {self.workload_type}")

    command.extend([
        "--region",
        self.region,
        "--project",
        self.project,
        "--format",
        "json",
    ])
    try:
      output = subprocess.check_output(command, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as e:
      stderr = e.stderr.decode("utf-8", errors="replace")
      raise exceptions.ConfigurationError(
          f"Error describing deployment: {stderr}"
      ) from e
    try:
      return json.loads(output)
    # ValueError covers both malformed JSON and non-UTF-8 output.
    except ValueError as e:
      raise exceptions.ConfigurationError(
          f"Error parsing deployment description: {e}"
      ) from e

  def _GetServiceAccountFromWorkloadJson(
      self, workload_json: dict[str, Any]
  ) -> str:
    """Retrieves the service account from the workload JSON.

    Args:
      workload_json: A dict, the JSON representation of the Cloud Run workload.

    Returns:
      A str, the service account name.

    Raises:
      exceptions.ServiceAccountError: If the service account is not found in
        the workload JSON.
    """
    if self.workload_type == constants.WorkloadType.INSTANCE:
      service_account = workload_json.get(constants.SPEC, {}).get(
          constants.SERVICE_ACCOUNT_NAME
      )
    else:
      template = workload_json.get(constants.SPEC, {}).get(
          constants.TEMPLATE, {}
      )
      service_account = template.get(constants.SPEC, {}).get(
          constants.SERVICE_ACCOUNT_NAME
      )
    if not service_account:
      raise exceptions.ServiceAccountError(
          "Service account not found for workload."
      )
    return service_account

  def HostKeyAlias(self):
    """Returns the host key alias for the SSH connection."""
    return f"cloud-run-{self.project_number}-{self.region}"

  def GetSshCommandComponents(self):
    """Returns the SSH command components."""
    # The PuTTY binary in gcloud does not natively support passing signed
    # certificates via flags. Since OpenSSH is now officially supported on
    # Windows 10 and later, and Cloud Run SSH is a completely new feature,
    # falling back to OpenSSH on Windows is safe.
    if platforms.OperatingSystem.IsWindows():
      env = ssh.Environment(ssh.Suite.OPENSSH, None, is_windows=True)
    else:
      env = ssh.Environment.Current()
    env.RequireSSH()
    keys = ssh.Keys.FromFilename(env=env)
    keys.EnsureKeysExist(overwrite=False)
    user = constants.SSH_ROOT_USER

    # Note: this actually creates the certificate.
    ssh.GetOsloginState(
        None,
        None,
        user,
        keys.GetPublicKey().ToEntry(),
        None,
        self.release_track,
        cloud_run_params={
            "deployment_name": self.deployment_name,
            "project_id": self.project,
            "region": self.region,
            "service_account": self.service_account,
            "workload_type": self.workload_type,
        },
        env=env,
    )
    cert_file = ssh.CertFileFromCloudRunDeployment(
        project=self.project,
        region=self.region,
        deployment=self.deployment_name,
        workload_type=self.workload_type,
    )
    dest_addr = self.HostKeyAlias()
    remote = ssh.Remote(dest_addr, user)

    ca_keys = self._FetchSshCaPublicKeys()
    if ca_keys:
      known_hosts = ssh.KnownHosts.FromDefaultFile()
      known_hosts.AddCertAuthority(
          host_pattern=f"cloud-run-*-{self.region}",
          ca_public_keys=list(ca_keys),
      )
      known_hosts.Write()

    if self.revision:
      deployment_name = f"{self.deployment_name}/revisions/{self.revision}"
    elif self.execution:
      deployment_name = f"{self.deployment_name}/executions/{self.execution}"
    else:
      deployment_name = self.deployment_name
    iap_tunnel_args = CreateSshTunnelArgs(
        self.release_track,
        self.project_number,
        self.project,
        deployment_name,
        self.workload_type,
        self.region,
        self.instance,
        self.container,
        self.iap_tunnel_url_override,
    )

    ssh_helper = ssh_utils.BaseSSHCLIHelper()
    ssh_options = ssh_helper.GetConfig(
        host_key_alias=dest_addr,
        strict_host_key_checking="yes",
    )

    return SshCommandComponents(
        env=env,
        remote=remote,
        cert_file=cert_file,
        iap_tunnel_args=iap_tunnel_args,
        options=ssh_options,
        identity_file=keys.key_file,
    )

  def Run(self):
    """Run the SSH command."""

    cmd_components = self.GetSshCommandComponents()

    return ssh.SSHCommand(
        remote=cmd_components.remote,
        cert_file=cmd_components.cert_file,
        iap_tunnel_args=cmd_components.iap_tunnel_args,
        options=cmd_components.options,
        identity_file=cmd_components.identity_file,
    ).Run(cmd_components.env)

  def RunScp(
      self,
      sources,
      destination,
      recursive=False,
      compress=False,
      extra_flags=None,
  ):
    """Run the SCP command."""

    cmd_components = self.GetSshCommandComponents()

    return ssh.SCPCommand(
        sources=sources,
        destination=destination,
        recursive=recursive,
        compress=compress,
        cert_file=cmd_components.cert_file,
        iap_tunnel_args=cmd_components.iap_tunnel_args,
        options=cmd_components.options,
        identity_file=cmd_components.identity_file,
        extra_flags=extra_flags,
    ).Run(cmd_components.env)

  def _FetchSshCaPublicKeys(self) -> Sequence[str] | None:
    """Retrieves the CA public keys for the current region from a gstatic URL.

    Returns:
      A Sequence of strings, where each string is a public key, or None if
      the keys could not be fetched.
    """

    template = (
        constants.SSH_CA_PUBLIC_KEY_URL_QUAL_TEMPLATE
        if self._UseQualDomain()
        else constants.SSH_CA_PUBLIC_KEY_URL_TEMPLATE
    )
    endpoint = template.format(
        region=self.region
    )

    try:
      with core_requests.GetSession() as session:
        response = session.get(endpoint, timeout=10)
    except core_requests.requests.exceptions.RequestException:
      log.debug(
          "Failed to fetch SSH CA public keys from %s.",
          endpoint,
          exc_info=True,
      )
      return None
    else:
      if response.status_code != 200:
        log.debug(
            "Failed to fetch SSH CA public keys from %s. Received status"
            " code: %s",
            endpoint,
            response.status_code,
        )
        return None
      return [k.strip() for k in response.text.splitlines() if k.strip()]
