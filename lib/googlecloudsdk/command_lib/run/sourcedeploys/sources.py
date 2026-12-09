# -*- coding: utf-8 -*- #
# Copyright 2024 Google LLC. All Rights Reserved.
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
"""Sources for Cloud Run Functions."""

import dataclasses
import enum
import os
from typing import Any
import uuid

from apitools.base.py import exceptions as api_exceptions
from apitools.base.py import transfer  # pytype: disable=import-error
from googlecloudsdk.api_lib.cloudbuild import snapshot as snapshot_lib
from googlecloudsdk.api_lib.storage import storage_api
from googlecloudsdk.api_lib.storage import storage_util
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.command_lib.builds import staging_bucket_util
from googlecloudsdk.command_lib.run import flags
from googlecloudsdk.command_lib.run import validators
from googlecloudsdk.command_lib.run.sourcedeploys import region_name_util
from googlecloudsdk.command_lib.run.sourcedeploys import types
from googlecloudsdk.command_lib.storage import storage_url
from googlecloudsdk.core import exceptions as core_exceptions
from googlecloudsdk.core import log
from googlecloudsdk.core import properties
from googlecloudsdk.core import resources
from googlecloudsdk.core.util import files
from googlecloudsdk.core.util import times

_GCS_PREFIX = 'gs://'
_MAX_BUCKET_NAME_LENGTH = 63


class BucketNameError(core_exceptions.Error):
  """Error for bucket name generation."""


class ArchiveType(enum.Enum):
  ZIP = 'Zip'
  TAR = 'Tar'


@dataclasses.dataclass(frozen=True)
class UploadedSource(object):
  """Represents an uploaded source in GCS."""

  bucket: str
  name: str
  generation: int


def UploadThroughCloudRun(
    source_to_upload,
    region,
    service_ref,
    kms_key=None,
    archive_type=ArchiveType.ZIP,
):
  """Upload source code through Cloud Run API.

  Args:
    source_to_upload: The source to upload.
    region: The region to upload to.
    service_ref: The Cloud Run service resource reference.
    kms_key: Optional. The KMS key to use for encryption.
    archive_type: Optional. The type of archive being uploaded. Determines the
      archive format and MIME type when the source is a local directory. For a
      pre-packaged archive file, the MIME type is derived from the file
      extension, falling back to archive_type if unrecognized.

  Returns:
    UploadedSource, The uploaded source metadata.
  """
  parent = 'projects/{project}/locations/{region}'.format(
      project=properties.VALUES.core.project.Get(required=True), region=region
  )

  messages = apis.GetMessagesModule('run', 'v2')
  run_client = apis.GetClientInstance('run', 'v2', location=region)
  request = messages.RunProjectsLocationsSourceUploadsUploadRequest(
      parent=parent,
      googleCloudRunV2UploadSourceRequest=messages.GoogleCloudRunV2UploadSourceRequest(
          service=service_ref.servicesId,
          encryptionKey=kms_key,
      ),
  )
  mime_type = (
      'application/gzip'
      if archive_type == ArchiveType.TAR
      else 'application/zip'
  )
  if os.path.isdir(source_to_upload):
    with files.TemporaryDirectory() as tmpdir:
      if archive_type == ArchiveType.TAR:
        archive_path = os.path.join(tmpdir, 'source.tar.gz')
        snapshot_lib.Snapshot(
            source_to_upload, include_gitignore=False
        ).MakeTarball(archive_path)
      else:
        archive_path = os.path.join(tmpdir, 'source.zip')
        snapshot_lib.Snapshot(
            source_to_upload, include_gitignore=False
        ).MakeZipFile(archive_path)
      upload = transfer.Upload.FromFile(archive_path, mime_type=mime_type)
      try:
        response = run_client.projects_locations_sourceUploads.Upload(
            request, upload=upload
        )
      # handle the case where the source is too big to upload through Cloud Run
      # API. The exception and message is from
      # apitools/base/py/transfer.py
      except api_exceptions.InvalidUserInputError as e:
        if 'Upload too big' in str(e):
          log.error(
              'Source code is too large to upload through Cloud Run API. Please'
              ' use preuploaded Cloud Storage object or use --no-run-upload to'
              ' upload through GCS.'
          )
        raise e
      finally:
        upload.stream.close()
  else:
    archive_path = source_to_upload
    upload = transfer.Upload.FromFile(
        archive_path, mime_type=_GetMimeType(archive_path, mime_type)
    )
    try:
      response = run_client.projects_locations_sourceUploads.Upload(
          request, upload=upload
      )
    # handle the case where the source is too big to upload through Cloud Run
    # API. The exception and message is from
    # apitools/base/py/transfer.py
    except api_exceptions.InvalidUserInputError as e:
      if 'Upload too big' in str(e):
        log.error(
            'Source code is too large to upload through Cloud Run API. Please'
            ' use preuploaded Cloud Storage object or use --no-run-upload to'
            ' upload through GCS.'
        )
      raise e
    finally:
      upload.stream.close()

  return UploadedSource(
      response.cloudStorageSource.bucket,
      response.cloudStorageSource.object,
      response.cloudStorageSource.generation,
  )


