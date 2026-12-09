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
"""Functions to add flags in rollout sequence commands."""

from __future__ import annotations

import math
import textwrap
from typing import Any, List

from apitools.base.protorpclite import messages
from googlecloudsdk.api_lib.container.fleet import util
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.calliope import exceptions
from googlecloudsdk.calliope import parser_arguments
from googlecloudsdk.calliope import parser_extensions
from googlecloudsdk.command_lib.container.fleet import resources as fleet_resources
from googlecloudsdk.core import log
from googlecloudsdk.core import yaml
from googlecloudsdk.generated_clients.apis.gkehub.v1alpha import gkehub_v1alpha_messages as fleet_messages_alpha
from googlecloudsdk.generated_clients.apis.gkehub.v1beta import gkehub_v1beta_messages as fleet_messages_beta


_PROGRESSION_GATE_KEYS = frozenset({'health-check'})
_HEALTH_CHECK_STRATEGY_KEYS = (
    'threshold-strategy',
    'deviation-strategy',
    'boolean-strategy',
)
_THRESHOLD_STRATEGY_KEYS = frozenset({
    'lower-limit',
    'upper-limit',
    'violation-duration',
})
_DEVIATION_STRATEGY_KEYS = frozenset({'failing-deviation-direction'})
_BOOLEAN_STRATEGY_KEYS = frozenset({'expected-value', 'tolerance-count'})


def _UnwrapYamlValue(value: Any) -> Any:
  """Unwraps a yaml_location_value object to its underlying Python value."""
  return getattr(value, 'value', value)


def _OptionalValue(data: dict[str, Any], key: str) -> Any:
  """Returns the unwrapped value for key in data, or None if absent/null."""
  if key not in data:
    return None
  return _UnwrapYamlValue(data[key])


def _ValidateKeys(
    data: Any, allowed_keys: frozenset[str], context: str
) -> None:
  """Validates that data is a dict containing only allowed keys."""
  if not isinstance(data, dict):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{context} must be a mapping.'
    )
  unknown_keys = sorted(set(data.keys()) - allowed_keys)
  if unknown_keys:
    raise exceptions.InvalidArgumentException(
        '--stage-config',
        f'Unknown key(s) in {context}: {", ".join(unknown_keys)}.',
    )


def _ParseString(value: Any, field_name: str) -> str:
  unwrapped = _UnwrapYamlValue(value)
  if not isinstance(unwrapped, str):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a string.'
    )
  return unwrapped


def _ParseBool(value: Any, field_name: str) -> bool:
  unwrapped = _UnwrapYamlValue(value)
  if not isinstance(unwrapped, bool):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a boolean.'
    )
  return unwrapped


def _ParseFloat(value: Any, field_name: str) -> float:
  """Parses a finite YAML numeric value as a float."""
  unwrapped = _UnwrapYamlValue(value)
  if isinstance(unwrapped, bool) or not isinstance(unwrapped, (int, float)):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a finite number.'
    )
  try:
    float_val = float(unwrapped)
  except OverflowError as e:
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a finite number.'
    ) from e
  if not math.isfinite(float_val):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a finite number.'
    )
  return float_val


def _ParseInt(value: Any, field_name: str) -> int:
  unwrapped = _UnwrapYamlValue(value)
  if isinstance(unwrapped, bool) or not isinstance(unwrapped, int):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be an integer.'
    )
  return unwrapped


def _ParseStringList(value: Any, field_name: str) -> list[str]:
  """Parses a YAML list of strings."""
  unwrapped = _UnwrapYamlValue(value)
  if not isinstance(unwrapped, list):
    raise exceptions.InvalidArgumentException(
        '--stage-config', f'{field_name} must be a list.'
    )
  result = []
  for item in unwrapped:
    item_val = _UnwrapYamlValue(item)
    if not isinstance(item_val, str):
      raise exceptions.InvalidArgumentException(
          '--stage-config', f'Items in {field_name} must be strings.'
      )
    result.append(item_val)
  return result


