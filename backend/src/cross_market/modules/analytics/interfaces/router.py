from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from cross_market.modules.analytics.application import (
    attribution,
    backtest,
    backtest_grid,
    observation,
    portfolio_backtest,
    portfolio_grid,
    portfolio_observation,
    risk,
    risk_contribution,
    risk_stress,
    service,
    tail_service,
)
from cross_market.modules.analytics.application.attribution_schemas import AttributionResponse
from cross_market.modules.analytics.application.backtest_grid_schemas import (
    BacktestGridRequest,
    BacktestGridResponse,
)
from cross_market.modules.analytics.application.backtest_schemas import (
    BacktestRequest,
    BacktestResponse,
)
from cross_market.modules.analytics.application.observation_schemas import (
    ObservationListResponse,
    ObservationSaveRequest,
    StrategyObservationDTO,
)
from cross_market.modules.analytics.application.portfolio_backtest_schemas import (
    PortfolioBacktestRequest,
    PortfolioBacktestResponse,
)
from cross_market.modules.analytics.application.portfolio_grid_schemas import (
    PortfolioGridRequest,
    PortfolioGridResponse,
)
from cross_market.modules.analytics.application.portfolio_observation_schemas import (
    PortfolioObservationDTO,
    PortfolioObservationListResponse,
    PortfolioObservationSaveRequest,
)
from cross_market.modules.analytics.application.risk_contribution_schemas import (
    RiskContributionResponse,
)
from cross_market.modules.analytics.application.risk_schemas import PortfolioRiskResponse
from cross_market.modules.analytics.application.risk_stress_schemas import StressTestResponse
from cross_market.modules.analytics.application.schemas import AnalyticsOverviewResponse, Currency
from cross_market.modules.analytics.application.tail_schemas import (
    TailCandidateQuery,
    TailCandidatesResponse,
    TailSaveRequest,
    TailSessionListResponse,
    TailSessionResponse,
)
from cross_market.shared.database import get_session
from cross_market.shared.exceptions import BUSINESS_ERROR_RESPONSES
from cross_market.shared.security import require_token

router = APIRouter(
    prefix="/api/v1/analytics",
    tags=["analytics"],
    dependencies=[Depends(require_token)],
    responses=BUSINESS_ERROR_RESPONSES,
)
Session = Annotated[Any, Depends(get_session, scope="function")]


@router.get("/overview", response_model=AnalyticsOverviewResponse)
async def analytics_overview(
    request: Request,
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    snapshot_limit: Annotated[int, Query(ge=2, le=100)] = 60,
):
    return await service.get_overview(
        session,
        request.app.state.quote_service,
        base_currency=base_currency,
        snapshot_limit=snapshot_limit,
    )


@router.get("/risk", response_model=PortfolioRiskResponse)
async def portfolio_risk(
    request: Request,
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    snapshot_limit: Annotated[int, Query(ge=2, le=100)] = 60,
):
    return await risk.get_risk(
        session,
        request.app.state.quote_service,
        base_currency=base_currency,
        snapshot_limit=snapshot_limit,
    )


@router.get("/risk-contribution", response_model=RiskContributionResponse)
async def risk_contribution_view(
    request: Request,
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    window: Annotated[int, Query(ge=40, le=250)] = 120,
    adjustment: Annotated[Literal["raw", "qfq", "hfq"], Query()] = "qfq",
):
    """组合波动率与各标的成分风险贡献（历史样本口径，汇率风险未计入）。"""
    return await risk_contribution.get_risk_contribution(
        session,
        request.app.state.quote_service,
        request.app.state.history_service,
        base_currency=base_currency,
        window=window,
        adjustment=adjustment,
    )


@router.get("/stress-test", response_model=StressTestResponse)
async def stress_test_view(
    request: Request,
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    window: Annotated[int, Query(ge=40, le=250)] = 250,
    adjustment: Annotated[Literal["raw", "qfq", "hfq"], Query()] = "qfq",
    confidence: Annotated[Literal["95", "99"], Query()] = "95",
):
    """历史模拟法 VaR/CVaR 与线性情景冲击（原币口径，汇率风险未计入）。"""
    return await risk_stress.get_stress_test(
        session,
        request.app.state.quote_service,
        request.app.state.history_service,
        base_currency=base_currency,
        window=window,
        adjustment=adjustment,
        confidence_pct=Decimal(confidence),
    )


@router.get("/attribution", response_model=AttributionResponse)
async def portfolio_attribution(
    session: Session,
    base_currency: Annotated[Currency, Query()] = "CNY",
    snapshot_limit: Annotated[int, Query(ge=2, le=100)] = 60,
):
    """冻结观察快照口径的组合收益归因：价格 / 换手 / 现金 / 汇率 + 显式残差。"""
    return await attribution.get_attribution(
        session,
        base_currency=base_currency,
        snapshot_limit=snapshot_limit,
    )