def Upload(
    source,
    region,
    resource_ref,
    source_bucket=None,
    archive_type=ArchiveType.ZIP,
    respect_gitignore=True,
    check_source_bucket_via_list=False,
):
  """Uploads a source to a staging bucket.

  Args:
    source: Location of the source to be uploaded. Can be local path or a
      reference to a GCS object.
    region: The region to upload to.
    resource_ref: The Cloud Run service resource reference.
    source_bucket: The source bucket to upload to, if not None.
    archive_type: The type of archive to upload.
    respect_gitignore: boolean, whether the users .gitignore file should be
      respected when creating the achive to upload.
    check_source_bucket_via_list: Whether to check source bucket existence in
      the project via List before creating it.

  Returns:
    storage_v1_messages.Object, The written GCS object.
  """
  gcs_client = storage_api.StorageClient(location=region)

  bucket_name = _GetOrCreateBucket(
      gcs_client, region, source_bucket, check_source_bucket_via_list
  )
  object_name = _GetObject(source, resource_ref, archive_type)
  log.debug(f'Uploading source to {_GCS_PREFIX}{bucket_name}/{object_name}')

  object_ref = resources.REGISTRY.Create(
      collection='storage.objects',
      bucket=bucket_name,
      object=object_name,
  )
  return staging_bucket_util.Upload(
      source,
      object_ref,
      gcs_client,
      ignore_file=None,
      hide_logs=True,
      respect_gitignore=respect_gitignore,
  )


def GetGcsObject(source: str, location: str):
  """Retrieves the GCS object corresponding to the source location string.

  Args:
    source: The source location string in the format `gs://<bucket>/<object>`.
    location: The location of the GCS object. Used to create a REP client when
      regional endpoints are enabled.

  Returns:
    storage_v1_messages.Object, The GCS object.
  """
  object_ref = storage_util.ObjectReference.FromUrl(source)
  return storage_api.StorageClient(location=location).GetObject(object_ref)


def IsGcsObject(source: str) -> bool:
  """Returns true if the source is located remotely in a GCS object."""
  return isinstance(source, str) and source.startswith(_GCS_PREFIX)


def ParseGcsSource(source: str) -> tuple[str, str, int | None]:
  """Parses a `gs://<bucket>/<object>(#<generation>)` source location.

  Args:
    source: The source location string.

  Returns:
    A (bucket, object, generation) tuple. `generation` is None when the source
    does not pin a specific generation.

  Raises:
    core_exceptions.Error: If the source is not a well-formed GCS object URL.
  """
  url = storage_url.storage_url_from_string(source)
  if (
      getattr(url, 'scheme', None) != storage_url.ProviderPrefix.GCS
      or not url.bucket_name
      or not url.resource_name
  ):
    raise core_exceptions.Error(
        f'Invalid Google Cloud Storage URL [{source}]. Must be in the format'
        ' gs://bucket/object(#generation).'
    )
  generation = int(url.generation) if url.generation else None
  return url.bucket_name, url.resource_name, generation


def ShouldUploadThroughRunApi(container_args: Any, release_track: Any) -> bool:
  """Returns True if the source should be uploaded via Cloud Run Upload Source API."""
  if not flags.IsRunUploadSupported(release_track):
    return False

  source_path = getattr(container_args, 'source', None)
  if IsGcsObject(source_path):
    return False

  if flags.FlagIsExplicitlySet(container_args, 'run_upload'):
    return bool(container_args.run_upload)

  # make no-build deployments to use Cloud Run Upload Source API as the default.
  if validators.IsNoBuildFromSource(release_track, container_args):
    return True
  # make local-build deployments to use Cloud Run Upload Source API as the
  # default.
  if validators.IsLocalBuildFromSource(release_track, container_args):
    return True

  return False


def GetGsutilUri(source) -> str:
  """Returns the gsutil URI of the GCS object.

  Args:
    source: The storage_v1_messages.Object.

  Returns:
    The gsutil URI of the format `gs://<bucket>/<object>(#<generation>)`.
  """
  source_path = f'gs://{source.bucket}/{source.name}'
  if source.generation is not None:
    source_path += f'#{source.generation}'
  return source_path


