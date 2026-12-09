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
"""Command decorator and helpers for Express resource labeling and sync."""

# gcloud-disable-gdu-domain

from __future__ import annotations

from collections.abc import Callable, Mapping
import dataclasses
import functools
import os
import stat
import types
from typing import Any

from googlecloudsdk.command_lib.express import discovery
from googlecloudsdk.command_lib.express import exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties

RESOURCE_LABEL_KEY = 'cloud-express-app'
_ACTION_CREATE = 'create'
_ACTION_DELETE = 'delete'
_ACTION_AUTH = 'auth'
_WEB_APPS_COLLECTION = 'firebase.projects.webApps'
_FIREBASE_API_VERSION = 'v1beta1'

TrackPredicate = Callable[[Any], bool]
LabelInjector = Callable[[Any, str], None]
ResourceExtractor = Callable[[Any, Any, str], list[str]]

_MAPS_API_SERVICES = frozenset({
    'addressvalidation.googleapis.com',
    'aerialview.googleapis.com',
    'airquality.googleapis.com',
    'areainsights.googleapis.com',
    'directions-backend.googleapis.com',
    'distance-matrix-backend.googleapis.com',
    'elevation-backend.googleapis.com',
    'geocoding-backend.googleapis.com',
    'geolocation.googleapis.com',
    'maps-android-backend.googleapis.com',
    'maps-backend.googleapis.com',
    'maps-embed-backend.googleapis.com',
    'maps-ios-backend.googleapis.com',
    'maptiles.googleapis.com',
    'navigationsdk.googleapis.com',
    'places-backend.googleapis.com',
    'places.googleapis.com',
    'placewidgets.googleapis.com',
    'pollen.googleapis.com',
    'roads.googleapis.com',
    'routeoptimization.googleapis.com',
    'routes.googleapis.com',
    'solar.googleapis.com',
    'static-maps-backend.googleapis.com',
    'street-view-image-backend.googleapis.com',
    'tile.googleapis.com',
    'timezone-backend.googleapis.com',
    'weather.googleapis.com',
})


@dataclasses.dataclass(frozen=True)
class TrackConfig:
  """Metadata describing how a `TrackCommand`-decorated `Run` is configured."""

  command_key: str
  should_track: TrackPredicate | None = None
  inject_label: LabelInjector | None = None
  extract_resources: ResourceExtractor | None = None


@dataclasses.dataclass(frozen=True)
class _HookRule:
  """Metadata describing how one tracked `gcloud` command maps to Express."""

  action: str
  field_name: str


_HOOK_RULES: Mapping[str, _HookRule] = types.MappingProxyType({
    'run.deploy': _HookRule(_ACTION_CREATE, 'runService'),
    'run.services.delete': _HookRule(_ACTION_DELETE, 'runService'),
    'firestore.databases.create': _HookRule(
        _ACTION_CREATE, 'firestoreDatabase'
    ),
    'firestore.databases.delete': _HookRule(
        _ACTION_DELETE, 'firestoreDatabase'
    ),
    'firebase.sql.services.create': _HookRule(_ACTION_CREATE, 'sqlService'),
    'firebase.sql.services.delete': _HookRule(_ACTION_DELETE, 'sqlService'),
    'storage.buckets.create': _HookRule(_ACTION_CREATE, 'storageBucket'),
    'storage.buckets.delete': _HookRule(_ACTION_DELETE, 'storageBucket'),
    'services.api-keys.create': _HookRule(_ACTION_CREATE, 'mapsApiKey'),
    'services.api-keys.delete': _HookRule(_ACTION_DELETE, 'mapsApiKey'),
    'firebase.auth.providers.enable': _HookRule(_ACTION_AUTH, 'auth'),
})


def _FiredataSyncErrors() -> tuple[type[BaseException], ...]:
  """Returns expected exception types for best-effort Firedata sync."""
  # pylint: disable=g-import-not-at-top
  from apitools.base.py import exceptions as apitools_exceptions
  from google.auth import exceptions as google_auth_exceptions
  from googlecloudsdk.core import exceptions as core_exceptions
  # pylint: enable=g-import-not-at-top

  return (
      core_exceptions.Error,
      apitools_exceptions.Error,
      google_auth_exceptions.GoogleAuthError,
      OSError,
      ValueError,
  )


