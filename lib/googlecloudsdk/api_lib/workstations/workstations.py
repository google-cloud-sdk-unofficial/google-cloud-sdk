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
"""Cloud Workstations workstations API utilities."""

import contextlib
import datetime
import socket
import ssl
import sys
import threading
import time

from apitools.base.py.exceptions import Error
from apitools.base.py.exceptions import HttpError
from google.auth import exceptions as google_auth_exceptions
from googlecloudsdk.api_lib.auth import external_account as auth_external_account
from googlecloudsdk.api_lib.util import waiter
from googlecloudsdk.api_lib.workstations.util import GetClientInstance
from googlecloudsdk.api_lib.workstations.util import GetMessagesModule
from googlecloudsdk.api_lib.workstations.util import VERSION_MAP
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.util.apis import arg_utils
from googlecloudsdk.command_lib.util.ssh import containers
from googlecloudsdk.command_lib.util.ssh import ssh
from googlecloudsdk.core import config as core_config
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import execution_utils
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources
from googlecloudsdk.core.credentials import creds as c_creds
from googlecloudsdk.core.credentials import exceptions as creds_exceptions
from googlecloudsdk.core.credentials import store
from googlecloudsdk.core.util import retry
from googlecloudsdk.core.util import times
from requests import certs
import six
import websocket
import websocket._exceptions as websocket_exceptions


MIN_CREDS_EXPIRY = datetime.timedelta(minutes=30)
MIN_CREDS_EXPIRY_SECONDS = '{}s'.format(int(MIN_CREDS_EXPIRY.total_seconds()))
REFRESH_CREDENTIALS_INTERVAL_SECONDS = (
    MIN_CREDS_EXPIRY - datetime.timedelta(minutes=2)
).total_seconds()
MIN_REFRESH_INTERVAL_SECONDS = 30
REFRESH_RETRY_INITIAL_BACKOFF_SECONDS = 30
REFRESH_RETRY_MAX_BACKOFF_SECONDS = 300
PUSH_CREDENTIALS_QUIET_MAX_WAIT_MS = 60000
_PUSH_CREDENTIALS_REDACT_REASON = (
    'Contains OAuth access token. Set log_http_show_request_body property to'
    ' True to print the body of this request.'
)


