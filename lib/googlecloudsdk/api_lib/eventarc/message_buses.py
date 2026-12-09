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
"""Utilities for Eventarc MessageBuses API."""


from apitools.base.py import list_pager
from googlecloudsdk.api_lib.eventarc import base
from googlecloudsdk.api_lib.eventarc import common
from googlecloudsdk.api_lib.eventarc import common_publishing
from googlecloudsdk.api_lib.util import apis
from googlecloudsdk.core import exceptions
from googlecloudsdk.core import resources


class NoFieldsSpecifiedError(exceptions.Error):
  """Error when no fields were specified for a Patch operation."""


def GetMessageBusURI(resource):
  message_buses = resources.REGISTRY.ParseRelativeName(
      resource.name, collection='eventarc.projects.locations.messageBuses'
  )
  return message_buses.SelfLink()


def GetDefaultMessageBusName(location_ref):
  """Returns the relative resource name of the default message bus."""
  return '{}/defaultMessageBus'.format(location_ref.RelativeName())


def _BuildMessageBusMessage(
    messages, name, logging_config, crypto_key_name, labels
):
  """Builds a MessageBus proto message."""
  logging_config_enum = None
  if logging_config is not None:
    logging_config_enum = messages.LoggingConfig(
        logSeverity=messages.LoggingConfig.LogSeverityValueValuesEnum(
            logging_config
        ),
    )
  return messages.MessageBus(
      name=name,
      loggingConfig=logging_config_enum,
      cryptoKeyName=crypto_key_name,
      labels=labels,
  )


def _BuildMessageBusUpdateMask(
    logging_config, crypto_key, clear_crypto_key, labels
):
  """Builds a comma-separated update mask for a MessageBus."""
  update_mask = []
  if logging_config:
    update_mask.append('loggingConfig')
  if crypto_key or clear_crypto_key:
    update_mask.append('cryptoKeyName')
  if labels:
    update_mask.append('labels')

  if not update_mask:
    raise NoFieldsSpecifiedError('Must specify at least one field to update.')
  return ','.join(update_mask)


def _BuildCloudEventAttributes(publishing_messages, event_attributes):
  """Builds CloudEvent attributes map for Eventarc Publishing v1."""
  if event_attributes is None:
    return None
  cloud_event_cls = (
      publishing_messages.GoogleCloudEventarcPublishingV1CloudEvent
  )
  attr_value_cls = (
      publishing_messages.GoogleCloudEventarcPublishingV1CloudEventCloudEventAttributeValue
  )
  return cloud_event_cls.AttributesValue(
      additionalProperties=[
          cloud_event_cls.AttributesValue.AdditionalProperty(
              key=key,
              value=attr_value_cls(ceString=value),
          )
          for key, value in event_attributes.items()
      ]
  )


def _BuildCloudEventProtoMessage(
    publishing_messages,
    event_id,
    event_type,
    event_source,
    event_data,
    event_attributes,
):
  """Builds a CloudEvent proto message for Eventarc Publishing v1."""
  if (
      event_id is None
      or event_type is None
      or event_source is None
      or event_data is None
  ):
    return None
  return publishing_messages.GoogleCloudEventarcPublishingV1CloudEvent(
      id=event_id,
      type=event_type,
      source=event_source,
      specVersion='1.0',
      textData=event_data,
      attributes=_BuildCloudEventAttributes(
          publishing_messages, event_attributes
      ),
  )


def _BuildPublishRequestBody(
    publishing_messages,
    json_message,
    avro_message,
    event_id,
    event_type,
    event_source,
    event_data,
    event_attributes,
    destination_enrollment_ref=None,
):
  """Builds a PublishRequest body for Eventarc Publishing v1."""
  return publishing_messages.GoogleCloudEventarcPublishingV1PublishRequest(
      protoMessage=_BuildCloudEventProtoMessage(
          publishing_messages,
          event_id,
          event_type,
          event_source,
          event_data,
          event_attributes,
      ),
      avroMessage=avro_message,
      jsonMessage=json_message,
      destinationEnrollment=(
          destination_enrollment_ref.RelativeName()
          if destination_enrollment_ref
          else None
      ),
  )


