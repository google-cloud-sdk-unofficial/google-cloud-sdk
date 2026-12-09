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
"""IAM policy helpers for Google Distributed Cloud connected zones."""

from typing import Any

from googlecloudsdk.calliope.concepts import concepts
from googlecloudsdk.command_lib.iam import iam_util
from googlecloudsdk.command_lib.util.apis import yaml_data
from googlecloudsdk.command_lib.util.concepts import concept_parsers
from googlecloudsdk.core import exceptions

_API_VERSION = 'v1alpha'
_ZONE_RESOURCE_PATH = 'edge_cloud.zone.projzone'

_PREFIX_TO_PRINCIPAL_FIELD = {
    'user': 'user',
    'serviceaccount': 'serviceAccount',
    'group': 'group',
}


class InvalidMemberError(exceptions.Error):
  """The --member flag cannot be parsed into a Principal."""


def AddZoneResourceArg(parser: Any, verb: str) -> None:
  """Registers the positional zone resource arg plus --project / --location.

  Args:
    parser: Calliope argument parser to register the zone resource arg on.
    verb: Action phrase describing the command operation (for example, 'to add
      the IAM policy binding to').
  """
  zone_data = yaml_data.ResourceYAMLData.FromPath(_ZONE_RESOURCE_PATH)
  concept_parsers.ConceptParser.ForResource(
      'zone',
      concepts.ResourceSpec.FromYaml(
          zone_data.GetData(), api_version=_API_VERSION
      ),
      'The Google Distributed Cloud connected zone {0}.'.format(verb),
      required=True,
  ).AddToParser(parser)


def ParseMember(member: str) -> tuple[str, str]:
  """Splits `--member` into a Principal field name and an identifier.

  Args:
    member: Raw `--member` flag value in `PREFIX:IDENTIFIER` form.

  Returns:
    A `(field, identifier)` tuple where `field` is one of `'user'`,
    `'serviceAccount'`, or `'group'`, and `identifier` is the stripped
    principal identifier.

  Raises:
    InvalidMemberError: If `member` lacks a `:` separator, uses an unsupported
      prefix, or has an empty identifier.
  """
  if ':' not in member:
    raise InvalidMemberError(
        'Invalid --member [{0}]. Expected format PREFIX:IDENTIFIER where '
        'PREFIX is one of user, serviceAccount, group.'.format(member)
    )

  prefix, identifier = member.split(':', 1)
  normalized = prefix.strip().lower().replace('_', '').replace('-', '')

  if normalized not in _PREFIX_TO_PRINCIPAL_FIELD:
    raise InvalidMemberError(
        'Invalid --member prefix [{0}]. Supported prefixes for Google '
        'Distributed Cloud zones are: user, serviceAccount, group.'.format(
            prefix
        )
    )

  identifier = identifier.strip()
  if not identifier:
    raise InvalidMemberError(
        'Invalid --member [{0}]. The identifier after the prefix is '
        'empty.'.format(member)
    )

  return _PREFIX_TO_PRINCIPAL_FIELD[normalized], identifier


def _MatchingPrincipal(
    binding: Any, role: str, field: str, identifier: str
) -> Any | None:
  """Finds a Principal in `binding` matching `(role, field, identifier)`.

  Args:
    binding: Edgecontainer `Binding` message to inspect.
    role: Target IAM role name.
    field: `Principal` attribute name (`'user'`, `'serviceAccount'`, or
      `'group'`).
    identifier: Principal identifier to match against.

  Returns:
    The matching `Principal` message, or `None` when `binding.role != role` or
    no `Principal` in `binding.members` matches `(field, identifier)`.
  """
  if binding.role != role:
    return None
  for principal in binding.members:
    if getattr(principal, field, None) == identifier:
      return principal
  return None


def AddBindingToZoneIamPolicy(
    messages: Any, policy: Any, member: str, role: str
) -> bool:
  """Adds a binding to a zone IAM policy in place.

  Args:
    messages: Edgecontainer apitools messages module.
    policy: Edgecontainer `IamPolicy` message, mutated in place if a new
      binding or member is added.
    member: Raw `--member` flag value in `PREFIX:IDENTIFIER` form.
    role: IAM role name to grant.

  Returns:
    `True` if a binding or member was added to `policy`, or `False` if the
    `(member, role)` binding already existed.

  Raises:
    InvalidMemberError: If `member` cannot be parsed into a `Principal`.
  """
  field, identifier = ParseMember(member)

  for binding in policy.bindings:
    if _MatchingPrincipal(binding, role, field, identifier) is not None:
      return False

  principal = messages.Principal(**{field: identifier})

  for binding in policy.bindings:
    if binding.role == role:
      binding.members.append(principal)
      return True

  policy.bindings.append(messages.Binding(members=[principal], role=role))
  return True


def RemoveBindingFromZoneIamPolicy(
    policy: Any, member: str, role: str
) -> None:
  """Removes a binding from a zone IAM policy in place.

  Prunes any binding whose member list becomes empty after removal.

  Args:
    policy: Edgecontainer `IamPolicy` message, mutated in place.
    member: Raw `--member` flag value in `PREFIX:IDENTIFIER` form.
    role: IAM role name to revoke.

  Raises:
    InvalidMemberError: If `member` cannot be parsed into a `Principal`.
    iam_util.IamPolicyBindingNotFound: If no binding matches `(member, role)`.
  """
  field, identifier = ParseMember(member)

  found = False
  for binding in policy.bindings:
    match = _MatchingPrincipal(binding, role, field, identifier)
    if match is not None:
      binding.members.remove(match)
      found = True
      break
  if not found:
    raise iam_util.IamPolicyBindingNotFound(
        'Policy binding with the specified principal and role not found!'
    )

  policy.bindings[:] = [
      binding for binding in policy.bindings if binding.members
  ]
