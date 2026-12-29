"""Pydantic request models and shared validation types for conductor endpoints."""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Path
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

UUID_PATTERN = (
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_UUID_RE = re.compile(UUID_PATTERN)

SourceSite = Literal["youtube", "patreon", "rss"]


def canonicalize_uuid(value: Any) -> str:
    """Return a canonical lowercase UUID string, or the stripped input on failure."""
    if isinstance(value, UUID):
        return str(value)
    text = str(value).strip()
    try:
        return str(UUID(text))
    except ValueError, TypeError, AttributeError:
        return text


def _validate_uuid_str(value: Any) -> str:
    if isinstance(value, UUID):
        return str(value)
    if not isinstance(value, str):
        raise ValueError("must be a UUID string")
    text = value.strip()
    if not _UUID_RE.match(text):
        raise ValueError("must be a valid UUID")
    return str(UUID(text))


def _canonicalize_uuid_path(value: str) -> str:
    return str(UUID(value))


# Validates a UUID and keeps the value as a canonical string, matching the
# strings existing SQL params / audit records expect.
UUIDStr = Annotated[str, BeforeValidator(_validate_uuid_str)]
# Path parameters: validate syntax with FastAPI, then canonicalize to lowercase
# so SQL/AAD/audit comparisons are case-insensitive for UUID inputs.
UUIDPath = Annotated[
    str,
    Path(pattern=UUID_PATTERN),
    AfterValidator(_canonicalize_uuid_path),
]


class PipelineSettingsUpdate(BaseModel):
    """Subset of pipeline settings to update; unknown keys are rejected."""

    model_config = ConfigDict(extra="forbid")

    auto_discover: bool | None = None
    auto_download: bool | None = None
    analytics_enabled: bool | None = None
    analytics_store_queries: bool | None = None
    min_episode_duration_seconds: int | None = Field(default=None, ge=0)
    chunk_target_words: int | None = Field(default=None, ge=1, le=100000)
    job_history_retention_days: int | None = Field(default=None, ge=0, le=36500)
    analytics_query_retention_days: int | None = Field(default=None, ge=0, le=36500)
    analytics_aggregate_retention_days: int | None = Field(default=None, ge=0, le=36500)
    discovery_schedule: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _reject_explicit_nulls(self):
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class PodcastCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=100)
    display_name: str | None = Field(default=None, max_length=300)
    enabled: bool = True
    display_order: int = Field(default=0, ge=0)

    @field_validator("id", mode="before")
    @classmethod
    def _strip_id(cls, value):
        return value.strip() if isinstance(value, str) else value


class PodcastUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, max_length=300)
    enabled: bool = True
    display_order: int = Field(default=0, ge=0)
    priority: int = Field(default=0, ge=0)


class PodcastOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(
        min_length=1,
        max_length=1000,
    )


class SourceFilters(BaseModel):
    """Validated per-source discovery filters (unknown keys rejected)."""

    model_config = ConfigDict(extra="forbid")

    title_exclude: list[Annotated[str, Field(max_length=200)]] = Field(
        default_factory=list,
        max_length=100,
    )

    @field_validator("title_exclude")
    @classmethod
    def _strip_terms(cls, values):
        return [value.strip() for value in values if value.strip()]


class SourceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(default="", max_length=300)
    site: SourceSite = "youtube"
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = True
    filters: SourceFilters = Field(default_factory=SourceFilters)

    @field_validator("url", mode="before")
    @classmethod
    def _strip_url(cls, value):
        return value.strip() if isinstance(value, str) else value


class SourceUpdateRequest(SourceCreateRequest):
    pass


class SourcePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)
    site: SourceSite
    name: str | None = Field(default=None, max_length=300)
    enabled: bool | None = None
    filters: SourceFilters | None = None

    @field_validator("url", mode="before")
    @classmethod
    def _strip_url(cls, value):
        return value.strip() if isinstance(value, str) else value


class SourceApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUIDStr
    auto_queue: bool = True


class EpisodeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, max_length=2000)
    publication_date: date | None = None
    duration_seconds: float | None = Field(default=None, ge=0)


class EpisodeMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duplicate_id: UUIDStr


class AttentionIgnoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(default="", max_length=64)
    ignored: bool = True


class JobPurgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    older_than_days: int | None = Field(default=None, ge=0, le=36500)


SearchPlaceholdersBody = Annotated[
    list[Annotated[str, Field(max_length=200)]],
    Field(max_length=100),
]


class WhatsNewCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=10000)

    @field_validator("content", mode="before")
    @classmethod
    def _strip_content(cls, value):
        return value.strip() if isinstance(value, str) else value
