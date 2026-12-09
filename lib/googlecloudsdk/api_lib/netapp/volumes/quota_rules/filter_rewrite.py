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
"""Filter expression rewrite backend for Cloud NetApp volume quota reports."""

from __future__ import annotations

from googlecloudsdk.core.resource import resource_expr_rewrite
from googlecloudsdk.core.resource import resource_lex
from googlecloudsdk.core.resource import resource_property


_VALID_QUOTA_TYPES = frozenset((
    'INDIVIDUAL_USER_QUOTA',
    'INDIVIDUAL_GROUP_QUOTA',
    'DEFAULT_USER_QUOTA',
    'DEFAULT_GROUP_QUOTA',
))

_NUMERIC_FIELDS = frozenset((
    'disk_limit_mib',
    'disk_used_bytes',
    'used_percent',
))

_NUMERIC_OPS = frozenset(('=', '<', '<=', '>', '>='))


def _QuoteString(value: str) -> str:
  """Returns an AIP-160 double-quoted string literal for value."""
  escaped = value.replace('\\', '\\\\').replace('"', '\\"')
  return f'"{escaped}"'


def _OrField(expression: str) -> str | None:
  """Returns 'type' or 'target' if expression is a single-field OR clause."""
  lex = resource_lex.Lexer(expression)
  field = None
  while True:
    token = lex.Token(' ()', balance_parens=True)
    if not token:
      return field
    if token == 'OR':
      continue
    if token == 'AND':
      return None
    if token.startswith('type='):
      token_field = 'type'
    elif token.startswith('target='):
      token_field = 'target'
    else:
      return None
    if field is not None and field != token_field:
      return None
    field = token_field


class Backend(resource_expr_rewrite.Backend):
  """NetApp quota report resource filter expression rewrite backend."""

  def RewriteOR(self, left, right):
    """Rewrites <left OR right> when both sides filter the same type/target."""
    left_field = _OrField(left)
    if left_field is None or left_field != _OrField(right):
      return None
    return f'{left} OR {right}'

  def RewriteNOT(self, expression):
    """Falls back to client-side filtering because backend rejects NOT."""
    del expression
    return None

  def RewriteTerm(self, key, op, operand, key_type):
    """Rewrites a supported <key op operand> term, or returns None."""
    del key_type
    name = resource_property.ConvertToSnakeCase(key)

    if name == 'type':
      if op != '=':
        return None
      values = operand if isinstance(operand, list) else [operand]
      if not values or any(not isinstance(value, str) for value in values):
        return None
      normalized = [value.upper() for value in values]
      if any(value not in _VALID_QUOTA_TYPES for value in normalized):
        return None
      return ' OR '.join(
          f'type="{value}"' for value in dict.fromkeys(normalized)
      )

    if name == 'target':
      if op != '=':
        return None
      values = operand if isinstance(operand, list) else [operand]
      if not values or any(
          not isinstance(value, str) or not value for value in values
      ):
        return None
      return ' OR '.join(
          f'target={_QuoteString(value)}' for value in dict.fromkeys(values)
      )

    if name in _NUMERIC_FIELDS:
      if (
          op not in _NUMERIC_OPS
          or not isinstance(operand, str)
          or not operand.isascii()
          or not operand.isdigit()
      ):
        return None
      bound = int(operand, 10)
      if op == '<' and bound == 0:
        return None
      return f'{name}{op}{bound}'

    return None
