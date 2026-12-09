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
"""Shared resource args for insights dataset-configs command."""


import csv
import enum
import os
from typing import Sequence

from googlecloudsdk.command_lib.storage import errors
from googlecloudsdk.command_lib.storage import errors_util
from googlecloudsdk.command_lib.storage import storage_url
from googlecloudsdk.core.util import files


class ConfigType(enum.Enum):
  PROJECTS = 'projects'
  FOLDERS = 'folders'


def get_source_configs_list(
    source_configs_file: str, config_type: ConfigType
) -> Sequence[int]:
  """Parses a CSV file to extract a list of source configs.

  Args:
    source_configs_file: The path to the CSV file.
    config_type: The type of config from ConfigType enum. This is used to
      generate relevant error messages.

  Returns:
    A list of source config IDs as integers.

  Raises:
    errors.Error | ValueError: If the file format is invalid or if a config ID
    is not a valid number.
  """
  source_configs_abs_path = os.path.expanduser(source_configs_file)

  with files.FileReader(source_configs_abs_path) as f:
    try:
      reader = csv.reader(f)

      source_configs_list = []
      for row_number, row in enumerate(reader):
        row = [element.strip() for element in row if element.strip()]

        if (len(row)) > 1:
          raise ValueError(
              'Row {} Should have excatly 1 column, but found {} columns'
              .format(row_number, len(row))
          )
        if any(row) and row[0].strip():
          try:
            source_configs_list.append(int(row[0].strip()))
          except ValueError:
            raise ValueError(
                'Source {} number {} is not a valid number'.format(
                    config_type.value.rstrip('s'), row[0].strip()
                )
            )
    except Exception as e:
      raise errors.Error(
          'Invalid format for file {} provided for the --source-{}-file'
          ' flag.\nError: {}'.format(source_configs_file, config_type.value, e)
      )

  return source_configs_list


def get_existing_source_config(dataset_config_relative_name, client):
  """Gets the existing source config for the dataset config."""
  dataset_config = client.get_dataset_config(dataset_config_relative_name)

  if dataset_config.organizationScope:
    return f'Organization: {dataset_config.organizationNumber}'
  elif dataset_config.sourceProjects is not None:
    return f'sourceProjects: {dataset_config.sourceProjects.projectNumbers}'
  elif dataset_config.sourceFolders is not None:
    return f'sourceFolders: {dataset_config.sourceFolders.folderNumbers}'
  return None


def get_new_source_config(
    organization_scope, source_projects_list, source_folders_list
):
  """Gets the new scope for the dataset config."""
  if organization_scope:
    return f'organizationScope: {organization_scope}'
  elif source_projects_list is not None:
    return f'sourceProjects: {source_projects_list}'
  elif source_folders_list is not None:
    return f'sourceFolders: {source_folders_list}'
  return None


def parse_cloud_storage_destinations(
    command_list: Sequence[str],
    destinations: Sequence[str],
) -> Sequence[str]:
  """Normalizes and validates Cloud Storage sink destination buckets.

  Accepts either bare bucket names (for example, `my-bucket`) or Cloud Storage
  bucket URLs (for example, `gs://my-bucket` or `gs://my-bucket/`) and returns
  bare bucket names without the `gs://` prefix.

  Args:
    command_list: Command path tokens from `args.command_path`.
    destinations: Raw destination bucket strings supplied by the user.

  Returns:
    A list of validated bare Cloud Storage bucket names.

  Raises:
    errors.InvalidUrlError: If any entry is not a valid GCS bucket URL or bare
      bucket name.
  """
  normalized_buckets = []
  for destination in destinations:
    bucket_url = storage_url.storage_url_from_string(
        storage_url.add_gcs_scheme_if_missing(destination)
    )
    errors_util.raise_error_if_not_gcs_bucket(command_list, bucket_url)
    normalized_buckets.append(bucket_url.bucket_name)
  return normalized_buckets


def get_sink_kwargs(args):
  """Extracts non-None Cloud Storage sink keyword arguments from CLI args.

  Args:
    args: Parsed Calliope command arguments containing sink flags.

  Returns:
    A dict of non-None sink keyword arguments for InsightsApi create/update.
  """
  sink_kwargs = {}
  if args.sinks is not None:
    sink_kwargs['sinks'] = args.sinks
  if args.cloud_storage_destinations is not None:
    sink_kwargs['cloud_storage_destinations'] = (
        parse_cloud_storage_destinations(
            args.command_path, args.cloud_storage_destinations
        )
    )
  if args.cloud_storage_destination_path is not None:
    sink_kwargs['cloud_storage_destination_path'] = (
        args.cloud_storage_destination_path
    )
  if args.cloud_storage_schedule_repeats is not None:
    sink_kwargs['cloud_storage_schedule_repeats'] = (
        args.cloud_storage_schedule_repeats
    )
  return sink_kwargs