def _CreateAppsClient(project_id: str) -> Any | None:
  """Constructs a Firedata `AppsClient`, or `None` in strict regional mode.

  Under `global` and `regional-preferred` modes, temporarily overrides
  `regional/endpoint_compatibility` to `NOT_SUPPORTED` so global Firedata calls
  succeed from `@base.RegionalEndpointsSupported` commands.

  Args:
    project_id: Express project ID billed via `X-Goog-User-Project`.

  Returns:
    A configured `AppsClient`, or `None` when
    `regional.IsRegionalEndpointRequired()` is `True` so strict
    `--endpoint-mode=regional` invocations never emit global Firedata RPCs.
  """
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.api_lib.firebase import apps as firebase_apps
  from googlecloudsdk.core.util import regional
  # pylint: enable=g-import-not-at-top

  if regional.IsRegionalEndpointRequired():
    log.debug(
        'Skipping global Firedata sync because strict regional endpoints are'
        ' required.'
    )
    return None

  properties.VALUES.PushInvocationValues()
  try:
    properties.VALUES.SetInvocationValue(
        properties.VALUES.regional.endpoint_compatibility,
        properties.constants.regional.NOT_SUPPORTED,
        None,
    )
    return firebase_apps.AppsClient(quota_project=project_id)
  finally:
    properties.VALUES.PopInvocationValues()


def _ValidatedClientApp(client_app: str, project_id: str) -> str | None:
  """Validates `client_app` as a `WebApp` resource in `project_id`."""
  if '?' in client_app or '#' in client_app:
    log.warning(
        'Ignoring invalid Express `clientApp` [%s]; skipping Firebase web app'
        ' sync.',
        client_app,
    )
    return None
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.core import resources
  # pylint: enable=g-import-not-at-top

  try:
    ref = resources.REGISTRY.Parse(
        client_app,
        params={'projectsId': project_id},
        collection=_WEB_APPS_COLLECTION,
        api_version=_FIREBASE_API_VERSION,
    )
  except resources.Error as e:
    log.warning(
        'Ignoring invalid Express `clientApp` [%s]: %s; skipping Firebase web'
        ' app sync.',
        client_app,
        e,
    )
    return None
  if ref.projectsId != project_id:
    log.warning(
        'Express `clientApp` [%s] belongs to project [%s], not [%s]; skipping'
        ' Firebase web app sync.',
        client_app,
        ref.projectsId,
        project_id,
    )
    return None
  return ref.RelativeName()


def _ActiveProject(args: Any) -> str | None:
  """Returns `--project` from `args` if set, else active `core/project`."""
  return getattr(args, 'project', None) or properties.VALUES.core.project.Get()


def _LoadActiveExpressFile() -> Any | None:
  """Loads the nearest regular `cloud-express.yaml` when tracking is active.

  Returns:
    The loaded `ExpressFile`, or `None` when running in a non-default universe,
    when no regular `cloud-express.yaml` exists in the current directory
    hierarchy, or when the discovered path or file contents fail validation.
  """
  if not properties.IsDefaultUniverse():
    return None
  try:
    path, exists = discovery.ResolveExpressPath()
  except (exceptions.ExpressFileError, OSError) as e:
    log.debug(
        'Ignoring invalid `%s` path: %s', discovery.EXPRESS_FILENAME, e
    )
    return None
  if not exists:
    return None
  try:
    file_stat = os.lstat(path)
  except OSError as e:
    log.debug('Ignoring unreadable `%s` path: %s', path, e)
    return None
  if not stat.S_ISREG(file_stat.st_mode):
    log.debug(
        'Ignoring non-regular `%s` path: %s', discovery.EXPRESS_FILENAME, path
    )
    return None

  # Lazy-import metadata (ruamel.yaml) only after a regular file is found.
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express import metadata
  # pylint: enable=g-import-not-at-top

  try:
    return metadata.ExpressFile.Load(path)
  except exceptions.ExpressFileError as e:
    log.warning('Ignoring invalid `%s`: %s', metadata.EXPRESS_FILENAME, e)
    return None


def _TargetsMapsApi(args: Any) -> bool:
  """Returns whether `args.api_target` includes a Google Maps Platform API."""
  for target in getattr(args, 'api_target', None) or ():
    if isinstance(target, Mapping):
      service = target.get('service')
      if isinstance(service, str) and service.lower() in _MAPS_API_SERVICES:
        return True
  return False


