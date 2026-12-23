"""Validated arguments for each tool. The JSON schemas shown to the model come from these."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

Metric = Literal[
    "latency_p95_ms",
    "error_rate_pct",
    "cpu_pct",
    "memory_mb",
    "request_rate_rps",
    "db_connections",
]
ServiceName = Annotated[str, Field(min_length=1, max_length=64)]
Query = Annotated[str, Field(min_length=1, max_length=500)]
Timestamp = Annotated[
    datetime,
    AfterValidator(lambda ts: ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts),
]


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TimeRangeArgs(ToolArgs):
    start: Timestamp | None = Field(None, description="ISO 8601. Default: incident window start.")
    end: Timestamp | None = Field(None, description="ISO 8601. Default: incident window end.")


class SearchLogsArgs(TimeRangeArgs):
    query: str | None = Field(
        None,
        max_length=500,
        description="What to look for: a description, an error text or an id. "
        "Omit to list the most frequent messages.",
    )
    service: ServiceName | None = Field(None, description="Only this service.")
    levels: list[Literal["INFO", "WARN", "ERROR"]] | None = Field(
        None, min_length=1, description="Only these log levels."
    )
    limit: int = Field(10, ge=1, le=20)


class QueryMetricsArgs(TimeRangeArgs):
    metric: Metric | None = Field(
        None, description="Omit for an overview of every metric that changed, on any service."
    )
    service: ServiceName | None = Field(
        None, description="One service, with a time series. Omit to compare all services."
    )


class RecentDeploysArgs(TimeRangeArgs):
    service: ServiceName | None = Field(None, description="Only this service.")


class SearchRunbooksArgs(ToolArgs):
    query: Query = Field(description="Symptoms or suspected cause.")
    limit: int = Field(3, ge=1, le=5)
