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
"""Flags and helpers for Filestore volume commands."""

import re

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions
from googlecloudsdk.calliope.concepts import concepts
from googlecloudsdk.command_lib.util.apis import yaml_data
from googlecloudsdk.command_lib.util.concepts import concept_parsers

API_VERSION = 'v1beta1'

_ACCESS_MODES = {
    'read-only': 'READ_ONLY',
    'read-write': 'READ_WRITE',
}
_SQUASH_MODES = {
    'no-root-squash': 'NO_ROOT_SQUASH',
    'root-squash': 'ROOT_SQUASH',
}

IP_ACL_HELP = """\
An IP ACL for the volume. Repeat the flag to add more than one ACL. Each ACL
accepts these keys:

*ip-ranges*::: Required. IP addresses or CIDR ranges that can access the
volume, separated by `;`, for example `10.0.0.0/24;10.0.1.5`. Quote the value
so the shell does not interpret `;`.

*access-mode*::: Either `read-only` or `read-write`.

*squash-mode*::: Either `no-root-squash` or `root-squash`.

*anon-uid*::: The user ID that root is mapped to when `squash-mode` is
`root-squash`.

*anon-gid*::: The group ID that root is mapped to when `squash-mode` is
`root-squash`.
:::
"""


def VolumeQuotaType():
  """Returns a parser for volume quota sizes that yields an integer in MiB."""
  return arg_parsers.BinarySize(
      lower_bound='100MiB',
      upper_bound='100GiB',
      default_unit='MiB',
      target_unit='MiB',
  )


def GetVolumeResourceSpec():
  """Returns the positional volume resource spec from resources.yaml.

  Returns:
    concepts.ResourceSpec, the spec of a Filestore volume resource.
  """
  return concepts.ResourceSpec.FromYaml(
      yaml_data.ResourceYAMLData.FromPath('filestore.volume').GetData(),
      is_positional=True,
      api_version=API_VERSION,
  )


def AddVolumeResourceArg(parser, verb):
  """Adds the positional VOLUME resource argument to the parser.

  Args:
    parser: The argparse parser.
    verb: str, the action performed on the volume, used in the help text.
  """
  concept_parsers.ConceptParser.ForResource(
      'volume',
      GetVolumeResourceSpec(),
      'The Filestore volume to {}.'.format(verb),
      required=True,
  ).AddToParser(parser)


def _ChoiceParser(choices, key):
  """Returns a parser that maps a choice to its API enum name.

  Upper-case enum names, such as `READ_WRITE`, are accepted as aliases.

  Args:
    choices: {str: str}, a map from lower-case hyphenated choices to API enum
      names.
    key: str, the name of the dict key, used in error messages.

  Returns:
    A function that maps a choice to its API enum name.
  """

  def Parse(value):
    normalized = value.strip().lower().replace('_', '-')
    if normalized not in choices:
      raise arg_parsers.ArgumentTypeError(
          '{} must be one of [{}]; received: {}'.format(
              key, ', '.join(sorted(choices)), value
          )
      )
    return choices[normalized]

  return Parse


def _ParseIpRanges(value):
  ip_ranges = [ip_range.strip() for ip_range in value.split(';')]
  if not all(ip_ranges):
    raise arg_parsers.ArgumentTypeError(
        'ip-ranges must be a non-empty list of IP addresses or CIDR ranges '
        'separated by ";"; received: {}'.format(value)
    )
  return ip_ranges


def IpAclType():
  """Returns a parser for one --ip-acl value."""
  return arg_parsers.ArgDict(
      spec={
          'ip-ranges': _ParseIpRanges,
          'access-mode': _ChoiceParser(_ACCESS_MODES, 'access-mode'),
          'squash-mode': _ChoiceParser(_SQUASH_MODES, 'squash-mode'),
          'anon-uid': arg_parsers.BoundedInt(lower_bound=0),
          'anon-gid': arg_parsers.BoundedInt(lower_bound=0),
      },
      required_keys=['ip-ranges'],
  )


def AddIpAclArg(parser, extra_help=''):
  """Adds the repeatable --ip-acl flag to the parser."""
  parser.add_argument(
      '--ip-acl',
      type=IpAclType(),
      action='append',
      metavar=(
          'ip-ranges=IP_RANGES,[access-mode=ACCESS_MODE],'
          '[squash-mode=SQUASH_MODE],[anon-uid=ANON_UID],[anon-gid=ANON_GID]'
      ),
      help=IP_ACL_HELP + extra_help,
  )


def ParseIpAcls(messages, ip_acls):
  """Converts parsed --ip-acl values to NfsExportOptions messages.

  Args:
    messages: The Filestore API messages module.
    ip_acls: [dict], the parsed --ip-acl values, or None.

  Returns:
    [NfsExportOptions], the IP ACLs. Empty if ip_acls is None.
  """
  options_type = messages.NfsExportOptions
  result = []
  for ip_acl in ip_acls or []:
    options = options_type(ipRanges=ip_acl['ip-ranges'])
    if 'access-mode' in ip_acl:
      options.accessMode = options_type.AccessModeValueValuesEnum(
          ip_acl['access-mode']
      )
    if 'squash-mode' in ip_acl:
      options.squashMode = options_type.SquashModeValueValuesEnum(
          ip_acl['squash-mode']
      )
    if 'anon-uid' in ip_acl:
      options.anonUid = ip_acl['anon-uid']
    if 'anon-gid' in ip_acl:
      options.anonGid = ip_acl['anon-gid']
    result.append(options)
  return result


