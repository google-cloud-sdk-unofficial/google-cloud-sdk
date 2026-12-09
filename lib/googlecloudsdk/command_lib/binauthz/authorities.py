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
"""Hooks for Binary Authorization authorities commands."""

from __future__ import annotations

import re
from typing import Any

from googlecloudsdk.api_lib.cloudkms import cryptokeyversions
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.calliope import exceptions as calliope_exceptions
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import resources
from googlecloudsdk.core.util import files

_API_NAME = 'binaryauthorization'
_API_VERSION = 'v2alpha'
_CLOUDKMS_KEY_VERSION_COLLECTION = (
    'cloudkms.projects.locations.keyRings.cryptoKeys.cryptoKeyVersions'
)
_CLOUDKMS_API_VERSION = 'v1'
_MAX_KEY_ID_LENGTH = 512
_MAX_PUBLIC_KEYS_PER_AUTHORITY = 32
_PEM_HEADER_RE = re.compile(r'-----BEGIN ([^-]+)-----')
_SINGLE_PUBLIC_KEY_PEM_RE = re.compile(
    r'\A\s*-----BEGIN PUBLIC KEY-----\r?\n'
    r'(?:[A-Za-z0-9+/=]+\r?\n)+'
    r'-----END PUBLIC KEY-----\s*\Z'
)


class Error(core_exceptions.Error):
  """Base error for binauthz authorities helpers."""


class KeyNotFoundError(Error):
  """Raised when a matching public key is not found on an authority."""


def _ValidateKeyId(key_id: str | None) -> None:
  """Validates optional key_id non-empty and length constraints."""
  if key_id is None:
    return
  if not key_id:
    raise calliope_exceptions.InvalidArgumentException(
        '--key-id',
        '--key-id cannot be empty.',
    )
  if len(key_id) > _MAX_KEY_ID_LENGTH:
    raise calliope_exceptions.InvalidArgumentException(
        '--key-id',
        f'--key-id must be at most {_MAX_KEY_ID_LENGTH} characters.',
    )


def _ResolveSignatureAlgorithm(
    messages: Any, enum_name: str | None, flag_name: str
) -> Any:
  """Looks up a v2alpha PkixPublicKey signature algorithm enum value."""
  sig_alg_enum = messages.PkixPublicKey.SignatureAlgorithmValueValuesEnum
  try:
    value = sig_alg_enum.lookup_by_name(enum_name) if enum_name else None
  except KeyError:
    value = None
  if value is None or enum_name == 'SIGNATURE_ALGORITHM_UNSPECIFIED':
    raise calliope_exceptions.InvalidArgumentException(
        flag_name,
        f'Unsupported signature algorithm [{enum_name}].',
    )
  return value


def _ReadAndValidatePemPublicKey(file_path: str) -> str:
  """Reads a local file and validates it holds one PEM PUBLIC KEY block."""
  raw_bytes = files.ReadBinaryFileContents(file_path)
  try:
    pem = raw_bytes.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
  except UnicodeDecodeError as e:
    raise calliope_exceptions.InvalidArgumentException(
        '--pkix-public-key-file-path',
        f'Public key file [{file_path}] is not valid UTF-8 text: {e}',
    ) from e

  headers = _PEM_HEADER_RE.findall(pem)
  if headers != ['PUBLIC KEY'] or not _SINGLE_PUBLIC_KEY_PEM_RE.match(pem):
    raise calliope_exceptions.InvalidArgumentException(
        '--pkix-public-key-file-path',
        f'Public key file [{file_path}] must contain exactly one PEM '
        'PUBLIC KEY block ("-----BEGIN PUBLIC KEY-----...").',
    )
  return pem