def _ExtractApiKeyCreateNames(result: Any) -> list[str]:
  """Extracts created API key resource names from LRO `result`."""
  response_msg = getattr(result, 'response', None)
  if response_msg is not None:
    # pylint: disable=g-import-not-at-top
    from apitools.base.py import encoding
    # pylint: enable=g-import-not-at-top

    payload = encoding.MessageToPyValue(response_msg)
    if isinstance(payload, Mapping) and isinstance(payload.get('name'), str):
      return [payload['name']]
  if isinstance(result, Mapping) and isinstance(result.get('name'), str):
    return [result['name']]
  return []


def _ExtractResourceNames(
    command_key: str,
    args: Any,
    result: Any,
    project_id: str,
    extract_resources: ResourceExtractor | None = None,
    tracked_maps_api_key: str | None = None,
) -> list[str]:
  """Extracts canonical resource names targeted by `command_key`."""
  if extract_resources is not None:
    return extract_resources(args, result, project_id)

  if command_key == 'firestore.databases.create':
    db_id = getattr(args, 'database', None) or '(default)'
    return [f'projects/{project_id}/databases/{db_id}']

  if command_key == 'firestore.databases.delete':
    db_id = getattr(args, 'database', None)
    return [f'projects/{project_id}/databases/{db_id}'] if db_id else []

  if command_key in (
      'firebase.sql.services.create',
      'firebase.sql.services.delete',
  ):
    service = getattr(args, 'service', None)
    if not service:
      return []
    if service.startswith('projects/'):
      normalized = service.rstrip('/')
      parts = normalized.split('/')
      if (
          len(parts) == 6
          and parts[1] == project_id
          and parts[2] == 'locations'
          and parts[3]
          and parts[4] == 'services'
          and parts[5]
      ):
        return [normalized]
      return []
    location = getattr(args, 'location', None)
    if not location:
      return []
    return [f'projects/{project_id}/locations/{location}/services/{service}']

  if command_key == 'services.api-keys.create':
    if not _TargetsMapsApi(args):
      return []
    return _ExtractApiKeyCreateNames(result)

  if command_key == 'services.api-keys.delete':
    concepts = getattr(args, 'CONCEPTS', None)
    key_concept = getattr(concepts, 'key', None)
    key_ref = key_concept.Parse() if key_concept is not None else None
    if key_ref is None:
      return []
    ref_project = getattr(key_ref, 'projectsId', None)
    if ref_project and ref_project != project_id:
      if not (
          ref_project.isdigit()
          and tracked_maps_api_key
          and tracked_maps_api_key.startswith(f'projects/{ref_project}/')
      ):
        return []
    return [key_ref.RelativeName()]

  return []


