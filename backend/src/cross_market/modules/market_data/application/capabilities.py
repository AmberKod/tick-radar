"""数据能力只读契约构建器。

输入只有配置与进程内熔断快照，不发起任何外部请求，也不输出密钥或代理明文。
`dataset_markets` 显式声明「哪个市场由哪个源提供」，禁止从 markets × datasets
推断笛卡尔积——例如腾讯提供美股报价与日线，但分钟线只覆盖沪深。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from cross_market.modules.market_data.application.capabilities_schemas import (
    CapabilitiesResponse,
    DatasetCapability,
    DatasetMarketCapability,
    PriorityCapability,
    ProviderCapability,
)

Status = Literal["ok", "degraded", "unknown", "unconfigured", "unavailable"]
Transport = Literal["REST", "WS", "REST+WS"]

# 严重度排序：聚合数据集状态时取最严重的一项，避免用局部可用掩盖整体缺口。
_SEVERITY: dict[str, int] = {
    "ok": 0,
    "unknown": 1,
    "degraded": 2,
    "unconfigured": 3,
    "unavailable": 4,
}

_DATASET_LABELS: dict[str, str] = {
    "quote.realtime": "实时报价",
    "kline.daily": "日线 K 线",
    "kline.minute": "15 分钟 K 线",
    "sparkline.daily": "近 N 日走势",
    "cx.quote": "币股报价",
    "cx.kline": "币股 K 线",
}

_DATASET_MARKETS: dict[str, tuple[str, ...]] = {
    "quote.realtime": ("CN", "HK", "US", "CX"),
    "kline.daily": ("CN", "HK", "US"),
    "kline.minute": ("CN", "HK", "US"),
    "sparkline.daily": ("CN", "HK", "US"),
    "cx.quote": ("CX",),
    "cx.kline": ("CX",),
}


@dataclass(frozen=True)
class _ProviderSpec:
    name: str
    label: str
    breaker: str | None
    dataset_markets: tuple[tuple[str, tuple[str, ...]], ...]


_PROVIDERS: tuple[_ProviderSpec, ...] = (
    _ProviderSpec(
        "futu_openapi",
        "富途 OpenAPI",
        "futu_openapi",
        (
            ("quote.realtime", ("CN", "HK", "US")),
            ("kline.daily", ("CN", "HK", "US")),
            ("sparkline.daily", ("CN", "HK", "US")),
        ),
    ),
    _ProviderSpec(
        "usmart_openapi",
        "uSMART SG OpenAPI",
        "usmart_openapi",
        (("quote.realtime", ("CN", "HK", "US")),),
    ),
    _ProviderSpec(
        "tencent_public",
        "腾讯公开行情",
        "tencent_public",
        (
            ("quote.realtime", ("CN", "HK", "US")),
            ("kline.daily", ("CN", "HK", "US")),
            ("kline.minute", ("CN",)),
            ("sparkline.daily", ("CN", "HK", "US")),
        ),
    ),
    _ProviderSpec(
        "sina_public",
        "新浪公开行情",
        "sina_public",
        (("quote.realtime", ("CN", "HK", "US")),),
    ),
    _ProviderSpec(
        "tdx",
        "通达信备用行情",
        "tdx",
        (("quote.realtime", ("CN", "HK", "US")),),
    ),
    _ProviderSpec(
        "finnhub",
        "Finnhub 美股",
        "finnhub_rest",
        (("quote.realtime", ("US",)),),
    ),
    _ProviderSpec(
        "alpaca_minute_iex",
        "Alpaca 美股 15m",
        "alpaca_minute_iex",
        (("kline.minute", ("US",)),),
    ),
    _ProviderSpec(
        "tdx_mac_ex",
        "通达信扩展行情",
        None,
        (("kline.minute", ("HK", "US")),),
    ),
    _ProviderSpec(
        "bitget_cx",
        "Bitget 币股",
        None,
        (("cx.quote", ("CX",)), ("cx.kline", ("CX",))),
    ),
    _ProviderSpec(
        "binance_cx",
        "币安币股",
        None,
        (("cx.quote", ("CX",)), ("cx.kline", ("CX",))),
    ),
)

# 与运行时实际尝试顺序保持一致：已配置且未熔断的源才会出现在顺序里。
_DATASET_ORDERS: dict[tuple[str, str], tuple[str, ...]] = {
    ("quote.realtime", "CN"): (
        "futu_openapi",
        "usmart_openapi",
        "tencent_public",
        "sina_public",
        "tdx",
    ),
    ("quote.realtime", "HK"): (
        "futu_openapi",
        "usmart_openapi",
        "tencent_public",
        "sina_public",
        "tdx",
    ),
    ("quote.realtime", "US"): (
        "futu_openapi",
        "usmart_openapi",
        "finnhub",
        "tencent_public",
        "sina_public",
        "tdx",
    ),
    ("quote.realtime", "CX"): ("bitget_cx", "binance_cx"),
    ("kline.daily", "CN"): ("futu_openapi", "tencent_public"),
    ("kline.daily", "HK"): ("futu_openapi", "tencent_public"),
    ("kline.daily", "US"): ("futu_openapi", "tencent_public"),
    ("kline.minute", "CN"): ("tencent_public",),
    ("kline.minute", "HK"): ("tdx_mac_ex",),
    ("kline.minute", "US"): ("alpaca_minute_iex", "tdx_mac_ex"),
    ("sparkline.daily", "CN"): ("futu_openapi", "tencent_public"),
    ("sparkline.daily", "HK"): ("futu_openapi", "tencent_public"),
    ("sparkline.daily", "US"): ("futu_openapi", "tencent_public"),
    ("cx.quote", "CX"): ("bitget_cx", "binance_cx"),
    ("cx.kline", "CX"): ("bitget_cx", "binance_cx"),
}

# 对外暴露的场景优先级名称（顺序取自对应数据集与市场）。
_PRIORITY_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("cn.realtime", "quote.realtime", "CN"),
    ("hk.realtime", "quote.realtime", "HK"),
    ("us.realtime", "quote.realtime", "US"),
    ("daily.generic", "kline.daily", "CN"),
    ("cn.minute", "kline.minute", "CN"),
    ("hk.minute", "kline.minute", "HK"),
    ("us.minute", "kline.minute", "US"),
    ("cx.quote", "cx.quote", "CX"),
    ("cx.kline", "cx.kline", "CX"),
)


def _secret_configured(settings: object, attr: str) -> bool:
    value = getattr(settings, attr, None)
    if not value:
        return False
    getter = getattr(value, "get_secret_value", None)
    if getter is not None:
        return bool(getter())
    return True


def _flags(settings: object) -> dict[str, tuple[bool, bool, bool, Transport]]:
    """返回每个源是否启用、是否配置完成、是否配置代理与传输协议。"""
    observation = bool(getattr(settings, "market_observation_enabled", True))
    fallback = bool(getattr(settings, "quote_fallback_enabled", True))
    finnhub = bool(getattr(settings, "finnhub_enabled", False))
    finnhub_ws = bool(getattr(settings, "finnhub_ws_enabled", True))
    alpaca = bool(getattr(settings, "alpaca_enabled", False))
    tdx = bool(getattr(settings, "tdx_ex_enabled", False))
    cx = bool(getattr(settings, "exchange_quote_enabled", True))
    cx_ws = bool(getattr(settings, "exchange_quote_ws_enabled", False))
    # 富途只要拿到 Token 就算配置完成；行情/历史两个开关任一打开即视为启用。
    futu_token = _secret_configured(settings, "futu_access_token") or bool(
        str(getattr(settings, "futu_token_file", "") or "").strip()
    )
    futu_enabled = futu_token and bool(
        getattr(settings, "futu_quote_enabled", True)
        or getattr(settings, "futu_history_enabled", True)
    )
    usmart_configured = bool(
        str(getattr(settings, "usmart_token_file", "") or "").strip()
        and str(getattr(settings, "usmart_private_key_file", "") or "").strip()
    )
    usmart_enabled = usmart_configured and bool(getattr(settings, "usmart_quote_enabled", True))
    fallback_source = str(getattr(settings, "quote_fallback_source", "sina") or "sina")
    sina_enabled = observation and fallback and fallback_source == "sina"
    tdx_quote_enabled = observation and fallback and fallback_source == "tdx"
    return {
        "futu_openapi": (futu_enabled, futu_token, False, "REST"),
        "usmart_openapi": (usmart_enabled, usmart_configured, False, "REST"),
        "tencent_public": (observation, observation, False, "REST"),
        "sina_public": (sina_enabled, sina_enabled, False, "REST"),
        "tdx": (tdx_quote_enabled, tdx_quote_enabled, False, "REST"),
        "finnhub": (
            finnhub,
            finnhub,
            _secret_configured(settings, "finnhub_proxy_url"),
            "REST+WS" if finnhub and finnhub_ws else "REST",
        ),
        "alpaca_minute_iex": (
            alpaca,
            alpaca,
            _secret_configured(settings, "alpaca_proxy_url"),
            "REST",
        ),
        "tdx_mac_ex": (tdx, tdx, False, "REST"),
        "bitget_cx": (
            cx,
            cx,
            _secret_configured(settings, "exchange_quote_proxy_url"),
            "REST+WS" if cx and cx_ws else "REST",
        ),
        "binance_cx": (
            cx,
            cx,
            _secret_configured(settings, "exchange_quote_proxy_url"),
            "REST",
        ),
    }


def _provider_status(
    enabled: bool, configured: bool, circuit: dict[str, object] | None
) -> tuple[Status, list[str]]:
    if not enabled or not configured:
        return "unconfigured", ["未配置或已关闭"]
    if circuit is None:
        # 无熔断器接入的源缺少运行态证据，保持 unknown，不冒充可用。
        return "unknown", ["无运行态熔断证据"]
    if circuit.get("status") == "open":
        remaining = circuit.get("cooldown_remaining_seconds", 0.0)
        return "degraded", [f"熔断冷却中，剩余 {remaining} 秒"]
    if circuit.get("status") == "half_open":
        return "unknown", ["半开探测中"]
    if int(circuit.get("successes") or 0) > 0:
        return "ok", []
    return "unknown", ["尚未产生成功调用记录"]


def build_capabilities(
    settings: object,
    breaker_snapshot: dict[str, dict[str, object]],
    *,
    checked_at: datetime | None = None,
) -> CapabilitiesResponse:
    """把配置与熔断快照翻译成数据集 × 市场的可用性视图。"""
    flags = _flags(settings)
    providers: dict[str, ProviderCapability] = {}
    consumable: dict[str, bool] = {}

    for spec in _PROVIDERS:
        enabled, configured, proxy, transport = flags[spec.name]
        circuit = breaker_snapshot.get(spec.breaker) if spec.breaker else None
        status, warnings = _provider_status(enabled, configured, circuit)
        circuit_status = str(circuit.get("status")) if circuit else "n/a"
        providers[spec.name] = ProviderCapability(
            name=spec.name,
            label=spec.label,
            transport=transport,
            enabled=enabled,
            configured=configured,
            proxy_configured=proxy,
            status=status,
            circuit_status=circuit_status,  # type: ignore[arg-type]
            consecutive_failures=int((circuit or {}).get("consecutive_failures") or 0),
            cooldown_remaining_seconds=float(
                (circuit or {}).get("cooldown_remaining_seconds") or 0.0
            ),
            last_error_code=(circuit or {}).get("last_error_code"),  # type: ignore[arg-type]
            last_success_seconds_ago=(circuit or {}).get("last_success_seconds_ago"),  # type: ignore[arg-type]
            datasets=sorted({name for name, _ in spec.dataset_markets}),
            dataset_markets={name: list(markets) for name, markets in spec.dataset_markets},
            warnings=warnings,
        )
        consumable[spec.name] = enabled and configured and circuit_status != "open"

    datasets: list[DatasetCapability] = []
    for dataset, markets in _DATASET_MARKETS.items():
        entries: list[DatasetMarketCapability] = []
        dataset_warnings: list[str] = []
        for market in markets:
            order = _DATASET_ORDERS.get((dataset, market), ())
            available = [name for name in order if consumable.get(name)]
            first_index = order.index(available[0]) if available else len(order)
            # 只把「本该可用却因熔断被跳过」的源记为降级；未配置的源在 note 里披露。
            skipped = [name for name in order[:first_index] if all(flags[name][:2])]
            unconfigured = [name for name in order[:first_index] if not flags[name][0]]
            if not available:
                any_open = any(
                    providers[name].circuit_status == "open" for name in order if name in providers
                )
                status: Status = "unavailable" if any_open else "unconfigured"
                entries.append(
                    DatasetMarketCapability(
                        market=market,
                        status=status,
                        source=None,
                        fallback_from=[],
                        note="候选源全部熔断" if any_open else "没有可用的候选源配置",
                    )
                )
                dataset_warnings.append(f"{market}: {'候选源全部熔断' if any_open else '未配置'}")
                continue
            source = available[0]
            source_status = providers[source].status
            status = "degraded" if skipped else ("ok" if source_status == "ok" else "unknown")
            note_parts: list[str] = []
            if skipped:
                note_parts.append(f"已跳过熔断源 {'、'.join(skipped)}")
            if unconfigured:
                note_parts.append(f"未配置 {'、'.join(unconfigured)}")
            if status == "unknown":
                note_parts.append("尚无成功调用证据")
            entries.append(
                DatasetMarketCapability(
                    market=market,
                    status=status,
                    source=source,
                    fallback_from=skipped,
                    note="；".join(note_parts),
                )
            )
            if status == "degraded":
                dataset_warnings.append(f"{market}: 已降级到 {source}")
        overall = max(entries, key=lambda item: _SEVERITY[item.status]).status
        datasets.append(
            DatasetCapability(
                name=dataset,
                label=_DATASET_LABELS[dataset],
                status=overall,
                markets=entries,
                warnings=dataset_warnings,
            )
        )

    priorities = [
        PriorityCapability(
            name=name,
            order=[
                provider
                for provider in _DATASET_ORDERS[(dataset, market)]
                if consumable.get(provider)
            ],
        )
        for name, dataset, market in _PRIORITY_SOURCES
    ]

    return CapabilitiesResponse(
        checked_at=checked_at or datetime.now(UTC),
        providers=list(providers.values()),
        datasets=datasets,
        priorities=priorities,
    )