class MessageBusClientV1(base.EventarcClientBase):
  """MessageBus Client for interaction with v1 of Eventarc MessageBuses API."""

  def __init__(self):
    """Initializes the instance."""
    super(MessageBusClientV1, self).__init__(
        common.API_NAME, common.API_VERSION_1, 'message bus'
    )

    self._messages = self._client.MESSAGES_MODULE
    self._service = self._client.projects_locations_messageBuses

    # Eventarc Publishing client
    publishing_client = apis.GetClientInstance(
        common_publishing.API_NAME, common_publishing.API_VERSION_1
    )

    self._publishing_messages = publishing_client.MESSAGES_MODULE
    self._publishing_service = publishing_client.projects_locations_messageBuses

  def Create(self, message_bus_ref, message_bus_message, dry_run=False):
    """Creates a new MessageBus.

    Args:
      message_bus_ref: Resource, the MessageBus to create.
      message_bus_message: MessageBus, the messageBus message that holds
        messageBus' name, crypto key name, etc.
      dry_run: If set, the changes will not be committed, only validated

    Returns:
      A long-running operation for create.
    """
    create_req = (
        self._messages.EventarcProjectsLocationsMessageBusesCreateRequest(
            parent=message_bus_ref.Parent().RelativeName(),
            messageBus=message_bus_message,
            messageBusId=message_bus_ref.Name(),
            validateOnly=dry_run,
        )
    )
    return self._service.Create(create_req)

  def Get(self, message_bus_ref):
    """Gets the requested MessageBus.

    Args:
      message_bus_ref: Resource, the MessageBus to get.

    Returns:
      The MessageBus message.
    """
    get_req = self._messages.EventarcProjectsLocationsMessageBusesGetRequest(
        name=message_bus_ref.RelativeName()
    )
    return self._service.Get(get_req)

  def List(self, location_ref, limit, page_size):
    """List available messageBuses in location.

    Args:
      location_ref: Resource, the location to list MessageBuses in.
      limit: int or None, the total number of results to return.
      page_size: int, the number of entries in each batch (affects requests
        made, but not the yielded results).

    Returns:
      A generator of MessageBuses in the location.
    """
    list_req = self._messages.EventarcProjectsLocationsMessageBusesListRequest(
        parent=location_ref.RelativeName(), pageSize=page_size
    )
    return list_pager.YieldFromList(
        service=self._service,
        request=list_req,
        field='messageBuses',
        limit=limit,
        batch_size=page_size,
        batch_size_attribute='pageSize',
    )

  def Patch(self, message_bus_ref, message_bus_message, update_mask):
    """Updates the specified MessageBus.

    Args:
      message_bus_ref: Resource, the MessageBus to update.
      message_bus_message: MessageBus, the messageBus message that holds
        messageBus' name, crypto key name, etc.
      update_mask: str, a comma-separated list of MessageBus fields to update.

    Returns:
      A long-running operation for update.
    """
    patch_req = (
        self._messages.EventarcProjectsLocationsMessageBusesPatchRequest(
            name=message_bus_ref.RelativeName(),
            messageBus=message_bus_message,
            updateMask=update_mask,
        )
    )
    return self._service.Patch(patch_req)

  def Delete(self, message_bus_ref):
    """Deletes the specified MessageBus.

    Args:
      message_bus_ref: Resource, the MessageBus to delete.

    Returns:
      A long-running operation for delete.
    """
    delete_req = (
        self._messages.EventarcProjectsLocationsMessageBusesDeleteRequest(
            name=message_bus_ref.RelativeName()
        )
    )
    return self._service.Delete(delete_req)

  def Publish(
      self,
      message_bus_ref,
      json_message,
      avro_message,
      event_id,
      event_type,
      event_source,
      event_data,
      event_attributes,
      destination_enrollment_ref,
  ):
    """Publish a Cloud Event to a MessageBus.

    Args:
      message_bus_ref: Resource, the message bus to publish to.
      json_message: str, the json string to publish.
      avro_message: byte, the avro payload to publish.
      event_id: str, the id of the event.
      event_type: str, the type of the event.
      event_source: str, the source of the event.
      event_data: str, the data of the event.
      event_attributes: dict, the attributes of the event.
      destination_enrollment_ref: Resource, the enrollment to deliver the event
        to.
    """

    publish_req = self._publishing_messages.EventarcpublishingProjectsLocationsMessageBusesPublishRequest(
        messageBus=message_bus_ref.RelativeName(),
        googleCloudEventarcPublishingV1PublishRequest=_BuildPublishRequestBody(
            self._publishing_messages,
            json_message,
            avro_message,
            event_id,
            event_type,
            event_source,
            event_data,
            event_attributes,
            destination_enrollment_ref=destination_enrollment_ref,
        ),
    )

    # GoogleCloudEventarcPublishingV1PublishEventsResponse
    self._publishing_service.Publish(publish_req)

  def ListEnrollments(self, message_bus_ref, limit, page_size):
    """List available enrollments attached to the specified messageBus."""
    list_req = self._messages.EventarcProjectsLocationsMessageBusesListEnrollmentsRequest(
        parent=message_bus_ref.RelativeName(), pageSize=page_size
    )
    return list_pager.YieldFromList(
        service=self._service,
        method='ListEnrollments',
        request=list_req,
        field='enrollments',
        limit=limit,
        batch_size=page_size,
        batch_size_attribute='pageSize',
    )

  def BuildMessageBus(
      self, message_bus_ref, logging_config, crypto_key_name, labels
  ):
    return _BuildMessageBusMessage(
        self._messages,
        message_bus_ref.RelativeName(),
        logging_config,
        crypto_key_name,
        labels,
    )

  def BuildUpdateMask(
      self, logging_config, crypto_key, clear_crypto_key, labels
  ):
    """Builds an update mask for updating a MessageBus.

    Args:
      logging_config: bool, whether to update the logging config.
      crypto_key: bool, whether to update the crypto key.
      clear_crypto_key: bool, whether to clear the crypto key.
      labels: bool, whether to update the labels.

    Returns:
      The update mask as a string.


    Raises:
      NoFieldsSpecifiedError: No fields are being updated.
    """
    return _BuildMessageBusUpdateMask(
        logging_config, crypto_key, clear_crypto_key, labels
    )

  def LabelsValueClass(self):
    """Returns the labels value class."""
    return self._messages.MessageBus.LabelsValue

  @property
  def _resource_label_plural(self):
    return 'message-buses'