def _ParseEnum(
    value: Any, enum_cls: type[messages.Enum], field_name: str
) -> Any:
  """Parses and normalizes a YAML enum string against enum_cls values."""
  allowed_names = frozenset(
      name for name in enum_cls.names() if not name.endswith('_UNSPECIFIED')
  )
  unwrapped = _UnwrapYamlValue(value)
  if not isinstance(unwrapped, str):
    raise exceptions.InvalidArgumentException(
        '--stage-config',
        f'{field_name} must be a string (one of:'
        f' {", ".join(sorted(allowed_names))}).',
    )
  normalized = unwrapped.upper().replace('-', '_')
  if normalized not in allowed_names:
    raise exceptions.InvalidArgumentException(
        '--stage-config',
        f'Invalid value {unwrapped!r} for {field_name}. Must be one of:'
        f' {", ".join(sorted(allowed_names))}.',
    )
  return getattr(enum_cls, normalized)


_HEALTH_CHECK_SCALAR_FIELDS = (
    ('check-name', 'checkName', _ParseString),
    ('description', 'description', _ParseString),
    ('min-passing-ratio', 'minPassingRatio', _ParseFloat),
    ('metric-name', 'metricName', _ParseString),
    ('monitored-resource-type', 'monitoredResourceType', _ParseString),
    ('namespaces', 'namespaces', _ParseStringList),
    ('dry-run', 'dryRun', _ParseBool),
    ('immediate-pause-enabled', 'immediatePauseEnabled', _ParseBool),
)
_HEALTH_CHECK_KEYS = frozenset(
    {k for k, _, _ in _HEALTH_CHECK_SCALAR_FIELDS}
    | {'window-operation', 'upgrade-types'}
    | set(_HEALTH_CHECK_STRATEGY_KEYS)
)


