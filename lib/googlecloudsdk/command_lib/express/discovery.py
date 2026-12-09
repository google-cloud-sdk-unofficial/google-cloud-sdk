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
"""Path discovery for `cloud-express.yaml`."""

from __future__ import annotations

import os

from googlecloudsdk.command_lib.express import exceptions
from googlecloudsdk.core.util import files

EXPRESS_FILENAME = 'cloud-express.yaml'
_VCS_MARKERS = ('.git', '.hg', '.jj')


def _CheckNotDirectory(candidate: str) -> None:
  """Raises `ExpressFileError` if `candidate` is an existing directory."""
  if os.path.isdir(candidate):
    raise exceptions.ExpressFileError(
        f'Expected [{candidate}] to be a file, but found a directory.'
    )


def ResolveExpressPath(
    directory: str | None = None,
    cwd: str | None = None,
) -> tuple[str, bool]:
  """Resolves the target `cloud-express.yaml` path and whether it exists.

  Args:
    directory: Explicit directory to inspect (`~` is expanded) without walking
      parent directories. When `None`, walks upward from `cwd`, stopping at the
      nearest VCS root (`.git`, `.hg`, `.jj`) or at `$HOME`.
    cwd: Starting working directory used when `directory` is `None`. When
      `None`, defaults to `files.GetCWD()`.

  Returns:
    A `(target_path, exists_on_disk)` tuple where `target_path` is the
    discovered file path when `exists_on_disk` is `True`, or the default
    creation path (the VCS root when inside a repository, else the starting
    directory) when `exists_on_disk` is `False`.

  Raises:
    ExpressFileError: If `directory` points to a non-directory file or if a
      candidate `cloud-express.yaml` path is itself a directory.
  """
  if directory is not None:
    target_dir = os.path.realpath(files.ExpandHomeDir(directory))
    if os.path.exists(target_dir) and not os.path.isdir(target_dir):
      raise exceptions.ExpressFileError(
          f'Path [{target_dir}] is not a directory.'
      )
    candidate = os.path.join(target_dir, EXPRESS_FILENAME)
    _CheckNotDirectory(candidate)
    return candidate, os.path.exists(candidate)

  start_dir = os.path.realpath(cwd if cwd is not None else files.GetCWD())
  home_raw = files.ExpandHomeDir('~')
  home_dir = os.path.realpath(home_raw) if home_raw else None

  current = start_dir
  vcs_root: str | None = None
  while True:
    candidate = os.path.join(current, EXPRESS_FILENAME)
    _CheckNotDirectory(candidate)
    if os.path.exists(candidate):
      return candidate, True
    if any(
        os.path.exists(os.path.join(current, marker)) for marker in _VCS_MARKERS
    ):
      vcs_root = current
      break
    parent = os.path.dirname(current)
    if parent == current or (home_dir and current == home_dir):
      break
    current = parent

  create_dir = vcs_root if vcs_root is not None else start_dir
  return os.path.join(create_dir, EXPRESS_FILENAME), False
