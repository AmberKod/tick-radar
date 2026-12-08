import asyncio
import hashlib
import json
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from time import monotonic
from typing import Protocol

from cross_market.modules.indicators.application.extras import (
    FORMULA_NOTES,
    WARMUP_WARNING,
    compute,
    extra_hash,
    extra_params,
    extra_warmup,
)
from cross_market.modules.indicators.application.schemas import (
    DailyIndicatorExtras,
    DailyIndicatorsResponse,
    IndicatorExtraPoint,
    IndicatorPoint,
    IndicatorRequest,
)
from cross_market.modules.indicators.domain.calculations import Bar, Params, calculate_daily
from cross_market.modules.market_data.application.history_schemas import HistoryResponse
from cross_market.shared.exceptions import AppError


class HistoryReader(Protocol):
    async def get_history(
        self, symbol: str, limit: int = 120, adjustment: str = "raw"
    ) -> HistoryResponse: ...


class IndicatorService:
    def __init__(
        self,
        history_service: HistoryReader,
        *,
        cache_size: int = 32,
        cache_ttl_seconds: float = 60,
    ):
        if not isinstance(cache_size, int) or not 0 <= cache_size <= 128:
            raise ValueError("cache_size必须在0至128之间，0表示关闭")
        if not 0 < cache_ttl_seconds <= 300:
            raise ValueError("cache_ttl_seconds必须在0至300秒之间")
        self.history_service = history_service
        self._cache_size = cache_size
        self._cache_ttl = cache_ttl_seconds
        self._clock = monotonic
        self._results = OrderedDict()
        # 同实例计算阶段串行化，重复请求等待首个计算，避免每个请求起一条计算线程。
        # 获取历史仍在锁外，每次用最新元数据重建响应；不缓存失败或整份历史响应。
        self._calculation_lock = asyncio.Lock()

    async def _calculate(self, request, source, bars, parameters, extras):
        key_data = {
            "algorithm": "daily-decimal80-v1",
            "request": request.model_dump(mode="json"),
            "source_context": {
                "symbol": source.symbol,
                "market": source.market,
                "currency": source.currency,
                "adjustment": source.adjustment,
                "source": source.source,
            },
            "bars": [item.model_dump(mode="json") for item in source.bars],
        }
        canonical = json.dumps(key_data, sort_keys=True, separators=(",", ":"))
        key = hashlib.sha256(canonical.encode()).hexdigest()
        async with self._calculation_lock:
            now = self._clock()
            expired = [k for k, entry in self._results.items() if now - entry[0] >= self._cache_ttl]
            for expired_key in expired:
                del self._results[expired_key]
            cached = self._results.get(key)
            if cached is not None:
                self._results.move_to_end(key)
                return deepcopy(cached[1])
            points = await asyncio.to_thread(calculate_daily, bars, parameters)
            extra_points = await asyncio.to_thread(compute, bars, extras) if extras else None
            result = (points, extra_points, datetime.now(UTC))
            if self._cache_size:
                self._results[key] = (self._clock(), deepcopy(result))
                while len(self._results) > self._cache_size:
                    self._results.popitem(last=False)
            return result

    async def calculate_daily(self, request: IndicatorRequest) -> DailyIndicatorsResponse:
        parameters = request.parameters.model_dump()
        p = Params(**parameters)
        warmup_requested = max(
            p.ma_period,
            p.macd_slow + p.macd_signal - 1,
            p.kdj_lookback,
            p.atr_period,
            5 * max(p.macd_slow, p.kdj_k, p.kdj_d, p.atr_period),
        )
        extras = extra_params(request.extras) if request.extras else None
        # 仅在请求RSI/BOLL时才扩大预取；未请求时预取根数与原行为完全一致。
        fetch_warmup = max(warmup_requested, extra_warmup(extras)) if extras else warmup_requested
        fetch_limit = min(640, request.limit + fetch_warmup)
        source = await self.history_service.get_history(
            request.symbol, fetch_limit, request.adjustment
        )
        try:
            bars = []
            for item in source.bars:
                opening = Decimal(item.open)
                high, low, close = Decimal(item.high), Decimal(item.low), Decimal(item.close)
                if not opening.is_finite() or opening <= 0 or not low <= opening <= high:
                    raise ValueError("日线开盘价无效")
                bars.append(Bar(item.date, high, low, close))
            points, extra_points, calculated_at = await self._calculate(
                request, source, bars, p, extras
            )
        except (ValueError, InvalidOperation) as exc:
            raise AppError(503, "INDICATOR_HISTORY_INVALID", "指标源日线数据无效") from exc
        visible = source.bars[-request.limit :]
        latest = visible[-1].date if visible else None
        complete = len(visible) >= request.limit
        history = source.model_copy(
            deep=True,
            update={
                "bars": [item.model_copy(deep=True) for item in visible],
                "actual_count": len(visible),
                "requested_limit": request.limit,
                "latest_date": latest,
                "earliest_date": visible[0].date if visible else None,
                "data_as_of": latest,
                "history_complete": complete,
                "coverage_reason": (
                    "已达到展示请求条数，不代表完整上市历史或无缺日"
                    if complete
                    else "展示日线少于请求条数，历史覆盖不足"
                ),
            },
        )
        warmup_bars = max(0, len(bars) - request.limit)
        warnings = list(source.warnings)
        if not source.history_complete:
            warnings.append("源历史未达到预取请求条数，指标预热历史可能不足")
        if warmup_bars < warmup_requested:
            warnings.append(
                f"预热不足：期望{warmup_requested}根，实际裁掉{warmup_bars}根；"
                "640根预取上限或源历史覆盖可能限制预热"
            )
        extras_result = None
        if extras:
            if warmup_bars < extra_warmup(extras):
                warnings.append(
                    f"RSI/BOLL预热不足：期望{extra_warmup(extras)}根，实际裁掉{warmup_bars}根"
                )
            if fetch_warmup > warmup_requested:
                warnings.append(WARMUP_WARNING)
            extras_result = DailyIndicatorExtras(
                parameters=request.extras.model_copy(deep=True),
                parameter_hash=extra_hash(request.extras),
                warmup_requested=extra_warmup(extras),
                points=[
                    IndicatorExtraPoint(**asdict(point))
                    for point in extra_points[-request.limit :]
                ],
                formula_notes=list(FORMULA_NOTES),
            )
        warnings.append("指标仅供观察，不产生交易信号或告警；预热不保证递归指标绝对收敛")
        warnings.append("不同limit可能改变额外历史与递归种子，重叠日期结果可能存在微小差异")
        canonical = json.dumps(parameters, sort_keys=True, separators=(",", ":"))
        return DailyIndicatorsResponse(
            history=history,
            parameters=request.parameters.model_copy(deep=True),
            parameter_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            source_bars=len(bars),
            warmup_bars=warmup_bars,
            warmup_requested=warmup_requested,
            visible_bars=len(visible),
            points=[IndicatorPoint(**asdict(point)) for point in points[-request.limit :]],
            as_of=latest,
            calculated_at=calculated_at,
            warnings=warnings,
            formula_notes=[
                "SMA：n根收盘价均值，前n-1根为空",
                "EMA：前n根均值作种子，alpha=2/(n+1)，中间不舍入",
                "DIF=EMA快-EMA慢；DEA以signal个有效DIF均值作种子；MACD=2*(DIF-DEA)",
                "KDJ：滚动高低价RSV，高低相等取50；K/D初值50，按各自周期递推；J=3K-2D不截断",
                "TR首根=高-低，之后兼顾昨收缺口；ATR前n个TR均值作种子，之后Wilder递推",
                "Decimal精度80；输出10位小数、ROUND_HALF_EVEN，负零规范为零；未成熟值为空",
            ],
            extras=extras_result,
        )