def _BuildPublicKeyFromArgs(args: Any, messages: Any) -> Any | None:
  """Constructs a v2alpha PublicKey message from PKIX or KMS flags.

  Args:
    args: Parsed argparse namespace containing key flags.
    messages: binaryauthorization v2alpha apitools messages module.

  Returns:
    messages.PublicKey if a PKIX or KMS key was specified, otherwise None.
  """
  if args.pkix_public_key_file_path is not None:
    if not args.pkix_public_key_file_path.strip():
      raise calliope_exceptions.InvalidArgumentException(
          '--pkix-public-key-file-path',
          '--pkix-public-key-file-path cannot be empty.',
      )
    pem = _ReadAndValidatePemPublicKey(args.pkix_public_key_file_path)
    enum_name = (
        args.signature_algorithm.upper().replace('-', '_')
        if args.signature_algorithm
        else None
    )
    sig_alg = _ResolveSignatureAlgorithm(
        messages, enum_name, '--signature-algorithm'
    )
    key_id = args.key_id
    _ValidateKeyId(key_id)
    return messages.PublicKey(
        keyId=key_id,
        pkixPublicKey=messages.PkixPublicKey(
            pem=pem,
            signatureAlgorithm=sig_alg,
        ),
    )

  if args.kms_key_version is not None:
    if not args.kms_key_version.strip():
      raise calliope_exceptions.InvalidArgumentException(
          '--kms-key-version',
          '--kms-key-version cannot be empty.',
      )
    key_version_ref = resources.REGISTRY.Parse(
        args.kms_key_version,
        collection=_CLOUDKMS_KEY_VERSION_COLLECTION,
        api_version=_CLOUDKMS_API_VERSION,
    )
    kms_public_key = cryptokeyversions.GetPublicKey(key_version_ref)
    kms_alg_name = (
        kms_public_key.algorithm.name if kms_public_key.algorithm else None
    )
    sig_alg = _ResolveSignatureAlgorithm(
        messages, kms_alg_name, '--kms-key-version'
    )
    key_id = (
        args.key_id
        if args.key_id is not None
        else key_version_ref.RelativeName()
    )
    _ValidateKeyId(key_id)
    return messages.PublicKey(
        keyId=key_id,
        pkixPublicKey=messages.PkixPublicKey(
            pem=kms_public_key.pem,
            signatureAlgorithm=sig_alg,
        ),
    )

  return None


def SetPublicKeyOnCreateRequest(
    unused_ref: Any, args: Any, request: Any
) -> Any:
  """Populates Authority.publicKeys on CreateAuthorityRequest if provided."""
  del unused_ref
  messages = apis.GetMessagesModule(_API_NAME, _API_VERSION)
  public_key = _BuildPublicKeyFromArgs(args, messages)
  if public_key is None:
    if args.key_id is not None:
      raise calliope_exceptions.InvalidArgumentException(
          '--key-id',
          '--key-id cannot be specified without --pkix-public-key-file-path '
          'or --kms-key-version.',
      )
    return request

  if request.authority is None:
    request.authority = messages.Authority()
  request.authority.publicKeys = [public_key]
  return request


def AddPublicKeyToRequest(ref: Any, args: Any, request: Any) -> Any:
  """Appends a new PublicKey onto Authority.publicKeys for update."""
  messages = apis.GetMessagesModule(_API_NAME, _API_VERSION)
  public_key = _BuildPublicKeyFromArgs(args, messages)
  if public_key is None:
    raise calliope_exceptions.InvalidArgumentException(
        '--pkix-public-key-file-path',
        'Either --pkix-public-key-file-path or --kms-key-version must be '
        'specified.',
    )
  existing_keys = list(request.authority.publicKeys or [])

  if len(existing_keys) >= _MAX_PUBLIC_KEYS_PER_AUTHORITY:
    key_flag = (
        '--pkix-public-key-file-path'
        if args.pkix_public_key_file_path
        else '--kms-key-version'
    )
    raise calliope_exceptions.InvalidArgumentException(
        key_flag,
        f'Cannot add public key: authority [{ref.RelativeName()}] already '
        f'has the maximum of {_MAX_PUBLIC_KEYS_PER_AUTHORITY} public keys.',
    )

  if public_key.keyId and any(
      existing.keyId == public_key.keyId for existing in existing_keys
  ):
    raise calliope_exceptions.InvalidArgumentException(
        '--key-id',
        f'Public key with key ID [{public_key.keyId}] already exists on '
        f'authority [{ref.RelativeName()}].',
    )

  existing_keys.append(public_key)
  request.authority.publicKeys = existing_keys
  request.updateMask = 'publicKeys'
  return request


def RemovePublicKeyFromRequest(ref: Any, args: Any, request: Any) -> Any:
  """Removes a matching PublicKey from Authority.publicKeys for update."""
  existing_keys = list(request.authority.publicKeys or [])
  if args.key_id is not None:
    if not args.key_id:
      raise calliope_exceptions.InvalidArgumentException(
          '--key-id',
          '--key-id cannot be empty.',
      )
    remaining_keys = [key for key in existing_keys if key.keyId != args.key_id]
    if len(remaining_keys) == len(existing_keys):
      raise KeyNotFoundError(
          f'No public key with key ID [{args.key_id}] found on authority '
          f'[{ref.RelativeName()}].'
      )
  else:
    if not args.fingerprint:
      raise calliope_exceptions.InvalidArgumentException(
          '--fingerprint',
          '--fingerprint cannot be empty.',
      )
    remaining_keys = [
        key for key in existing_keys if key.fingerprint != args.fingerprint
    ]
    if len(remaining_keys) == len(existing_keys):
      raise KeyNotFoundError(
          f'No public key with fingerprint [{args.fingerprint}] found on '
          f'authority [{ref.RelativeName()}].'
      )

  request.authority.publicKeys = remaining_keys
  request.updateMask = 'publicKeys'
  return request