class DefaultMessageBusClientV1(base.EventarcClientBase):
  """Client for interaction with v1 of Eventarc DefaultMessageBus API."""

  def __init__(self, location=None):
    """Initializes the instance.

    Args:
      location: str or None, optional region for regional endpoints (REP). If
        None, regional routing is omitted when optional (global endpoint is
        used) and raises ValueError when regional endpoints are required.
    """
    super().__init__(
        common.API_NAME,
        common.API_VERSION_1,
        'default message bus',
        location=location,
    )
    self._messages = self._client.MESSAGES_MODULE
    self._service = self._client.projects_locations

  def Get(self, location_ref):
    """Gets the default MessageBus for the specified location.

    Args:
      location_ref: Resource, the location of the default MessageBus.

    Returns:
      The MessageBus message.
    """
    get_req = (
        self._messages.EventarcProjectsLocationsGetDefaultMessageBusRequest(
            name=GetDefaultMessageBusName(location_ref)
        )
    )
    return self._service.GetDefaultMessageBus(get_req)

  def Patch(self, location_ref, message_bus_message, update_mask):
    """Updates the default MessageBus for the specified location.

    Args:
      location_ref: Resource, the location of the default MessageBus.
      message_bus_message: MessageBus, the messageBus message that holds default
        message bus fields to update.
      update_mask: str, a comma-separated list of MessageBus fields to update.

    Returns:
      A long-running operation for update.
    """
    patch_req = (
        self._messages.EventarcProjectsLocationsUpdateDefaultMessageBusRequest(
            name=GetDefaultMessageBusName(location_ref),
            messageBus=message_bus_message,
            updateMask=update_mask,
        )
    )
    return self._service.UpdateDefaultMessageBus(patch_req)

  def BuildMessageBus(
      self, location_ref, logging_config, crypto_key_name, labels
  ):
    """Builds a MessageBus message for the default MessageBus.

    Args:
      location_ref: Resource, the location of the default MessageBus.
      logging_config: str or None, log severity for the default MessageBus. If
        None, loggingConfig is left unset.
      crypto_key_name: str or None, KMS crypto key resource name for CMEK. If
        None, cryptoKeyName is left unset (clearing it when included in the
        update mask).
      labels: MessageBus.LabelsValue or None, labels value to set. If None,
        labels is left unset.

    Returns:
      The constructed MessageBus message.
    """
    return _BuildMessageBusMessage(
        self._messages,
        GetDefaultMessageBusName(location_ref),
        logging_config,
        crypto_key_name,
        labels,
    )

  def BuildUpdateMask(
      self, logging_config, crypto_key, clear_crypto_key, labels
  ):
    """Builds an update mask for updating the default MessageBus.

    Args:
      logging_config: bool, whether to update the logging config.
      crypto_key: bool, whether to update the crypto key.
      clear_crypto_key: bool, whether to clear the crypto key.
      labels: bool, whether to update the labels.

    Returns:
      The update mask as a string.

    Raises:
      NoFieldsSpecifiedError: No fields are being updated.
    """
    return _BuildMessageBusUpdateMask(
        logging_config, crypto_key, clear_crypto_key, labels
    )

  def LabelsValueClass(self):
    """Returns the labels value class."""
    return self._messages.MessageBus.LabelsValue

  @property
  def _resource_label_plural(self):
    return 'default-message-bus'


