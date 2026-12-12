"""组合回测观察台账：保存、列表与删除。

沿用单票台账的三条硬约束：

1. **保存即冻结**：落库的是当时算出来的指标、逐标的贡献与基准，不做原地更新；
   重跑生成新记录，这样「上周 -6.83%、这周 -9.10%」能被看见，而不是被悄悄覆盖。
2. **幂等**：`request_id` 唯一，网络重试不会写出第二条；重复提交返回已存在的那条，
   并且不重跑回测（省掉一次多标的取数）。
3. **不落空结果**：组合回测抛错（混币种/样本不足/无共同交易日/取数失败）时直接透传，
   不写半条记录。

与单票台账的差别：组合的标的与权重是**一组**，因此存 `legs`（目标权重）而不是单个
`symbol`；期末实际权重是漂移结果，不能拿来复现配置，所以不入库。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from cross_market.modules.analytics.application import portfolio_backtest
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    PortfolioAssetDTO,
    PortfolioBacktestRequest,
    PortfolioBenchmark,
    PortfolioMetrics,
)
from cross_market.modules.analytics.application.portfolio_observation_schemas import (
    PortfolioObservationDTO,
    PortfolioObservationLeg,
    PortfolioObservationListResponse,
    PortfolioObservationParamsEcho,
    PortfolioObservationSaveRequest,
)
from cross_market.modules.analytics.infrastructure.portfolio_observation_models import (
    PortfolioBacktestObservation,
)
from cross_market.shared.exceptions import AppError


def _dto(row: PortfolioBacktestObservation) -> PortfolioObservationDTO:
    # 0020 落库的记录没有逐标的策略字段（当时所有标的只能跟随记录级策略），
    # 读取时用记录级策略补齐：这是等价还原，不是猜测。
    legs = [{"strategy": row.strategy, **leg} for leg in row.legs]
    assets = [{"strategy": row.strategy, **asset} for asset in row.assets]
    return PortfolioObservationDTO(
        id=row.id,
        request_id=row.request_id,
        label=row.label,
        note=row.note,
        strategy=row.strategy,
        weight_mode=row.weight_mode,
        rebalance=row.rebalance,
        adjustment=row.adjustment,
        currency=row.currency,
        legs=[PortfolioObservationLeg.model_validate(leg) for leg in legs],
        params=PortfolioObservationParamsEcho.model_validate(row.params),
        metrics=PortfolioMetrics.model_validate(row.metrics),
        benchmark=PortfolioBenchmark.model_validate(row.benchmark),
        assets=[PortfolioAssetDTO.model_validate(asset) for asset in assets],
        from_date=row.from_date,
        to_date=row.to_date,
        trading_days=row.trading_days,
        created_at=row.created_at,
    )


async def _find_by_request(session, request_id: str) -> PortfolioBacktestObservation | None:
    return await session.scalar(
        select(PortfolioBacktestObservation).where(
            PortfolioBacktestObservation.request_id == request_id
        )
    )


async def save_observation(session, history_service, body: PortfolioObservationSaveRequest):
    existing = await _find_by_request(session, body.request_id)
    if existing is not None:
        return _dto(existing)

    request = PortfolioBacktestRequest.model_validate(
        body.model_dump(exclude={"request_id", "label", "note"})
    )
    result = await portfolio_backtest.run_portfolio_backtest(history_service, request)

    row = PortfolioBacktestObservation(
        request_id=body.request_id,
        label=body.label.strip(),
        note=body.note.strip(),
        strategy=result.strategy,
        weight_mode=result.weight_mode,
        rebalance=result.rebalance,
        adjustment=result.adjustment,
        currency=result.currency,
        # 存请求里的目标权重原值，不用期末权重或百分比反算，避免精度与口径漂移；
        # 策略存**实际生效**的那一个，异构组合才复现得出来。
        legs=[
            {"symbol": asset.symbol, "weight": str(leg.weight), "strategy": asset.strategy}
            for leg, asset in zip(request.symbols, result.assets, strict=True)
        ],
        params=PortfolioObservationParamsEcho(
            **result.params.model_dump(),
            limit=request.limit,
            adjustment=result.adjustment,
            weight_mode=result.weight_mode,
            rebalance=result.rebalance,
        ).model_dump(mode="json"),
        metrics=result.metrics.model_dump(mode="json"),
        benchmark=result.benchmark.model_dump(mode="json"),
        assets=[asset.model_dump(mode="json") for asset in result.assets],
        from_date=result.start_date,
        to_date=result.end_date,
        trading_days=result.trading_days,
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
                409, "PORTFOLIO_OBSERVATION_DUPLICATE", "同一请求 ID 已存在，请刷新后重试"
            ) from exc
        return _dto(replay)
    await session.refresh(row)
    return _dto(row)


async def list_observations(
    session,
    *,
    strategy: str | None = None,
    rebalance: str | None = None,
    limit: int = 50,
) -> PortfolioObservationListResponse:
    conditions = []
    if strategy:
        conditions.append(PortfolioBacktestObservation.strategy == strategy)
    if rebalance:
        conditions.append(PortfolioBacktestObservation.rebalance == rebalance)
    base = select(PortfolioBacktestObservation)
    count_query = select(func.count()).select_from(PortfolioBacktestObservation)
    if conditions:
        base = base.where(*conditions)
        count_query = count_query.where(*conditions)
    rows = await session.scalars(
        base.order_by(
            PortfolioBacktestObservation.created_at.desc(),
            PortfolioBacktestObservation.id.desc(),
        ).limit(limit)
    )
    total = await session.scalar(count_query) or 0
    return PortfolioObservationListResponse(items=[_dto(row) for row in rows], total=int(total))


async def delete_observation(session, observation_id: str) -> None:
    row = await session.get(PortfolioBacktestObservation, observation_id)
    if row is None:
        raise AppError(404, "PORTFOLIO_OBSERVATION_NOT_FOUND", "组合观察记录不存在或已被删除")
    await session.delete(row)
    await session.flush()