def AddVolumeCreateArgs(parser):
  """Adds the arguments of the volumes create command to the parser."""
  AddVolumeResourceArg(parser, 'create')
  parser.add_argument(
      '--quota',
      type=VolumeQuotaType(),
      help=(
          'Maximum size of the volume, for example `512MiB` or `10GiB`. If no'
          ' unit is given, MiB is assumed. Must be between 100 MiB and 100'
          " GiB. If omitted, the volume pool's default volume quota is used."
      ),
  )
  AddIpAclArg(
      parser,
      extra_help=(
          '\nIf no ACL is given, the volume may be created in the `WARM` state'
          ' with no mount point until ACLs are set with'
          ' `volumes update --ip-acl`, which activates it.'
      ),
  )


def AddVolumeRestoreArgs(parser):
  """Adds the arguments of the volumes restore command to the parser."""
  AddVolumeResourceArg(parser, 'create from the backup')
  parser.add_argument(
      '--source-backup',
      required=True,
      help=(
          'The Filestore backup to restore. Either the ID of a backup in the'
          " volume pool's location, or the backup's full resource name"
          ' `projects/{project}/locations/{location}/backups/{backup}`. The'
          ' backup must have been taken from a volume in the same volume pool.'
      ),
  )
  AddIpAclArg(parser)
  base.ASYNC_FLAG.AddToParser(parser)


_BACKUP_NAME_PATTERN = re.compile(
    r'^projects/[^/]+/locations/[^/]+/backups/[^/]+$'
)


def GetSourceBackupName(volume_ref, source_backup):
  """Returns the full resource name of the --source-backup backup.

  Args:
    volume_ref: The resource reference of the volume to create.
    source_backup: str, a backup ID or a full backup resource name.

  Raises:
    exceptions.InvalidArgumentException: If source_backup is empty or only
      whitespace, or contains '/' but does not match
      projects/{project}/locations/{location}/backups/{backup}.

  Returns:
    str, the backup resource name. A backup ID is resolved in the volume's
    project and location, because the backend only restores backups taken
    from the same volume pool.
  """
  source_backup = source_backup.strip()
  if not source_backup:
    raise exceptions.InvalidArgumentException(
        '--source-backup', 'The backup ID or name must not be empty.'
    )
  if '/' not in source_backup:
    return 'projects/{}/locations/{}/backups/{}'.format(
        volume_ref.projectsId, volume_ref.locationsId, source_backup
    )
  if not _BACKUP_NAME_PATTERN.match(source_backup):
    raise exceptions.InvalidArgumentException(
        '--source-backup',
        'Expected a backup ID or a resource name of the form '
        'projects/{{project}}/locations/{{location}}/backups/{{backup}}; '
        'received: {}'.format(source_backup),
    )
  return source_backup


def AddVolumeUpdateArgs(parser):
  """Adds the arguments of the volumes update command to the parser."""
  AddVolumeResourceArg(parser, 'update')
  update_group = parser.add_group(
      mutex=True,
      required=True,
      help=(
          'The volume setting to update. The service accepts one kind of'
          ' change per request.'
      ),
  )
  update_group.add_argument(
      '--quota',
      type=VolumeQuotaType(),
      help=(
          'New maximum size of the volume, for example `4GiB`. If no unit is'
          ' given, MiB is assumed. Must be between 100 MiB and 100 GiB. Quota'
          ' can only grow: it must be at least the current quota. `HOT` and'
          ' `COLD` volumes can be resized; `WARM` volumes cannot.'
      ),
  )
  AddIpAclArg(
      update_group,
      extra_help=(
          '\nThe given ACLs replace all existing IP ACLs on the volume. NFS'
          ' clients outside the new ACLs lose access. Setting ACLs on a'
          ' `WARM` volume activates it (`HOT`) and gives it a mount point. To'
          ' set ACLs on a `COLD` volume, use `volumes unfreeze --ip-acl`.'
      ),
  )
  update_group.add_argument(
      '--clear-ip-acls',
      action='store_true',
      help=(
          'Remove all IP ACLs from a `HOT` volume. NFS clients lose access to'
          ' the volume.'
      ),
  )


def AddVolumeFreezeArgs(parser):
  """Adds the arguments of the volumes freeze command to the parser."""
  AddVolumeResourceArg(parser, 'freeze')


def AddVolumeUnfreezeArgs(parser):
  """Adds the arguments of the volumes unfreeze command to the parser."""
  AddVolumeResourceArg(parser, 'unfreeze')
  AddIpAclArg(
      parser,
      extra_help=(
          '\nIf given, the volume becomes `HOT` with these ACLs. If omitted,'
          ' the service restores the volume from its stored ACLs: a volume'
          ' without stored ACLs gets the default export rule and becomes'
          ' `HOT`, and a volume whose ACLs were cleared becomes `WARM` with'
          ' no mount point until ACLs are set with `volumes update --ip-acl`,'
          ' which activates it.'
      ),
  )
  base.ASYNC_FLAG.AddToParser(parser)
