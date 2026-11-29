from datetime import UTC, date, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

TailStage = Literal["CANDIDATES", "REVIEW", "EXECUTION", "POSTMORTEM", "DONE"]


class TailCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(max_length=40)
    name: str | None = Field(default=None, max_length=120)
    price: str | None = Field(default=None, max_length=64)
    change_percent: str | None = Field(default=None, max_length=32)
    flags: list[str] = Field(default_factory=list, max_length=10)
    selected: bool = False
    reason: str = Field(default="", max_length=200)


class TailReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position_plan: str = Field(default="", max_length=200)
    stop_loss_plan: str = Field(default="", max_length=200)
    above_ma60: bool | None = None
    no_chase: bool = False
    market_ok: bool = False
    note: str = Field(default="", max_length=500)


class TailExecution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planned_price: str = Field(default="", max_length=32)
    quantity: int | None = Field(default=None, ge=0, le=1_000_000_000)
    position_percent: str = Field(default="", max_length=16)
    executed: bool = False
    note: str = Field(default="", max_length=500)


class TailPostmortem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    followed_plan: bool = False
    emotion: str = Field(default="", max_length=120)
    reason: str = Field(default="", max_length=500)
    improvements: str = Field(default="", max_length=500)
    score: int | None = Field(default=None, ge=0, le=5)
    note: str = Field(default="", max_length=500)


class TailPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidates: list[TailCandidate] = Field(default_factory=list, max_length=50)
    review: TailReview = Field(default_factory=TailReview)
    execution: TailExecution = Field(default_factory=TailExecution)
    postmortem: TailPostmortem = Field(default_factory=TailPostmortem)


class TailSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: TailStage
    payload: TailPayload
    # 更新时必填；新建时省略。
    version: int | None = Field(default=None, ge=1)


class TailSessionResponse(BaseModel):
    trade_date: date
    stage: TailStage
    payload: TailPayload
    version: int
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("created_at", "updated_at", mode="before")
    @classmethod
    def utc(cls, value):
        # SQLite 返回无时区 datetime；统一按 UTC 输出，避免响应模型校验失败。
        if isinstance(value, datetime):
            return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return value


class TailSessionListResponse(BaseModel):
    items: list[TailSessionResponse]


class TailCandidateRow(BaseModel):
    symbol: str
    name: str | None
    price: str | None
    change_percent: str | None
    flags: list[str]
    quality_status: str
    market_state: str


class TailCandidatesResponse(BaseModel):
    items: list[TailCandidateRow]
    checked_at: AwareDatetime
    warnings: list[str]


class TailCandidateQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbols: list[str] = Field(min_length=1, max_length=50)

    @field_validator("symbols")
    @classmethod
    def strip(cls, symbols: list[str]) -> list[str]:
        cleaned = [item.strip().upper() for item in symbols if item.strip()]
        if not cleaned:
            raise ValueError("至少需要一个证券代码")
        return cleaned


def now_for_payload(value: datetime | None = None) -> datetime:
    from datetime import UTC

    return (value or datetime.now(UTC)).astimezone(UTC)
