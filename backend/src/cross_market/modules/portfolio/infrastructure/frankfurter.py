import asyncio
import json
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, DecimalException
from hashlib import sha256

import httpx

SOURCE = "FRANKFURTER_ECB_REFERENCE"
PIVOT = "EUR"
SYMBOLS = ("CNY", "HKD", "USD")
ENDPOINT = "https://api.frankfurter.dev/v1/latest"
PARAMS = {"base": PIVOT, "symbols": ",".join(SYMBOLS)}
SOURCE_URL = f"{ENDPOINT}?base=EUR&symbols=CNY,HKD,USD"
MAX_BODY_BYTES = 16 * 1024


class FxSourceUnavailable(Exception):
    pass


class FxSourceInvalid(Exception):
    pass


@dataclass(frozen=True)
class FxSourceSnapshot:
    reference_date: date
    eur_rates: dict[str, str]
    raw_body: str
    raw_sha256: str
    fetched_at: datetime
    source_url: str = SOURCE_URL


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FxSourceInvalid
        result[key] = value
    return result


def _reject_constant(_constant):
    raise FxSourceInvalid


def parse_body(body: bytes, fetched_at: datetime) -> FxSourceSnapshot:
    if fetched_at.utcoffset() is None:
        raise ValueError("fetched_at 必须包含时区")
    fetched_at = fetched_at.astimezone(UTC)
    if len(body) > MAX_BODY_BYTES:
        raise FxSourceInvalid
    try:
        raw_body = body.decode("utf-8")
        data = json.loads(
            raw_body,
            parse_float=Decimal,
            parse_int=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_keys,
        )
        if not isinstance(data, dict) or data.get("base") != PIVOT:
            raise FxSourceInvalid
        amount = data.get("amount", Decimal(1))
        if not isinstance(amount, Decimal) or amount != 1:
            raise FxSourceInvalid
        raw_date = data.get("date")
        if not isinstance(raw_date, str):
            raise FxSourceInvalid
        reference_date = date.fromisoformat(raw_date)
        if reference_date.isoformat() != raw_date or reference_date > fetched_at.date():
            raise FxSourceInvalid
        values = data.get("rates")
        if not isinstance(values, dict) or values.keys() != set(SYMBOLS):
            raise FxSourceInvalid
        rates = {}
        for symbol in SYMBOLS:
            rate = values[symbol]
            if (
                not isinstance(rate, Decimal)
                or not rate.is_finite()
                or not Decimal("1e-12") <= rate <= Decimal("1e6")
            ):
                raise FxSourceInvalid
            rates[symbol] = format(rate, "f")
    except (ValueError, DecimalException, RecursionError) as exc:
        raise FxSourceInvalid from exc
    return FxSourceSnapshot(reference_date, rates, raw_body, sha256(body).hexdigest(), fetched_at)


async def fetch_latest(client: httpx.AsyncClient) -> FxSourceSnapshot:
    return await _fetch(client, ENDPOINT)


async def fetch_reference(client: httpx.AsyncClient, requested_date: date) -> FxSourceSnapshot:
    if type(requested_date) is not date:
        raise ValueError("参考日期必须为 date")
    if not date(1999, 1, 4) <= requested_date <= datetime.now(UTC).date():
        raise ValueError("参考日期必须介于 1999-01-04 与当前 UTC 日期之间")
    endpoint = f"https://api.frankfurter.dev/v1/{requested_date.isoformat()}"
    snapshot = await _fetch(client, endpoint)
    if not 0 <= (requested_date - snapshot.reference_date).days <= 7:
        raise FxSourceInvalid
    return replace(snapshot, source_url=f"{endpoint}?base=EUR&symbols=CNY,HKD,USD")


async def _fetch(client: httpx.AsyncClient, endpoint: str) -> FxSourceSnapshot:
    body = bytearray()
    try:
        async with asyncio.timeout(6):
            async with client.stream(
                "GET",
                endpoint,
                params=PARAMS,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                follow_redirects=False,
                timeout=httpx.Timeout(6, connect=2),
            ) as response:
                response.raise_for_status()
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise FxSourceInvalid
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > MAX_BODY_BYTES:
                        raise FxSourceInvalid
                    body.extend(chunk)
    except (httpx.HTTPError, TimeoutError) as exc:
        raise FxSourceUnavailable from exc
    return parse_body(bytes(body), datetime.now(UTC))