class RolloutSequenceFlags:
  """Add flags to the fleet rolloutsequence command surface."""

  def __init__(
      self,
      parser: parser_arguments.ArgumentInterceptor,
      release_track: base.ReleaseTrack = base.ReleaseTrack.BETA,
  ):
    self._parser = parser
    self._release_track = release_track

  @property
  def parser(self):
    return self._parser

  @property
  def release_track(self):
    return self._release_track

  def AddAsync(self):
    base.ASYNC_FLAG.AddToParser(self.parser)

  def AddDisplayName(self):
    self.parser.add_argument(
        '--display-name',
        type=str,
        help=textwrap.dedent("""\
            Display name of the rollout sequence.
        """),
    )

  def AddLabels(self):
    self.parser.add_argument(
        '--labels',
        help='Labels for the rollout sequence.',
        metavar='KEY=VALUE',
        type=arg_parsers.ArgDict(),
    )

  def AddStageConfig(self, required: bool = False) -> None:
    self.parser.add_argument(
        '--stage-config',
        type=arg_parsers.FileContents(),
        required=required,
        help="""\
            Path to the YAML file containing the stage configurations. The YAML
            file should contain a list of stages. Fleet projects and soak_duration are required.
            If label_selector is not specified, there is no filtering.
            A fleet project is the project where the fleet is hosted.
            Example:

            ```yaml
            - stage:
              fleet-projects:
              # Expected format: projects/{project}
              - projects/my-dev-project
              soak-duration: 7d # Or 168h or 604800s
            - stage:
              fleet-projects:
              - projects/my-prod-project
              soak-duration: 3600s
              label-selector: resource.labels.canary=='true'
            - stage:
              fleet-projects:
              # Expected format: projects/{project}
              - projects/my-prod-project
              soak-duration: 30m
              ```
        """,
    )

  def AddAutoRolloutScope(self) -> None:
    self.parser.add_argument(
        '--auto-rollout-scope',
        type=arg_parsers.ArgList(
            element_type=lambda val: val.upper().replace('-', '_'),
            choices=[
                'CONTROL_PLANE_MINOR',
                'CONTROL_PLANE_PATCH',
                'NODE_MINOR',
                'NODE_PATCH',
                'ALL',
                'NONE',
            ],
        ),
        metavar='SCOPE',
        help=textwrap.dedent("""\
            Specifies the types of upgrades for which rollouts are automatically
            created. `ALL` and `NONE` cannot be combined with other values.
        """),
    )

  def AddIgnoredClustersSelectorFlags(self, is_update: bool = False):
    """Add flags for ignored clusters selector."""
    if is_update:
      group = self.parser.add_mutually_exclusive_group()
      self._AddIgnoredClustersSelectorFlag(group)
      self._AddClearIgnoredClustersSelectorFlag(group)
    else:
      self._AddIgnoredClustersSelectorFlag(self.parser)

  def _AddIgnoredClustersSelectorFlag(self, group):
    group.add_argument(
        '--ignored-clusters-selector',
        type=str,
        help="""\
            Selector for clusters to exclude from the Rollout Sequence.
            Must be a valid Common Expression Language (CEL) expression.
            Example: "resource.labels.ignored=='true'"
            """,
    )

  def _AddClearIgnoredClustersSelectorFlag(self, group):
    group.add_argument(
        '--clear-ignored-clusters-selector',
        action='store_true',
        help='Clear the ignored clusters selector.',
    )

  def AddUpgradeFlags(self):
    """Add flags for upgrade command."""
    group = self.parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        '--control-plane-version',
        type=str,
        help=textwrap.dedent("""\
            The GKE cluster version to upgrade the control plane to.
        """),
    )
    group.add_argument(
        '--node-version',
        type=str,
        help=textwrap.dedent("""\
            The GKE version to upgrade the nodes to.
        """),
    )
    self.parser.add_argument(
        '--force',
        action='store_true',
        help=(
            'Force rollout creation even if an active rollout exists on the'
            ' first stage of the sequence.'
        ),
    )
    self.parser.add_argument(
        '--ignore-maintenance-policies',
        action='store_true',
        default=False,
        help=textwrap.dedent("""\
            If set, the rollout will ignore any maintenance policies
            (Maintenance Windows and Maintenance Exclusions) set on the
            clusters.
        """),
    )
    self.parser.add_argument(
        '--ignore-cluster-disruption-budgets',
        action='store_true',
        default=False,
        help=textwrap.dedent("""\
            If set, the rollout will ignore the disruption budgets
            of the clusters.
        """),
    )
    soak_override_group = self.parser.add_mutually_exclusive_group(
        required=False
    )
    soak_override_group.add_argument(
        '--soak-duration-overrides-per-stage',
        type=arg_parsers.ArgDict(value_type=arg_parsers.Duration()),
        default=None,
        metavar='STAGE_NUMBER=DURATION',
        help=textwrap.dedent("""\
            Overrides the soak duration for specific stages of the rollout,
            in the format STAGE_NUMBER=DURATION (e.g., 1=1h,2=30m).
        """),
    )
    soak_override_group.add_argument(
        '--soak-duration-override-all-stages',
        type=arg_parsers.Duration(),
        default=None,
        help=textwrap.dedent("""\
            Overrides the soak duration for all stages of the rollout.
        """),
    )
    self.parser.add_argument(
        '--patch-only',
        action='store_true',
        default=False,
        help=textwrap.dedent("""\
            If set, the rollout will only upgrade clusters that are already on
            the minor version of the target version, but are on an earlier
            patch version.
        """),
    )
    self.parser.add_argument(
        '--prioritized',
        action='store_true',
        default=False,
        help=textwrap.dedent("""\
            If set, conflicting rollouts will be paused, to allow this rollout
            to progress through the sequence. Conflicting rollouts running on
            the first stage will be canceled, to allow this rollout to be
            created.
        """),
    )

  def AddRolloutSequenceResourceArg(self):
    fleet_resources.AddRolloutSequenceResourceArg(
        parser=self.parser,
        api_version=util.VERSION_MAP[self.release_track],
    )