class DefaultMessageBusPublishingClientV1:
  """Client for publishing events to the Eventarc default MessageBus API."""

  def __init__(self, location=None):
    """Initializes the instance.

    Args:
      location: str or None, optional region for regional endpoints (REP). If
        None, regional routing is omitted when optional (global endpoint is
        used) and raises ValueError when regional endpoints are required.
    """
    publishing_client = apis.GetClientInstance(
        common_publishing.API_NAME,
        common_publishing.API_VERSION_1,
        location=location,
    )
    self._messages = publishing_client.MESSAGES_MODULE
    # TODO(b/561617072): Switch to `projects_locations_defaultMessageBus` if
    # the public publishing discovery doc adds a dedicated defaultMessageBus
    # collection. Both share the `v1/{+messageBus}:publish` path template, so
    # passing `GetDefaultMessageBusName(location_ref)` routes requests to
    # `projects/{project}/locations/{location}/defaultMessageBus:publish`.
    self._service = publishing_client.projects_locations_messageBuses

  def Publish(
      self,
      location_ref,
      json_message,
      avro_message,
      event_id,
      event_type,
      event_source,
      event_data,
      event_attributes,
  ):
    """Publishes a CloudEvent to the default MessageBus.

    Args:
      location_ref: Resource, the location of the default MessageBus.
      json_message: str or None, the JSON string payload to publish.
      avro_message: bytes or None, the binary Avro payload to publish.
      event_id: str or None, the id of the event.
      event_type: str or None, the type of the event.
      event_source: str or None, the source of the event.
      event_data: str or None, the data of the event.
      event_attributes: dict or None, the attributes of the event.

    Returns:
      The PublishResponse message returned by the API.
    """
    req_cls = (
        self._messages.EventarcpublishingProjectsLocationsMessageBusesPublishRequest
    )
    publish_req = req_cls(
        messageBus=GetDefaultMessageBusName(location_ref),
        googleCloudEventarcPublishingV1PublishRequest=_BuildPublishRequestBody(
            self._messages,
            json_message,
            avro_message,
            event_id,
            event_type,
            event_source,
            event_data,
            event_attributes,
        ),
    )
    return self._service.Publish(publish_req)