def _GetOrCreateBucket(
    gcs_client, region, bucket_name=None, check_source_bucket_via_list=False
):
  """Gets or Creates bucket used to store sources."""
  using_default_bucket = bucket_name is None
  bucket = bucket_name or _GetDefaultBucketName(region)
  cors = [
      storage_util.GetMessages().Bucket.CorsValueListEntry(
          method=['GET'],
          origin=[
              'https://*.cloud.google.com',
              'https://*.corp.' + 'google.com',  # To bypass sensitive words
              'https://*.corp.' + 'google.com:*',  # To bypass sensitive words
              'https://*.cloud.google',
              'https://*.byoid.goog',
          ],
      )
  ]
  labels = {
      'used-by': 'cloudrun',
  }

  try:
    log.debug(f'Creating bucket {bucket} in region {region}')
    if check_source_bucket_via_list:
      # CreateBucketIfNotListed always checks ownership, and throws an error if
      # the bucket belongs to a different project.
      gcs_client.CreateBucketIfNotListed(
          bucket,
          location=region,
          cors=cors,
          enable_uniform_level_access=True,
          labels=labels,
      )
    else:
      gcs_client.CreateBucketIfNotExists(
          bucket,
          location=region,
          # To throw an error if bucket belongs to a different project.
          check_ownership=True,
          cors=cors,
          enable_uniform_level_access=True,
          labels=labels,
      )
    return bucket
  except (
      api_exceptions.HttpForbiddenError,
      storage_api.BucketInWrongProjectError,
  ) as e:
    # when bucket belongs to a different project, we get one of the above
    # errors.
    # case 1: ownership check blocked due to vpc-sc.
    # case 2: ownership check succeeds, but bucket belongs to a different
    # project.
    # This is to handle Denial-of-Service attacks. See b/419851587
    if using_default_bucket:
      random_bucket = _GetRandomBucketName()
      log.debug(
          f'Failed to provision {bucket}, retrying with {random_bucket}'
          f' in region {region}'
      )
      if check_source_bucket_via_list:
        # CreateBucketIfNotListed always checks ownership, and throws an error
        # if the bucket belongs to a different project.
        gcs_client.CreateBucketIfNotListed(
            random_bucket,
            location=region,
            cors=cors,
            enable_uniform_level_access=True,
            labels=labels,
        )
      else:
        gcs_client.CreateBucketIfNotExists(
            random_bucket,
            location=region,
            # To throw an error if bucket belongs to a different project.
            check_ownership=True,
            cors=cors,
            enable_uniform_level_access=True,
            labels=labels,
        )
      return random_bucket
    raise e


def _GetMimeType(archive_path: str, default: str) -> str:
  """Returns the MIME type of an archive file based on its extension.

  Args:
    archive_path: Path to the archive file.
    default: MIME type to return if the extension is not recognized.
  """
  lower_path = archive_path.lower()
  if lower_path.endswith('.zip'):
    return 'application/zip'
  if lower_path.endswith(('.tar.gz', '.tgz', '.gz')):
    return 'application/gzip'
  return default


def _GetArchiveSuffix(path: str) -> str:
  """Returns the archive extension of `path`, keeping `.tar.gz` intact."""
  if path.endswith('.tar.gz'):
    return '.tar.gz'
  return os.path.splitext(path)[1]


def _GetObject(source, resource_ref, archive_type=ArchiveType.ZIP):
  """Gets the object name for a source to be uploaded."""
  suffix = '.tar.gz' if archive_type == ArchiveType.TAR else '.zip'
  if source.startswith(_GCS_PREFIX) or os.path.isfile(source):
    suffix = _GetArchiveSuffix(source)

  # TODO(b/319452047) update object naming
  file_name = '{stamp}-{uuid}{suffix}'.format(
      stamp=times.GetTimeStampFromDateTime(times.Now()),
      uuid=uuid.uuid4().hex,
      suffix=suffix,
  )

  object_path = (
      f'{types.GetKind(resource_ref)}s/{resource_ref.Name()}/{file_name}'
  )
  return object_path


def _GetDefaultBucketName(region: str) -> str:
  """Returns the default regional bucket name.

  Args:
    region: Cloud Run region.

  Returns:
    GCS bucket name.
  """
  safe_project = (
      properties.VALUES.core.project.Get(required=True)
      .replace(':', '_')
      .replace('.', '_')
      # The string 'google' is not allowed in bucket names.
      .replace('google', 'elgoog')
  )
  return (
      _GetBucketName(safe_project, region)
      if region is not None
      else f'run-sources-{safe_project}'
  )


def _GetBucketName(safe_project, region):
  """Generates a regional bucket name, shortening the region if necessary.

  Args:
    safe_project: The project ID, with characters unsafe for bucket names
      replaced.
    region: The Cloud Run region.

  Returns:
    A valid GCS bucket name.

  Raises:
    BucketNameError: If the region is too long and cannot be shortened.
  """
  bucket_name_base = f'run-sources-{safe_project}-{region}'
  if len(bucket_name_base) <= _MAX_BUCKET_NAME_LENGTH:
    return bucket_name_base

  try:
    short_region = region_name_util.ShortenGcpRegion(region)
  except region_name_util.UnknownRegionError as e:
    raise BucketNameError(
        f'Could not generate bucket name for region [{region}] because it is'
        ' too long and the region is not a known region to shorten.'
    ) from e

  return f'run-sources-{safe_project}-{short_region}'


def _GetRandomBucketName() -> str:
  """Returns a random bucket name.

  Returns:
    GCS bucket name.
  """
  suffix = uuid.uuid4().hex
  return f'run-sources-{suffix}'
