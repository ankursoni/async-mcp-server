"""Entities for the application."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, List, Optional, Self
from uuid import UUID, uuid4

from annotated_types import Gt
from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, Unicode
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declarative_base, mapped_column, relationship
from sqlalchemy.types import Uuid

from app.config import get_config
from app.enum import FailureCode, ProcessStatus, TaskType
from app.util import extend_method, is_callable, now_utc

config = get_config()


Base = declarative_base()


class Requestor(Base):
    """Class for requestor table."""

    __tablename__ = "requestor"

    # primary and foreign keys
    requestor_id: Mapped[UUID] = mapped_column(Uuid(), default=uuid4, primary_key=True)
    requests: Mapped[Optional[List["Request"]]] = relationship(
        back_populates="requestor", lazy="raise_on_sql"
    )

    # core fields
    name: Mapped[str] = mapped_column(Unicode(100))
    access_key: Mapped[str] = mapped_column(Unicode(100))
    is_enabled: Mapped[bool] = mapped_column(Boolean(), default=True)

    # time and duration fields
    first_created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )

    @classmethod
    def get_exclude_fields_for_dict(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "requestor_id",
            "requests",
        )

    @classmethod
    def get_exclude_fields_for_logging(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "access_key",
        )


class Request(Base):
    """Class for request table."""

    __tablename__ = "request"

    # primary and foreign keys
    request_id: Mapped[UUID] = mapped_column(Uuid(), default=uuid4, primary_key=True)
    requestor_id: Mapped[UUID] = mapped_column(ForeignKey("requestor.requestor_id"))
    requestor: Mapped["Requestor"] = relationship(
        back_populates="requests", lazy="raise_on_sql"
    )
    tasks: Mapped[Optional[List["Task"]]] = relationship(
        back_populates="request", cascade="all, delete-orphan", lazy="raise_on_sql"
    )

    # core fields
    provider_type: Mapped[Optional[str]] = mapped_column(Unicode(100))
    request_properties: Mapped[dict] = mapped_column(JSONB())
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", JSONB())
    response_properties: Mapped[Optional[dict]] = mapped_column(JSONB())
    status: Mapped[ProcessStatus] = mapped_column(
        Unicode(100), default=ProcessStatus.NOT_STARTED
    )
    failure_code: Mapped[Optional[FailureCode]] = mapped_column(Unicode(100))

    # time and duration fields
    start_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    total_duration_seconds: Mapped[Optional[Decimal]] = mapped_column(Numeric(11, 3))
    first_created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )

    @classmethod
    def get_exclude_fields_for_dict(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "request_id",
            "requestor_id",
            "requestor",
            "request_properties",
            "metadata_",
            "response_properties",
        )

    @classmethod
    def get_exclude_fields_for_logging(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "metadata_",
            "responsee_properties",
        )

    __table_args__ = (
        Index(
            "ix_request_request_properties_gin",
            "request_properties",
            postgresql_using="gin",
        ),
        Index(
            "ix_request_metadata_gin",
            "metadata",
            postgresql_using="gin",
        ),
        Index(
            "ix_request_response_properties_gin",
            "response_properties",
            postgresql_using="gin",
        ),
    )


class Task(Base):
    """Class for task table."""

    __tablename__ = "task"

    # primary and foreign keys
    task_id: Mapped[UUID] = mapped_column(Uuid(), default=uuid4, primary_key=True)
    request_id: Mapped[UUID] = mapped_column(ForeignKey("request.request_id"))
    request: Mapped["Request"] = relationship(
        back_populates="tasks", lazy="raise_on_sql"
    )

    # core fields
    task_type: Mapped[TaskType] = mapped_column(Unicode(100))
    status: Mapped[ProcessStatus] = mapped_column(
        Unicode(100), default=ProcessStatus.NOT_STARTED
    )
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", JSONB())
    failure_code: Mapped[Optional[FailureCode]] = mapped_column(Unicode(100))

    # time and duration fields
    start_time: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), default=now_utc
    )
    end_time: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    task_process_duration_seconds: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(11, 3)
    )
    total_duration_seconds: Mapped[Optional[Decimal]] = mapped_column(Numeric(11, 3))
    first_created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc, onupdate=now_utc
    )

    @classmethod
    def get_exclude_fields_for_dict(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "task_id",
            "request_id",
            "request",
            "metadata_",
        )

    @classmethod
    def get_exclude_fields_for_logging(cls) -> set[str]:
        return (
            "_sa_instance_state",
            "request",
            "metadata_",
        )

    __table_args__ = (
        Index(
            "ix_task_metadata_gin",
            "metadata",
            postgresql_using="gin",
        ),
    )


def _validate_time_fields(self):
    if self.last_updated and self.first_created:
        assert (
            self.last_updated >= self.first_created
        ), f"last updated - {self.last_updated} is less than first created - {self.first_created}"


def _validate_duration_fields(self):
    if self.end_time and self.start_time:
        assert (
            self.end_time > self.start_time
        ), f"end time - {self.end_time} is less than start time = {self.start_time}"
    if (
        self.start_time
        and self.first_created
        and (not hasattr(self, "task_type") or self.task_type != TaskType.INFERENCE)
    ):
        assert (
            self.start_time >= self.first_created
            or (self.first_created - self.start_time).total_seconds() < 5
        ), f"start time - {self.start_time} is less than first created time - {self.first_created}"
    if (
        self.end_time
        and self.first_created
        and (not hasattr(self, "task_type") or self.task_type != TaskType.INFERENCE)
    ):
        assert (
            self.end_time > self.first_created
            or (self.first_created - self.end_time).total_seconds() < 5
        ), f"end time - {self.end_time} is less than first created tim - {self.first_created}"
    if (
        self.total_duration_seconds
        and hasattr(self, "inference_process_duration_seconds")
        and self.inference_process_duration_seconds
    ):
        assert (
            self.total_duration_seconds >= self.inference_process_duration_seconds
        ), f"total duration seconds = {self.total_duration_seconds} is less than inference duration seconds - {self.inference_process_duration_seconds}"
    if (
        self.total_duration_seconds
        and hasattr(self, "task_process_duration_seconds")
        and self.task_process_duration_seconds
    ):
        assert (
            self.total_duration_seconds >= self.task_process_duration_seconds
        ), f"total duration seconds - {self.total_duration_seconds} is less than task process duration seconds - {self.task_process_duration_seconds}"
    if self.end_time and self.start_time and self.total_duration_seconds:
        actual_duration_seconds = (self.end_time - self.start_time).total_seconds()
        assert (
            abs(actual_duration_seconds - float(self.total_duration_seconds)) < 1
        ), f"difference between end time - {self.end_time} and start time - {self.start_time} is not equal to total duration seconds - {self.total_duration_seconds}"
    if (
        hasattr(self, "inference_process_duration_seconds")
        and self.inference_process_duration_seconds
        and hasattr(self, "response_message_enqueue_duration_seconds")
        and self.response_message_enqueue_duration_seconds
        and self.total_duration_seconds
    ):
        assert (
            self.total_duration_seconds
            >= self.inference_process_duration_seconds
            + self.response_message_enqueue_duration_seconds
        ), f"total duration seconds - {self.total_duration_seconds} is less than sum of inference process duration seconds - {self.inference_process_duration_seconds} and response message enqueue duration seconds - {self.response_message_enqueue_duration_seconds}"


class EntityModel(BaseModel):
    """Base for pydantic models validated from SQLAlchemy entities.

    Relationships use ``lazy="raise_on_sql"``, so reading one that was not
    loaded raises. Validation reads only what is loaded: an unloaded
    relationship counts as ``None`` and never triggers a query.
    """

    model_config = ConfigDict(from_attributes=True, arbitrary_types_allowed=True)

    @model_validator(mode="before")
    @classmethod
    def unloaded_relationships_as_none(cls, value: Any) -> Any:
        state = sa_inspect(value, raiseerr=False)
        if state is None or not hasattr(state, "unloaded"):
            return value  # not an ORM instance (e.g. a dict)
        relationships = set(state.mapper.relationships.keys())
        data = {}
        for name in cls.model_fields:
            if name in relationships:
                # Checked before any attribute access: reading an unloaded
                # relationship is exactly what raises.
                data[name] = None if name in state.unloaded else getattr(value, name)
            elif hasattr(value, name):
                data[name] = getattr(value, name)
        return data


class RequestorModel(EntityModel):
    """Class for requestor model."""

    # primary and foreign keys
    requestor_id: UUID
    requests: List[Request] | None

    # core fields
    name: Annotated[str, StringConstraints(max_length=Requestor.name.type.length)]
    is_enabled: bool

    # time and duration fields
    first_created: datetime
    last_updated: datetime

    @model_validator(mode="after")
    def check_time(self) -> Self:
        _validate_time_fields(self)
        return self


class RequestModel(EntityModel):
    """Class for request model."""

    # primary and foreign keys
    request_id: UUID
    requestor_id: UUID
    requestor: Requestor | None
    tasks: List[Task] | None

    # core fields
    request_properties: dict[str, Any]
    metadata_: dict[str, Any] | None
    response_properties: dict[str, Any] | None
    status: ProcessStatus
    failure_code: FailureCode | None
    provider_type: Annotated[
        Optional[str],
        StringConstraints(max_length=Request.provider_type.type.length),
    ] = None

    # time and duration fields
    start_time: datetime | None
    end_time: datetime | None
    total_duration_seconds: Annotated[Decimal, Gt(0)] | None
    first_created: datetime
    last_updated: datetime

    @model_validator(mode="after")
    def check_time_and_duration(self) -> Self:
        _validate_time_fields(self)
        _validate_duration_fields(self)
        return self


class TaskModel(EntityModel):
    """Class for task model."""

    # primary and foreign keys
    task_id: UUID
    request_id: UUID
    request: Request

    # core fields
    task_type: TaskType
    status: ProcessStatus
    metadata_: dict[str, Any] | None
    failure_code: FailureCode | None

    # time and duration fields
    start_time: datetime | None
    end_time: datetime | None
    task_process_duration_seconds: Annotated[Decimal, Gt(0)] | None
    total_duration_seconds: Annotated[Decimal, Gt(0)] | None
    first_created: datetime
    last_updated: datetime

    @model_validator(mode="after")
    def check_time_and_duration(self) -> Self:
        _validate_time_fields(self)
        _validate_duration_fields(self)
        return self


@extend_method(StrEnum, "get_object_as_dict")
def _enum_as_dict(self) -> dict[str, str]:
    """Get object as dictionary"""
    return {"key": self.name, "value": str(self)}


class TradeMeSuburb(Base):
    """Trade Me Property suburb, from the Trade Me localities catalogue.

    The primary key is Trade Me's own ``SuburbId`` so a resolved row can be
    passed straight to the rental search ``suburb`` parameter.
    """

    __tablename__ = "trademe_suburb"
    __table_args__ = (
        # Trigram index for the suburb resolver's case-insensitive LIKE matching.
        Index(
            "ix_trademe_suburb_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )

    # primary key (Trade Me SuburbId)
    suburb_id: Mapped[int] = mapped_column(
        Integer(), primary_key=True, autoincrement=False
    )

    # core fields
    name: Mapped[str] = mapped_column(Unicode(150), nullable=False, index=True)
    district_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    district: Mapped[str] = mapped_column(Unicode(150), nullable=False)
    region_id: Mapped[int] = mapped_column(Integer(), nullable=False)
    region: Mapped[str] = mapped_column(Unicode(150), nullable=False)

    # time fields
    first_created: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=now_utc
    )

    @classmethod
    def get_exclude_fields_for_dict(cls) -> set[str]:
        return {"_sa_instance_state"}


class TradeMeSuburbModel(BaseModel):
    """Validation model for a Trade Me suburb."""

    model_config = ConfigDict(from_attributes=True)

    suburb_id: Annotated[int, Gt(0)]
    name: Annotated[str, StringConstraints(max_length=TradeMeSuburb.name.type.length)]
    district_id: Annotated[int, Gt(0)]
    district: Annotated[
        str, StringConstraints(max_length=TradeMeSuburb.district.type.length)
    ]
    region_id: Annotated[int, Gt(0)]
    region: Annotated[
        str, StringConstraints(max_length=TradeMeSuburb.region.type.length)
    ]
    first_created: Optional[datetime] = None


@extend_method(Request, "get_object_as_dict")
@extend_method(Task, "get_object_as_dict")
@extend_method(TradeMeSuburb, "get_object_as_dict")
def _entity_as_dict(self) -> dict[str, str]:
    """Get object as dictionary"""
    return {
        k: (v.get_object_as_dict() if is_callable(v, "get_object_as_dict") else v)
        for k, v in self.__dict__.items()
        if k
        not in (
            self.get_exclude_fields_for_dict()
            if is_callable(self, "get_exclude_fields_for_dict")
            else ()
        )
    } | (self.add_items_to_dict() if is_callable(self, "add_items_to_dict") else {})
