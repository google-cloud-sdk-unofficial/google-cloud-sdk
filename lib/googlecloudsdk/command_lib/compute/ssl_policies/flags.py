# -*- coding: utf-8 -*- #
# Copyright 2017 Google LLC. All Rights Reserved.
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
"""Flags and helpers for the compute ssl-policies commands."""


from googlecloudsdk.calliope import arg_parsers
from googlecloudsdk.calliope import base
from googlecloudsdk.command_lib.compute import completers as compute_completers
from googlecloudsdk.command_lib.compute import flags as compute_flags

# The default output format for the list sub-command.
DEFAULT_LIST_FORMAT = """\
    table(
      name,
      profile,
      minTlsVersion,
      postQuantumKeyExchange
    )"""

# The default output format for the list sub-command.
DEFAULT_AGGREGATED_LIST_FORMAT = """\
    table(
      name,
      region.basename(),
      profile,
      minTlsVersion,
      postQuantumKeyExchange
    )"""


# Mapping between user supplied argument to the string expected by API.
_TLS_VERSION_MAP = {
    '1.0': 'TLS_1_0',
    '1.1': 'TLS_1_1',
    '1.2': 'TLS_1_2',
    '1.3': 'TLS_1_3',
}


class GlobalSslPoliciesCompleter(compute_completers.ListCommandCompleter):

  def __init__(self, **kwargs):
    super(GlobalSslPoliciesCompleter, self).__init__(
        collection='compute.sslPolicies',
        list_command='compute ssl-policies list --global --uri',
        **kwargs)


class RegionalSslPoliciesCompleter(compute_completers.ListCommandCompleter):

  def __init__(self, **kwargs):
    super(RegionalSslPoliciesCompleter, self).__init__(
        collection='compute.regionSslPolicies',
        list_command='compute ssl-policies list --filter=region:* --uri',
        **kwargs)


class SslPoliciesCompleter(compute_completers.ListCommandCompleter):
  """An SSL policy completer for a resource argument."""

  def __init__(self, **kwargs):
    super(SslPoliciesCompleter, self).__init__(
        completers=[GlobalSslPoliciesCompleter, RegionalSslPoliciesCompleter],
        **kwargs)


def GetSslPolicyArgument(required=True, plural=False):
  """Returns the resource argument object for the SSL policy flag."""
  return compute_flags.ResourceArgument(
      name='SSL_POLICY',
      resource_name='SSL policy',
      completer=SslPoliciesCompleter,
      plural=plural,
      custom_plural='SSL policies',
      required=required,
      global_collection='compute.sslPolicies')


def GetSslPolicyArgumentForOtherResource(proxy_type, required=False):
  """Returns the flag for specifying the SSL policy."""
  return compute_flags.ResourceArgument(
      name='--ssl-policy',
      resource_name='SSL policy',
      completer=SslPoliciesCompleter,
      plural=False,
      required=required,
      global_collection='compute.sslPolicies',
      short_help=(
          'A reference to an SSL policy resource that defines the server-side '
          'support for SSL features.'),
      detailed_help="""\
        A reference to an SSL policy resource that defines the server-side
        support for SSL features and affects the connections between clients
        and load balancers that are using the {proxy_type} proxy. The SSL
        policy must exist and cannot be
        deleted while referenced by a target {proxy_type} proxy.
        """.format(proxy_type=proxy_type))


def GetSslPolicyMultiScopeArgument(
    required=True, plural=False, help_text=None
):
  """Returns the resource argument object for the SSL policy flag."""
  return compute_flags.ResourceArgument(
      name='SSL_POLICY',
      resource_name='SSL policy',
      completer=SslPoliciesCompleter,
      plural=plural,
      custom_plural='SSL policies',
      required=required,
      regional_collection='compute.regionSslPolicies',
      global_collection='compute.sslPolicies',
      detailed_help=help_text,
  )


def GetSslPolicyMultiScopeArgumentForOtherResource(proxy_type, required=False):
  """Returns the flag for specifying the SSL policy."""
  return compute_flags.ResourceArgument(
      name='--ssl-policy',
      resource_name='SSL policy',
      completer=SslPoliciesCompleter,
      plural=False,
      required=required,
      regional_collection='compute.regionSslPolicies',
      global_collection='compute.sslPolicies',
      global_help_text=(
          'If set, the SSL policy specified by `--ssl-policy` is a global'
          ' resource rather than a regional one.'
      ),
      region_help_text=(
          'Google Cloud region of the regional SSL policy to operate on (for'
          ' example, `us-central1`).'
      ),
      short_help=(
          'Name or URI of an existing SSL policy resource that defines the'
          ' server-side support for SSL features.'
      ),
      detailed_help="""\
        Name or URI of an existing SSL policy resource (for example,
        `my-ssl-policy`) that defines the server-side support for SSL features
        and affects the connections between clients and load balancers that are
        using the {proxy_type} proxy. The SSL policy must already exist and
        cannot be deleted while referenced by a target {proxy_type} proxy.
        """.format(proxy_type=proxy_type))


