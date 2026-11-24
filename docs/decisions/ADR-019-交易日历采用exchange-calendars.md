# ADR-019：交易日历采用 exchange-calendars

- 状态：已实施，2026-11-23 补记，动机待确认
- 偏离：开源调研方案 4.7（推荐 pandas_market_calendars 作为基础库，exchange_calendars 作为备选或交叉校验）

## 背景

V2.3 第 14 章把 `pandas_market_calendars` 和 `exchange_calendars` 并列为候选，要求先验证市场覆盖并支持人工覆盖。调研方案倾向前者。

## 决策

固定使用 `exchange-calendars==4.13.3`，封装在 `modules/market_calendar/`，业务模块不直接依赖该库。

- 沪深北共用 XSHG；中国香港用 XHKG；NYSE、NASDAQ、AMEX 共用 XNYS 常规日历。
- 库中的 BSE 别名实际指孟买交易所，本系统不使用该别名。
- 有效范围为交易所本地日期 2026-01-01 至 2026-12-31；覆盖外或加载失败返回 UNKNOWN，不按工作日猜测。
- 临时全日闭市通过 `TR_CALENDAR_CLOSED_DATES` 配置，按交易所和本地日期生效。

## 动机（推断，待确认）

- 版本锁死后，日历规则只随显式升级变化，便于逐日对照交易所公告核验。
- 避免引入 pandas_market_calendars 及其传递依赖。

## 影响

- V2.3 第 5.4 节的 `t_market_calendar` 表、定时更新和 `CALENDAR_STALE` 降级状态没有实现；日历“更新”等于升级依赖并重新核对。
- 环境变量覆盖只支持临时全日闭市，不支持临时开市、半日变更或单证券停牌。
- 集合竞价、盘前、盘后未细分。
- **2027 年日历需要在年底前升级依赖并重新核对**，否则 2027-01-01 起所有交易所返回 UNKNOWN，尾盘提醒和日终预检随之停止。

## 何时重新评估

需要集合竞价等细分时段、需要在不重建容器的情况下更新日历、或 exchange-calendars 对某交易所的规则与官方公告出现无法通过配置覆盖的差异时。
