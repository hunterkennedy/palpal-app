from datetime import date as Date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field


class EpisodeExistsResponse(BaseModel):
    exists: bool


class ErrorResponse(BaseModel):
    detail: str


class ChunkResult(BaseModel):
    id: str
    episode_id: str
    chunk_index: int
    text: str
    start_time: float
    end_time: float
    duration: float
    start_formatted: str
    start_minutes: float
    word_count: int
    podcast_id: str
    podcast_name: str
    source_name: str
    site: str
    episode_title: str
    video_id: str
    publication_date: Date | None
    rank: float | None = None
    text_highlighted: str | None = None
    title_highlighted: str | None = None


class SearchResponse(BaseModel):
    total: int
    page: int
    page_size: int
    results: list[ChunkResult]
    corrected_query: str | None = None
    relaxed: bool = False


class ChunksResponse(BaseModel):
    chunks: list[ChunkResult]
    has_more_before: bool
    has_more_after: bool


class EpisodeFilter(BaseModel):
    status: str | None = Field(
        default=None, max_length=50
    )  # status, 'attention', 'blacklisted', or 'all'
    podcast_id: str | None = Field(default=None, max_length=100)
    site: str | None = Field(default=None, max_length=20)
    q: str | None = Field(default=None, max_length=500)


class BulkActionRequest(BaseModel):
    episode_ids: list[Annotated[str, Field(max_length=100)]] = Field(
        default_factory=list,
        max_length=5000,
    )
    action: Literal["retry", "process", "delete", "blacklist", "unblacklist", "retranscribe"]
    # When all_matching is true, `filter` resolves the target set server-side
    # instead of shipping every id from the browser. This is what powers
    # "select all N matching" in the admin console.
    all_matching: bool = False
    filter: EpisodeFilter | None = None


class PodcastResult(BaseModel):
    id: str
    display_name: str
    image: str
    has_icon: bool
    social_sections: list
    display_order: int


class AnalyticsSearchEvent(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    result_count: int = Field(ge=0, le=1_000_000_000)
    # Single podcast id or comma-separated selection from the search filter.
    podcast_filter: str | None = Field(default=None, max_length=6000)
    top_podcast_ids: list[str] = Field(default_factory=list, max_length=10)
    corrected: bool = False
    podcast_scope: Literal["all", "single", "multi"] = "all"
    date_range: Literal[
        "all", "last_week", "last_month", "last_3_months", "last_year", "custom"
    ] = "all"
    group_by: Literal["none", "podcast", "episode"] = "none"


class AnalyticsFeatureEvent(BaseModel):
    feature: str = Field(min_length=1, max_length=50)
    action: str = Field(min_length=1, max_length=50)


class AnalyticsOpenEvent(BaseModel):
    podcast_id: str = Field(min_length=1, max_length=100)
    episode_id: UUID | None = None
    chunk_id: UUID | None = None
    source_site: str | None = Field(default=None, max_length=50)
