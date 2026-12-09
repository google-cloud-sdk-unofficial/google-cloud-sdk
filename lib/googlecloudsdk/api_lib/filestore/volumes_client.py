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
"""Client for Filestore volumes in volume pools."""

from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.api_lib.util import waiter
from googlecloudsdk.core import resources

API_NAME = 'file'
BETA_API_VERSION = 'v1beta1'
OPERATIONS_COLLECTION = 'file.projects.locations.operations'


class VolumesClient:
  """Wrapper for the volumePools.volumes methods of the Filestore API."""

  def __init__(self, version=BETA_API_VERSION, location=None):
    """Initializes the client.

    Args:
      version: str, the Filestore API version.
      location: str, the location of the volumes, used to select the regional
        endpoint when regional/endpoint_mode is set. None uses the global
        endpoint.
    """
    self._version = version
    self.client = apis.GetClientInstance(API_NAME, version, location=location)
    self.messages = apis.GetMessagesModule(API_NAME, version)

  @property
  def _service(self):
    return self.client.projects_locations_volumePools_volumes

  def GetVolume(self, volume_ref):
    """Gets a volume.

    Args:
      volume_ref: The volume resource reference.

    Returns:
      The Volume message.
    """
    request = self.messages.FileProjectsLocationsVolumePoolsVolumesGetRequest(
        name=volume_ref.RelativeName()
    )
    return self._service.Get(request)

  def CreateVolume(self, volume_ref, quota_mib=None, ip_acls=None):
    """Creates a volume. The API call is synchronous.

    Args:
      volume_ref: The volume resource reference.
      quota_mib: int, the maximum size of the volume in MiB, or None to use the
        pool's default volume quota.
      ip_acls: [NfsExportOptions], the IP ACLs of the volume, or None.

    Returns:
      The created Volume message.
    """
    volume = self.messages.Volume(ipAcls=ip_acls or [])
    if quota_mib is not None:
      volume.quotaMib = quota_mib
    request = (
        self.messages.FileProjectsLocationsVolumePoolsVolumesCreateRequest(
            parent=volume_ref.Parent().RelativeName(),
            volumeId=volume_ref.Name(),
            volume=volume,
        )
    )
    return self._service.Create(request)

  def CreateVolumeFromSource(
      self, volume_ref, backup_name, request_id, ip_acls=None
  ):
    """Starts creating a volume from a Filestore backup.

    Args:
      volume_ref: The resource reference of the volume to create.
      backup_name: str, the full resource name of the source backup.
      request_id: str, a UUID4 that makes retries of this request idempotent.
      ip_acls: [NfsExportOptions], the IP ACLs of the volume, or None.

    Returns:
      The long-running Operation message.
    """
    body = self.messages.CreateFromSourceRequest(
        volumeId=volume_ref.Name(),
        backup=backup_name,
        ipAcls=ip_acls or [],
        requestId=request_id,
    )
    request = self.messages.FileProjectsLocationsVolumePoolsVolumesCreateFromSourceRequest(
        parent=volume_ref.Parent().RelativeName(),
        createFromSourceRequest=body,
    )
    return self._service.CreateFromSource(request)

  def UpdateVolume(self, volume_ref, volume, update_mask):
    """Updates a volume. The API call is synchronous.

    Args:
      volume_ref: The volume resource reference.
      volume: The Volume message with the fields to update set.
      update_mask: str, comma-separated field paths to update.

    Returns:
      The updated Volume message.
    """
    request = self.messages.FileProjectsLocationsVolumePoolsVolumesPatchRequest(
        name=volume_ref.RelativeName(),
        volume=volume,
        updateMask=update_mask,
    )
    return self._service.Patch(request)

  def UnfreezeVolume(self, volume_ref, request_id, ip_acls=None):
    """Starts unfreezing a COLD volume.

    Args:
      volume_ref: The volume resource reference.
      request_id: str, a UUID4 that makes retries of this request idempotent.
      ip_acls: [NfsExportOptions], the IP ACLs to apply to the unfrozen volume,
        or None to let the service choose.

    Returns:
      The long-running Operation message.
    """
    request = (
        self.messages.FileProjectsLocationsVolumePoolsVolumesUnfreezeRequest(
            name=volume_ref.RelativeName(),
            unfreezeVolumeRequest=self.messages.UnfreezeVolumeRequest(
                ipAcls=ip_acls or [], requestId=request_id
            ),
        )
    )
    return self._service.Unfreeze(request)

  def GetOperationRef(self, operation):
    """Returns the resource reference of a long-running operation."""
    return resources.REGISTRY.ParseRelativeName(
        operation.name,
        collection=OPERATIONS_COLLECTION,
        api_version=self._version,
    )

  def WaitForOperation(self, operation_ref, message):
    """Waits for a long-running operation to finish.

    Args:
      operation_ref: The operation resource reference.
      message: str, the progress message to display while waiting.

    Raises:
      waiter.OperationError: If the operation finished with an error.

    Returns:
      The response field of the finished operation.
    """
    return waiter.WaitFor(
        waiter.CloudOperationPollerNoResources(
            self.client.projects_locations_operations
        ),
        operation_ref,
        message,
    )
