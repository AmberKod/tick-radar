# ADR-021：Redis 键按模块前缀命名

- 状态：已实施，2026-11-23 补记，动机待确认
- 偏离：V2.3 第 10.1 节（统一前缀加版本号，如 `cmm:v1:quote:{market}:{symbol}`）、附录 A（`redis.key_prefix: cmm:v1`）

## 背景

V2.3 第 10.1 节建议所有键带 `cmm:v1` 前缀；但同一文档第 15.5 节和附录 F 给出的 Worker 心跳键是不带前缀的 `health:worker:main`，设计自身并不统一。

## 决策

不使用全局前缀和版本号，按模块前缀命名：

| 键或频道 | 用途 | 定义位置 |
|---|---|---|
| `market:quote:{symbol}` | 最新报价快照 | `market_data/infrastructure/cache.py` |
| `market:refresh:{symbol}` | 刷新租约 | 同上 |
| `market:quote.updated` | 报价更新 Pub/Sub 频道 | 同上 |
| `health:worker:main` | Worker 进程心跳 | `shared/config.py` |
| `health:worker:task:{name}` | 任务级成功心跳 | `apps/worker/` |
| `lock:worker:main` | Worker 实例锁 | `shared/config.py` |

`{symbol}` 是含市场的标准代码（如 `CN:600519`），所以键里不再单独放市场段。此表只列了核对到的键，不保证完整。

## 动机（推断，待确认）

- 心跳键沿用了设计第 15.5 节的原样命名，其余键按同一风格延伸。
- Redis 实例为本项目专用，没有与其他应用共用的命名冲突。

## 影响

- 没有版本段，缓存载荷结构发生不兼容变更时不能靠切换前缀平滑过渡，需要清理旧键或让读取方兼容两种结构。
- Redis 中只有可重建数据，清空后由 Worker 重新采集，所以这一影响有限。
- 若将来与其他项目共用 Redis 实例，需要补全局前缀。

## 何时重新评估

Redis 实例需要与其他应用共用，或缓存结构出现需要新旧并存的不兼容升级时。
