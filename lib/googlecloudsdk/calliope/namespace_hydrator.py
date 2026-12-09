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

"""Calliope JSON argument hydration library."""

import argparse
import base64
from collections.abc import Mapping
import copy
import dataclasses
import json
from typing import Any

from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.core.util import times


@dataclasses.dataclass(frozen=True)
class Arg:
  """A parsed flag or positional argument from Go's clap parser.

  Attributes:
    name: Flag or positional argument name emitted by Go.
    value: Parsed argument value, or None when unset.
    is_set: True if the argument was explicitly supplied on the command line.
    source: Origin of value ('cli', 'default', 'unset', or None).
    seq: 1-based CLI occurrence index when set on the command line, or 0 when
      unset.
    converted: True if Go already parsed and converted value to its wire
      representation.
    dest: Target Namespace attribute name.
    cli_flag_name: Canonical CLI option token for this flag.
  """

  name: str
  value: Any = None
  is_set: bool = False
  _dest: str | None = None
  source: str | None = None
  seq: int = 0
  converted: bool = False

  @classmethod
  def FromDict(cls, data: Mapping[str, Any]) -> 'Arg':
    return cls(
        name=data['name'],
        value=data.get('value'),
        is_set=bool(data.get('is_set', False)),
        _dest=data.get('dest'),
        source=data.get('source'),
        seq=int(data.get('seq') or 0),
        converted=bool(data.get('converted', False)),
    )

  @property
  def dest(self) -> str:
    return self._dest or self.name.lstrip('-').replace('-', '_')

  @property
  def cli_flag_name(self) -> str:
    return self.name if self.name.startswith('-') else f'--{self.name}'


@dataclasses.dataclass(frozen=True)
class Payload:
  """The deserialized GOCLOUD_PAYLOAD emitted by the Go CLI."""

  command_path: list[str] = dataclasses.field(default_factory=list)
  flags: tuple[Arg, ...] = ()
  args: tuple[Arg, ...] = ()
  parse_error: str | None = None

  @classmethod
  def FromJson(cls, payload_json: str) -> 'Payload':
    """Deserializes a GOCLOUD_PAYLOAD JSON string into a Payload.

    Args:
      payload_json: The raw JSON string emitted by the Go CLI.

    Returns:
      The deserialized Payload instance.

    Raises:
      ValueError: If payload_json is not valid JSON or does not match the
        expected payload schema.
    """
    try:
      data = json.loads(payload_json)
      if not isinstance(data, Mapping):
        raise ValueError(
            f'Expected a JSON object, got {type(data).__name__}'
        )
      parse_error = data.get('parse_error')
      if parse_error is not None and not isinstance(parse_error, str):
        raise ValueError(
            'Expected parse_error to be a string, got'
            f' {type(parse_error).__name__}'
        )
      return cls(
          command_path=list(data.get('command_path') or []),
          flags=tuple(Arg.FromDict(item) for item in data.get('flags') or []),
          args=tuple(Arg.FromDict(item) for item in data.get('args') or []),
          parse_error=parse_error,
      )
    except (KeyError, TypeError, ValueError) as e:
      raise ValueError(f'Invalid GOCLOUD_PAYLOAD: {e}') from e


def _ResolveFlagValue(action: Any, flag: Arg) -> Any:
  """Resolves a hydrated flag value against Calliope action metadata."""
  if action is None:
    return flag.value
  unwrapped = parser_extensions.UnwrapAction(action)
  prop, kind, prop_val = getattr(
      unwrapped, 'store_property', (None, None, None)
  )
  if (
      prop is not None
      and kind == 'bool'
      and flag.is_set
      and isinstance(flag.value, bool)
  ):
    return 'true' if flag.value else 'false'
  if prop is not None and kind == 'value':
    if flag.is_set:
      if (
          flag.value is not None
          and type(prop_val) in (bool, int, float, str, list, dict, tuple)
          and type(flag.value) is type(prop_val)
      ):
        return flag.value
      return prop_val
    return action.default
  if parser_extensions.IsValueStoreConstAction(unwrapped):
    if flag.is_set:
      return getattr(unwrapped, 'const', flag.value)
    return action.default
  if (
      not flag.is_set
      and flag.value is None
      and isinstance(action.default, (dict, list))
  ):
    return copy.deepcopy(action.default)
  if (
      not flag.is_set
      and action.default is not None
      and type(action.default) not in (bool, int, float, str, list, dict, tuple)
      and str(action.default) == flag.value
  ):
    return action.default
  return flag.value


