"""日终自动快照：每个交易日冻结一份组合估值，供回撤 / 归因 / 风险旗标使用。

**为什么需要它**：`t_asset_observation_snapshot` 原本只能通过
`POST /api/v1/portfolio/snapshots` 手工冻结。没有自动冻结，`overview` 的净值曲线与
区间回撤、`attribution` 的收益归因、`risk` 的组合回撤旗标全部空转——代码和测试都在，
但永远拿不到数据。

口径（写死，避免被当成正式估值）：

- **一个交易日一份**，按基准币种各存一份（CNY / HKD / USD），因为分析端点按基准币种查询；
  同一时点的三种币种口径描述的是同一个组合，只是换算币种不同，不存在「三份不同快照」。
- `request_id` 由「交易日 + 基准币种」派生的**确定性 UUID5**，重复执行是幂等的：
  机器重启、任务重跑都不会写出第二条。
- 快照里的价格是**各市场最近的收盘价**：A 股 / 港股取前一交易日收盘，美股取当日凌晨收盘。
  因此 `generated_at` 只是冻结时刻，不等于所有持仓的报价时刻——每笔报价的接收时间
  已经逐条记在快照里，本模块不假装那是实时值。
- 非交易日、以及账户为空时不冻结：往净值曲线里塞平点会让回撤与归因失真。
"""

from dataclasses import dataclass
from datetime import date
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy.ext.asyncio import AsyncSession

from cross_market.modules.portfolio.application import snapshots
from cross_market.modules.portfolio.application.snapshot_schemas import SnapshotCreate
from cross_market.shared.exceptions import AppError

# 与 consolidated.CURRENCIES 一致；三种基准币种各冻结一份，保证任一币种视图都有数据。
DAILY_CURRENCIES = ("CNY", "HKD", "USD")
# 派生命名空间：改这个字符串等于换一套 request_id，会让已冻结的日期重新冻结一遍。
_REQUEST_NAMESPACE = "tickradar:daily-snapshot"


def request_id_for(trade_date: date, currency: str) -> str:
    """由「交易日 + 基准币种」派生确定性 UUID；同日同币种永远得到同一个 request_id。"""
    return str(uuid5(NAMESPACE_URL, f"{_REQUEST_NAMESPACE}:{trade_date.isoformat()}:{currency}"))


def note_for(trade_date: date) -> str:
    """note 必须确定性——重跑时请求体要逐字节一致，否则会被判成幂等冲突。"""
    return f"日终自动快照：{trade_date.isoformat()} 收盘（次日早上冻结）"


@dataclass(frozen=True, slots=True)
class FreezeOutcome:
    """单个基准币种的冻结结果；`status` 只取 created / existing / failed 三态。"""

    currency: str
    status: str
    snapshot_id: str | None = None
    error: str | None = None


async def freeze_daily_snapshots(
    session: AsyncSession,
    quote_service,
    *,
    trade_date: date,
    currencies: tuple[str, ...] = DAILY_CURRENCIES,
) -> list[FreezeOutcome]:
    """为指定交易日冻结各基准币种的日终快照；已存在的币种直接返回 existing。

    单个币种失败不阻断其余币种——三份里成功两份仍然有可用数据，
    失败原因逐条返回给调用方写进任务状态，不吞掉。
    """
    outcomes: list[FreezeOutcome] = []
    for currency in currencies:
        request_id = request_id_for(trade_date, currency)
        existing = await snapshots.find_by_request_id(session, request_id)
        if existing is not None:
            outcomes.append(FreezeOutcome(currency, "existing", existing.id))
            continue
        try:
            snapshot = await snapshots.create_snapshot(
                session,
                SnapshotCreate(
                    request_id=request_id,
                    base_currency=currency,
                    note=note_for(trade_date),
                ),
                quote_service,
            )
        except AppError as exc:
            outcomes.append(FreezeOutcome(currency, "failed", None, exc.code))
        else:
            outcomes.append(FreezeOutcome(currency, "created", snapshot.id))
    return outcomes
