"""V2.45 专项：A 股尾盘工作流（0018 迁移、CAS 保存、阶段门禁、候选标记）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cross_market.modules.analytics.application.tail_schemas import (
    TailCandidate,
    TailExecution,
    TailPayload,
    TailPostmortem,
    TailReview,
    TailSaveRequest,
)
from cross_market.modules.analytics.application.tail_service import (
    _validate_stage,
    build_candidates,
    get_session,
    list_sessions,
    save_session,
)
from cross_market.modules.market_data.application.schemas import QuoteDTO
from cross_market.shared.database import SCHEMA_REVISION
from cross_market.shared.exceptions import AppError

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 11, 27)


def _payload(selected: bool = True, **review_kwargs) -> TailPayload:
    review = TailReview(
        position_plan="半仓",
        stop_loss_plan="跌破 5% 止损",
        above_ma60=True,
        no_chase=True,
        market_ok=True,
        **review_kwargs,
    )
    return TailPayload(
        candidates=[TailCandidate(symbol="CN:600519", name="贵州茅台", selected=selected)],
        review=review,
    )


def test_migration_0018_creates_table_and_guards_downgrade(tmp_path):
    path = tmp_path / "tail.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    command.upgrade(config, "head")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == SCHEMA_REVISION
        columns = {row[1] for row in connection.execute(text("PRAGMA table_info(t_tail_session)"))}
        assert {"trade_date", "stage", "payload", "version"} <= columns
        connection.execute(
            text(
                "INSERT INTO t_tail_session (id, trade_date, stage, payload, version, created_at, "
                "updated_at) VALUES ('t1', '2026-11-27', 'DONE', '{}', 1, "
                "'2026-11-27 07:00:00', '2026-11-27 07:00:00')"
            )
        )
    engine.dispose()
    with pytest.raises(RuntimeError, match="拒绝降级"):
        command.downgrade(config, "0017")


def test_stage_gate_blocks_incomplete_review_and_postmortem():
    with pytest.raises(AppError) as empty:
        _validate_stage("REVIEW", _payload(selected=False))
    assert empty.value.code == "TAIL_NO_CANDIDATE"

    payload = _payload()
    payload.review.stop_loss_plan = " "
    with pytest.raises(AppError) as no_stop:
        _validate_stage("REVIEW", payload)
    assert no_stop.value.code == "TAIL_REVIEW_INCOMPLETE"

    ok = _payload()
    ok.execution = TailExecution(executed=True, planned_price="0", quantity=100)
    with pytest.raises(AppError) as bad_price:
        _validate_stage("EXECUTION", ok)
    assert bad_price.value.code == "TAIL_EXECUTION_INCOMPLETE"

    done = _payload()
    done.postmortem = TailPostmortem(score=None, improvements="")
    with pytest.raises(AppError) as incomplete:
        _validate_stage("DONE", done)
    assert incomplete.value.code == "TAIL_POSTMORTEM_INCOMPLETE"

    finished = _payload()
    finished.postmortem = TailPostmortem(score=4, improvements="减少临盘改价")
    _validate_stage("DONE", finished)  # 不抛错即通过


async def test_save_get_list_and_version_conflict(tmp_path):
    path = tmp_path / "tail-flow.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection_url"] = f"sqlite+aiosqlite:///{path}"
    await asyncio.to_thread(command.upgrade, config, "head")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as session:
        async with session.begin():
            assert await get_session(session, DAY) is None
            created = await save_session(
                session, DAY, TailSaveRequest(stage="CANDIDATES", payload=_payload())
            )
            assert created.version == 1 and created.trade_date == DAY

    async with factory() as session:
        async with session.begin():
            updated = await save_session(
                session,
                DAY,
                TailSaveRequest(stage="REVIEW", payload=_payload(), version=1),
            )
            assert updated.version == 2 and updated.stage == "REVIEW"

    async with factory() as session:
        async with session.begin():
            with pytest.raises(AppError) as stale:
                await save_session(
                    session,
                    DAY,
                    TailSaveRequest(stage="REVIEW", payload=_payload(), version=1),
                )
            assert stale.value.code == "TAIL_VERSION_CONFLICT"

    async with factory() as session:
        listing = await list_sessions(session, 10)
        assert [item.trade_date for item in listing.items] == [DAY]
        assert listing.items[0].payload.candidates[0].symbol == "CN:600519"
    await engine.dispose()


class _FakeQuoteService:
    def __init__(self):
        now = datetime.now(UTC)
        self.response = SimpleNamespace(
            checked_at=now,
            quotes=[
                QuoteDTO(
                    symbol="CN:600519",
                    name="贵州茅台",
                    market="CN",
                    currency="CNY",
                    provider_symbol="sh600519",
                    price="1500",
                    prev_close="1480",
                    change_percent="9.9000",
                    quality_status="UNKNOWN",
                    market_state="REGULAR_SESSION",
                ),
                QuoteDTO(
                    symbol="CN:000001",
                    name="平安银行",
                    market="CN",
                    currency="CNY",
                    provider_symbol="sz000001",
                    price="11",
                    prev_close="11.2",
                    change_percent="-1.7857",
                    quality_status="UNKNOWN",
                    market_state="REGULAR_SESSION",
                ),
            ],
        )

    async def snapshot(self, symbols):
        return self.response


async def test_candidates_flag_extremes_without_faking_missing_fields():
    response = await build_candidates(["CN:600519", "CN:000001"], _FakeQuoteService())
    by_symbol = {item.symbol: item for item in response.items}
    assert "接近涨停" in by_symbol["CN:600519"].flags
    assert "过热" in by_symbol["CN:600519"].flags
    assert "下跌" in by_symbol["CN:000001"].flags
    assert any("不含量比" in warning for warning in response.warnings)
