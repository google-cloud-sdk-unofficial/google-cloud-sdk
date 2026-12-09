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

"""Command to create an HA Controller."""


import textwrap

from googlecloudsdk.api_lib.compute import base_classes
from googlecloudsdk.api_lib.compute.ha_controllers import utils as api_utils
from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.compute import exceptions as compute_exceptions
from googlecloudsdk.command_lib.compute.ha_controllers import utils
from googlecloudsdk.command_lib.util.apis import arg_utils


_NODE_AFFINITY_FILE_HELP_TEXT = textwrap.dedent("""\
    The JSON/YAML file containing the configuration of desired nodes onto
    which instance in this zone could be scheduled. These rules filter the nodes
    according to their node affinity labels. A node's affinity labels come
    from the node template of the group the node is in.

    The file should contain a list of a JSON/YAML objects. For an example,
    see https://cloud.google.com/compute/docs/nodes/provisioning-sole-tenant-vms#configure_node_affinity_labels.
    The following list describes the fields:

    *key*::: Corresponds to the node affinity label keys of
    the Node resource.
    *operator*::: Specifies the node selection type. Must be one of:
      `IN`: Requires Compute Engine to seek for matched nodes.
      `NOT_IN`: Requires Compute Engine to avoid certain nodes.
    *values*::: Optional. A list of values which correspond to the node
    affinity label values of the Node resource.
    """)