class Workstations:
  """The Workstations set of Cloud Workstations API functions."""

  def __init__(self, release_track=base.ReleaseTrack.BETA, location=None):
    self._release_track = release_track
    self._location = location
    self.api_version = VERSION_MAP.get(release_track)
    self.client = GetClientInstance(release_track, location=location)
    self._push_credentials_client = None
    self._cached_credential_file_email = None
    self.messages = GetMessagesModule(release_track)
    self._service = (
        self.client.projects_locations_workstationClusters_workstationConfigs_workstations
    )
    self.threading_event = threading.Event()
    self.tcp_tunnel_open = False

  def ListUsableWorkstations(self, args):
    list_usable_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsListUsableRequest(
        parent=args.CONCEPTS.config.Parse().RelativeName()
    )
    return self._service.ListUsable(list_usable_req).workstations

  def Start(self, args):
    """Start a workstation."""
    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
    workstation_id = arg_utils.GetFromNamespace(
        args, 'workstation', use_defaults=True
    )
    start_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsStartRequest(
        name=workstation_name
    )
    if getattr(args, 'boost', None):
      start_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsStartRequest(
          name=workstation_name,
          startWorkstationRequest=self.messages.StartWorkstationRequest(
              boostConfig=args.boost
          ),
      )

    op_ref = self._service.Start(start_req)

    log.status.Print('Starting workstation: [{}]'.format(workstation_id))

    if getattr(args, 'async_', False):
      log.status.Print('Check operation [{}] for status.'.format(op_ref.name))
      return op_ref

    op_resource = resources.REGISTRY.ParseRelativeName(
        op_ref.name,
        collection='workstations.projects.locations.operations',
        api_version=self.api_version,
    )
    poller = waiter.CloudOperationPoller(
        self._service, self.client.projects_locations_operations
    )

    waiter.WaitFor(
        poller,
        op_resource,
        'Waiting for operation [{}] to complete'.format(op_ref.name),
    )
    log.status.Print('Started workstation [{}].'.format(workstation_id))

  def Stop(self, args):
    """Stop a workstation."""
    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
    workstation_id = arg_utils.GetFromNamespace(
        args, 'workstation', use_defaults=True
    )
    stop_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsStopRequest(
        name=workstation_name
    )
    op_ref = self._service.Stop(stop_req)

    log.status.Print('Stopping workstation: [{}]'.format(workstation_id))

    if args.async_:
      log.status.Print('Check operation [{}] for status.'.format(op_ref.name))
      return op_ref

    op_resource = resources.REGISTRY.ParseRelativeName(
        op_ref.name,
        collection='workstations.projects.locations.operations',
        api_version=self.api_version,
    )
    poller = waiter.CloudOperationPoller(
        self._service, self.client.projects_locations_operations
    )

    waiter.WaitFor(
        poller,
        op_resource,
        'Waiting for operation [{}] to complete'.format(op_ref.name),
    )
    log.status.Print('Stopped workstation [{}].'.format(workstation_id))

  def Suspend(self, args):
    """Suspend a workstation.

    This keeps the assignment to the existing VM but suspends it, rather than
    stopping the workstation which unassigns the VM.

    Args:
      args: argparse.Namespace, The arguments passed to the command.

    Returns:
      An Operation reference if --async is specified, otherwise None.
    """
    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
    workstation_id = arg_utils.GetFromNamespace(
        args, 'workstation', use_defaults=True
    )
    suspend_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsSuspendRequest(
        name=workstation_name
    )
    op_ref = self._service.Suspend(suspend_req)

    log.status.Print('Suspending workstation: [{}]'.format(workstation_id))

    if getattr(args, 'async_', False):
      log.status.Print('Check operation [{}] for status.'.format(op_ref.name))
      return op_ref

    op_resource = resources.REGISTRY.ParseRelativeName(
        op_ref.name,
        collection='workstations.projects.locations.operations',
        api_version=self.api_version,
    )
    poller = waiter.CloudOperationPoller(
        self._service, self.client.projects_locations_operations
    )

    waiter.WaitFor(
        poller,
        op_resource,
        'Waiting for operation [{}] to complete'.format(op_ref.name),
    )
    log.status.Print('Suspended workstation [{}].'.format(workstation_id))

  def Update(self, args):
    """Update a workstation."""
    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
    workstation_id = arg_utils.GetFromNamespace(
        args, 'workstation', use_defaults=True
    )
    workstation = self.messages.Workstation()
    update_mask = []

    if args.IsSpecified('pd_disk_size'):
      update_mask.append('persistent_directories')
      pd = self.messages.WorkstationPersistentDirectory()

      pd.mountPath = '/home'
      pd.sizeGb = args.pd_disk_size
      workstation.persistentDirectories = [pd]

    if not update_mask:
      log.status.Print('No updates requested.')
      return

    update_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsPatchRequest(
        name=workstation_name,
        updateMask=','.join(update_mask),
        workstation=workstation,
        allowMissing=True,
    )

    op_ref = self._service.Patch(update_req)

    log.status.Print('Updating workstation: [{}]'.format(workstation_id))

    if getattr(args, 'async_', False):
      log.status.Print('Check operation [{}] for status.'.format(op_ref.name))
      return op_ref

    op_resource = resources.REGISTRY.ParseRelativeName(
        op_ref.name,
        collection='workstations.projects.locations.operations',
        api_version=self.api_version,
    )
    poller = waiter.CloudOperationPoller(
        self._service, self.client.projects_locations_operations
    )

    waiter.WaitFor(
        poller,
        op_resource,
        'Waiting for operation [{}] to complete'.format(op_ref.name),
    )
    log.status.Print('Updated workstation [{}].'.format(workstation_id))
    return self._service.Get(
        self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsGetRequest(
            name=workstation_name
        )
    )

  def StartTcpTunnel(self, args, threaded=False):
    """Start a TCP tunnel to a workstation."""
    config_name = args.CONCEPTS.workstation.Parse().Parent().RelativeName()
    try:
      config = self.client.projects_locations_workstationClusters_workstationConfigs.Get(
          self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsGetRequest(
              name=config_name
          )
      )
      if (
          hasattr(config, 'disableTcpConnections')
          and config.disableTcpConnections
      ):
        log.error(
            'TCP tunneling is disabled for workstations under this'
            ' configuration.'
        )
        sys.exit(1)
    except HttpError:
      # The user may not have permission to get the config. In that
      # case just proceed, and if tcp tunneling is disabled the error
      # message just won't be as nice.
      pass

    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()

    # Look up the workstation host and determine port
    try:
      workstation = self.client.projects_locations_workstationClusters_workstationConfigs_workstations.Get(
          self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsGetRequest(
              name=workstation_name
          )
      )
    except HttpError as e:
      # Specified workstation does not exist
      if threaded:
        self.threading_event.set()
      log.error(e)
      sys.exit(1)

    self.host = workstation.host
    self.port = args.workstation_port
    if (
        workstation.state
        != self.messages.Workstation.StateValueValuesEnum.STATE_RUNNING
    ):
      if getattr(args, 'start_workstation', False):
        self.Start(args)
        self.client.projects_locations_workstationClusters_workstationConfigs_workstations.Get(
            self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsGetRequest(
                name=workstation_name
            )
        )
      else:
        if threaded:
          self.threading_event.set()
        log.error(
            'Workstation is not running. Use --start-workstation to start it.'
        )
        sys.exit(1)

    # Generate an access token and refresh it periodically
    self._FetchAccessToken(workstation_name, threaded)

    # Bind on the local TCP port before pushing credentials or starting
    # background refresh threads so bind failures fail fast cleanly.
    host, port = self._GetLocalHostPort(args)
    self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    self.socket.bind((host, port))
    self.socket.listen(1)

    initial_expiry = None
    if not threaded and getattr(args, 'push_oauth_credentials', False):
      workstation_id = arg_utils.GetFromNamespace(
          args, 'workstation', use_defaults=True
      )
      try:
        initial_expiry = self.PushCredentials(
            workstation_name, workstation_id=workstation_id
        )
      except BaseException:
        self.socket.close()
        raise

    self._RefreshAccessToken(workstation_name, threaded)

    if port == 0:
      log.status.Print(
          'Picking local unused port [{0}].'.format(
              self.socket.getsockname()[1]
          )
      )

    # Accept new client connections
    log.status.Print(
        'Listening on port [{0}].'.format(self.socket.getsockname()[1])
    )

    if threaded:
      # Notifies threads that the TCP tunnel was started
      self.tcp_tunnel_open = True
      self.threading_event.set()
      while self.tcp_tunnel_open:
        conn, addr = self.socket.accept()
        self._AcceptConnection(conn, addr)
    else:
      if getattr(args, 'push_oauth_credentials', False):
        refresh_context = self._RefreshCredentialsBackground(
            workstation_name, initial_expiry=initial_expiry
        )
      else:
        refresh_context = contextlib.nullcontext()
      with refresh_context:
        try:
          with execution_utils.RaisesKeyboardInterrupt():
            while True:
              conn, addr = self.socket.accept()
              self._AcceptConnection(conn, addr)
        except KeyboardInterrupt:
          log.info('Keyboard interrupt received.')

    log.status.Print('Server shutdown complete.')

  def Ssh(self, args):
    """SSH's to a workstation."""
    self.env = ssh.Environment.Current()
    self.env.RequireSSH()

    keys = ssh.Keys.FromFilename()
    keys.EnsureKeysExist(overwrite=False)

    host, port = self._GetLocalHostPort(args)

    remote = ssh.Remote(host=host, user=args.user)

    port = (
        args.local_host_port.port
        if int(args.local_host_port.port) != 0
        else six.text_type(self.socket.getsockname()[1])
    )

    options = {
        'UserKnownHostsFile': '/dev/null',
        'StrictHostKeyChecking': 'no',
        'ServerAliveInterval': '0',
    }

    extra_flags = self._ParseSshFlags(args)

    remainder = []
    if args.ssh_args:
      remainder.extend(args.ssh_args)

    tty = not args.command
    command_list = args.command.split(' ') if args.command else None
    remote_command = containers.GetRemoteCommand(None, command_list)

    cmd = ssh.SSHCommand(
        remote=remote,
        port=port,
        options=options,
        extra_flags=extra_flags,
        tty=tty,
        remainder=remainder,
        remote_command=remote_command,
    )

    if getattr(args, 'push_oauth_credentials', False):
      workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
      workstation_id = arg_utils.GetFromNamespace(
          args, 'workstation', use_defaults=True
      )
      initial_expiry = self.PushCredentials(
          workstation_name, workstation_id=workstation_id
      )
      with self._RefreshCredentialsBackground(
          workstation_name, initial_expiry=initial_expiry
      ):
        return cmd.Run(self.env)

    return cmd.Run(self.env)

  def ValidateLocalOAuthCredentials(self):
    """Validates that local OAuth credentials can be pushed to a workstation."""
    self._GetLocalOAuthToken()

  def PushAndRefreshCredentials(self, args):
    """Pushes local OAuth credentials and blocks to refresh them periodically."""
    workstation_name = args.CONCEPTS.workstation.Parse().RelativeName()
    workstation_id = arg_utils.GetFromNamespace(
        args, 'workstation', use_defaults=True
    )
    initial_expiry = self.PushCredentials(
        workstation_name, workstation_id=workstation_id
    )
    log.status.Print(
        'Keeping process open to periodically refresh credentials for '
        'workstation [{}]. Press Ctrl+C to exit.'.format(workstation_id)
    )
    done = threading.Event()
    try:
      with execution_utils.RaisesKeyboardInterrupt():
        self._RunRefreshCredentialsLoop(
            workstation_name, done, initial_expiry=initial_expiry
        )
    except KeyboardInterrupt:
      log.info('Keyboard interrupt received.')

  def _GetPushCredentialsClient(self):
    """Returns a dedicated API client for PushCredentials with body redaction."""
    if self._push_credentials_client is None:
      self._push_credentials_client = GetClientInstance(
          self._release_track,
          location=self._location,
          redact_request_body_reason=_PUSH_CREDENTIALS_REDACT_REASON,
      )
    return self._push_credentials_client

  def PushCredentials(self, workstation_name, workstation_id=None, quiet=False):
    """Pushes local OAuth credentials to a running workstation.

    Args:
      workstation_name: str, full resource name of the workstation.
      workstation_id: Optional str, workstation ID for status messages.
      quiet: bool, if True suppresses status messages and uses a shorter LRO
        polling timeout suitable for background refreshes.

    Returns:
      datetime.datetime, expiration time of the pushed OAuth credential.
    """
    oauth_token, expiry = self._GetLocalOAuthToken()

    push_req = self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsPushCredentialsRequest(
        workstation=workstation_name,
        pushCredentialsRequest=self.messages.PushCredentialsRequest(
            applicationDefaultCredentials=oauth_token
        ),
    )
    if not quiet and workstation_id:
      log.status.Print(
          'Pushing OAuth credentials to workstation: [{}]'.format(
              workstation_id
          )
      )

    push_client = self._GetPushCredentialsClient()
    op_ref = (
        push_client.projects_locations_workstationClusters_workstationConfigs_workstations.PushCredentials(
            push_req
        )
    )

    if op_ref.done:
      if op_ref.error:
        raise waiter.OperationError(
            op_ref.error.message, error_status=op_ref.error
        )
    else:
      op_resource = resources.REGISTRY.ParseRelativeName(
          op_ref.name,
          collection='workstations.projects.locations.operations',
          api_version=self.api_version,
      )
      poller = waiter.CloudOperationPollerNoResources(
          push_client.projects_locations_operations
      )
      if quiet:
        try:
          waiter.PollUntilDone(
              poller,
              op_resource,
              max_wait_ms=PUSH_CREDENTIALS_QUIET_MAX_WAIT_MS,
          )
        except retry.RetryException as e:
          raise waiter.TimeoutError(
              'Operation {} timed out: {}'.format(op_ref.name, e)
          ) from e
      else:
        waiter.WaitFor(
            poller,
            op_resource,
            'Waiting for operation [{}] to complete'.format(op_ref.name),
        )

    if not quiet and workstation_id:
      log.status.Print(
          'Pushed OAuth credentials to workstation [{}].'.format(workstation_id)
      )
    return expiry

  def _GetCredentialEmail(self, cred):
    """Derives the account email for user credentials without reloading."""
    cred_file_override = properties.VALUES.auth.credential_file_override.Get()
    if cred_file_override:
      if (
          self._cached_credential_file_email
          and self._cached_credential_file_email[0] == cred_file_override
      ):
        return self._cached_credential_file_email[1]
      email = auth_external_account.GetExternalAccountId(cred)
      if email:
        self._cached_credential_file_email = (cred_file_override, email)
      return email

    return properties.VALUES.core.account.Get()

  def _GetLocalOAuthToken(self):
    """Loads fresh local user credentials and formats an OAuthToken message."""
    if properties.VALUES.auth.disable_credentials.GetBool():
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials when '
          'auth/disable_credentials is set.'
      )

    if properties.VALUES.auth.impersonate_service_account.Get():
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials when '
          'auth/impersonate_service_account is set. Only user account '
          'credentials are supported.'
      )

    cred = store.LoadFreshCredential(
        min_expiry_duration=MIN_CREDS_EXPIRY_SECONDS,
        allow_account_impersonation=False,
    )
    if not cred or not cred.token:
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials without valid OAuth '
          'credentials. Authenticate with `gcloud auth login`.'
      )

    if not c_creds.IsUserAccountCredentials(cred):
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials for non-user '
          'credentials. Only user account credentials are supported; '
          'authenticate with `gcloud auth login`.'
      )

    email = self._GetCredentialEmail(cred)
    if not email:
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials without an account email. '
          'Authenticate with `gcloud auth login` or specify `--account`.'
      )

    if not cred.expiry:
      raise core_exceptions.Error(
          'Cannot push workstation OAuth credentials because the active '
          'credentials do not have an expiration time.'
      )

    raw_scopes = getattr(cred, 'scopes', None) or core_config.CLOUDSDK_SCOPES
    if isinstance(raw_scopes, six.string_types):
      scopes = raw_scopes
    else:
      scopes = ' '.join(raw_scopes)

    expire_time = times.FormatDateTime(cred.expiry, tzinfo=times.UTC)

    return (
        self.messages.OAuthToken(
            accessToken=cred.token,
            email=email,
            scopes=scopes,
            expireTime=expire_time,
        ),
        cred.expiry,
    )

  def _GetNextRefreshIntervalSeconds(self, expiry):
    """Computes the wait duration in seconds before the next credential refresh."""
    if not expiry:
      return REFRESH_CREDENTIALS_INTERVAL_SECONDS
    if expiry.tzinfo is None:
      expiry_utc = expiry.replace(tzinfo=times.UTC)
    else:
      expiry_utc = expiry.astimezone(times.UTC)
    remaining_seconds = (
        expiry_utc - times.Now(tzinfo=times.UTC)
    ).total_seconds()
    wait_seconds = min(
        REFRESH_CREDENTIALS_INTERVAL_SECONDS, remaining_seconds / 2
    )
    return max(MIN_REFRESH_INTERVAL_SECONDS, wait_seconds)

  def _IsReauthError(self, exc):
    """Returns True if exc indicates interactive reauthentication is required."""
    if isinstance(
        exc,
        (
            creds_exceptions.ReauthenticationException,
            creds_exceptions.WebLoginRequiredReauthError,
            google_auth_exceptions.ReauthFailError,
        ),
    ):
      return True
    cause = getattr(exc, '__cause__', None)
    return isinstance(cause, google_auth_exceptions.ReauthFailError)

  def _WaitForRefresh(self, done, timeout):
    """Waits up to timeout seconds for done to be set."""
    return done.wait(timeout)

  def _RunRefreshCredentialsLoop(
      self, workstation_name, done, initial_expiry=None
  ):
    """Periodically refreshes workstation credentials until done is set."""
    wait_seconds = self._GetNextRefreshIntervalSeconds(initial_expiry)
    retry_backoff_seconds = REFRESH_RETRY_INITIAL_BACKOFF_SECONDS
    while not self._WaitForRefresh(done, wait_seconds):
      try:
        expiry = self.PushCredentials(workstation_name, quiet=True)
        wait_seconds = self._GetNextRefreshIntervalSeconds(expiry)
        retry_backoff_seconds = REFRESH_RETRY_INITIAL_BACKOFF_SECONDS
      except Exception as e:  # pylint: disable=broad-except
        if self._IsReauthError(e):
          log.warning(
              'Failed to refresh workstation OAuth credentials because '
              'reauthentication is required. Run `gcloud auth login` to '
              're-authenticate: %s',
              e,
          )
        else:
          log.warning(
              'Failed to refresh workstation OAuth credentials: %s', e
          )
        wait_seconds = retry_backoff_seconds
        retry_backoff_seconds = min(
            retry_backoff_seconds * 2, REFRESH_RETRY_MAX_BACKOFF_SECONDS
        )

  @contextlib.contextmanager
  def _RefreshCredentialsBackground(
      self, workstation_name, initial_expiry=None
  ):
    """Context manager that refreshes credentials in a background thread.

    Interactive prompting is suppressed while the background refresh thread is
    active so reauthentication prompts cannot contend with an active terminal
    session (e.g. ssh).

    Args:
      workstation_name: str, full resource name of the workstation.
      initial_expiry: Optional datetime.datetime, expiry of the initially
        pushed credential.

    Yields:
      threading.Event signaled when the background refresh stops.
    """
    done = threading.Event()
    thread = threading.Thread(
        target=self._RunRefreshCredentialsLoop,
        args=(workstation_name, done),
        kwargs={'initial_expiry': initial_expiry},
        daemon=True,
    )
    properties.VALUES.PushInvocationValues()
    try:
      properties.VALUES.SetInvocationValue(
          properties.VALUES.core.disable_prompts, True, None
      )
      thread.start()
      yield done
    finally:
      done.set()
      properties.VALUES.PopInvocationValues()

  def _ParseSshFlags(self, args):
    """Obtain extra flags from the command arguments."""
    extra_flags = []
    if args.ssh_flag:
      for flag in args.ssh_flag:
        if flag and flag != '--':
          for flag_part in flag.split():
            extra_flags.append(flag_part)
    return extra_flags

  def _FetchAccessToken(self, workstation, threaded=False):
    """Fetches an access token for tunneling traffic to the workstation."""
    try:
      self.access_token = self.client.projects_locations_workstationClusters_workstationConfigs_workstations.GenerateAccessToken(
          self.messages.WorkstationsProjectsLocationsWorkstationClustersWorkstationConfigsWorkstationsGenerateAccessTokenRequest(
              workstation=workstation
          )
      ).accessToken
    except Error as e:
      if threaded:
        self.threading_event.set()
      log.error('Error fetching access token: {0}'.format(e))
      sys.exit(1)

  def _RefreshAccessToken(self, workstation, threaded=False):
    def Refresh():
      while True:
        time.sleep(2700)  # 45 minutes
        self._FetchAccessToken(workstation, threaded)

    t = threading.Thread(target=Refresh)
    t.daemon = True
    t.start()

  def _GetLocalHostPort(self, args):
    host = args.local_host_port.host or 'localhost'
    port = args.local_host_port.port or '0'
    return host, int(port)

  def _AcceptConnection(self, client, _):
    """Opens a WebSocket connection."""
    cert_reqs = ssl.CERT_REQUIRED
    ca_certs = certs.where()

    custom_ca_certs = properties.VALUES.core.custom_ca_certs_file.Get()
    no_validate = (
        properties.VALUES.auth.disable_ssl_validation.GetBool() or False
    )

    if no_validate:
      ca_certs = None
      cert_reqs = ssl.CERT_NONE
    if custom_ca_certs:
      ca_certs = custom_ca_certs

    server = websocket.WebSocketApp(
        'wss://%s/_workstation/tcp/%d' % (self.host, self.port),
        header={'Authorization': 'Bearer %s' % self.access_token},
        on_open=lambda ws: self._ForwardClientToServer(client, ws),
        on_data=lambda ws, data, op, finished: client.send(data),
        on_error=lambda ws, e: self._OnWebsocketError(client, e),
    )

    def Run():
      proxy_type = properties.VALUES.proxy.proxy_type.Get()
      if proxy_type == 'http' or proxy_type == 'http_no_tunnel':
        http_proxy_host = properties.VALUES.proxy.address.Get()
        http_proxy_port = properties.VALUES.proxy.port.Get()
        http_proxy_auth = (
            properties.VALUES.proxy.username.Get(),
            properties.VALUES.proxy.password.Get(),
        )

        server.run_forever(
            sslopt={
                'cert_reqs': cert_reqs,
                'ca_certs': ca_certs,
            },
            proxy_type='http',
            http_proxy_host=http_proxy_host,
            http_proxy_port=http_proxy_port,
            http_proxy_auth=http_proxy_auth,
        )
      else:
        server.run_forever(
            sslopt={
                'cert_reqs': cert_reqs,
                'ca_certs': ca_certs,
            },
            proxy_type=proxy_type,
        )

    t = threading.Thread(target=Run)
    t.daemon = True
    t.start()

  def _ForwardClientToServer(self, client, server):
    """Forwards data from the client to the server."""

    def Forward():
      while True:
        data = client.recv(4096)
        if not data:
          break
        try:
          server.send(data)
        except websocket_exceptions.WebSocketConnectionClosedException:
          log.error('Connection to Cloud Workstation lost.')
          break

    t = threading.Thread(target=Forward)
    t.daemon = True
    t.start()

  def _OnWebsocketError(self, client, error):
    """Handles WebSocket errors."""
    if (
        isinstance(error, websocket_exceptions.WebSocketBadStatusException)
        and error.status_code == 503
    ):
      log.error(
          'The workstation does not have a server running on port {0}.'.format(
              self.port
          )
      )
      client.close()
    elif isinstance(
        error, websocket_exceptions.WebSocketConnectionClosedException
    ):
      pass
    else:
      log.error('Error connecting to workstation: {0}'.format(error))
