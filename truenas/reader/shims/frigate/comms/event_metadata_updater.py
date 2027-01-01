from enum import Enum


class EventMetadataTypeEnum(str, Enum):
    attribute = "attribute"
    lpr_event_create = "lpr_event_create"
    save_lpr_snapshot = "save_lpr_snapshot"
    sub_label = "sub_label"


class EventMetadataPublisher: ...