def GetClearSslPolicyArgumentForOtherResource(proxy_type, required=False):
  """Returns the flag for clearing the SSL policy."""
  return base.Argument(
      '--clear-ssl-policy',
      action='store_true',
      default=False,
      required=required,
      help="""\
      If set, removes any attached SSL policy from the target {} proxy and
      reverts the proxy to the default Google Cloud SSL policy settings.
      """.format(proxy_type))


def GetDescriptionFlag():
  """Returns the flag for SSL policy description."""
  return base.Argument(
      '--description',
      help='An optional, textual description for the SSL policy.')


def GetProfileFlag(default=None):
  """Returns the flag for specifying the SSL policy profile."""
  return base.Argument(
      '--profile',
      choices={
          'COMPATIBLE': (
              'Compatible profile. Allows the broadest set of clients, even '
              'those which support only out-of-date SSL features, to negotiate '
              'SSL with the load balancer.'),
          'MODERN':
              ('Modern profile. Supports a wide set of SSL features, allowing '
               'modern clients to negotiate SSL.'),
          'RESTRICTED':
              ('Restricted profile. Supports a reduced set of SSL features, '
               'intended to meet stricter compliance requirements.'),
          'CUSTOM': (
              'Custom profile. Allows customization by selecting only the '
              'features which are required. The list of all available features '
              'can be obtained using:\n\n'
              '  gcloud compute ssl-policies list-available-features\n'),
          'FIPS_202205': (
              'FIPS_202205 profile. Supports a reduced set of SSL features, '
              'intended to meet stricter compliance requirements.'),
      },
      default=default,
      help=(
          'SSL policy profile. Changing profile from CUSTOM to '
          'COMPATIBLE|MODERN|RESTRICTED|FIPS_202205 will clear the '
          'custom-features field.'))


def GetMinTlsVersionFlag(default=None):
  """Returns the flag for specifying minimum TLS version of an SSL policy."""
  return base.Argument(
      '--min-tls-version',
      choices={
          '1.0': 'TLS 1.0.',
          '1.1': 'TLS 1.1.',
          '1.2': 'TLS 1.2.',
          '1.3': 'TLS 1.3.',
      },
      default=default,
      help='Minimum TLS version.')


def GetCustomFeaturesFlag():
  """Returns the flag for specifying custom features in an SSL policy."""
  return base.Argument(
      '--custom-features',
      metavar='CUSTOM_FEATURES',
      type=arg_parsers.ArgList(),
      help=(
          'Comma-separated list of custom SSL/TLS cryptographic features '
          'to enable for the policy (for example, '
          '`TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384,'
          'TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384`), required when the '
          'profile being used is `CUSTOM`.\n\n'
          'The list of all supported custom features can be obtained using:\n\n'
          '  gcloud compute ssl-policies list-available-features\n'))


def GetPostQuantumKeyExchangeFlag():
  """Returns the flag for specifying post-quantum key exchange."""
  return base.Argument(
      '--post-quantum-key-exchange',
      choices={
          'DEFAULT': (
              'Post-quantum key exchange is disabled until it becomes enabled '
              'by default on load balancers.'),
          'DEFERRED': (
              'Post-quantum key exchange with clients is temporarily '
              'disabled.'),
          'ENABLED': (
              'Post-quantum key exchange is enabled.'),
      },
      help='Whether to use post-quantum key exchange.')


def ParseTlsVersion(tls_version):
  return _TLS_VERSION_MAP[tls_version] if tls_version else None


def GetTlsModeFlag():
  """Returns the flag for specifying TLS mode."""
  return base.Argument(
      '--tls-mode',
      choices={
          'SIMPLE': 'Secures connections with standard TLS semantics.',
          'MUTUAL': (
              'Secures connections to the backends that use mutual TLS by '
              'presenting client certificates for authentication.'
          )
      },
      help='Indicates how TLS is enforced for server connections.'
  )


def GetTlsSettingsSubjectAltNamesFlag():
  """Returns the flag for subject alternative names in server TLS settings."""
  return base.Argument(
      '--tls-settings-subject-alt-names',
      metavar='SUBJECT_ALT_NAME',
      type=arg_parsers.ArgList(),
      help="""\
      A comma-separated list of alternate names used to verify the subject
      identity in the certificate presented by the client during mutual TLS
      (mTLS) handshakes.
      """,
  )