def _IsArgJSONTypeWrapper(arg_type: Any) -> bool:
  """Returns True if arg_type is a YAML _ArgJSONType converter wrapper."""
  return (
      type(arg_type).__name__ == '_ArgJSONType'
      and callable(getattr(arg_type, '_EncodeInput', None))
      and isinstance(getattr(arg_type, 'arg_type', None), arg_parsers.ArgJSON)
  )


def _IsPlainArgList(arg_type: Any) -> bool:
  """Returns True if arg_type is an ArgList that keeps base __call__."""
  return isinstance(arg_type, arg_parsers.ArgList) and (
      type(arg_type).__call__ is arg_parsers.ArgList.__call__
  )


def _ShouldHydrateListElements(action: Any, arg_type: Any) -> bool:
  """Returns True if a list payload should hydrate each element via arg_type."""
  if _IsMultiValueAction(action):
    return True
  is_whole_list_json_or_yaml = isinstance(
      arg_type, (arg_parsers.ArgJSON, arg_parsers.YAMLFileContents)
  ) or _IsArgJSONTypeWrapper(arg_type)
  return not is_whole_list_json_or_yaml


def _IsMultiValueAction(action: Any) -> bool:
  """Returns True if action collects multiple CLI values into a list."""
  nargs = getattr(action, 'nargs', None)
  if nargs in ('*', '+', '...') or (isinstance(nargs, int) and nargs > 1):
    return True
  cls_name = type(action).__name__
  qual_name = getattr(type(action), '__qualname__', '')
  return cls_name in ('_AppendAction', 'ExtendConstAction') or (
      'FlattenAction' in qual_name
  )


# Temporal parsers whose string payloads are re-parsed by calling the parser
# itself, so empty-string handling and ArgumentTypeError wrapping match Python.
_TEMPORAL_PARSERS = (
    arg_parsers.Datetime.Parse,
    arg_parsers.Datetime.ParseUtcTime,
    arg_parsers.Day.Parse,
    times.ParseDateTime,
    times.ParseDuration,
)


def _FinishConvertedFile(value: Any, arg_type: Any) -> Any:
  """Applies post-read steps to file contents that Go already read.

  Go only reads files for the exact FileContents and YAMLFileContents types, so
  subclasses that override __call__ never arrive here with converted=True.

  Args:
    value: The JSON-decoded file contents emitted by Go.
    arg_type: The argparse type callable of the target action.

  Returns:
    The contents in the form the Python type would have produced.

  Raises:
    ValueError: If YAMLFileContents validation fails.
  """
  arg_type_cls = type(arg_type)
  if (
      arg_type_cls is arg_parsers.FileContents
      and arg_type.binary
      and isinstance(value, str)
  ):
    return base64.b64decode(value)
  if (
      arg_type_cls is arg_parsers.YAMLFileContents
      and arg_type.validator
      and not arg_type.validator(value)
  ):
    raise ValueError(f'Invalid YAML/JSON content [{value}]')
  return value


def _HydrateScalar(
    value: Any,
    arg_type: Any,
    *,
    is_set: bool = False,
    converted: bool = False,
) -> Any:
  """Rehydrates a JSON-decoded scalar value into its Calliope Python object."""
  if arg_type is None:
    return value
  if _IsArgJSONTypeWrapper(arg_type):
    if not converted and isinstance(value, str):
      return arg_type(value)
    if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
      try:
        # pylint: disable=protected-access
        return arg_type._EncodeInput(value)
        # pylint: enable=protected-access
      except arg_parsers.ArgumentTypeError as e:
        raise arg_parsers.ArgumentTypeError(f'Bad value [{value}]: {e}') from e
    return value
  if isinstance(arg_type, arg_parsers.ArgJSON):
    if not converted and isinstance(value, str):
      return arg_type(value)
    return value
  if isinstance(value, str):
    if arg_type in _TEMPORAL_PARSERS:
      return arg_type(value)
  if converted:
    return _FinishConvertedFile(value, arg_type)
  if not is_set or not isinstance(value, str):
    return value
  if callable(arg_type) and not isinstance(
      arg_type, (arg_parsers.ArgDict, arg_parsers.ArgList)
  ):
    return arg_type(value)
  return value


def _HydrateValue(
    value: Any,
    action: Any,
    *,
    is_set: bool = False,
    converted: bool = False,
) -> Any:
  """Rehydrates a payload value (scalar or list) using target arg_type."""
  action = parser_extensions.UnwrapAction(action)
  if action is None or (value is None and not (is_set and converted)):
    return value
  arg_type = getattr(action, 'type', None)
  if arg_type is None:
    return value
  if isinstance(value, list):
    if _IsPlainArgList(arg_type):
      elem_type = getattr(arg_type, 'element_type', None)
      return [
          _HydrateScalar(item, elem_type, is_set=is_set, converted=converted)
          for item in value
      ]
    if _ShouldHydrateListElements(action, arg_type):
      return [
          _HydrateScalar(item, arg_type, is_set=is_set, converted=converted)
          for item in value
      ]
  return _HydrateScalar(value, arg_type, is_set=is_set, converted=converted)


