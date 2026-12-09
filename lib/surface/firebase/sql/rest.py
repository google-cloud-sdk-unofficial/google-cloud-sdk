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
"""Command to send HTTP requests to a Firebase SQL Connect PostgREST endpoint."""

from __future__ import annotations

import json
import sys
import typing

from googlecloudsdk.api_lib.firebase import sql as sql_util
from googlecloudsdk.calliope import actions
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.firebase.sql import flags
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import properties
from googlecloudsdk.core.console import console_io


@typing.overload
def _ReadFileOrInline(
    raw_value: str | None, *, binary: typing.Literal[True]
) -> bytes | None: ...


@typing.overload
def _ReadFileOrInline(
    raw_value: str | None, *, binary: typing.Literal[False]
) -> str | None: ...


def _ReadFileOrInline(
    raw_value: str | None, *, binary: bool
) -> bytes | str | None:
  """Reads a flag value from `@file` / `@-` or returns an inline value.

  Args:
    raw_value: Inline value, `@file` / `@-` path, or None.
    binary: If True, reads raw bytes from `@file` / `@-` or UTF-8-encodes an
      inline string; if False, reads or returns UTF-8 text.

  Returns:
    Raw bytes (when `binary` is True), UTF-8 text (when `binary` is False), or
    None if `raw_value` is None.
  """
  if raw_value is None:
    return None
  if raw_value.startswith('@'):
    if len(raw_value) == 1:
      raise core_exceptions.Error("Missing file path after '@' prefix.")
    return console_io.ReadFromFileOrStdin(raw_value[1:], binary=binary)
  return raw_value.encode('utf-8') if binary else raw_value