class RolloutSequenceFlagParser:
  """Parse flags during fleet rolloutsequence command runtime."""

  def __init__(
      self, args: parser_extensions.Namespace, release_track: base.ReleaseTrack
  ):
    self.args = args
    self.release_track = release_track
    self.messages = util.GetMessagesModule(release_track)

  def IsEmpty(self, message: messages.Message) -> bool:
    """Determines if a message is empty.

    Args:
      message: A message to check the emptiness.

    Returns:
      A bool indictating if the message is equivalent to a newly initialized
      empty message instance.
    """
    return message == type(message)()

  def TrimEmpty(self, message: messages.Message):
    """Trim empty messages to avoid cluttered request."""
    if not self.IsEmpty(message):
      return message
    return None

  def RolloutSequence(
      self,
  ) -> (
      fleet_messages_alpha.RolloutSequence | fleet_messages_beta.RolloutSequence
  ):
    """Parse the arguments into a RolloutSequence message.

    Returns:
      A RolloutSequence message.
    """
    rollout_sequence = self.messages.RolloutSequence()
    rollout_sequence.name = util.RolloutSequenceName(self.args)
    rollout_sequence.displayName = self._DisplayName()
    rollout_sequence.labels = self._Labels()
    rollout_sequence.stages = self._Stages()
    rollout_sequence.ignoredClustersSelector = self._IgnoredClustersSelector()

    rollout_creation_scope = self._AutoRolloutScope()
    if rollout_creation_scope is not None:
      rollout_sequence.autoUpgradeConfig = self.messages.AutoUpgradeConfig(
          rolloutCreationScope=rollout_creation_scope
      )

    return rollout_sequence

  def _DisplayName(self) -> str:
    return self.args.display_name

  def _Labels(
      self,
  ) -> (
      fleet_messages_alpha.RolloutSequence.LabelsValue
      | fleet_messages_beta.RolloutSequence.LabelsValue
  ):
    """Parses --labels."""
    if '--labels' not in self.args.GetSpecifiedArgs():
      return None

    labels = self.args.labels
    labels_value = self.messages.RolloutSequence.LabelsValue()
    for key, value in labels.items():
      labels_value.additionalProperties.append(
          self.messages.RolloutSequence.LabelsValue.AdditionalProperty(
              key=key, value=value
          )
      )
    return labels_value

  def _Stages(
      self,
  ) -> List[fleet_messages_alpha.Stage | fleet_messages_beta.Stage]:
    """Parses --stage-config."""
    if '--stage-config' not in self.args.GetSpecifiedArgs():
      return []

    try:
      stage_data_list = yaml.load(self.args.stage_config, location_value=True)
    except yaml.YAMLParseError as e:
      raise ValueError(f'Error parsing YAML file: {e}') from e
    except Exception as e:
      raise ValueError(f'Error reading config file: {e}') from e

    if not isinstance(stage_data_list, list):
      raise ValueError('The config file should contain a list of stages.')

    stages = []
    for stage_data in stage_data_list:
      # Initialize optional parameters to None
      cluster_selector = self.messages.ClusterSelector(
          labelSelector=stage_data.get('label-selector')
      )
      soak_duration = stage_data.get('soak-duration')
      if not soak_duration:
        raise ValueError('soak-duration is required in the yaml file')

      try:
        # Support duration units like 'm', 'h', 'd'.
        soak_duration = f'{arg_parsers.Duration()(soak_duration)}s'
      except (arg_parsers.ArgumentTypeError, TypeError):
        # Fallback to the raw value if it's already in the 'Ns' format
        # or if it's invalid (the backend will catch it).
        pass

      fleet_projects = stage_data.get('fleet-projects')
      if not fleet_projects:
        raise ValueError('fleet-projects is required in the yaml file')

      if not isinstance(fleet_projects, list):
        raise ValueError('fleet-projects should be a list in the yaml file')

      cluster_selector = self.TrimEmpty(cluster_selector)
      stage = self.messages.Stage(
          clusterSelector=cluster_selector,
          soakDuration=soak_duration,
          fleetProjects=fleet_projects,
      )
      if 'progression-gates' in stage_data:
        if self.release_track != base.ReleaseTrack.ALPHA:
          raise exceptions.InvalidArgumentException(
              '--stage-config',
              'progression-gates is only supported in the alpha release track.',
          )
        stage.progressionGates = self._ParseProgressionGates(
            stage_data['progression-gates']
        )
      stages.append(stage)

    return stages

  def _ParseProgressionGates(
      self, gates_data: Any
  ) -> list[fleet_messages_alpha.ProgressionGate]:
    """Parses progression-gates[] from a stage config."""
    unwrapped_gates = _UnwrapYamlValue(gates_data)
    if not isinstance(unwrapped_gates, list):
      raise exceptions.InvalidArgumentException(
          '--stage-config', 'progression-gates must be a list.'
      )

    gates = []
    for gate_data in unwrapped_gates:
      unwrapped_gate = _UnwrapYamlValue(gate_data)
      _ValidateKeys(
          unwrapped_gate, _PROGRESSION_GATE_KEYS, 'progression-gates[]'
      )
      # TODO(b/581955064): Remove or update this check once other progression
      # gate types are supported.
      if 'health-check' not in unwrapped_gate:
        raise exceptions.InvalidArgumentException(
            '--stage-config',
            'Each progression-gates[] entry must specify health-check.',
        )
      gates.append(
          self.messages.ProgressionGate(
              healthCheck=self._ParseHealthCheck(
                  unwrapped_gate['health-check']
              )
          )
      )
    return gates

  def _ParseHealthCheck(self, hc_data: Any) -> fleet_messages_alpha.HealthCheck:
    """Parses progression-gates[].health-check."""
    unwrapped_hc = _UnwrapYamlValue(hc_data)
    _ValidateKeys(unwrapped_hc, _HEALTH_CHECK_KEYS, 'health-check')

    present_strategies = [
        key for key in _HEALTH_CHECK_STRATEGY_KEYS if key in unwrapped_hc
    ]
    if len(present_strategies) != 1:
      found = ', '.join(present_strategies) or 'none'
      raise exceptions.InvalidArgumentException(
          '--stage-config',
          'Exactly one of threshold-strategy, deviation-strategy,'
          f' boolean-strategy must be specified on health-check; found:'
          f' {found}.',
      )

    hc = self.messages.HealthCheck()
    for yaml_key, proto_attr, parser_fn in _HEALTH_CHECK_SCALAR_FIELDS:
      val = _OptionalValue(unwrapped_hc, yaml_key)
      if val is not None:
        setattr(hc, proto_attr, parser_fn(val, f'health-check.{yaml_key}'))

    window_op = _OptionalValue(unwrapped_hc, 'window-operation')
    if window_op is not None:
      hc.windowOperation = _ParseEnum(
          window_op,
          self.messages.HealthCheck.WindowOperationValueValuesEnum,
          'health-check.window-operation',
      )

    upgrade_types = _OptionalValue(unwrapped_hc, 'upgrade-types')
    if upgrade_types is not None:
      hc.upgradeTypes = self._ParseUpgradeTypes(upgrade_types)

    self._ApplyHealthCheckStrategy(hc, unwrapped_hc)
    return hc

  def _ParseUpgradeTypes(
      self, upgrade_types_data: Any
  ) -> list[
      fleet_messages_alpha.HealthCheck.UpgradeTypesValueListEntryValuesEnum
  ]:
    """Parses health-check.upgrade-types."""
    unwrapped = _UnwrapYamlValue(upgrade_types_data)
    if not isinstance(unwrapped, list):
      raise exceptions.InvalidArgumentException(
          '--stage-config', 'health-check.upgrade-types must be a list.'
      )
    enum_cls = self.messages.HealthCheck.UpgradeTypesValueListEntryValuesEnum
    return [
        _ParseEnum(
            item,
            enum_cls,
            'health-check.upgrade-types',
        )
        for item in unwrapped
    ]

  def _ApplyHealthCheckStrategy(
      self, hc: fleet_messages_alpha.HealthCheck, unwrapped_hc: dict[str, Any]
  ) -> None:
    """Applies the single configured health-check evaluation strategy."""
    if 'threshold-strategy' in unwrapped_hc:
      hc.thresholdStrategy = self._ParseFloatThresholdStrategy(
          unwrapped_hc['threshold-strategy']
      )
    elif 'deviation-strategy' in unwrapped_hc:
      hc.deviationStrategy = self._ParseAutotunedDeviationStrategy(
          unwrapped_hc['deviation-strategy']
      )
    elif 'boolean-strategy' in unwrapped_hc:
      hc.booleanStrategy = self._ParseBooleanAssertionStrategy(
          unwrapped_hc['boolean-strategy']
      )

  def _ParseFloatThresholdStrategy(
      self, strategy_data: Any
  ) -> fleet_messages_alpha.FloatThresholdStrategy:
    """Parses health-check.threshold-strategy."""
    unwrapped = _UnwrapYamlValue(strategy_data)
    _ValidateKeys(
        unwrapped, _THRESHOLD_STRATEGY_KEYS, 'health-check.threshold-strategy'
    )
    strategy = self.messages.FloatThresholdStrategy()
    lower_limit = _OptionalValue(unwrapped, 'lower-limit')
    if lower_limit is not None:
      strategy.lowerLimit = _ParseFloat(
          lower_limit,
          'health-check.threshold-strategy.lower-limit',
      )
    upper_limit = _OptionalValue(unwrapped, 'upper-limit')
    if upper_limit is not None:
      strategy.upperLimit = _ParseFloat(
          upper_limit,
          'health-check.threshold-strategy.upper-limit',
      )
    if strategy.lowerLimit is None and strategy.upperLimit is None:
      raise exceptions.InvalidArgumentException(
          '--stage-config',
          'health-check.threshold-strategy must specify at least one of'
          ' lower-limit or upper-limit.',
      )
    duration_val = _OptionalValue(unwrapped, 'violation-duration')
    if duration_val is not None:
      if not isinstance(duration_val, str) or not duration_val.strip():
        raise exceptions.InvalidArgumentException(
            '--stage-config',
            'health-check.threshold-strategy.violation-duration must be a'
            ' non-empty duration string.',
        )
      try:
        seconds = arg_parsers.Duration()(duration_val)
      except arg_parsers.ArgumentTypeError as e:
        raise exceptions.InvalidArgumentException(
            '--stage-config',
            f'Invalid health-check.threshold-strategy.violation-duration: {e}',
        ) from e
      strategy.violationDuration = f'{seconds}s'
    return strategy

  def _ParseAutotunedDeviationStrategy(
      self, strategy_data: Any
  ) -> fleet_messages_alpha.AutotunedDeviationStrategy:
    """Parses health-check.deviation-strategy."""
    unwrapped = _UnwrapYamlValue(strategy_data)
    _ValidateKeys(
        unwrapped, _DEVIATION_STRATEGY_KEYS, 'health-check.deviation-strategy'
    )
    strategy = self.messages.AutotunedDeviationStrategy()
    direction = _OptionalValue(unwrapped, 'failing-deviation-direction')
    if direction is not None:
      direction_enum = (
          self.messages.AutotunedDeviationStrategy
          .FailingDeviationDirectionValueValuesEnum
      )
      strategy.failingDeviationDirection = _ParseEnum(
          direction,
          direction_enum,
          'health-check.deviation-strategy.failing-deviation-direction',
      )
    return strategy

  def _ParseBooleanAssertionStrategy(
      self, strategy_data: Any
  ) -> fleet_messages_alpha.BooleanAssertionStrategy:
    """Parses health-check.boolean-strategy."""
    unwrapped = _UnwrapYamlValue(strategy_data)
    if unwrapped is None:
      unwrapped = {}
    _ValidateKeys(
        unwrapped, _BOOLEAN_STRATEGY_KEYS, 'health-check.boolean-strategy'
    )
    strategy = self.messages.BooleanAssertionStrategy()
    expected_value = _OptionalValue(unwrapped, 'expected-value')
    if expected_value is not None:
      strategy.expectedValue = _ParseFloat(
          expected_value,
          'health-check.boolean-strategy.expected-value',
      )
    tolerance_count = _OptionalValue(unwrapped, 'tolerance-count')
    if tolerance_count is not None:
      strategy.toleranceCount = _ParseInt(
          tolerance_count,
          'health-check.boolean-strategy.tolerance-count',
      )
    return strategy

  def Project(self) -> str:
    return self.args.project

  def Location(self) -> str:
    return self.args.location

  def _IgnoredClustersSelector(
      self,
  ) -> (
      fleet_messages_alpha.ClusterSelector
      | fleet_messages_beta.ClusterSelector
      | None
  ):
    """Parses --ignored-clusters-selector flag."""
    if getattr(self.args, 'clear_ignored_clusters_selector', False):
      return None

    ignored_clusters_selector = self.messages.ClusterSelector(
        labelSelector=self.args.ignored_clusters_selector
    )
    return self.TrimEmpty(ignored_clusters_selector)

  def _AutoRolloutScope(
      self,
  ) -> (
      fleet_messages_alpha.RolloutCreationScope
      | fleet_messages_beta.RolloutCreationScope
      | None
  ):
    """Parses --auto-rollout-scope flag."""
    if '--auto-rollout-scope' not in self.args.GetSpecifiedArgs():
      return None

    # Values are already upper-cased and validated by the flag's ArgList type.
    upper_vals = self.args.auto_rollout_scope

    scope_enum = (
        self.messages.RolloutCreationScope.UpgradeTypesValueListEntryValuesEnum
    )
    upgrade_type_by_name = {
        'CONTROL_PLANE_MINOR': scope_enum.CONTROL_PLANE_MINOR,
        'CONTROL_PLANE_PATCH': scope_enum.CONTROL_PLANE_PATCH,
        'NODE_MINOR': scope_enum.NODE_MINOR,
        'NODE_PATCH': scope_enum.NODE_PATCH,
    }

    if ('ALL' in upper_vals or 'NONE' in upper_vals) and len(
        set(upper_vals)
    ) > 1:
      raise exceptions.InvalidArgumentException(
          '--auto-rollout-scope',
          'ALL and NONE cannot be combined with other values.',
      )

    if 'ALL' not in upper_vals:
      log.warning(
          'You can restrict GKE from rolling out certain types of cluster '
          'upgrades to your rollout sequence, however this does not prevent '
          'GKE from performing mandatory auto-upgrades to ensure that the '
          'cluster remains performant, available, and secure. GKE will '
          'auto-upgrade clusters running a minor version at the end of '
          'support, and cluster control planes that have not been upgraded '
          'in 90 days, regardless of how you have restricted the scope of '
          'rollouts. For more information, see '
          'https://docs.cloud.google.com/kubernetes-engine/versioning'
      )

    if 'ALL' in upper_vals:
      return self.messages.RolloutCreationScope(
          upgradeTypes=[
              scope_enum.CONTROL_PLANE_MINOR,
              scope_enum.CONTROL_PLANE_PATCH,
              scope_enum.NODE_MINOR,
              scope_enum.NODE_PATCH,
          ]
      )

    if 'NONE' in upper_vals:
      return self.messages.RolloutCreationScope(upgradeTypes=[])

    upgrade_types = [upgrade_type_by_name[val] for val in upper_vals]
    return self.messages.RolloutCreationScope(upgradeTypes=upgrade_types)

  def Async(self) -> bool:
    """Parses --async flag.

    The internal representation of --async is set to args.async_, defined in
    calliope/base.py file.

    Returns:
      bool, True if specified, False if unspecified.
    """
    return self.args.async_

  def UpgradeType(
      self,
  ) -> (
      fleet_messages_alpha.UpgradeRolloutSequenceRequest.UpgradeTypeValueValuesEnum
      | None
  ):
    """Parses upgrade type based on flags."""
    if self.args.control_plane_version:
      return (
          self.messages.UpgradeRolloutSequenceRequest.UpgradeTypeValueValuesEnum.CONTROL_PLANE
      )
    if self.args.node_version:
      return (
          self.messages.UpgradeRolloutSequenceRequest.UpgradeTypeValueValuesEnum.NODE
      )
    return None

  def Version(self) -> str | None:
    """Parses version based on flags."""
    return self.args.control_plane_version or self.args.node_version

  def Force(self) -> bool:
    """Parses force flag."""
    return getattr(self.args, 'force', False)

  def IgnoreMaintenancePolicies(self) -> bool:
    """Parses ignore-maintenance-policies flag."""
    return getattr(self.args, 'ignore_maintenance_policies', False)

  def IgnoreClusterDisruptionBudgets(self) -> bool:
    """Parses ignore-disruption-budgets flag."""
    return getattr(self.args, 'ignore_cluster_disruption_budgets', False)

  def SoakDurationOverrideAllStages(self) -> str | None:
    """Parses soak-duration-override-all-stages flag."""
    duration_sec = getattr(self.args, 'soak_duration_override_all_stages', None)
    if duration_sec is None:
      return None
    return f'{duration_sec}s'

  def SoakDurationOverridePerStage(
      self,
  ) -> (
      fleet_messages_alpha.PerStageSoakDurationOverrides
      | fleet_messages_beta.PerStageSoakDurationOverrides
      | None
  ):
    """Parses soak-duration-overrides-per-stage flag."""
    val_dict = getattr(self.args, 'soak_duration_overrides_per_stage', None)
    if not val_dict:
      return None
    overrides = []
    for stage, duration_sec in sorted(val_dict.items()):
      overrides.append(
          self.messages.PerStageSoakDurationOverrides.StageOverridesValue.AdditionalProperty(
              key=str(stage), value=f'{duration_sec}s'
          )
      )
    overrides_val = (
        self.messages.PerStageSoakDurationOverrides.StageOverridesValue(
            additionalProperties=overrides
        )
    )
    return self.messages.PerStageSoakDurationOverrides(
        stageOverrides=overrides_val
    )

  def PatchOnly(self) -> bool:
    """Parses patch only flag."""
    return getattr(self.args, 'patch_only', False)

  def Prioritized(self) -> bool:
    """Parses prioritized flag."""
    return getattr(self.args, 'prioritized', False)