def HydrateNamespace(calliope_command, payload: Payload):
  """Constructs and populates a Calliope Namespace from a Go payload.

  Args:
    calliope_command: calliope.backend.Command, The resolved Calliope command.
    payload: Payload, The parsed Go payload.

  Returns:
    parser_extensions.Namespace, The populated Calliope namespace object.
  """
  # NOTE: To avoid loading parent commands or configuring/parsing ancestor args
  # in Python, gocloud (Go) should:
  # 1. Supply the target argparse `dest` attribute on each flag/arg item.
  # 2. Pass property overrides via standard `CLOUDSDK_<SECTION>_<PROPERTY>`
  #    environment variables (which `properties.VALUES` reads natively).
  # pylint: disable=protected-access
  parser = calliope_command._parser
  parser._calliope_command = calliope_command
  ns = parser_extensions.Namespace()
  ns._SetParser(parser)
  # pylint: enable=protected-access
  # Mirror Command.__init__ parser defaults so commands that inspect
  # args.calliope_command or args.command_path (e.g. base.TopicCommand.Run)
  # see the same attributes as a Python-parsed namespace.
  ns.calliope_command = calliope_command
  command_path = (
      calliope_command.GetPath()
      if hasattr(calliope_command, 'GetPath')
      else None
  )
  if not isinstance(command_path, (list, tuple)):
    command_path = payload.command_path
  ns.command_path = list(command_path)

  option_actions = getattr(parser, '_option_string_actions', None)
  if not isinstance(option_actions, dict):
    option_actions = {}
  raw_actions = getattr(parser, '_actions', None)
  if not isinstance(raw_actions, (list, tuple)):
    raw_actions = ()
  dest_actions = {}
  pos_actions = {}
  for act in raw_actions:
    # Only real argparse actions carry type and default metadata to hydrate
    # with; other parser entries are ignored.
    if not isinstance(act, argparse.Action) or not act.dest:
      continue
    dest_actions.setdefault(act.dest, act)
    if not act.option_strings:
      pos_actions[act.dest] = act

  specified_args = ns.GetSpecifiedArgsDict()
  dest_seqs: dict[str, int] = {}
  dest_sources: dict[str, str | None] = {}

  for flag in payload.flags:
    cli_name = flag.cli_flag_name
    opt_action = option_actions.get(cli_name)
    val_action = opt_action or dest_actions.get(flag.dest)
    value = _HydrateValue(
        _ResolveFlagValue(val_action, flag),
        val_action,
        is_set=flag.is_set,
        converted=flag.converted,
    )
    if flag.is_set:
      if flag.dest not in specified_args or flag.seq >= dest_seqs.get(
          flag.dest, 0
      ):
        setattr(ns, flag.dest, value)
        if opt_action and opt_action.option_strings:
          cli_name = opt_action.option_strings[0]
        specified_args[flag.dest] = cli_name
        dest_seqs[flag.dest] = flag.seq
        dest_sources[flag.dest] = 'cli'
    elif not hasattr(ns, flag.dest) or (
        flag.dest not in specified_args
        and (
            (
                dest_sources.get(flag.dest) == 'unset'
                and flag.source == 'default'
            )
            or (getattr(ns, flag.dest) is None and value is not None)
        )
    ):
      setattr(ns, flag.dest, value)
      dest_sources[flag.dest] = flag.source

  for arg in payload.args:
    pos_action = pos_actions.get(arg.dest)
    action = pos_action or dest_actions.get(arg.dest)
    value = _HydrateValue(
        arg.value,
        action,
        is_set=arg.is_set,
        converted=arg.converted,
    )
    if arg.is_set:
      if arg.dest not in specified_args or arg.seq >= dest_seqs.get(
          arg.dest, 0
      ):
        setattr(ns, arg.dest, value)
        specified_args[arg.dest] = arg.name
        dest_seqs[arg.dest] = arg.seq
        dest_sources[arg.dest] = 'cli'
    elif pos_action is not None and pos_action.nargs in ('?', '*'):
      zero_val = (
          []
          if (pos_action.nargs == '*' and pos_action.default is None)
          else value
      )
      setattr(ns, arg.dest, zero_val)
      dest_sources[arg.dest] = arg.source
    elif not hasattr(ns, arg.dest) or (
        arg.dest not in specified_args
        and dest_sources.get(arg.dest) == 'unset'
        and arg.source == 'default'
    ):
      setattr(ns, arg.dest, value)
      dest_sources[arg.dest] = arg.source

  return ns
