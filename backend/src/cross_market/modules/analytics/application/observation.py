"""策略观察台账：保存、列表与删除。

三条硬约束：
1. **保存即冻结**：落库的是当时算出来的指标与数据区间，不做原地更新；重跑生成新记录，
   这样「上周跑出来 12%、这周跑出来 9%」能被看见，而不是被悄悄覆盖。
2. **幂等**：`request_id` 唯一，网络重试不会写出第二条；重复提交返回已存在的那条。
3. **不落空结果**：回测本身抛错（样本不足/参数非法/取数失败）时直接透传错误，不写半条记录。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from cross_market.modules.analytics.application import backtest
from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestMetrics,
    BacktestRequest,
)
from cross_market.modules.analytics.application.observation_schemas import (
    ObservationListResponse,
    ObservationParamsEcho,
    ObservationSaveRequest,
    StrategyObservationDTO,
)
from cross_market.modules.analytics.infrastructure.observation_models import StrategyObservation
from cross_market.shared.exceptions import AppError

STRATEGY_MA_CROSS = "ma_cross"


def _dto(row: StrategyObservation) -> StrategyObservationDTO:
    return StrategyObservationDTO(
        id=row.id,
        request_id=row.request_id,
        symbol=row.symbol,
        market=row.market,
        currency=row.currency,
        strategy=row.strategy,
        label=row.label,
        note=row.note,
        params=ObservationParamsEcho.model_validate(row.params),
        metrics=BacktestMetrics.model_validate(row.metrics),
        data_source=row.data_source,
        bars_used=row.bars_used,
        from_date=row.from_date,
        to_date=row.to_date,
        open_position=row.open_position,
        created_at=row.created_at,
    )


async def _find_by_request(session, request_id: str) -> StrategyObservation | None:
    return await session.scalar(
        select(StrategyObservation).where(StrategyObservation.request_id == request_id)
    )


async def save_observation(session, history_service, body: ObservationSaveRequest):
    existing = await _find_by_request(session, body.request_id)
    if existing is not None:
        # 幂等重放：同一次提交重试不重复写，也不重跑回测（省一次外部取数）。
        return _dto(existing)

    result = await backtest.run_backtest(
        history_service,
        BacktestRequest.model_validate(body.model_dump(exclude={"request_id", "label", "note"})),
    )
    row = StrategyObservation(
        request_id=body.request_id,
        symbol=result.symbol,
        market=result.market,
        currency=result.currency,
        strategy=STRATEGY_MA_CROSS,
        label=body.label.strip(),
        note=body.note.strip(),
        params=ObservationParamsEcho(
            fast=result.params.fast,
            slow=result.params.slow,
            limit=body.limit,
            adjustment=result.adjustment,
            fee_rate=result.params.fee_rate,
            slippage_rate=result.params.slippage_rate,
            initial_cash=result.params.initial_cash,
        ).model_dump(mode="json"),
        metrics=result.metrics.model_dump(mode="json"),
        data_source=result.data_source,
        bars_used=result.bars_used,
        from_date=result.from_date,
        to_date=result.to_date,
        open_position=result.open_position,
        created_at=datetime.now(UTC),
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError as exc:
        # 并发提交同一个 request_id：唯一键兜底，回读到先落库的那条。
        replay = await _find_by_request(session, body.request_id)
        if replay is None:
            raise AppError(
                409, "OBSERVATION_DUPLICATE", "同一请求 ID 已存在，请刷新后重试"
            ) from exc
        return _dto(replay)
    await session.refresh(row)
    return _dto(row)


async def list_observations(
    session,
    *,
    symbol: str | None = None,
    strategy: str | None = None,
    limit: int = 50,
) -> ObservationListResponse:
    conditions = []
    if symbol:
        conditions.append(StrategyObservation.symbol == symbol.strip())
    if strategy:
        conditions.append(StrategyObservation.strategy == strategy)
    base = select(StrategyObservation)
    count_query = select(func.count()).select_from(StrategyObservation)
    if conditions:
        base = base.where(*conditions)
        count_query = count_query.where(*conditions)
    rows = await session.scalars(
        base.order_by(StrategyObservation.created_at.desc(), StrategyObservation.id.desc()).limit(
            limit
        )
    )
    total = await session.scalar(count_query) or 0
    return ObservationListResponse(items=[_dto(row) for row in rows], total=int(total))


async def delete_observation(session, observation_id: str) -> None:
    row = await session.get(StrategyObservation, observation_id)
    if row is None:
        raise AppError(404, "OBSERVATION_NOT_FOUND", "观察记录不存在或已被删除")
    await session.delete(row)
    await session.flush()