def _ApplySingleSlotCreate(
    express_file: Any,
    field_name: str,
    candidates: list[str],
) -> bool:
  """Records the first matching/empty candidate or warns on slot collision."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express import metadata
  # pylint: enable=g-import-not-at-top

  changed = False
  for candidate in candidates:
    recorded = express_file.GetField(field_name)
    if recorded is None:
      express_file.Update(fields={field_name: candidate})
      changed = True
    elif isinstance(recorded, str) and metadata.ResourcesMatch(
        field_name, recorded, candidate
    ):
      if recorded != candidate:
        express_file.Update(fields={field_name: candidate})
        changed = True
    else:
      log.warning(
          '`%s` at [%s] already tracks `%s`=[%s]; keeping existing entry and'
          ' not overwriting with [%s].',
          metadata.EXPRESS_FILENAME,
          express_file.path,
          field_name,
          recorded,
          candidate,
      )
  return changed


def _ApplySingleSlotDelete(
    express_file: Any,
    field_name: str,
    candidates: list[str],
    project_id: str,
) -> bool:
  """Clears `field_name` when one of `candidates` matches the tracked value."""
  # pylint: disable=g-import-not-at-top
  from googlecloudsdk.command_lib.express import metadata
  # pylint: enable=g-import-not-at-top

  recorded = express_file.GetField(field_name)
  if not isinstance(recorded, str):
    return False
  if not any(
      metadata.ResourcesMatch(field_name, recorded, candidate)
      for candidate in candidates
  ):
    return False
  if express_file.project_id is None:
    express_file.Update(project_id=project_id)
  return express_file.ClearField(field_name)


def _HandleFirebaseAuthEnable(
    express_file: Any,
    args: Any,
    result: Any,
    project_id: str,
) -> tuple[bool, Any | None]:
  """Updates `auth` and `oauthClient` after `firebase auth providers enable`."""
  app_arg = getattr(args, 'app', None)
  if express_file.client_app and app_arg:
    if app_arg not in (express_file.firebase_app_id, express_file.client_app):
      log.warning(
          'Firebase app [%s] differs from Express `clientApp` [%s] in [%s];'
          ' skipping Express auth tracking.',
          app_arg,
          express_file.client_app,
          express_file.path,
      )
      return False, None

  before = express_file.ToDict()
  express_file.Update(auth=True)

  oauth_client = getattr(args, 'client_id', None)
  if not oauth_client and isinstance(result, Mapping):
    raw_client = result.get('clientId') or result.get('oauthClientId')
    if isinstance(raw_client, str) and raw_client:
      oauth_client = raw_client

  fetched_web_app = None
  if not oauth_client and express_file.client_app:
    validated_app = _ValidatedClientApp(express_file.client_app, project_id)
    if validated_app is not None:
      try:
        apps_client = _CreateAppsClient(project_id)
        if apps_client is not None:
          fetched_web_app = apps_client.GetWebApp(validated_app)
      except _FiredataSyncErrors() as e:
        log.debug(
            'Unable to inspect WebApp oauthLinks on [%s]: %s',
            validated_app,
            e,
            exc_info=True,
        )
      if fetched_web_app is not None and fetched_web_app.oauthLinks:
        link_client = fetched_web_app.oauthLinks[-1].oauthClientId
        if isinstance(link_client, str) and link_client:
          oauth_client = link_client

  if oauth_client:
    _ApplySingleSlotCreate(express_file, 'oauthClient', [oauth_client])

  return express_file.ToDict() != before, fetched_web_app


def _SyncWebAppLabels(
    express_file: Any,
    project_id: str,
    existing_web_app: Any | None = None,
) -> None:
  """Best-effort syncs Express labels onto `express_file.client_app`.

  Args:
    express_file: Loaded `ExpressFile` whose fields should be mirrored as
      `express.cloud/*` labels.
    project_id: Express project ID billed via `X-Goog-User-Project`.
    existing_web_app: Previously fetched Firedata `WebApp` message to reuse, or
      `None` to fetch the current `WebApp` before patching labels.
  """
  if not express_file.client_app:
    return
  validated_app = _ValidatedClientApp(express_file.client_app, project_id)
  if validated_app is None:
    return
  try:
    apps_client = _CreateAppsClient(project_id)
    if apps_client is None:
      return
    apps_client.PatchWebAppLabels(
        validated_app,
        express_file.ToExpressLabels(),
        existing_web_app=existing_web_app,
    )
  except _FiredataSyncErrors() as e:
    log.debug(
        'Failed to sync Express labels on [%s]: %s',
        validated_app,
        e,
        exc_info=True,
    )
    log.warning(
        'Updated [%s], but failed to sync Express app labels to Firebase web'
        ' app [%s]: %s. Run `gcloud alpha express init` to retry.',
        express_file.path,
        validated_app,
        e,
    )


def _PreRun(
    args: Any,
    inject_label: LabelInjector | None = None,
) -> tuple[Any, str] | None:
  """Defaults `core/project`, injects labels, and returns Express state."""
  try:
    express_file = _LoadActiveExpressFile()
    if express_file is None:
      return None
    express_project = express_file.EffectiveProjectId()
    if not express_project:
      return None

    active_project = _ActiveProject(args)
    if not active_project:
      properties.VALUES.SetInvocationValue(
          properties.VALUES.core.project, express_project, None
      )
      log.status.Print(
          f'Using Express project [{express_project}] from'
          f' [{express_file.path}].'
      )
    elif active_project != express_project:
      log.warning(
          'Active project [%s] differs from Express project [%s] in [%s];'
          ' skipping Express resource tracking.',
          active_project,
          express_project,
          express_file.path,
      )
      return None

    if args is not None and express_file.app_slug and inject_label is not None:
      inject_label(args, express_file.app_slug)
    return express_file, express_project
  # Express tracking must never abort or fail the wrapped gcloud command.
  except Exception as e:  # pylint: disable=broad-except
    log.debug('Express pre-run hook failed: %s', e, exc_info=True)
    return None


def _PostRun(
    command_key: str,
    express_file: Any,
    express_project: str,
    args: Any,
    result: Any = None,
    extract_resources: ResourceExtractor | None = None,
) -> None:
  """Synchronizes `cloud-express.yaml` and Firedata `WebApp.labels`."""
  rule = _HOOK_RULES[command_key]
  if (
      (
          args is not None
          and args.IsKnownAndSpecified('async_')
          and getattr(args, 'async_', False)
      )
      or getattr(args, 'dry_run', False)
      or getattr(args, 'validate_only', False)
  ):
    return

  try:
    active_project = _ActiveProject(args)
    if active_project and active_project != express_project:
      return

    existing_web_app = None
    if rule.action == _ACTION_AUTH:
      changed, existing_web_app = _HandleFirebaseAuthEnable(
          express_file, args, result, express_project
      )
    else:
      candidates = _ExtractResourceNames(
          command_key,
          args,
          result,
          express_project,
          extract_resources=extract_resources,
          tracked_maps_api_key=express_file.maps_api_key,
      )
      if not candidates:
        return
      if rule.action == _ACTION_CREATE:
        changed = _ApplySingleSlotCreate(
            express_file, rule.field_name, candidates
        )
      else:
        changed = _ApplySingleSlotDelete(
            express_file, rule.field_name, candidates, express_project
        )

    if not changed:
      return
    express_file.Save()
    _SyncWebAppLabels(
        express_file, express_project, existing_web_app=existing_web_app
    )
  # Express tracking must never abort or fail the wrapped gcloud command.
  except Exception as e:  # pylint: disable=broad-except
    log.debug('Express post-run hook failed: %s', e, exc_info=True)
    log.warning(
        'Command succeeded, but failed to update Express metadata: %s. Run'
        ' `gcloud alpha express init` to retry.',
        e,
    )


def _ShouldTrack(should_track: TrackPredicate | None, args: Any) -> bool:
  """Evaluates optional `should_track` predicate without aborting commands."""
  if should_track is None:
    return True
  try:
    return bool(should_track(args))
  # Express tracking must never abort or fail the wrapped gcloud command.
  except Exception as e:  # pylint: disable=broad-except
    log.debug('Express should_track predicate failed: %s', e, exc_info=True)
    return False


def TrackCommand(
    command_key: str,
    *,
    should_track: TrackPredicate | None = None,
    inject_label: LabelInjector | None = None,
    extract_resources: ResourceExtractor | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
  """Decorates a Calliope `Command.Run(self, args)` for Express tracking.

  Before `Run` executes, defaults `core/project` from the nearest
  `cloud-express.yaml` (when unset) and invokes `inject_label` if supplied.
  After `Run` succeeds with `exit_code == 0`, updates `cloud-express.yaml` and
  syncs Firedata `WebApp.labels`.

  Args:
    command_key: Track-agnostic command identifier in `_HOOK_RULES` (for
      example, `'run.deploy'` or `'storage.buckets.create'`).
    should_track: Optional predicate `(args) -> bool` evaluated before pre-run;
      when `False`, both pre-run and post-run tracking are skipped silently.
    inject_label: Optional callback `(args, app_slug) -> None` invoked before
      `Run` to attach `cloud-express-app=<app_slug>` onto command args.
    extract_resources: Optional callback `(args, result, project_id) ->
      list[str]` invoked after `Run` to extract canonical resource names.

  Returns:
    A decorator wrapping a `Command.Run(self, args)` method.

  Raises:
    ValueError: If `command_key` is not a registered Express-tracked command.
  """
  if command_key not in _HOOK_RULES:
    raise ValueError(f'Unknown Express-tracked command: {command_key!r}')

  config = TrackConfig(
      command_key=command_key,
      should_track=should_track,
      inject_label=inject_label,
      extract_resources=extract_resources,
  )

  def _Decorator(func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(func)
    def _Wrapped(self: Any, args: Any, *extra_args: Any, **kwargs: Any) -> Any:
      if not _ShouldTrack(should_track, args):
        return func(self, args, *extra_args, **kwargs)
      active_express = _PreRun(args, inject_label=inject_label)
      result = func(self, args, *extra_args, **kwargs)
      if active_express is not None and not getattr(self, 'exit_code', 0):
        express_file, express_project = active_express
        hook_result = (
            None if isinstance(result, types.GeneratorType) else result
        )
        _PostRun(
            command_key,
            express_file,
            express_project,
            args,
            hook_result,
            extract_resources=extract_resources,
        )
      return result

    _Wrapped.express_track_config = config
    return _Wrapped

  return _Decorator