@base.DefaultUniverseOnly
@base.ReleaseTracks(base.ReleaseTrack.ALPHA, base.ReleaseTrack.PREVIEW)
class Create(base.CreateCommand):
  """Create an HA Controller.

  Create a High Availability (HA) Controller, which helps
  ensure that a virtual machine (VM) instance remains operational by
  automatically managing failover across two zones.
  """

  detailed_help = {
      'EXAMPLES': """\
          To create an HA Controller named `my-ha-controller` in the
          `us-central1` region that manages the VM `my-instance` across the
          `us-central1-a` and `us-central1-b` zones with automatic failover,
          run:

            $ {command} my-ha-controller \\
                --region=us-central1 \\
                --instance-name=my-instance \\
                --failover-initiation=automatic \\
                --zone-configuration=zone=us-central1-a \\
                --zone-configuration=zone=us-central1-b
          """,
  }

  @classmethod
  def Args(cls, parser):
    base.ASYNC_FLAG.AddToParser(parser)
    utils.AddHaControllerNameArgToParser(
        parser, cls.ReleaseTrack().name.lower()
    )
    messages = utils.GetMessagesModule(cls.ReleaseTrack().name.lower())
    parser.add_argument(
        '--description',
        help=(
            'An optional, user-provided description for the HA Controller to'
            ' help identify its purpose.'
        ),
    )
    parser.add_argument(
        '--instance-name',
        help=(
            'The name of the existing VM that the HA Controller manages. This'
            ' VM must already exist in one of the zones specified in'
            ' --zone-configuration.'
        ),
    )
    parser.add_argument(
        '--failover-initiation',
        required=True,
        type=lambda x: arg_utils.ChoiceToEnum(
            x,
            messages.HaController.FailoverInitiationValueValuesEnum,
        ),
        help=(
            'Specifies how a failover is triggered. Set to manual-only if you'
            ' want to trigger failovers yourself. Must be one of:'
            f' {utils.EnumTypeToChoices(messages.HaController.FailoverInitiationValueValuesEnum)}'
        ),
    )

    reservation_affinity_enum = (
        messages.HaControllerZoneConfigurationReservationAffinity.ConsumeReservationTypeValueValuesEnum
    )
    if cls.ReleaseTrack() == base.ReleaseTrack.PREVIEW:
      reservation_affinity_type = (
          lambda x: utils.ReservationAffinityChoiceToEnum(
              x, reservation_affinity_enum
          )
      )
      reservation_affinity_choices = ', '.join(
          utils.SUPPORTED_RESERVATION_AFFINITY_CHOICES
      )
    else:
      reservation_affinity_type = lambda x: arg_utils.ChoiceToEnum(
          x, reservation_affinity_enum
      )
      reservation_affinity_choices = utils.EnumTypeToChoices(
          reservation_affinity_enum
      )
    parser.add_argument(
        '--zone-configuration',
        required=True,
        type=arg_parsers.ArgObject(
            enable_file_upload=False,
            spec={
                'reservation': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies the reservation name. The reservation must'
                        ' exist within the HA Controller region.'
                    ),
                ),
                'reservation-affinity': arg_parsers.ArgObject(
                    value_type=reservation_affinity_type,
                    help_text=(
                        'Specifies the reservation-affinity value.'
                        f' Must be one of: {reservation_affinity_choices}'
                    ),
                ),
                'node': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies the node name. The node must exist within'
                        ' the HA Controller region.'
                    ),
                ),
                'node-group': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies the node-group name. The node-group must'
                        ' exist within the HA Controller region.'
                    ),
                ),
                'node-affinity-file': arg_parsers.ArgObject(
                    value_type=arg_parsers.FileContents(),
                    enable_file_upload=False,
                    help_text=_NODE_AFFINITY_FILE_HELP_TEXT,
                ),
                'node-project': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies the name of the project with shared sole'
                        ' tenant node groups to create an instance in.'
                    ),
                ),
                'zone': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies the zone. The zone must be within the HA'
                        ' Controller region.'
                    ),
                ),
            },
        ),
        action=arg_parsers.FlattenAction(),
        help=(
            'Configures the two zones for the HA Controller and specifies how'
            ' VM capacity is reserved in each zone. You can also specify an'
            ' existing reservation or a node-group to guarantee capacity. You'
            ' must specify at least the name of the primary zone where the VM'
            ' instance is located. If only one zone configuration is provided,'
            ' it will be assumed to be the primary zone, and'
            ' the other zone will be inferred based on the replica zones of'
            ' the boot disk currently attached to the instance. During'
            ' inference, the node and reservation affinities will be copied'
            " from the instance to the primary zone's configuration."
        ),
    )
    network_auto_config_help = (
        'This flag configures the regional internal passthrough Network'
        ' Load Balancer for the HA Controller.'
    )
    if cls.ReleaseTrack() == base.ReleaseTrack.PREVIEW:
      network_auto_config_help += (
          ' If you want to configure per-zone IP addresses for the'
          ' network interfaces of the virtual machine, then use the'
          ' `--instance-network-interface` flag.'
      )
    parser.add_argument(
        '--network-auto-configuration',
        required=False,
        type=arg_parsers.ArgObject(
            required_keys=['stack-type'],
            spec={
                'stack-type': arg_parsers.ArgObject(
                    value_type=lambda x: arg_utils.ChoiceToEnum(
                        x,
                        messages.HaControllerNetworkingAutoConfigurationInternal.StackTypeValueValuesEnum),
                    help_text=(
                        'Specifies the IP stack type for'
                        ' the network configuration. The value must be'
                        ' compatible with the stack type of the instance, and'
                        ' it must be one of:'
                        f' {utils.EnumTypeToChoices(messages.HaControllerNetworkingAutoConfigurationInternal.StackTypeValueValuesEnum)}.'
                    ),
                ),
                'address': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies an optional IPv4 virtual IP (VIP)'
                        ' address for the regional forwarding rule. If you'
                        ' don\'t specify an address and `stack-type` includes'
                        ' IPv4 (`ipv4-only` or `ipv4-ipv6`), then the system'
                        ' allocates an ephemeral IPv4 address from the subnet.'
                    ),
                ),
                'internal-ipv6-address': arg_parsers.ArgObject(
                    value_type=str,
                    help_text=(
                        'Specifies an optional internal IPv6 virtual'
                        ' IP (VIP) address for the regional forwarding rule.'
                        ' If you don\'t specify an address and `stack-type`'
                        ' includes IPv6 (`ipv6-only` or `ipv4-ipv6`), then the'
                        ' system allocates an ephemeral IPv6 address from the'
                        ' subnet.'
                    ),
                ),
            },
        ),
        action=arg_parsers.FlattenAction(),
        help=network_auto_config_help,
    )
    if cls.ReleaseTrack() == base.ReleaseTrack.PREVIEW:
      parser.add_argument(
          '--instance-network-interface',
          required=False,
          type=arg_parsers.ArgObject(
              spec={
                  'zone': arg_parsers.ArgObject(
                      value_type=str,
                      help_text=(
                          'Specifies the zone of the network interface. The'
                          ' zone must be specified in --zone-configuration.'
                      ),
                  ),
                  'name': arg_parsers.ArgObject(
                      value_type=str,
                      help_text=(
                          'Specifies the name of the network interface (for'
                          ' example, nic0).'
                      ),
                  ),
                  'address': arg_parsers.ArgObject(
                      value_type=str,
                      help_text=(
                          'Specifies an optional IPv4 address to assign to the'
                          ' network interface in the specified zone.'
                      ),
                  ),
                  'internal-ipv6-address': arg_parsers.ArgObject(
                      value_type=str,
                      help_text=(
                          'Specifies an optional internal IPv6 address to'
                          ' assign to the network interface in the specified'
                          ' zone.'
                      ),
                  ),
              },
          ),
          action=arg_parsers.FlattenAction(),
          help=(
              'Configures per-zone IP addresses for the instance network'
              ' interfaces.'
          ),
      )
    parser.add_argument(
        '--backend-service',
        required=False,
        type=arg_parsers.ArgList(min_length=1),
        help=(
            'Specifies existing backend service references (names or full URLs'
            ' can be used) to be used with the HA Controller.'
        ),
    )

    parser.add_argument(
        '--migrate-disks-to-regional',
        action=arg_parsers.StoreTrueFalseAction,
        help=(
            'Specifies whether to migrate the zonal disks of the VM to'
            ' regional disks. The HA controller requires regional disks. To'
            ' migrate the disks, you must supply the --zone-configuration'
            ' flag for the two zones where the regional disks store and'
            ' replicate data.'
        ),
    )

  def Run(self, args):
    holder = base_classes.ComputeApiHolder(self.ReleaseTrack())
    client = holder.client
    ha_controller_ref = args.CONCEPTS.ha_controller.Parse()
    # Safely extract valid zones
    configuration_zones = [
        c.get('zone') for c in args.zone_configuration if 'zone' in c
    ]
    if len(configuration_zones) != 2 and args.migrate_disks_to_regional:
      raise compute_exceptions.AbortedError(
          'If you migrate zonal disks to regional disks, then you must specify'
          ' both zone configurations with a valid "zone" key.'
      )
    ha_controller = client.messages.HaController(
        name=ha_controller_ref.Name(),
        region=ha_controller_ref.region,
        description=args.description,
        instanceName=args.instance_name,
        failoverInitiation=args.failover_initiation,
        zoneConfigurations=utils.MakeZoneConfiguration(
            args.zone_configuration,
            api_version=client.api_version,
            instance_network_interface=getattr(
                args, 'instance_network_interface', None
            ),
        ),
        networkingAutoConfiguration=utils.MakeNetworkConfiguration(
            args.network_auto_configuration,
            api_version=client.api_version,
        ),
    )
    if len(configuration_zones) == 2 and args.migrate_disks_to_regional:
      instance, primary_zone, secondary_zone = utils.ValidateReplicaZones(
          holder,
          args.instance_name or ha_controller_ref.Name(),
          ha_controller_ref.project,
          ha_controller_ref.region,
          configuration_zones,
      )
      utils.MigrateZonalDisksToRegional(
          holder,
          instance,
          ha_controller_ref.project,
          ha_controller_ref.region,
          primary_zone,
          secondary_zone,
      )
    if args.backend_service:
      ha_controller.backendServices = args.backend_service
    return api_utils.Insert(
        holder, ha_controller, ha_controller_ref, args.async_
    )
