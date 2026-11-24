# ADR-017：Worker 调度采用 asyncio 常驻任务

- 状态：已实施，2026-11-23 补记，动机待确认
- 偏离：V2.3 第 14 章技术栈（调度：APScheduler）、附录 F.5（`scheduler.add_job`）

## 背景

V2.3 建议由 APScheduler 按间隔触发 `quote_collector`、`alert_engine`、`notification_outbox` 等任务。

## 决策

不引入 APScheduler。`apps/worker/task_registry.py` 返回一组任务协程，`apps/worker/runtime.py` 的 `WorkerRuntime.run()` 为每个任务创建一个 asyncio 常驻任务，各任务在自身循环内按配置间隔休眠。主循环负责续租实例锁和写心跳；任一任务退出或续租失败时，整个 Worker 以非零状态退出，交给容器重启策略。

当前注册的任务：`quote_collector`、`alert_engine`、`notification_dispatcher`、`schedule_reminder`，分别受 `market_observation_enabled`、`alert_observation_enabled`、`schedule_reminders_enabled` 等配置开关控制。

## 动机（推断，待确认）

- 现有任务全部是固定间隔轮询，没有 cron 表达式、misfire 补偿或任务持久化的需求。
- 少一个依赖，任务的取消、失锁回滚和退出语义可以完全自己掌握。
- 尾盘提醒的“到点”判断放在领域层，按交易日历和宽限窗口计算，不依赖调度器的定时触发。

## 影响

- ADR-006（`task_registry.py` 集中注册任务）和 ADR-007（API 不启动调度）仍然成立。
- 没有 `misfire_grace_seconds`、`coalesce` 等调度器语义，V2.3 附录 A 的 `scheduler` 配置段不适用。
- 单个任务异常退出会带停整个 Worker，依赖 `restart: unless-stopped` 恢复。

## 何时重新评估

出现以下需求时再考虑引入调度库：按日历时刻触发的任务明显增多（如自动日终快照、定时备份）、需要任务错过后的补偿策略、或需要在不重启 Worker 的情况下动态增删任务。