@router.post("/backtest", response_model=BacktestResponse)
async def run_backtest(request: Request, body: BacktestRequest):
    """历史日线回测（快慢均线）。信号取自 t 收盘、成交在 t+1 开盘，无未来函数。"""
    return await backtest.run_backtest(request.app.state.history_service, body)


@router.post("/backtest/grid", response_model=BacktestGridResponse)
async def run_backtest_grid(request: Request, body: BacktestGridRequest):
    """参数网格寻优 + 样本外验证：样本内选参、样本外检验，不落库。"""
    return await backtest_grid.run_grid(request.app.state.history_service, body)


@router.post("/backtest/portfolio", response_model=PortfolioBacktestResponse)
async def run_portfolio_backtest(request: Request, body: PortfolioBacktestRequest):
    """组合级回测：多标的按目标权重分配，定期再平衡，附等权买入持有基准。"""
    return await portfolio_backtest.run_portfolio_backtest(
        request.app.state.history_service, body
    )


@router.post("/backtest/portfolio/grid", response_model=PortfolioGridResponse)
async def run_portfolio_backtest_grid(request: Request, body: PortfolioGridRequest):
    """组合层参数网格寻优 + 样本外验证：切点按共同可交易日，样本内选参、样本外检验。"""
    return await portfolio_grid.run_portfolio_grid(request.app.state.history_service, body)


@router.post("/backtest/observations", response_model=StrategyObservationDTO)
async def save_backtest_observation(
    request: Request, body: ObservationSaveRequest, session: Session
):
    """跑一次回测并把结果冻结成观察记录；同一 `request_id` 重复提交返回已有记录。"""
    return await observation.save_observation(session, request.app.state.history_service, body)


@router.get("/backtest/observations", response_model=ObservationListResponse)
async def list_backtest_observations(
    session: Session,
    symbol: Annotated[str | None, Query(max_length=40)] = None,
    strategy: Annotated[Literal["ma_cross", "rsi_reversal"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    """策略观察台账，按创建时间倒序。只读历史记录，不重跑回测。"""
    return await observation.list_observations(
        session, symbol=symbol, strategy=strategy, limit=limit
    )


@router.delete("/backtest/observations/{observation_id}", status_code=204)
async def delete_backtest_observation(observation_id: str, session: Session):
    await observation.delete_observation(session, observation_id)
    return Response(status_code=204)


@router.post(
    "/backtest/portfolio/observations", response_model=PortfolioObservationDTO
)
async def save_portfolio_observation(
    request: Request, body: PortfolioObservationSaveRequest, session: Session
):
    """跑一次组合回测并冻结成观察记录；同一 `request_id` 重复提交返回已有记录。"""
    return await portfolio_observation.save_observation(
        session, request.app.state.history_service, body
    )


@router.get(
    "/backtest/portfolio/observations", response_model=PortfolioObservationListResponse
)
async def list_portfolio_observations(
    session: Session,
    strategy: Annotated[Literal["ma_cross", "rsi_reversal"] | None, Query()] = None,
    rebalance: Annotated[Literal["none", "weekly", "monthly", "quarterly"] | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    """组合观察台账，按创建时间倒序。只读历史记录，不重跑回测。"""
    return await portfolio_observation.list_observations(
        session, strategy=strategy, rebalance=rebalance, limit=limit
    )


@router.delete("/backtest/portfolio/observations/{observation_id}", status_code=204)
async def delete_portfolio_observation(observation_id: str, session: Session):
    await portfolio_observation.delete_observation(session, observation_id)
    return Response(status_code=204)


@router.get("/tail-sessions", response_model=TailSessionListResponse)
async def tail_sessions(session: Session, limit: Annotated[int, Query(ge=1, le=90)] = 30):
    return await tail_service.list_sessions(session, limit)


@router.get("/tail-sessions/{trade_date}", response_model=TailSessionResponse | None)
async def tail_session(trade_date: date, session: Session):
    return await tail_service.get_session(session, trade_date)


@router.put("/tail-sessions/{trade_date}", response_model=TailSessionResponse)
async def save_tail_session(trade_date: date, body: TailSaveRequest, session: Session):
    return await tail_service.save_session(session, trade_date, body)


@router.post("/tail-candidates", response_model=TailCandidatesResponse)
async def tail_candidates(request: Request, body: TailCandidateQuery):
    return await tail_service.build_candidates(body.symbols, request.app.state.quote_service)
