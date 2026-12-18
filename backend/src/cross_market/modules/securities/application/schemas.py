import re
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# 真实股票交易所（7 所）与加密平台场所（2 家）分开列举，禁止互相套用校验规则。
ExchangeName = Literal["SSE", "SZSE", "BSE", "HKEX", "NASDAQ", "NYSE", "AMEX", "BINANCE", "BITGET"]
SecurityType = Literal["STOCK", "ETF", "ADR", "STOCK_PERP", "TOKEN_SPOT"]
Market = Literal["CN", "HK", "US", "CX"]
# 价格单位仍是三法币；USDT 是结算资产，存 settle_asset，不混进币种口径。
Currency = Literal["CNY", "HKD", "USD"]
AssetClass = Literal["EQUITY", "EXCHANGE_DERIVATIVE", "TOKENIZED_EQUITY"]
SecuritySource = Literal["MANUAL", "TENCENT_LOOKUP", "EXCHANGE_MANUAL"]

# 资产类别由证券类型推导，不接受请求方自行指定，避免把衍生品标成真实股票。
ASSET_CLASS_BY_TYPE: dict[str, str] = {
    "STOCK": "EQUITY",
    "ETF": "EQUITY",
    "ADR": "EQUITY",
    "STOCK_PERP": "EXCHANGE_DERIVATIVE",
    "TOKEN_SPOT": "TOKENIZED_EQUITY",
}

# CX:<场所>:<产品>:<平台原始符号>；平台原始符号只做字符集校验，不推断标的归属。
CX_SYMBOL = re.compile(r"CX:(BINANCE|BITGET):(PERP|SPOT):([A-Z0-9\u4e00-\u9fff]{2,40})")
UNDERLYING_SYMBOL = re.compile(r"(?:CN:[0-9]{6}|HK:[0-9]{5}|US:[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*)")


class SecurityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: str = Field(max_length=40)
    exchange: ExchangeName
    security_type: SecurityType
    name: str = Field(min_length=1, max_length=120)
    # 仅 CX 标的允许登记对应正股，用于正股-合约价差对照，不表示两者等价。
    underlying_symbol: str | None = Field(default=None, max_length=64)

    @field_validator("symbol", "exchange", "security_type", mode="before")
    @classmethod
    def normalize(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("underlying_symbol", mode="before")
    @classmethod
    def normalize_underlying(cls, value):
        return value.strip().upper() if isinstance(value, str) and value.strip() else None

    @model_validator(mode="after")
    def validate_identity(self):
        market, separator, ticker = self.symbol.partition(":")
        valid = False
        if separator and market == "CN" and re.fullmatch(r"[0-9]{6}", ticker):
            if self.security_type == "ETF":
                valid = (self.exchange == "SSE" and ticker.startswith("5")) or (
                    self.exchange == "SZSE" and ticker.startswith("15")
                )
            elif self.security_type == "STOCK":
                valid = (
                    (self.exchange == "SSE" and ticker.startswith("6"))
                    or (self.exchange == "SZSE" and ticker.startswith(("0", "3")))
                    or (self.exchange == "BSE" and ticker.startswith(("4", "8", "92")))
                )
        elif market == "HK":
            valid = (
                bool(re.fullmatch(r"[0-9]{5}", ticker))
                and self.exchange == "HKEX"
                and self.security_type in {"STOCK", "ETF", "ADR"}
            )
        elif market == "US":
            valid = (
                bool(re.fullmatch(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*", ticker))
                and self.exchange in {"NASDAQ", "NYSE", "AMEX"}
                and self.security_type in {"STOCK", "ETF", "ADR"}
            )
        elif market == "CX":
            match = CX_SYMBOL.fullmatch(self.symbol)
            if match:
                venue, product, _ = match.groups()
                product_matches = (product == "PERP" and self.security_type == "STOCK_PERP") or (
                    product == "SPOT" and self.security_type == "TOKEN_SPOT"
                )
                underlying_ok = self.underlying_symbol is None or bool(
                    UNDERLYING_SYMBOL.fullmatch(self.underlying_symbol)
                )
                valid = self.exchange == venue and product_matches and underlying_ok
        if not valid:
            raise ValueError("证券代码与交易所不匹配")
        if self.underlying_symbol is not None and market != "CX":
            raise ValueError("仅加密平台标的允许登记对应正股")
        return self


class SecurityFromQuote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    symbol: str = Field(max_length=40)
    exchange: Literal["SSE", "SZSE", "BSE", "HKEX", "NASDAQ", "NYSE", "AMEX"] | None = None
    security_type: Literal["STOCK", "ETF", "ADR"] = "STOCK"

    @model_validator(mode="after")
    def validate_identity(self):
        from cross_market.modules.market_data.application.symbols import resolve_exchange

        if self.symbol.split(":")[0] == "CX":
            raise ValueError("加密平台标的须显式登记，不走公开报价查询")
        exchange = resolve_exchange(self.symbol, self.exchange)
        SecurityCreate(
            symbol=self.symbol, exchange=exchange, security_type=self.security_type, name="校验"
        )
        return self


class SecurityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    status: Literal["ACTIVE", "INACTIVE"] | None = None

    @model_validator(mode="after")
    def no_null(self):
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("字段不可为空")
        return self


class SecurityDTO(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    symbol: str
    market: Market
    exchange: ExchangeName
    security_type: SecurityType
    name: str
    currency: Currency
    asset_class: AssetClass
    venue_symbol: str | None
    underlying_symbol: str | None
    settle_asset: str | None
    status: Literal["ACTIVE", "INACTIVE"]
    source: SecuritySource
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def utc(cls, value):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SecurityPage(BaseModel):
    items: list[SecurityDTO]
    total: int
    page: int
    page_size: int
