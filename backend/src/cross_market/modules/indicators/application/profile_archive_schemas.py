"""历史版本与固定版本默认指针；不自动改变图表或计算请求。"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from cross_market.modules.indicators.application.profile_schemas import ProfileResponse
from cross_market.shared.identifiers import EntityId


class ProfileRevisionResponse(BaseModel):
    revision_id: EntityId
    profile: ProfileResponse
    archived_at: AwareDatetime
    action: Literal["BASELINE", "CREATED", "UPDATED"]
    snapshot_sha256: str


class ProfileRevisionPage(BaseModel):
    items: list[ProfileRevisionResponse]
    total: int
    page: int
    page_size: int


class ProfileContext(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timeframe: Literal["day", "m15"]
    price_adjustment: Literal["raw", "qfq", "hfq", "vendor_unverified"]
    market: Literal["CN", "HK", "US"]

    @model_validator(mode="after")
    def supported(self):
        if self.timeframe == "m15":
            valid = self.market == "CN" and self.price_adjustment == "vendor_unverified"
        else:
            valid = self.price_adjustment != "vendor_unverified" and not (
                self.market == "US" and self.price_adjustment == "hfq"
            )
        if not valid:
            raise ValueError("默认配置周期、复权与实际市场不兼容")
        return self


class ProfileDefaultSet(ProfileContext):
    expected_revision: int = Field(strict=True, ge=0, le=2147483646)
    profile_id: EntityId
    profile_version: int = Field(strict=True, ge=1, le=2147483647)


class ProfileDefaultClear(ProfileContext):
    expected_revision: int = Field(strict=True, ge=0, le=2147483646)


class ProfileDefaultResponse(BaseModel):
    context: ProfileContext
    revision: int
    status: Literal["UNSET", "PINNED"]
    pinned: ProfileRevisionResponse | None = None
    updated_at: AwareDatetime | None = None

    @field_validator("updated_at", mode="before")
    @classmethod
    def aware(cls, value):
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value