@base.RegionalEndpointsNotSupported
@base.DefaultUniverseOnly
@base.ReleaseTracks(base.ReleaseTrack.ALPHA)
class Rest(base.Command):
  """Make an authenticated HTTP request to a service's PostgREST endpoint."""

  detailed_help = {
      'DESCRIPTION': (
          """\
          {command} sends an HTTP request to a Firebase SQL Connect service's
          PostgREST endpoint
          (`/v1/projects/{project}/locations/{location}/services/{service}/postgrest/...`)
          using `curl`-like flags.

          By default, `{command}` authenticates with the active `gcloud` CLI
          credentials and scopes quota billing (`X-Goog-User-Project`) to the
          target project, executing with administrative `service_role`
          privileges (bypassing PostgreSQL Row-Level Security).

          To test PostgreSQL table/function grants and Row-Level Security (RLS)
          policies as an end user or unauthenticated visitor, pass
          `--impersonate-auth-claims` or `--impersonate-unauthenticated`.
      """
      ),
      'EXAMPLES': (
          """\
          To query open tasks from the `todos` table:

            $ {command} "todos?done=eq.false&select=id,task" --service=my-service --location=us-central1

          To insert a row and return the inserted representation:

            $ {command} todos --service=my-service --location=us-central1 --header="Prefer: return=representation" --json='{"task": "Deploy to production"}'

          To update matching rows with `PATCH`:

            $ {command} "todos?id=eq.1" --service=my-service --location=us-central1 --request=PATCH --header="Prefer: return=representation" --data='{"done": true}'

          To invoke a PostgreSQL function exposed at `/rpc/complete_all_todos`:

            $ {command} rpc/complete_all_todos --service=my-service --location=us-central1 --json='{"owner_id": "user-123"}'

          To verify Row-Level Security (RLS) as Firebase Auth user `user-123`:

            $ {command} "orders?select=*" --service=my-service --location=us-central1 --impersonate-auth-claims='{"sub":"user-123"}'

          To verify Row-Level Security (RLS) as an unauthenticated (`anon`) visitor:

            $ {command} "orders?select=*" --service=my-service --location=us-central1 --impersonate-unauthenticated
      """
      ),
  }

  @classmethod
  def Args(cls, parser):
    parser.add_argument(
        'path',
        help=(
            'PostgREST relative path and optional query string under the'
            " service's `/postgrest` endpoint (for example,"
            ' `todos?select=id,task&done=eq.false`, `/todos`, or'
            ' `rpc/calculate_total`).'
        ),
    )
    flags.AddLocationFlag(parser, required=True)
    flags.AddServiceFlag(parser, required=True)

    body_group = parser.add_group(
        mutex=True,
        help='HTTP request body options.',
    )
    body_group.add_argument(
        '--data',
        metavar='DATA',
        suggestion_aliases=['--body', '--data-raw', '--data-binary'],
        help=(
            'HTTP request body payload (mirrors `curl --data`). Prefix with'
            ' `@` to read bytes from a file (for example, `@rows.json`) or'
            ' `@-` to read from standard input. Defaults `--request` to `POST`'
            ' when omitted, and sets `Content-Type: application/json` unless'
            ' overridden via `--header`.'
        ),
    )
    body_group.add_argument(
        '--json',
        metavar='JSON',
        suggestion_aliases=['--json-data'],
        help=(
            'JSON HTTP request body payload (mirrors `curl --json`). Prefix'
            ' with `@` to read bytes from a file (for example, `@rows.json`)'
            ' or `@-` to read from standard input. Defaults `--request` to'
            ' `POST` when omitted, and sets both'
            ' `Content-Type: application/json` and `Accept: application/json`'
            ' unless overridden via `--header`.'
        ),
    )

    impersonate_group = parser.add_group(
        mutex=True,
        help=(
            'Firebase Auth impersonation options for testing PostgreSQL grants'
            ' and Row-Level Security (RLS) policies via the'
            ' `X-Firebase-Auth-Impersonate` header. Requires Cloud IAM'
            ' authentication; when omitted, Cloud IAM requests run with'
            ' administrative `service_role` privileges.'
        ),
    )
    impersonate_group.add_argument(
        '--impersonate-auth-claims',
        metavar='CLAIMS_JSON',
        suggestion_aliases=['--impersonate-claims', '--auth-claims'],
        help=(
            'JSON object of Firebase Auth JWT claims to impersonate as an'
            ' `authenticated` user (must include a non-empty `sub` claim, for'
            ' example, `\'{"sub":"user-123","email_verified":true}\'`). Prefix'
            ' with `@` to read from a file or `@-` to read from standard input.'
        ),
    )
    impersonate_group.add_argument(
        '--impersonate-unauthenticated',
        action='store_true',
        default=False,
        suggestion_aliases=['--impersonate-anon', '--unauthenticated'],
        help=(
            'Impersonate an unauthenticated (`anon`) visitor to test public'
            ' access and Row-Level Security (sets'
            ' `X-Firebase-Auth-Impersonate: {"unauthenticated":true}`).'
        ),
    )

    parser.add_argument(
        '--head',
        action='store_true',
        default=False,
        help=(
            'Send a `HEAD` request (unless `--request` specifies another'
            ' method) and include the HTTP status line and response headers in'
            ' the output (mirrors `curl --head`).'
        ),
    )
    parser.add_argument(
        '--header',
        action='append',
        metavar='HEADER',
        suggestion_aliases=['--headers', '--http-headers'],
        help=(
            'HTTP request header in `Name: Value` format (mirrors'
            ' `curl --header`). Can be specified multiple times (for example,'
            ' `--header="Prefer: return=representation"` or'
            ' `--header="Range: 0-9"`).'
        ),
    )
    parser.add_argument(
        '--include',
        hidden=True,
        default=False,
        action=actions.DeprecationAction(
            '--include',
            warn=(
                'Flag {flag_name} is deprecated. Use --show-headers instead.'
            ),
            removed=False,
            action='store_true',
        ),
        help=(
            'Include the HTTP status line and response headers in the output'
            ' before the response body (deprecated alias for `--show-headers`,'
            ' mirrors `curl --include`).'
        ),
    )
    parser.add_argument(
        '--request',
        metavar='METHOD',
        suggestion_aliases=['--verb', '--method'],
        help=(
            'HTTP request method to use (mirrors `curl --request`): `GET`,'
            ' `POST`, `PATCH`, `PUT`, `DELETE`, `HEAD`, or `OPTIONS`'
            ' (case-insensitive). Defaults to `HEAD` when `--head` is set,'
            ' `POST` when `--data` or `--json` is set, and `GET` otherwise.'
        ),
    )
    parser.add_argument(
        '--show-headers',
        action='store_true',
        default=False,
        help=(
            'Include the HTTP status line and response headers in the output'
            ' before the response body (mirrors `curl --show-headers`).'
        ),
    )
    parser.add_argument(
        '--url-query',
        action='append',
        metavar='PARAM',
        suggestion_aliases=['--query-param'],
        help=(
            'Query parameter to append to the request URL (mirrors'
            ' `curl --url-query`). Can be specified multiple times.'
            ' `key=value` entries URL-encode the key and value; prefix with `+`'
            ' (for example, `+select=id,task`) to append a raw pre-encoded'
            ' query segment.'
        ),
    )

  def Run(self, args):
    project_id = properties.VALUES.core.project.Get(required=True)
    data_bytes = _ReadFileOrInline(args.data, binary=True)
    json_bytes = _ReadFileOrInline(args.json, binary=True)
    claims_json = _ReadFileOrInline(args.impersonate_auth_claims, binary=False)

    client = sql_util.SqlClient()
    response = client.RestRequest(
        project_id=project_id,
        location=args.location,
        service_id=args.service,
        path=args.path,
        method=args.request,
        headers=args.header,
        data=data_bytes,
        json_data=json_bytes,
        url_query=args.url_query,
        head=args.head,
        impersonate_unauthenticated=args.impersonate_unauthenticated,
        impersonate_auth_claims=claims_json,
    )

    show_headers = bool(args.show_headers or args.include or args.head)
    if not args.IsSpecified('format'):
      if properties.VALUES.core.user_output_enabled.GetBool():
        if show_headers:
          status_line = (
              f'HTTP/1.1 {response.status_code} {response.reason}'.rstrip()
              + '\n'
          )
          sys.stdout.buffer.write(status_line.encode('utf-8'))
          for name, val in response.headers:
            sys.stdout.buffer.write(f'{name}: {val}\n'.encode('utf-8'))
          sys.stdout.buffer.write(b'\n')
        if response.content:
          sys.stdout.buffer.write(response.content)
        sys.stdout.buffer.flush()
      return None

    parsed_body = None
    if response.content.strip():
      try:
        decoded_body = response.content.decode('utf-8')
      except UnicodeDecodeError as e:
        raise core_exceptions.Error(
            'Cannot apply --format to a non-UTF-8 HTTP response body.'
        ) from e
      try:
        parsed_body = json.loads(decoded_body)
      except ValueError as e:
        raise core_exceptions.Error(
            'No JSON object could be decoded from the HTTP response body:\n'
            + decoded_body
        ) from e

    if show_headers:
      return {
          'statusCode': response.status_code,
          'reason': response.reason,
          'headers': dict(response.headers),
          'body': parsed_body,
      }
    return parsed_body
