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
"""Common flags for Firebase SQL Connect commands."""


def AddLocationFlag(parser, required=True):
  """Adds the --location flag."""
  parser.add_argument(
      '--location',
      required=required,
      help='Google Cloud region (e.g. us-central1).',
  )


def AddServicePositionalArg(parser):
  """Adds the positional service argument."""
  parser.add_argument(
      'service',
      help='Firebase SQL Connect service ID.',
  )


def AddServiceFlag(parser, required=True):
  """Adds the --service flag."""
  parser.add_argument(
      '--service',
      required=required,
      help='Firebase SQL Connect service ID.',
  )


def AddSqlSourceDirFlag(parser, is_update=False):
  """Adds the --sql-source-dir flag."""
  help_text = (
      'Path to the local SQL root directory (for example, `./sql`), not its'
      ' `migrations/` subdirectory. Only migration files matching'
      ' `SQL_SOURCE_DIR/migrations/TIMESTAMP_NAME.sql` are loaded, where'
      " ``TIMESTAMP'' is a valid 14-digit UTC timestamp"
      " (``YYYYMMDDHHMMSS'') and ``NAME'' contains only ASCII letters,"
      ' digits, underscores, and hyphens (for example,'
      ' `./sql/migrations/20261201120000_create_users.sql`).\n\n'
      'Migrations run in chronological timestamp order inside a transaction by'
      ' default. For statements that cannot run inside a transaction (such as'
      ' `CREATE INDEX CONCURRENTLY`), add `-- firebase: transaction=false` at'
      ' the top of the file before the first statement and deploy it as the'
      ' only pending migration. Limits: 1 MiB per migration file and 4 MiB'
      ' total per request.'
  )
  if is_update:
    help_text += (
        '\n\n'
        'Keep previously applied migration files unchanged in `migrations/`'
        ' alongside new files with strictly newer 14-digit UTC timestamps.'
        ' Do not edit, rename, or omit applied migrations newer than the'
        ' oldest file in `migrations/`. Older applied migrations before the'
        ' oldest submitted file may be omitted to trim history. Violating'
        ' these rules fails with `FAILED_PRECONDITION`.\n\n'
        'If local migration files are missing or out of sync, run `gcloud'
        ' alpha firebase sql services describe` to inspect applied'
        ' migrations (`version`, `name`, `appliedAt`, and `statements`) and'
        ' reconstruct `VERSION_NAME.sql` files.'
    )
  parser.add_argument(
      '--sql-source-dir',
      help=help_text,
  )

