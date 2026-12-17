# TickRadar

跨市场个人股票监控与资产管理系统。单仓库管理前后端，分别安装、构建和运行；通过 HTTP/OpenAPI 契约通信。

## 工程边界

- `frontend/`：Vue 3 + TypeScript + Vite，按功能模块组织页面、API 和状态。
- `backend/`：FastAPI + SQLAlchemy，统一使用 `src/cross_market` 包路径；API、Worker 独立入口。
- `deploy/`：MySQL 8、Redis 7、迁移服务、API、Worker、Nginx 的 Compose 配置。
- `scripts/`：契约导出等工程工具。

当前提供真实报价观察版：按代码查询 A 股、中国香港市场及美股报价，从查询结果登记证券并加入自选，Worker 独立采集，自选页面读取共享缓存。价格延迟仍标未知，已完成首日部分市场盘中采样，三交易日稳定性与授权尚未通过；手工账本、持仓核算及观察提醒已启用，实时交易风控保持关闭。数据源选择不绑定富途或 OpenD。

## 本地运行

以下命令在仓库根目录执行。前端使用 pnpm，版本由 `frontend/package.json` 的 `packageManager` 字段固定。Windows Git Bash 使用 `backend/.venv/Scripts/python.exe`；其他系统改为 `backend/.venv/bin/python`。

```bash
python -m venv backend/.venv
backend/.venv/Scripts/python.exe -m pip install -c backend/constraints.txt -e "./backend[dev]"
pnpm --dir frontend install --frozen-lockfile

# API：与其他项目隔离使用 18100 端口。
backend/.venv/Scripts/python.exe -m uvicorn cross_market.apps.api.main:app --host 127.0.0.1 --port 18100

# 新终端启动前端，默认端口 15173，/api 请求代理至 18100。
pnpm --dir frontend run dev

# MySQL / Redis 可用时，在独立终端启动 Worker。
backend/.venv/Scripts/python.exe -m cross_market.apps.worker.main
```

后端连接参数使用 `TR_MYSQL_*`、`TR_REDIS_URL` 环境变量。后端不会自动读取仓库 `.env`；本地启动前需设置环境变量，Compose 则通过 `--env-file` 显式加载。数据库和缓存未运行时，系统状态页会显示真实异常；存活检查仍可访问，就绪检查返回 503。

## 容器运行

首次运行可使用下面的入口生成随机数据库密码和访问 Token；已有 `.env` 时会拒绝覆盖，凭据不输出。也可手工复制 `.env.example` 并替换示例值。Token 仅注入后端，不能写入 `VITE_*` 配置。需要已启动的 Docker Linux 引擎。

```bash
# 仅首次生成；已有本地配置时跳过这一行。
python scripts/init_local_env.py
docker compose --env-file .env -f deploy/docker-compose.yml config --quiet
docker compose --env-file .env -f deploy/docker-compose.yml up --build -d
```

访问 `http://127.0.0.1:18180`。仅 Nginx 映射回环地址；API、MySQL、Redis 不映射宿主机端口。迁移成功后才启动 API 和 Worker。数据库使用持久卷；删除持久卷会丢失数据。

## 使用行情观察版

1. 打开 `http://127.0.0.1:18180/market`，输入标准代码（如 `CN:600519`、`HK:00700`、`US:AAPL`）或点击示例查询；公共报价无需 Token。
2. 点击“加入自选”，输入本机 `.env` 中的 `TR_API_TOKEN`。Token 只保存在当前页面内存，刷新页面后需要重新验证。
3. 选择或创建分组，确认交易所和证券类型，再加入自选。名称来自本次真实查询；美股交易所必须手选，供应商已知交易所与选择冲突时拒绝登记。
4. 在行情看板切换市场筛选，或进入“自选股”管理备注、顺序和分组。检查时间、源端时间、采集时间分别展示。

默认 Worker 每轮间隔 30 秒采集最多 50 个去重标的，覆盖持仓、自选与观察规则；满额时最多预留10个规则轮转名额，行情看板和自选页通过鉴权 SSE 接收共享报价，不再定时请求报价接口。超过该总量的自选不保证后台覆盖；单个看板只展示所选分组前 50 个成员。可通过 `TR_QUOTE_REFRESH_INTERVAL_SECONDS`（10–300）和 `TR_QUOTE_MAX_SYMBOLS`（1–50）调整采集范围。API 不启动后台调度。只有所有标的均为本轮新接收且质量有效，才推进采集任务last_success_at；租约占用返回旧缓存记partial，不把持有旧价格当成功采集。

主源为腾讯公开观察源，另有新浪公开候选源作为技术失败时的按标的备用（见下节）；两者均为未授权公开源，delay_status 仍 UNKNOWN。刷新使用 15 秒随机 owner 租约，Worker 发布同时校验实例 owner；共享上游预算每分钟最多 30 个批请求，Redis 不可用时每进程降为 10 批。失败保留旧价格及原采集时间并标记滞后，有效报价缓存超过180秒标记滞后；INVALID/UNAVAILABLE保留原分类。另计算CN/HK源端标记年龄：常规交易时段超过180秒或超前超过5秒降为STALE，观察规则按求值时刻重新复核，不建立穿越基线、不生成事件。午休/常规时段外/休市只展示源端年龄，不因自然变旧新增此降级；美股源端时间的时区尚未确认，不强行归一化或计算源龄。源端年龄是供应商时间标记与检查时刻之差，不等于已核实网络延迟或授权实时行情；delay_status仍UNKNOWN。当前中国香港市场只接入 `HK:0xxxx` 港元柜台。

SSE 使用 `fetch` 流和内存 Token 请求头，连接及重连先发送最新全量快照，再接收报价更新；浏览器离线会取消旧连接并退避重连。连接显示“行情已连接/行情重连中”，切组、离开页面和退出会释放订阅。心跳每 10 秒发送，最长 300 秒轮换连接，每个 API 进程最多 8 条连接；缓存缺失等待 Worker，连接/重连不触发行情采集。Pub/Sub 不保存离线增量，事件 ID 不提供历史重放保证。页面分开展示源端标记年龄与本地采集年龄；SSE指纹排除年龄数字的自然变化，源端状态或质量变化仍会推送。

行情首页新增七所交易日历，区分常规交易、午间休市、常规时段外、休市和日历未知，并展示下一次开市/午后复市、收市、半日市标记及日历版本。常规日历状态与报价质量独立：开市不代表报价实时，延迟继续为 UNKNOWN；观察规则与站内通知已接入，实时止损和实时分钟更新尚未启用；沪深历史15分钟观察已接入，见下节。周末样本和页面闭环通过不代表阶段 0 Go；本轮已取得2026-11-23沪深与中国香港的实际盘中短窗口样本，美股开市、三交易日稳定性、独立备用源的授权与独立上游核实、主备切换演练和展示/缓存授权仍待验收。

日历固定使用已验证的 `exchange-calendars==4.13.3`，当前有效范围为交易所本地日期 `2026-01-01` 至 `2026-12-31`；覆盖外或加载失败返回 UNKNOWN，不按工作日猜测，也不推算下一年。沪深北的 2026 休市公告已逐日核对，显式共享 XSHG；库里的 BSE 别名实际指孟买交易所，本系统不使用该别名。中国香港使用 XHKG；NYSE、NASDAQ、AMEX 使用 XNYS 常规日历，并明确共享依据。午休、美国夏令时、提前收市及年初/年末边界已有回归，集合竞价细分、扩展时段、个股停牌与临时公告自动同步尚未实现。

临时全日闭市可通过 `TR_CALENDAR_CLOSED_DATES` JSON 配置，例如 `{"SSE:2026-12-31":"已核实的临时休市原因"}`，按具体交易所和本地日期生效，最多100项；这是格式示例，不是实际休市公告。配置更新后需重建 API/Worker 容器；系统会从下一次开闭市计算中跳过这些日期。空配置 `{}` 不覆盖日历，不提供临时开市、半日变更或单证券停牌入口。

2026 日历核对依据：[上交所休市公告](https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml)、[深交所休市公告](https://www.szse.cn/disclosure/notice/t20251222_618087.html)、[北交所休市公告](https://www.bse.cn/important_news/200027428.html)、[港交所证券市场假期](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/cc_SEHK_CT_075_2025.pdf)、[NYSE 假期和交易时间](https://nyse.com/trade/hours-calendars)、[Nasdaq 股票假期](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)。交易前仍需核对交易所临时公告；此模块不等同于自动交易或预警授权。

2026-11-23开盘实测（北京时间）：09:53:35–09:55:59双源8轮64次请求，腾讯沪市CN:600519源端年龄3.11–5.63秒、深市CN:002050为2.11–4.63秒，均8/8取得持续推进的源时间；中国香港HK:00700虽8/8返回，源端标记落后901.14–907.25秒，不能用于实时盘中止损。东财每标的仅2/8成功，其余断连，不能冻结为可靠备用。连接器只返回日期级时间且未证明独立上游，不作同步价差或真实延迟证明；US当时休市不计开盘验收。09:57–09:58修复后Worker/SSE实收3轮，HK正确STALE、沪深RECENT且qualityUNKNOWN；真实缓存+MySQL事务回滚验证2条规则1跳过1建基线、事件/Outbox/通知零增。后端720/前端144、探测43通过，资产11/尾盘14回归通过。无需新迁移（仍0008），不启用REALTIME；原始证据位于外层market-probe/artifacts/，正式链路证据为`artifacts/open-session-stack-20261123T015712240Z-4662065c.json`、`open-session-rule-gate.json`、`backend-open-session-tests.xml`和`frontend-open-session-tests.json`。

## 独立备用源与主备降级（观察）

行情源不再在 `QuoteService` 内部写死单一实现：`QuoteSource` 契约把「供应商代码映射、原始记录解析、批量抓取」收拢到同一个适配器，腾讯与新浪各实现一份。仍无 `t_security_provider_mapping` 表，代码映射留在适配器内。

- 主源仍是腾讯；仅当主源请求失败、某个标的缺记录或记录解析失败时，才对该标的降级到新浪，不按源龄或质量「择优」换源。腾讯港股源端已知落后约 15 分钟且会被判 STALE，但这不属于技术失败，不会因此改选源。
- 新浪覆盖沪深 `sh/sz` 六位代码、港股 `HK:0xxxx` 港元柜台与美股纯字母数字代码；北交所（`4/8/92` 开头）和带点划线的美股代码尚未验证覆盖，明确返回不映射，不猜测代码、也不为它们发请求。
- 两源字段布局不同：腾讯 `~` 分隔，新浪逗号分隔（CN 价格/昨收/日期取 `3/2/30+31`，HK 取 `6/3/17+18`，US 取 `1/26/3`）。已逐项对照昨收口径；新浪美股时间字段语义未核验，与腾讯 US 一致只保留原文、不转成行情时点。零价、负价、重复键、字段不足、跨市场布局错位一律拒绝，不编造报价。
- 主源与备用源各申请一次共享预算（每分钟最多 30 个批请求，Redis 故障时每进程 10 批）；没有可降级标的不申请第二次预算、不发请求。降级成功时报价 `source=sina_public`、`fallback_used=true`，前端来源列显示「新浪公开」并标注「备用源」，同时追加固定说明；双源都失败而保留旧价时清除本轮降级标记，不把旧价伪装成本轮降级成功。
- 可通过 `TR_QUOTE_FALLBACK_ENABLED=false` 回到单源行为。降级过程只记录固定事件码 `quote_source_fallback`，不回显供应商原文。

2026-11-25 实拉对照（北京 16:17 前后，A/H 已收市，来源：本地实拉腾讯/新浪公开接口，证据 `artifacts/quote-fallback-live.json`）：CN:600519 两源均为 1474.84、CN:000001 均为 12.40、US:AAPL 均为 354.07、US:MSFT 均为 496.13，五组昨收完全一致；HK:00700 腾讯 334.000、新浪 337.400，相差 3.400 港元，因两源源端时点不同（腾讯港股约落后 15 分钟），不作为价格错误，也不据此切换主源。拦截式重放验证主源失败时降级、主源可用时不请求备用源、预算闸门、无覆盖标的不空转扣费、双源失败清除降级标记。脚本位于外层 `market-probe/scripts/verify_quote_fallback.py`。

⚠️ 两个源都是未经授权的公开候选源，且是否共用上游尚未核实；本批只证明「技术链路可用」，**不构成独立备用源验收通过**，阶段 0B 的独立参考、授权、额度测算与主备切换演练仍未完成，`delay_status` 继续为 UNKNOWN。

## 历史日线 K 线

休市不会阻止查询已有历史数据。进入侧栏“历史K线”或点击报价表中的“历史K线”，也可直接打开 `http://127.0.0.1:18180/market/history?symbol=US:AAPL`；历史页面无需 Token，不依赖最新报价是否成功或交易日历是否开市。

- 支持真实日线蜡烛图及供应商原始成交量，红涨绿跌，可缩放、拖拽、悬停查看精确 OHLCV 字符串。默认120根，可选60/120/250/500/640根；接口范围1至640。
- A股、中国香港市场支持不复权/raw、前复权/qfq、后复权/hfq，具体标的仍以供应商返回为准；美股当前支持raw/qfq，hfq明确返回 `422 ADJUSTMENT_UNSUPPORTED`，不退回不复权冒充后复权。
- 港股复权走专用历史接口；美股先从历史响应的证券元信息核对代码及交易所后缀，再读取对应完整序列。类别股如 `US:BRK.B` 不截断。北交所样本历史覆盖不足或为空时会如实显示，不保证所有标的均有640根历史。
- 首批保守排除交易所本地日期为今天的 Bar，即使当日已收市也不纳入；页面明确实际起止日、请求/返回根数、复权和采集时间。历史数据不套用实时报价180秒过期规则，也不拼接当前报价。
- OHLC使用十进制字符串、日期严格升序，校验高低价范围、非负成交量和响应体大小；附加公司行动字段不当作OHLCV。成交量单位尚未独立核验，不混用不同市场的“股/手”。图上读数及成交量轴默认用万/亿简写；可点“完整数值”查看千分位完整值，悬停保留源端原值；仅显示缩放与舍入，不改变原始数据或计算。
- 本批使用独立60秒进程内缓存，最多32项；同进程请求有并发控制，历史上游预算30次HTTP/分钟（美股身份探测也计数）。单请求6秒、整个历史查询12秒，前端等待15秒；超限/忙碌显示错误，不无限请求或降级伪造。
- `history_complete` 只表示达到请求根数，不保证无缺日、全部上市历史或所有公司行动正确。前复权历史可能因后续公司行动修订。日线长期存储尚未实现；历史链路不启动Worker，不写实时缓存或广播，不落MySQL。日线指标及沪深历史15分钟观察已接入，见下节。

2026-11-22周末实测：`CN:600519`、`HK:00700`、`US:AAPL`及`US:BRK.B`均取得120根截至2026-11-20的日线；A股640根查询和已支持复权口径通过。真实浏览器9项验收、页面错误0，桌面及390px布局通过。证据为 `artifacts/history-validation.json`、`backend-history-tests.xml`、`frontend-history-tests.json`、`history-desktop.png`、`history-mobile.png`。源为腾讯公开历史接口，展示和长期存储许可仍待核实。

## 日线指标观察

打开“历史K线”并查询标的后，默认显示MA均线与MACD副图，图中可切换KDJ/ATR。“显示技术指标”开关立即重新查询，无需再点查询；展开“指标参数”可选择“短周期观察”或“标准参数”，也可调整周期后点击查询生效。参数编辑与计算提交分开；可在“我的指标配置”中保存至MySQL，见下节。输入非法值或MACD快线不小于慢线时不提交计算请求。只看纯K线可关闭开关，或通过`?symbol=US:AAPL&indicators=off`直接打开。

- 短周期观察：MA10、MACD(6,13,5)、KDJ(13,5,5)、ATR14；标准参数：MA20、MACD(12,26,9)、KDJ(9,3,3)、ATR14。
- MA叠加主图，可开关；MACD、KDJ、ATR在独立副图切换，成交量单独成区。悬停显示精确十进制字符串；未成熟值显示“预热不足”，图上不把空值当零。
- 指标最多展示500根，纯历史仍支持640根。接口按参数额外请求预热历史，总量最多640；响应说明源根数、实际裁掉的预热根数与期望预热数。来源不足或上限限制会提示，预热不保证递归指标绝对收敛；不同历史长度可能产生种子差异。
- 使用同一来源、同一复权序列计算后裁剪，指标日期与展示Bar严格对齐。保留原始历史截止日期和采集时间，单独标记计算时间、实际参数、参数SHA-256及`daily-v1`算法版本，不拼接当日或当前报价，不产生买卖信号或自动告警。
- 公式：SMA为窗口均值；EMA用前n项均值作种子，alpha=2/(n+1)；DIF为快慢EMA差，DEA用signal个有效DIF均值初始化，MACD柱为2×(DIF−DEA)。KDJ从完整回看窗口起算，K/D初值50，RSV零分母取50，递归平滑，J=3K−2D且不截断。ATR首根TR=高−低，之后兼顾昨收缺口；前n个TR均值初始化，再按Wilder递推。
- 领域计算使用Decimal精度80，最终输出10位小数、ROUND_HALF_EVEN，不在中间步骤人为截断。相同参数、相同输入和算法版本可复现；供应商指标的初始化或复权历史可能不同，不能只凭同名指标认定完全一致。

2026-11-22用同次真实历史数据，三市场短周期组合与美股标准组合共4组、3,840个输出值与独立pandas rolling/ewm参考逐点核对，绝对误差均≤1e-8。浏览器5项验收及原历史9项、SSE7项回归通过，页面错误0；证据为`artifacts/daily-indicators-reference.json`、`daily-indicators-browser.json`、`backend-indicators-tests.xml`、`frontend-indicators-tests.json`和`indicators-desktop.png`/`indicators-mobile.png`。本批不增加数据库表或Worker任务，配置档案持久化、指标缓存及规则引擎后续实施；历史15分钟指标范围见下节。

## RSI 与 BOLL（可选）

在历史K线的“指标参数”里勾选“同时计算 RSI 与 BOLL”，填写周期和 BOLL 倍数后点击查询。BOLL 三条线叠加在主图，可单独开关；RSI 是副图的第四个标签，带 30/70 参考线。日线和沪深15分钟都支持。参考线只是常见刻度，不是买卖信号。

- 接口：`POST /api/v1/indicators/daily` 与 `/minute` 的请求体新增可选 `extras`：`{rsi_period, boll_period, boll_multiplier}`，周期 2–120，倍数为 0.1–5、最多两位小数的十进制字符串。省略 `extras` 时请求、预取根数和响应与原先完全一致。
- 公式：RSI 取收盘价逐根涨跌，前 n 个涨幅、跌幅的简单均值作种子，之后按 Wilder 递推，`RSI = 100 × 平均涨幅 ÷ (平均涨幅 + 平均跌幅)`，两者都为零时取 50。BOLL 中轨为 n 根收盘价 SMA，标准差用总体口径（除以 n），上下轨为中轨 ± 倍数 × 标准差；下轨可以为负，不截断。精度与舍入同主指标。
- 版本：RSI/BOLL 有独立的算法版本 `daily-extras-v1` / `m15-extras-v1` 和独立的参数摘要。原八项参数、`daily-v1` / `m15-v1` 及其参数摘要不变，所以已保存的指标配置、历史档案和固定默认都不受影响。
- 限制：RSI/BOLL 参数**不随指标配置保存**，刷新页面后需重新勾选；纳入配置档案要改动档案的校验结构，留待后续。RSI 期望预热为 5 倍周期加 1，可能使预取历史多于未勾选时，主指标的递归种子随之有微小差异，响应会给出提示。

2026-11-25验收：后端新增18项（手算值、三组参数对独立 pandas 实现逐点比对、未请求时原行为不变的回归、接口校验），前端新增5项，Ruff/ESLint 通过。真实历史数据四组（CN:600519、HK:00700、US:AAPL 日线各640根，CN:000001 15分钟320根）共8714个值与独立 pandas 实现比对，最大绝对误差 8.3e-11。证据 `artifacts/indicator-extras-reference.json`，脚本在外层 `market-probe/scripts/verify_indicator_extras.py`。已重建并部署本机容器：真实接口核对了未请求时无 `extras`、请求后逐点对齐且主指标参数摘要不变、非法倍数返回422；真实浏览器7项通过、页面与控制台错误0，覆盖默认不请求、仅勾选不发请求、非法参数禁用查询、BOLL读数与响应一致、RSI标签与BOLL开关、15分钟周期及1440/390无横向溢出。证据另有 `artifacts/indicator-extras-browser.json`、`indicator-extras-1440.png`、`indicator-extras-390.png`，脚本 `market-probe/scripts/verify_indicator_extras_browser.cjs`（Playwright 不在默认位置时用 `PLAYWRIGHT_CORE`、`PLAYWRIGHT_CHROMIUM` 指定）。本批没有迁移。

## 沪深历史15分钟与同周期指标

在历史页将“周期”切换为“15分钟”，或直接打开 `http://127.0.0.1:18180/market/history?symbol=CN:600519&period=m15`。默认显示同一批分钟数据计算的MA和MACD，可切换KDJ/ATR，关闭“显示技术指标”可查看纯分钟K线。切周期自动查询一次，超过数量限制时需明确修改根数。

- 当前仅支持沪深CN市场，已实测 `CN:600519`、`CN:000001`；中国香港、美股及北京市场尚未获得有效分钟覆盖，明确返回 `422 MINUTE_MARKET_UNSUPPORTED`，不自动改为日线。
- 默认120根，纯分钟历史接口支持1至320根，分钟指标展示1至250根，含预热总输入最多320根。这是本版合同上限，不表示供应商绝对最大容量；达到请求条数不保证历史连续或全部覆盖。
- 供应商时间字符串按市场推断为 `Asia/Shanghai`，后端使用带时区UTC时间，图轴、悬停与读数明确北京时间。所有序列按完整分钟时间对齐，不把同一天多根Bar合并。
- 时间标签代表区间起点还是终点尚未核验，返回 `VENDOR_BAR_LABEL_UNVERIFIED`；每次呈现只保留时间标签不晚于当前UTC减15分钟的Bar，缓存命中也重做过滤。这不保证Bar最终完成，不提供实时刷新，不补午休、夜间或缺失Bar。
- 该分钟接口无已验证复权参数，标记 `adjustment=vendor_unverified`，不宣称raw/qfq/hfq，页面禁用复权选择；跨除权日的指标可靠性尚待核实。成交量保留源端单位，展示沿用万/亿简写与完整数值切换。
- 分钟指标版本 `m15-v1`，复用已核验的Decimal公式，输出实际参数、参数SHA-256、源根数、预热数量、截止时间和计算时间。按实际Bar跨日连续递推，不按日重置种子；预热不足会提示，不产生买卖信号或告警。
- 固定HTTPS来源、6秒请求/2MiB响应上限、每进程30HTTP/分钟预算、60秒最多32项进程缓存及1秒并发等待；历史和指标均只读，不新增MySQL表、报价缓存发布或Worker任务，数据展示/存储许可仍待核实。

2026-11-22验收：后端443项、前端89项测试通过，Ruff/ESLint/类型检查/构建通过；沪深2组真实分钟数据共1,920个指标输出与独立pandas参考逐点比对，误差均≤1e-8。真实分钟浏览器7项通过、页面错误0，桌面及390px截图核对通过；原有日线9项、日线指标7项与SSE7项回归通过。证据为 `artifacts/minute-indicators-reference.json`、`minute-browser-validation.json`、`backend-minute-tests.xml`、`frontend-minute-tests.json`、`minute-desktop.png`、`minute-mobile.png`；独立验收脚本位于外层 `market-probe/scripts/verify_minute_reference.py`、`verify_minute_browser.cjs`。分钟样本实际截止为北京时间2026-11-20 15:00，不能据此认定盘中时效或美股分钟链路已通过。

## 保存与复用指标配置

进入历史K线页，展开“指标参数”，在“我的指标配置”验证访问Token后管理个人配置。公共历史与指标计算仍可匿名使用。

1. 编辑参数并填写配置名称，点“另存为”，保存完整8项参数、当前周期与复权口径。日线页面保存全市场配置，15分钟页面保存CN配置。
2. 从“已保存配置”选择条目，再点“载入配置”。载入只填入参数；点击查询后才重新计算，图中“实际参数”继续展示当前结果使用的快照。
3. 修改参数或名称后点“覆盖更新”，基于已读取的版本保存。另一页面已更新时返回冲突，保留当前草稿；点“刷新配置”并重新选择后再操作，不自动重试覆盖。
4. 删除需要再次确认名称及版本。配置存MySQL，页面刷新后重新验证Token即可读取；Token仅当前页面内存保存，不存URL或浏览器存储。

配置列表按当前周期、复权和市场兼容性筛选；日线配置不会出现在15分钟列表。不把供应商未核实的分钟复权口径改称raw/qfq/hfq。名称去首尾空白后1至80字，按Unicode NFKC与casefold判同名；同参数不同名称允许保存。返回UUID、版本、算法版本、参数SHA-256及UTC创建/更新时间，更新和删除使用数据库版本条件，失败不会部分写入。

命名配置仍显式保存/载入，固定版本默认与不可变历史已接入，见下节；指标结果缓存、回测及预警规则引用仍待实施。原配置表迁移为`0004`，归档与默认迁移为`0012`。计算请求继续携带完整参数快照，不通过公开接口读取私有配置。共享HTTP与SSE客户端按会话代数校验迟到401，即使新旧登录使用相同Token也不会错误注销新会话；响应体读取期间取消保留取消语义。

2026-11-22验收：真实MySQL接口12项检查通过，覆盖Unicode同名、4并发同名仅1成功、2并发同版本更新仅1成功、旧版本写删冲突、重命名失败原子性、API独立重建后完整配置不变及仅清本轮记录。真实浏览器10项通过、页面错误0，覆盖保存/覆盖/显式载入再查询、刷新重登、外部更新冲突保留草稿、分钟上下文过滤、删除确认、退出清理和桌面/390px布局；证据 `artifacts/indicator-profiles-api.json`、`indicator-profiles-browser.json`、`profiles-desktop.png`、`profiles-mobile.png`，独立验收脚本在外层 `market-probe/scripts/verify_indicator_profiles.cjs`、`verify_profiles_browser.cjs`。

## 固定版本默认与指标历史档案

在历史K线的“我的指标配置”选择配置后，点击“设为此市场默认”；默认按当前实际市场、周期及复权口径隔离，固定到所选历史版本。以后覆盖、改名或删除当前配置都不改变默认参数。点击“载入默认”只填入表单，明确点击查询才计算和更新图表；登录或切市场不会自动应用默认。

- “查看历史版本”分页读取不可变档案，可显式载入旧参数或将旧版本固定为默认；历史选择时禁止直接覆盖当前配置，若要另建当前参数请另存为。载入会校验配置身份、版本、周期、复权、市场和算法。
- `0012`新增`t_indicator_profile_revision`及`t_indicator_profile_default`。升级只归档当时当前版本为BASELINE，不补造已丢失的早期版本；新建与覆盖更新同事务追加CREATED/UPDATED档案，保留完整参数/算法/名称/时间/版本及SHA256，读取校验内容摘要和关键列。
- 默认9个合法上下文预置空指针；PUT设置或POST清除均带expected_revision，清除仍递增修订号，旧页面不因清除后变空而覆盖新选择。并发CAS冲突保留当前表单且提示刷新，不自动重试。默认读取及所有历史接口鉴权，Token只驻内存。
- 删除只移除当前配置，档案与已固定默认继续存在；同名另存为拥有新ID，不接管旧默认。含档案或默认修改事实时拒绝降级，离线迁移拒绝；迁移前0011加密恢复点`artifacts/backups/20261123T122932_100818Z.trbk`在禁网临时MySQL恢复、重导出SHA256一致。

2026-11-23验收：后端1048、前端238及规范类型生产构建通过；真实API含迁移前v3→BASELINE、默认固定、CAS并发、清除ABA、删除保留、同名新ID、并发更新和API重建持久化，精确清理后9上下文恢复原始空指针；真实浏览器6组验证载入不计算/查询才应用、旧版本选择、删除后默认继续可载入、CN/US隔离、退出清理及1440/390无溢出，页面和控制台错误0。合成参数明确标记，不代表交易信号。证据：`artifacts/backend-profile-archive-tests.xml`、`frontend-profile-archive-tests.json`、`profile-archive-api.json`、`profile-archive-browser.json`及`profile-archive-1440.png`/`profile-archive-390.png`；验收脚本位于外层`market-probe/scripts/verify_profile_archive*`。

## 账户、流水与持仓核算

打开 `http://127.0.0.1:18180/portfolio`，验证Token后创建人民币/CNY、港元/HKD或美元/USD账户。每个账户只用一种记账币种，先记录入金，再搜索已登记证券录入实际买卖、分红或费用；不自动读取券商成交，不预置用户持仓。

- 支持入金、出金、买入、卖出、现金分红和独立费用。交易和分红要求证券币种等于账户币种；费用、税费也以账户币种录入，不自动换汇。沪深京与中国香港市场数量填写整数股/份，美股可填写最多8位小数的碎股，不按“手”自动乘数量。
- 金额、数量、价格均用十进制字符串传输，单笔最多16位整数、8位小数；正式MySQL使用`DECIMAL(32,8)`，时间使用UTC和`DATETIME(6)`，页面录入明确北京时间。成交总额和每次移除成本按8位`ROUND_HALF_EVEN`，领域计算精度80。
- 买入成本包含成交额、手续费与税费；卖出按原总成本与数量的比例移除成本，扣费税后的收入减移除成本为已实现盈亏。均价仅展示时舍入，不用舍入后的均价反算成本；全部清仓时剩余成本归零。分红到账净额独立累计，不冲减持仓成本；入出金不是投资收益，独立费用单列。
- 所有流水按发生时间、账户内序号重放，允许补录历史；每个时点均校验现金不能透支、持仓不能超卖，累计数量也受上限约束。账户当前不支持融资或做空；每账户最多10,000条含审计流水，达到后明确拒绝新增。
- 同一事务写入交易事实、关联现金流水与可重建持仓投影。账户级行锁防并发超卖，`request_id`及请求摘要防重复记账；网络结果不确定时先核对账本，保持原表单重试会沿用请求编号，内容不同但编号相同返回409。
- 错误流水通过“作废并重算/冲正”处理，需填写原因并再次确认。原事实保留为已作废，并增加关联冲正与反向现金审计记录；这不是另一笔反向市场成交。作废后重放若破坏后续现金或持仓，整笔拒绝且回滚。含任何财务事实的账户不能物理删除，可重命名或停用。
- 后台采集优先覆盖当前持仓，再补自选，合计最多50个去重标的；清仓标的不再占持仓优先目标。观察估值仅读共享缓存、不在打开页面时触发供应商请求，显示来源、源端原始时间、接收时间、质量和未知延迟。缺价/无效/超过覆盖时单项和不完整总市值、浮盈亏及净资产为`null`，不把缺价视作0；有效旧价会标陈旧观察。
- 页面按账户原币展示现金、成本、累计已实现收益、分红、独立费用与观察浮盈亏；数值用精确千分位、去冗余小数零，买卖流水金额显示实际成交总额。不跨币种相加，也不把累计或浮动盈亏标成“当日盈亏”。内部划转及按实际金额记账的换汇已支持；统一币种观察估值见下节。手工无现金拆股/并股见下节；送股配股等其他公司行为、历史汇兑损益和日度净值快照尚未实现。

2026-11-22验收：完整后端538项、前端114项及规范/类型/构建通过；独立Fraction有理数参考8组（含2,000随机操作）逐步核对零差异，4类无效领域输入拒绝。真实MySQL13项检查通过，覆盖手算、幂等/并发卖出、冲正原子性、API重建账本一致、无自选持仓的后台估值及清理。真实资产浏览器11项、指标配置10项、SSE7项回归通过，页面错误0，桌面与390px布局核对通过。本批迁移`0005`，迁移前0004加密恢复点为`artifacts/backups/20261122T130355_078640Z.trbk`。证据：`artifacts/backend-portfolio-tests.xml`、`frontend-portfolio-tests.json`、`portfolio-domain-reference.json`、`portfolio-api.json`、`portfolio-browser.json`及`portfolio-desktop.png`/`portfolio-mobile.png`；独立验收脚本保留在外层`market-probe/scripts/verify_portfolio*`。

## 无现金拆股与并股

在资产组合的账户账本中将流水类型选择为“拆并股”，选择证券，填写实际生效的北京时间、新股数、旧股数和事实来源备注。`新股数 / 旧股数`是持仓乘数，例如4 / 1将100股变为400股，1 / 10将100股变为10股；仅记录已核对的手工事实，不自动抓取公告或更改证券价格。

- 比例两端均为1至999999999的整数字符串且不能相等；数量、价格、金额、费、税全部为零，来源备注必填。服务端冻结市场最小数量单位，沪深京和中国香港为1股，美股为0.00000001股，不依赖未来元数据重解释。
- 按发生时有效持仓做精确整数商余数运算，保持总成本、现金、累计收益和内外资金流不变，均价由新数量重算。产生不可表示零股、数量越界或均价越界时整笔拒绝；不静默舍入、丢弃股份或虚构现金补偿，不处理有现金补偿的公司行为。
- 公司行为及冲正不增加现金表记录。普通冲正确认保留比例审计，按纠正后的事实重放；若仍能满足全部历史约束，后续卖出成本与已实现盈亏随之重算；超卖、透支、空仓拆并或精度不成立则拒绝并回滚。
- 双时间历史查询纳入冻结比例，固定知悉窗口不受后续冲正污染；观察快照的账本前缀摘要包括比例和精度，旧JSON不改写。新增空比例字段不改变旧普通流水的请求摘要或旧快照前缀，升级后原UUID重试保持有效。
- 迁移`0011`新增三个可空列；含拆并股或其冲正事实时拒绝降级丢弃比例，离线降级也拒绝。迁移前加密备份`artifacts/backups/20261123T072627_320441Z.trbk`已在无网络、无宿主端口的临时MySQL中恢复并验证重导出摘要一致。

其他公司行为、零股现金补偿、自动公司行为核验及正式日终核算仍待实施。公司行为不调整供应商报价，异步缓存价与股份生效时点可能不一致，当前估值仍只供观察。本批完整后端990/前端197测试、独立Fraction数量72660例与12组回放、真实MySQL/API7组、浏览器3组及原账本11/SSE7回归通过。证据为`artifacts/backend-splits-tests.xml`、`frontend-splits-tests.json`、`split-reference.json`、`splits-api.json`、`splits-browser.json`与`splits-browser-1440.png`/`splits-browser-390.png`；独立参考和真实链路脚本位于外层`market-probe/scripts/verify_split_reference.py`、`verify_splits.cjs`。

## 内部划转与实际金额换汇

在资产组合页选择“内部划转与换汇”，明确选择两个启用账户，按实际发生的北京时间填写本金、到账金额和源币手续费，核对两端预览后确认提交。此操作只记录已发生资金移动，不向银行或券商发起转账或兑换。

- 同币种两端本金必须相等；跨币种填写实际两端金额，冻结`目标到账/源端本金`计算的12位HALF_EVEN汇率，费外计。没有市场汇率请求或自动换汇，不用展示汇率反推事实金额；极小比率显示“小于显示精度”。
- 源现金扣本金加源币手续费，目标现金增加实收；内部本金计入`internal_net_flow`，不改`external_net_flow`；源费计独立费用，不伪装为买卖收益。账户仍按原币展示，不能跨币直接相加。
- 两账户按ID排序锁定，双端流水、关联现金与重建持仓投影同事务提交。幂等UUID及内容摘要防重复；缺失幂等键不做间隙加锁查找，唯一冲突后读取赢家。每个历史时点均不允许透支。
- 划转明细冻结创建时账户名、币种、两端金额和实际比率，并关联两端`TRANSFER_OUT/TRANSFER_IN`流水。普通流水入口拒绝单边冲正，需在划转历史填写原因、确认整体作废；双端原事实保留，新增两条冲正审计，重放若导致目标账户后续余额不足则整笔拒绝。相同整体冲正请求重试返回原结果。
- 迁移`0008`增加`t_portfolio_transfer`及流水`transfer_id`，原六种普通录入保持不变，未引入汇率估值、统一基准币种、汇兑损益或日度资产快照。

2026-11-23验收：后端688/前端139测试及规范/类型/构建通过。独立Fraction参考1205组汇率、1200组双边重放共15610检查通过；真实API7项（含重建持久化与精确清理）、浏览器6项及桌面1440/手机390通过。真实MySQL5组并发覆盖不相交账户、同源双花、同请求去重、相同整体冲正、全局编号内容冲突；合成记录均按已知ID清理。原资产11、尾盘配置14、SSE7回归；迁移前0007加密恢复点`20261123T010003_267928Z.trbk`认证通过。证据位于`artifacts/backend-transfers-tests.xml`、`frontend-transfers-tests.json`、`transfers-domain-reference.json`、`transfers-api.json`、`transfers-browser.json`、`transfers-mysql-concurrency.json`及`transfers-1440.png`/`transfers-390.png`。

## 统一币种观察估值与日参考汇率

资产组合页选择“统一估值”，默认CNY，可切换HKD/USD。汇总所有账户（包括停用账户），同时保留原币现金、持仓市值、净资产与折算金额。没有账户时显示零；有未覆盖资产时总额显示“未覆盖”，已知小计单独展示，不把缺价或缺汇率计为零。

- `GET /api/v1/portfolio/valuation?base_currency=CNY`只读取同一数据库事务内的账本及一次共享报价缓存快照，组合去重后最多50个证券；有效陈旧报价仅供观察并保留质量警告。MySQL使用REPEATABLE READ，在两账户读取之间提交划转时仍保持一致快照。
- “获取最新日参考汇率”显式调用鉴权`POST /api/v1/portfolio/fx/refresh`，固定使用Frankfurter v1的ECB日参考汇率，EUR底层同时取CNY/HKD/USD。来源为`https://api.frankfurter.dev/v1/latest?base=EUR&symbols=CNY,HKD,USD`；v1已弃用但官方承诺继续提供，不能用于实时交易。来源日期超过7个UTC自然日后不再用于跨币折算；同币种恒等折算不依赖外部汇率，空外币账户也不阻断完整性。
- 查看估值、`GET /portfolio/fx/latest`和`GET /portfolio/fx/history`均不请求外部来源。刷新使用当前单API进程的互斥锁及60秒尝试冷却，6秒来源总时限、2秒连接时限，禁止重定向、最多16KiB严格JSON；失败保留历史批次与原币账本。
- 迁移`0009`增加`t_fx_rate_batch`：日参考日期、EUR原始小数字符串、抓取UTC微秒、来源、原文及SHA256均保留。相同日期数值去重并保留首次抓取时间，同日更正版追加；最新按参考日期/抓取时间排序，页面金额绑定实际使用批次。
- 金额用原始EUR比值、80位Decimal上下文直接折算，最后八位HALF_EVEN；12位汇率仅供展示。逐账户现金与已知市值分别舍入后加总，净资产与展示分项一致。当前折算不改历史入出金、交易或实际金额换汇事实，不生成当日盈亏、历史汇兑损益或正式日快照。

2026-11-23验收：后端768/前端153测试及规范/类型/生产构建通过；独立Fraction整数商余数参考验证汇率54179项、金额54179项，共108358项通过。真实日参考批次参考日2026-11-20，三基准现金折算、鉴权/冷却、API重建持久化与原币账本不变通过；页面3组、1440/390布局及退出清空通过，页面/控制台错误0。隔离MySQL8组覆盖并发去重/同日修订/抓取排序/旧日期/回滚/取消/JSON与原文，另两组证实划转期间读取一致；合成数据已清理，仅保留真实参考批次。原资产11项、SSE7项回归通过。迁移前0008加密恢复点`20261123T023739_782168Z.trbk`已认证；证据：`artifacts/backend-consolidated-tests.xml`、`frontend-consolidated-tests.json`、`fx-domain-reference.json`、`fx-mysql-concurrency.json`、`consolidated-mysql-snapshot.json`、`consolidated-api.json`、`consolidated-browser.json`与`consolidated-1440.png`/`consolidated-390.png`。验证代码位于外层`market-probe/scripts/verify_fx*`及`verify_consolidated*`。

## 当前观察快照与历史资金流参考

资产组合页选择“观察快照”，选择CNY/HKD/USD、填写可选备注，点击“生成当前观察快照”并确认。服务端按当前时间冻结全账户估值、原币明细、异步报价质量及日参考汇率；不接受历史时点，不会用当前报价回填历史。此功能不是每日收市快照或正式收益曲线。

- 鉴权`POST /api/v1/portfolio/snapshots`接收`request_id`、`base_currency`和最多300字备注；相同UUID和载荷返回原结果，不重新估值。页面在不确定提交后冻结载荷，重试沿用UUID；修改内容必须另用请求编号。
- `GET /api/v1/portfolio/snapshots?base_currency=CNY&page=1&page_size=20`和`GET /api/v1/portfolio/snapshots/{id}`只读冻结档案，不请求报价或重新换算。迁移`0010`增加`t_asset_observation_snapshot`，保存完整JSON、SHA256、UTC微秒、请求摘要及账本前缀摘要；读取会核对内容与关键列，异常返回503。
- 同基准币种区间观察差额为`本次NAV－上次NAV－区间外部净资金流`。只把有效入金/出金计为外部流，内部划转、买卖、分红和费用不冒充外部流。首次无差额；任一估值缺覆盖、前期账本被补录/冲正、历史资金流缺适用FX时，差额为null并标明原因。历史快照始终不改写；补录后的新快照成为下一次比较的新基线。
- 外币外部流逐笔按发生UTC日及之前7个自然日内最近的归档参考率折算，每笔八位HALF_EVEN后求和；同币种用恒等1。引用的批次和折算值随快照冻结，不用未来参考日补历史。日参考可能在资金流发生后发布或补归档，不能称实际成交汇率或当时已知率。极小负数舍入为零时规范显示正零。
- “历史日参考汇率归档”显式调用`POST /api/v1/portfolio/fx/reference`，body为`{"reference_date":"YYYY-MM-DD"}`，允许1999-01-04至当前UTC日。固定来源Frankfurter v1历史端点，保留请求日、实际参考日及来源URL；周末可回退但最多7日。与最新刷新共享60秒尝试冷却；失败保留旧档案，归档成功也不会回写旧快照。
- MySQL快照创建使用事务结束才释放的命名锁，随后建立一致读视图，保证同请求不重复、并发请求不分叉；账本写入不依赖该快照锁。异常或取消回滚，锁释放失败会使连接失效，避免带锁归还连接池。

2026-11-23验收：完整后端823/前端163项、Ruff/ESLint/类型/生产构建通过。独立Fraction整数参考124场景、1623笔资金流、九币种对通过；隔离MySQL8组覆盖并发幂等、单链、冲突、只读、回滚、取消、锁恢复和补录后旧内容不变。真实HTTP四组、只读浏览器一组与真实写入浏览器四组通过：五次冻结、入金不计收益、费用差额、补录阻断、二次确认和2026-11-19历史参考归档；API重建后完整JSON、摘要和原币账本一致，页面错误0，1440/390布局通过。原账本11项/SSE7项回归通过；仅清理本轮合成账户和快照，保留真实参考汇率批次。迁移前0009加密恢复点`20261123T033026_041230Z.trbk`已认证。证据：`artifacts/backend-observation-tests.xml`、`frontend-observation-tests.json`、`observation-domain-reference.json`、`observation-mysql-concurrency.json`、`observation-snapshots-api.json`、`observation-snapshots-browser.json`、`observation-snapshots-write-browser.json`与`observation-snapshots-1440.png`/`observation-snapshots-390.png`；验证脚本在外层`market-probe/scripts/verify_observation*`。

正式跨市场日终快照仍需目标日最终收市价、逐市场会话与沿用价格口径、历史账本重放/纠错版本、公司行为及相应历史存储许可；本批不启动自动日终调度。

## 双时间原币历史账本

资产组合页选择“历史账本”，选择账户（包括停用账户）、北京时间业务截止与历史视图，点击“查询历史账本”。此查询只重放原币现金、持仓数量和成本，不请求历史或当前市场价，不计算历史NAV；账户名、证券名和启停状态明确采用当前资料。

- 鉴权只读`POST /api/v1/portfolio/accounts/{account_id}/as-of`接收`cutoff`、`view`和可选`known_at`，所有输入时点必须带时区且不在未来；知悉截止不得早于业务截止。无新迁移，数据库仍为`0010`。
- `RECORDED`默认知悉截止等于业务截止，只纳入当时已录入的原始业务；可另设知悉截止，查询“对同一业务截止，在另一知悉时点已掌握什么”。业务日期早但录入更晚的补录不会混入原窗口。已有流水后来变为REVERSED时，仍按冲正的发生和录入时点恢复此前有效状态，不直接沿用当前status抹去历史。
- `RESTATED`按当前已知的最新补录与纠错重述业务截止前账本；不接受`known_at`，响应明确返回本次查询的实际知悉时间。冲正只撤销原事实，不作为另一笔相反市场成交重放；缺失或冲突的审计关联、历史透支或超卖均拒绝生成，返回明确业务错误。
- 重放沿用80位Decimal、八位HALF_EVEN和移动平均成本，显示纳入记录、纠错排除、晚录排除数量及SHA256审计摘要。未进入知悉窗口的后续冲正不改变旧窗口事实摘要。查询不改流水、现金流水、账户版本或持仓投影，也不回写观察快照。
- 页面时间输入固定解释为北京时间，业务/知悉/核对三时点分别展示；变更账户、时点或视图会清除旧结果并使迟到请求失效。退出访问会清除私密查询条件和结果。

2026-11-23验收：完整后端830/前端175项与Ruff/ESLint/类型/生产构建通过；独立Fraction参考250场景、2000时间窗口查询和26158条纳入事实检查通过，输入未修改。真实MySQL顺序录入、晚补录、冲正及指定知悉窗口的7次查询均通过，查询前后四张账本表摘要一致；API重建后3次查询、审计摘要及原币账本保持一致。真实浏览器北京时间含秒输入、最新纠错结果、1440/390布局、退出清空与无新增行情请求通过，页面错误0。证据：`artifacts/backend-asof-tests.xml`、`frontend-asof-tests.json`、`asof-domain-reference.json`、`asof-api.json`、`asof-browser.json`和`asof-1440.png`/`asof-390.png`；独立脚本位于外层`market-probe/scripts/verify_asof*`。

## 逐证券日终预检

在资产组合页选择“日终预检”，输入证券代码和日期后显式查询。A 股及中国香港证券可推断交易所；美股需指定交易所，此选择仅用于查会话，不代表已独立核实上市身份。结果分别显示请求日期、实际会话、未复权收盘条目、来源查询时间与核对时间。

- `GET /api/v1/market-calendar/session?exchange=SSE&session_date=2026-11-22` 查询指定日期会话。交易日使用该日会话；休市只沿用已验证覆盖内最近的前一会话，并标注日期。覆盖外或无可用前会话返回 `UNKNOWN`；收市判断使用实际收市时刻，计入提前收市和夏令时。
- `GET /api/v1/market/history` 支持可选 `end=YYYY-MM-DD`，包含该日，省略时保持交易所当地昨天的旧口径。响应返回 `requested_end`、`effective_end`；当地今天或未来日期拒绝，来源返回晚于截止日的 Bar 也拒绝。
- 鉴权只读 `POST /api/v1/portfolio/close-preview` 按 `{symbol, exchange?, valuation_date}` 查询。未收市返回 `WAITING_CLOSE`；当地当日已收市但历史服务不开放当日日线时返回 `HISTORY_DATE_UNAVAILABLE`。只有实际会话日期精确匹配且未复权的条目才返回 `CLOSE_OBSERVED`；缺价不替换为任意旧价或当前报价。
- `formal_snapshot_ready` 固定为 `false`：预检不写账本或快照，不保存价格到业务库，不生成投资组合净值。美股上市身份、价格最终性、长期存储许可和公司行为仍需核实。

2026-11-23 验收：后端 953 项、前端 194 项通过；真实接口 7 组、浏览器 4 组通过，覆盖沪市、中国香港与美股历史样本、休市沿用、盘中门禁、覆盖外及纽约提前收市。接口和页面验收前后数据库表摘要一致；1440px/390px 无页面溢出，页面及控制台错误为 0。原历史页 9 项、行情推送 7 项回归通过；无迁移，数据库仍为 `0010`。证据：`artifacts/close-preview-api.json`、`close-preview-browser.json`、`close-preview-1440.png`、`close-preview-390.png`、`backend-close-preview-tests.xml`、`frontend-close-preview-tests.json`、`history-close-preview-regression.json`。

## 组合历史日终预检

资产组合页新增“组合预检”：填写北京时间业务截止、RECORDED／RESTATED视图、可选知悉截止及基准币，显式查询全账户历史原币事实与证券收盘条目覆盖。鉴权只读`POST /api/v1/portfolio/close-readiness`，不计算历史NAV、不生成或保存日终价格和快照。

- 所有账户使用同一UTC业务截止；仅纳入知悉截止前已录入的账户，停用账户仍在范围内。RECORDED默认知悉截止等于业务截止，RESTATED使用查询开始时的当前知悉范围；账户/证券名称、交易所与启停资料采用当前元数据。
- MySQL同一REPEATABLE READ事务读取账户、原始流水及FX档案，双端划转不会被单边读入。原币现金、成本、数量及审计摘要来自双时间重放；某账户账本错误时明确标为LEDGER_INVALID，金额null并阻断完整覆盖，其他账户仍可核对。
- 去重证券的目标日期为UTC业务截止换算到该市场当地日期。目标会话实际收市晚于业务截止时返回WAITING_CLOSE，即使现在已收市也不取穿越时点的价格；休市沿用只采用日历指定前会话。历史价格始终按当前来源查询，RECORDED并不表示价格在当时已知。
- 跨币非零敞口只检查业务截止UTC日及此前7日内、知悉截止前已归档的有效参考FX，不刷新来源或折算金额；同币/零敞口无需批次。基准币在本功能中仅用于判断FX覆盖。
- 每次最多100账户、20000条含审计事实、10个去重证券；前两项超限明确拒绝，证券超限或18秒来源总预算未完成的项目逐项标为未覆盖。沿用现有历史来源互斥/缓存/预算，不增加后台任务。
- DATA_OBSERVED只代表本次数据观察覆盖；来源最终性、历史存储许可、公司行为完整性、正式日终核算四项仍列为阻塞，`formal_snapshot_ready`恒为false。页面编辑清旧结果、退出清空、迟到请求不回填；金融金额字符串显示，不将未覆盖当0。

真实API四组、逐证券API七组与MySQL三组一致性验证通过，查询前后数据库摘要不变，合成账户已按已知ID清理。2026-11-23 19:50补齐真实浏览器六组验收：RESTATED/RECORDED/自定义知悉/今日阻塞四次明确查询载荷正确，原币金额精确显示、编辑清旧结果、退出清空且不持久化Token，页面/控制台错误0，1440px/390px无全局溢出；查询数据库摘要不变并清理本次合成数据。来源和组合口径默认折叠、原文可展开，正式阻塞与覆盖状态保持常显，避免重复说明拉长手机页面。完整后端1020项、前端222项及类型/规范/生产构建通过；新增固定知悉窗口晚冲正摘要稳定、断裂审计拒绝和部分超时保留已完成结果三条回归。证据：`artifacts/backend-portfolio-close-tests.xml`、`frontend-portfolio-close-tests.json`、`portfolio-close-api.json`、`portfolio-close-mysql.json`、`portfolio-close-browser.json`与`portfolio-close-1440.png`/`portfolio-close-390.png`；验证脚本在外层`market-probe/scripts/verify_portfolio_close*`。无新迁移，数据库仍为0011。

## 观察预警与站内通知

打开 `http://127.0.0.1:18180/alerts`，验证Token后在“预警规则”新建规则、搜索证券，明确填写触发阈值、重置阈值和冷却秒数。默认停用，勾选“启用规则”后由Worker评估；支持价格上穿/下穿、日涨跌幅高于/低于，以及绑定账户的持仓盈亏率高于/低于（见下节）共六种规则，暂无指标交叉、窗口波动或组合回撤规则；交易日尾盘提醒由独立配置与任务执行。

- `OBSERVATION`允许有效观察快照：身份/币种匹配、价格有限正数、接收时间不在未来且不超过180秒、质量为UNKNOWN或MARKET_CLOSED。来源实际延迟和源端时间语义仍未经验证，不适合作实时止损；`REALTIME`可以保存停用规则，但启用固定拒绝`REALTIME_NOT_VERIFIED`，没有开关绕过。
- 价格穿越首个有效样本只建基线，随后从阈值另一侧跨到阈值或外侧触发一次；首次就在阈值外侧不补造穿越。日涨跌幅按真实价格/昨收重新计算，首次满足水平条件可触发，不按交易日自动复位。
- 触发后进入TRIGGERED，只有到重置区或人工重置才回到ARMED；重置不清冷却。冷却期间的价格穿越只更新基线，不等冷却结束补发。无效/缺失样本或超过180秒接收断档会打断穿越基线，恢复第一笔不补触发。源端内容重复或接收时间未前进跳过。
- 规则、状态和事件保存在MySQL。每次修改/重置/删除携当前版本，冲突保留页面草稿，需刷新并重选；删除是软归档，旧触发事件保留完整规则及报价快照。事件按触发轮次唯一，复位后同内容可成为新一轮；事件和Outbox与状态在同一事务写入。
- “只读试算”使用已保存规则和共享缓存，展示模拟前后状态；不更新规则状态、不写事件或通知、不请求供应商。未保存草稿不会参与试算。
- 最多200条未归档规则；评估默认5秒扫描，缓存快照每批50标的。供应商采集每轮最多50，饱和时最多预留10个规则轮转名额，含主目标被截断的规则标的；轮转可能造成数据断档，不保证完整穿越捕获。关闭`TR_ALERT_OBSERVATION_ENABLED`停止评估；间隔配置为`TR_ALERT_SCAN_INTERVAL_SECONDS`与`TR_NOTIFICATION_DISPATCH_INTERVAL_SECONDS`。
- `IN_APP`站内通道默认且必配，外部渠道见下节。Worker默认2秒投递事务Outbox，失败退避最多5次后DEAD，保存每次投递尝试；手动重试增加5次额度并保留历史。收件箱与事件/Outbox有唯一约束，崩溃或并发重试不重复入箱，已投递不能重试。Worker事务进入及提交前核对实例owner，失锁或取消回滚。
- “通知投递测试”是独立投递测试，明确不代表行情触发；同请求UUID重试不重复创建。页面可刷新收件箱、单条或全部已读、按状态与渠道筛选投递记录、查看投递尝试及渠道配置状态。外部渠道凭据只在服务端配置，当前未配置真实凭据，也不执行自动交易。

2026-11-22验收：后端593项、前端124项及规范/类型/构建通过；独立状态机参考32场景、20,228步零差异。真实MySQL/API11项通过，包含并发版本冲突、只读试算、真实缓存触发、事件/投递/入箱一一对应、测试UUID幂等、已读与重建持久化、仅清合成记录；真实MySQL额外验证连续5次失败保存点回滚、DEAD手动恢复第6次仅入箱一次。真实预警浏览器8项通过、页面错误0，桌面及390px布局核对；初次截图暴露与概览alert-panel样式冲突，已改专用类并增加标题/表格实际宽度断言后复验。原资产11项、SSE7项回归通过。迁移`0006`，迁移前0005加密备份为`artifacts/backups/20261122T144021_006980Z.trbk`。证据：`artifacts/backend-alerts-tests.xml`、`frontend-alerts-tests.json`、`alert-domain-reference.json`、`alerts-api.json`、`alerts-browser.json`、`notification-recovery-validation.json`及`alerts-desktop.png`/`alerts-mobile.png`；独立验收脚本仍在外层`market-probe/scripts/`。

## 持仓盈亏观察规则（止盈/止损观察）

在预警规则中把规则类型选为“持仓盈亏率高于（止盈观察）”或“持仓盈亏率低于（止损观察）”，再选择持仓账户并填写百分比阈值，例如触发 `-5`、重置 `-3` 表示浮亏达到 5% 时提醒一次，回升到浮亏 3% 以内后才重新待命。仍是观察提醒，不是实时止损，也不会下单。

- 持仓盈亏率 =（观察价 × 持仓数量 − 持仓总成本）÷ 持仓总成本 × 100，精度 80、八位 `ROUND_HALF_EVEN`；直接用总成本计算，不用舍入后的均价反推。数量和成本取该账户当前账本投影，买入费税已计入成本，分红和已实现盈亏不计入。
- 规则必须绑定一个账户，且账户记账币种与证券币种一致，否则返回 `422 ALERT_ACCOUNT_CURRENCY_MISMATCH`；价格类和涨跌幅类规则不能带账户。创建时不要求已有持仓。
- 账户内没有该证券持仓（未买入或已清仓）时规则跳过并打断基线，不触发、不沿用旧成本；重新买入后按新成本重新评估。补录、冲正或拆并股改变数量或成本后，即使报价没变也会作为新样本重新评估。
- 条件首次满足即可触发，之后须进入重置区才再次待命；冷却、报价质量门禁（接收不超过 180 秒、常规时段源端超龄拒绝等）与其他观察规则相同。`REALTIME` 模式同样不能启用。
- 触发事件除规则和报价快照外，另存当时的持仓数量、总成本和均价；只读试算也返回这份摘要。普通规则的事件该列为数据库空值。
- 被规则引用的账户不能删除（含已归档规则，以保留事件追溯），返回 `409 ACCOUNT_REFERENCED`；可改为停用。
- 迁移 `0013` 为 `t_alert_rule` 增加可空的 `account_id`（外键、索引），为 `t_alert_log` 增加可空的 `position`；存在持仓盈亏规则或其触发事实时拒绝降级，离线降级也拒绝。

2026-11-24验收：后端1061、前端241项测试及Ruff/ESLint/类型检查/生产构建通过。迁移前0012加密恢复点`artifacts/backups/20261124T010013_265418Z.trbk`已在禁网临时MySQL恢复并验证重导出摘要一致。真实API+MySQL+自然运行的Worker六组通过：币种不一致与缺账户被拒、真实外键下被引用空账户删除返回409、Worker触发一次且事件盈亏率与按事件报价独立复算一致、持续满足不重复触发且站内通知恰好一条、试算返回持仓摘要且不写入、无持仓规则被跳过；合成数据按已知ID清理后各表行数与验收前一致。合成规则阈值为-99%，只用于验证链路，不代表交易信号；验收时美股休市，用的是休市观察价。持仓规则UI在下一批真实预警页浏览器回归中作只读检查，不提交规则数据。证据：`artifacts/position-alerts-api.json`；脚本位于外层`market-probe/scripts/verify_position_alerts.py`。

## 外部通知渠道（可选）

通知模块在站内 `IN_APP` 之外提供飞书自定义机器人（`FEISHU`）、Bark（`BARK`）、Telegram Bot（`TELEGRAM`）与 SMTP 邮件（`EMAIL`）四个适配器；不引入 Apprise，也不改变预警规则与状态机。四者均在「系统设置」页面配置与启停，凭据以 AES-GCM 密文存入 `t_system_setting`，密钥文件由 API 与 Worker 通过共享 Docker 卷访问，不写入日志、异常、接口响应或前端配置；`GET /api/v1/notifications/channels` 只返回渠道名和是否已配置。保存时校验地址与凭据格式，Worker 每轮自动加载最新配置，无需重启。

- 迁移 `0014` 把 `t_alert_outbox` 的唯一约束从 `event_id` 改为 `(event_id, channel)`，同一事件每个渠道各一条记录；MySQL 在线先建新唯一约束再删旧索引，SQLite 走批处理迁移。存在外部渠道行时拒绝降级，离线升降级均拒绝。
- `IN_APP` 记录首次投递（`attempts == 0`）且当时配置了外部渠道时，才按该时点的渠道集合派生外部记录；后续增删渠道不追溯补发历史事件。每渠道独立事务、独立退避、5 次失败转 DEAD、手动续试与窗口过期 EXPIRED 门禁；外部发送不可回滚，发送成功后事务若未提交会重发，因此外部渠道是“至少一次”语义，可能重复。
- Worker 新增第 5 个任务 `notification_channel_dispatcher`，每轮每个外部渠道最多取一条到期记录；未配置任何外部渠道时不注册该任务，健康页把它标为 `disabled`。发送超时固定 4 秒（连接 2 秒），响应体最多读取 64 KiB，失败只落固定错误码，不回显凭据。
- 飞书 Webhook 限定官方 HTTPS 域名，启用签名校验时按时间戳和密钥生成签名；Bark 设备密钥与服务端地址分离；Telegram 的 Bot Token 只进请求 URL，可选 HTTP(S) 代理。三者均校验上游成功标记，不把任意 2xx 当成功。

当前本地 `.env` 未配置任何真实凭据，`/channels` 返回 `IN_APP` 已配置、三个外部渠道未配置，健康页第 5 个任务为 `disabled`。代码与链路已用 `httpx.MockTransport` 全量拦截外部 HTTP 验收，未向真实外部服务发送过任何通知；真实外网发送、送达率与长期稳定性仍待用户配置凭据后验证。阶段 1 的“至少一个外部通知渠道”按设计本意仍以真实可用为准，不能把适配器就绪算作完成。

2026-11-24验收：完整后端1104项、前端241项测试通过（本机 pnpm 链接受 Windows junction 限制，前端测试/类型/规范/构建改在 `frontend-build` 容器内执行）；新增外部渠道专项39项和`0014`迁移专项4项。迁移前`0013`加密恢复点在禁网临时MySQL恢复并核对重导出摘要一致；真实MySQL由`0013`在线升级到`0014`后，`(event_id, channel)`唯一索引、首次派生、生产路径“配置变化不追溯补发”、成功发送、失败固定错误码、过期不发送、五次失败DEAD与人工续试共9组检查通过，所有外部HTTP均被MockTransport拦截，凭据不入库，结束时比对了三张受影响表的状态摘要。部署后`/health/ready`为healthy、未知渠道422、匿名401；11个后端模块与运行容器哈希一致。真实预警页浏览器9项通过、页面错误0，其中 `position_rule_ui` 只读检查持仓盈亏规则显示账户选择与百分比口径、切回价格规则后隐藏账户字段且不写入。验收后业务表为空、`t_fx_rate_batch=2`、9个默认上下文保持原始空指针。证据：`artifacts/notification-channels-api.json`、`frontend-final-tests.json`、`backend-final-tests.xml`、`backend-channels-full.xml`、`alerts-browser.json`；脚本位于外层`market-probe/scripts/verify_notification_channels.py`、`verify_alerts_browser.cjs`。

## 交易日尾盘提醒

在预警中心选择“交易日尾盘提醒”，配置上海、深圳或北京证券交易所，填写北京时间14:00至14:59内的1至8个不重复时点、提醒内容及30至600秒宽限。默认填入14:30、14:40、14:50且停用；保存后须显式勾选启用。定时提醒不依赖行情快照，不代表价格或策略条件已满足。

- 日历必须确认当天为交易日，覆盖、交易所、日期与常规交易时段均匹配；未知、超出覆盖或临时闭市时不发送。当前日历验证范围仅2026年，不能自动推算2027年。
- 仅当天执行，窗口为`[计划时刻, min(计划时刻+宽限, 当日收盘))`；恢复仍在窗口内可补发，超期记录MISSED，新启用或修改时已经过去的时点不追溯。停用期间不创建记录，也不补历史日期。
- 每个配置、交易日、时点唯一，编辑版本或重启不重复产生同一时点记录；执行记录保留配置版本和完整日历快照，软删除配置保留历史。最多50个未归档配置，每个配置最多8个时点。
- `ENQUEUED`仅表示已入Outbox，最终投递结果从“站内通知与投递”核对。定时通知携失效时刻，超过窗口转EXPIRED并记录未投递原因，不进入收件箱、不允许人工续试；普通观察通知的重试不受此限制。
- 今日预览仅读服务端当日判断，不接受客户端时间、不写执行记录或通知。管理接口全部鉴权，更新和删除带版本，409冲突保留表单草稿。
- Worker独立运行`schedule_reminder`，不依赖行情观察开关；`TR_SCHEDULE_REMINDERS_ENABLED`控制扫描，`TR_SCHEDULE_SCAN_INTERVAL_SECONDS`默认5秒。开启扫描不自动创建或启用配置，API不注册定时调度。

2026-11-23验收：后端660项、前端133项、规范/类型检查与构建通过（后端仅测试客户端依赖弃用警告1条）。独立领域时序6046例零差异；真实MySQL合成时钟7组均回滚，验证窗口内入队/同slot跨版本防重/边界错过/新启用不追溯/迟到投递EXPIRED/周末假日与覆盖外跳过。另用真实MySQL两个事务验证先建立旧快照、后等待行锁仍只一条执行记录与Outbox；本轮记录清理。真实时钟页面14项、桌面1440/手机390布局通过；API独立重建停用配置完整保留；资产11项、SSE7项回归通过。迁移`0007`，迁移前加密恢复点`20261123T002759_819381Z.trbk`认证通过。证据：`artifacts/backend-schedules-tests.xml`、`frontend-schedules-tests.json`、`schedule-domain-reference.json`、`schedules-mysql.json`、`schedule-concurrency.json`、`schedules-browser.json`、`schedule-persistence.json`与`schedules-1440.png`/`schedules-390.png`。合成时钟只用于领域/数据库验证，未修改服务端系统时钟，未预置启用用户计划；下午真实到点证据见下段。

2026-11-23真实到点补验：13:41:44创建本轮唯一SSE QA计划，14:00计划由自然运行的Worker在14:00:00.709920建立执行记录，14:00:00.719211写Outbox，14:00:02.306864站内投递成功；首次投递且run/Outbox/delivery/inbox各一条，后续至少6秒复核无新增。浏览器收件箱和1440/390截图通过，页面错误0。Worker在整个触发窗口连续运行，没有人工调用评估函数或修改时钟。后台观察进程未持续产出报告，主任务在14:01接手读取数据库持久化时间戳并完成唯一性、页面与清理复核；不是逐毫秒客户端观测。测试配置已停用、归档并按已知ID精确清理，用户基线不变。此证据仅覆盖当日单次SSE→IN_APP，不代表外部渠道或长期送达率。证据：`artifacts/schedule-live-20261123.json`及同名前缀pending/inbox的1440/390截图；独立脚本`../market-probe/scripts/verify_schedule_live.cjs`。

## 迁移与接口契约

MySQL 可用并已设置连接环境变量后执行迁移；应用启动不会自动建表。

```bash
backend/.venv/Scripts/python.exe -m alembic -c backend/alembic.ini upgrade head

# 导出契约无需启动 API；前端只消费契约 JSON，不导入 Python 源码。
backend/.venv/Scripts/python.exe scripts/export_openapi.py --output backend/openapi.json
pnpm --dir frontend run generate:api
```

## 加密备份与隔离恢复验收

运维入口独立运行，不在 API/Worker 启动时执行。首次安装额外依赖，并在仓库根目录执行：

```bash
backend/.venv/Scripts/python.exe -m pip install -c backend/constraints.txt -e "./backend[backup]"

# 仅首次生成；已有密钥时拒绝覆盖。
backend/.venv/Scripts/python.exe -m cross_market.operations.backup init-key
backend/.venv/Scripts/python.exe -m cross_market.operations.backup create

# 将下面路径替换为 create 输出的实际备份文件。
backend/.venv/Scripts/python.exe -m cross_market.operations.backup inspect artifacts/backups/<文件名>.trbk
backend/.venv/Scripts/python.exe -m cross_market.operations.backup restore-check artifacts/backups/<文件名>.trbk
```

`--key <路径>` 必须放在子命令之前，`create --output <目录>` 可选择另一个备份目录。所有相对路径以命令当前工作目录为基准；在仓库根目录之外执行时，应显式指定密钥、归档及输出目录的绝对路径。默认密钥为 `.local-secrets/backup.key`，备份为 `artifacts/backups/*.trbk`；密钥与备份禁止放进同一目录树，两者均被 Git 和镜像构建忽略。文件权限按 `0600` 创建；Windows 的实际访问控制由目录 ACL 决定。

- AES-256-GCM 对元数据和 SQL 做完整性认证。文件损坏或密钥错误时，在创建容器前拒绝；密钥丢失无法恢复，请另行安全保管。
- 导出仅使用 Compose `tick-radar/mysql` 容器的内部凭据，不读主机 `.env` 或打印密码，SQL 仅在内存和管道中传递，磁盘只落密文。
- 首版限制 SQL 为 64 MiB，只支持 InnoDB 基础表；视图、触发器、例程、事件或其他表引擎会拒绝。备份期间禁止 DDL/数据库迁移；数据写入通过一致性事务快照导出。
- `restore-check` 只会创建唯一临时 MySQL，禁网、不映射端口、不挂源卷，校验迁移版本、表行数和重新导出摘要后清理。它不提供覆盖当前数据库的入口；跨机演练还需预先准备归档中记录的本地 MySQL 镜像。
- 当前实现为按需备份与恢复验收，不自动创建计划、不自动删除历史文件。默认目录仍在同一台机器，异机复制、密钥独立保管、30 份日备份/12 份月备份的保留执行尚未配置。

2026-11-22 真实演练已恢复非空证券/自选数据，重导出摘要一致，源库恢复前后及合成数据清理后的摘要未改变；临时容器无残留。演练归档含当时的合成资料；清理后已另行生成并恢复验证不含合成记录的备份。应按归档的创建时间和验收报告选择恢复点，不能将演练备份当作日常业务备份。

## 接口与验证

- `GET /health/live`：API 存活。
- `GET /health/ready`：必需依赖就绪；Worker 失联时为降级，不误报 API 死亡。
- `GET /api/v1/system/status`：组件、Worker 与任务状态，含采集最近成功时间。
- `GET /api/v1/system/modules`：功能模块实施目录。
- `GET /openapi.json`：后端接口契约。
- `GET /api/v1/auth/session`：验证内存中的 Bearer Token。
- `GET /api/v1/events/stream?symbols=...`：鉴权 SSE，单次最多50代码；事件为 snapshot / quote.updated / heartbeat / error，data契约为 QuoteStreamEvent。Token不接受URL传递。
- `GET /api/v1/market-calendar/statuses`：公共七所常规日历，可用 `?exchange=NASDAQ` 筛选一所；不接受任意日期查询。
- `GET /api/v1/market/quote?symbol=...`、`GET /api/v1/market/quotes?symbols=...`：公共观察报价，匿名 GET 不允许强制刷新。
- `GET /api/v1/market/history?symbol=US:AAPL&limit=120&adjustment=raw`：公共历史日线，与实时链路及日历开市状态独立。
- `POST /api/v1/indicators/daily`：公共只读日线指标计算；body为`{symbol,limit,adjustment,parameters}`，不接受客户端上传Bar，不写入业务事实。
- `GET /api/v1/market/history/minute?symbol=CN:600519&limit=120`：公共沪深历史15分钟，最多320根，复权及标签起止语义未核验。
- `POST /api/v1/indicators/minute`：公共只读15分钟指标；body为`{symbol,limit,parameters}`，展示最多250根，不接受Bar或复权参数。
- `GET/POST /api/v1/indicators/profiles`：鉴权配置列表/创建；创建body为`{name,timeframe,price_adjustment,market_scope,parameters}`。
- `GET/PUT/DELETE /api/v1/indicators/profiles/{profile_id}`：鉴权配置读取/覆盖/删除；PUT需附当前`version`，DELETE需`?version=...`。旧版本冲突409，不自动覆盖。
- `GET/POST /api/v1/alerts/rules`、`GET/PUT/DELETE .../{rule_id}`：鉴权观察规则管理，修改及删除须当前版本；持仓盈亏规则另传 `account_id`。
- `POST /api/v1/alerts/rules/{rule_id}/reset`：带版本重置基线；`POST .../preview`为纯缓存只读试算。
- `GET /api/v1/alerts/events`：分页触发快照，可按规则过滤，包含归档规则事件。
- `GET /api/v1/notifications/inbox`、`PUT .../{message_id}/read`、`POST .../read-all`：站内收件箱及已读。
- `GET /api/v1/notifications/channels`：渠道名与是否已配置，不返回凭据；`GET /api/v1/notifications/outbox?channel=...`可按渠道筛选。
- `GET /api/v1/notifications/outbox`、`GET .../{outbox_id}/deliveries`、`POST .../{outbox_id}/retry`：投递记录与手动重试。
- `POST /api/v1/notifications/test`：带请求UUID的显式通知投递测试，不代表行情事件。
- `GET/POST /api/v1/portfolio/accounts`：鉴权账户列表/创建，币种CNY/HKD/USD。
- `GET/PUT/DELETE /api/v1/portfolio/accounts/{account_id}`：鉴权读取、重命名/启停、删除无流水空账户。
- `GET /api/v1/portfolio/accounts/{account_id}/ledger`：分页审计账本；`POST .../entries`录入六类流水，必传唯一`request_id`。
- `POST /api/v1/portfolio/accounts/{account_id}/entries/{entry_id}/reverse`：填写`request_id/reason`作废原流水并重算。
- `GET /api/v1/portfolio/accounts/{account_id}/summary`：原币现金、成本、已实现收益及持仓；`GET .../valuation`为只缓存观察估值，缺价总计为空。
- `POST /api/v1/market/refresh`：鉴权主动刷新，受共享租约和预算限制。
- `POST /api/v1/securities/from-quote`：鉴权真实查询后登记证券，来源标记 `TENCENT_LOOKUP`。
- `/api/v1/securities`：手工证券资料、分页搜索、市场筛选及名称/状态修改。
- `/api/v1/watchlist-groups`、`/api/v1/watchlists`：自选分组与成员增删、排序、备注和移动。

证券与自选接口全部需要 `Authorization: Bearer ...`；后端未配置 `TR_API_TOKEN` 时返回 `503 AUTH_NOT_CONFIGURED`，不会自动放行。Token 只在当前页面内存中保存，刷新和退出后需重新输入。手工证券资料标记为 `MANUAL`，不代表交易所或行情供应商已验证。

```bash
backend/.venv/Scripts/python.exe -m pytest -c backend/pyproject.toml backend/tests
backend/.venv/Scripts/python.exe -m ruff check backend
pnpm --dir frontend run lint
pnpm --dir frontend run test
pnpm --dir frontend run build
```

最新验证（2026-11-25，迁移 `0014`）：后端 1141 项、前端 244 项测试通过，Ruff、ESLint、类型检查、生产构建和 Compose 镜像构建通过；前端已由 npm 切换到 pnpm（锁定 `pnpm@12.6.0`），本机 junction 受限时测试与构建在 `frontend-build` 容器内执行。新增外部渠道专项 39 项、`0014` 迁移专项 4 项；真实 MySQL 由 `0013` 在线升级到 `0014`，迁移前加密恢复点禁网恢复通过，MockTransport 拦截全部外部 HTTP 的 9 组渠道检查通过；部署后 `/health/ready` healthy、`/channels` 中三个外部渠道均未配置、健康页第 5 任务 `disabled`，11 个后端模块与运行容器哈希一致。真实预警页浏览器 9 项通过、页面错误 0（含持仓盈亏规则 UI 只读检查）。行情页真实浏览器 9 项检查通过、页面运行错误 0，覆盖匿名查询、首次验证后保留报价、快捷加自选、美股交易所手选、四市场筛选、可读时间、自选页报价、退出与 Token 不落浏览器存储；桌面与 390px 布局已复验。既有业务证据位于忽略的 `artifacts/backend-market-tests.xml`、`frontend-market-tests.json`、`market-browser-validation.json`。本批日历验收 6 项通过、SSE 7 项回归通过，页面错误均为 0；最终测试与日历证据为 `backend-calendar-tests.xml`、`frontend-calendar-tests.json`、`market-calendar-validation.json`，含容器内午休、半日市、DST 和覆盖外 UNKNOWN 核验。本批新增新浪备用源与主备降级：后端专项 36 项、真实双源对照 5 项与拦截式降级链路通过，前端来源列显示中文源名与「备用源」标记，Ruff/ESLint/类型检查/生产构建通过；本机 Docker 引擎未运行，未做真实 API/浏览器容器验收。证据 `artifacts/quote-fallback-live.json`、`backend-fallback-final.xml`。

真实 Docker 链路也已通过：独立镜像构建、MySQL 8.4.13 迁移至 `0003`、Redis 心跳及实例锁、Nginx 静态页面与 API 代理。Nginx 使用 Docker DNS 动态解析 API 容器地址，API 独立重建后代理恢复已实测。关闭浏览器后的 35 秒无行情 HTTP 请求窗口中，两个自选的采集时间继续推进，采集任务为 success；证据为 `artifacts/market-worker-validation.json`。并发创建重复分组仅一次成功；不同分组并发写入序号连续；MySQL 重启后自选及备注保留。重复 Worker 被拒绝；Worker 停止时 API 仍为 200 并标记 `degraded/stale`，Redis 不可读时 Worker 为 `unknown`，恢复后整体 `healthy`。合成验证记录已清理。

默认 Web 端口使用 `18180`，避免本机已有服务占用 `18080`。Worker 不另开健康端口，由 API 汇总 Redis 心跳判断。容器验收不代表行情源实时能力验收；加密备份/隔离恢复已通过，定时与异机保管、开市时效和实时预警仍未完成。鉴权 SSE 和断线快照恢复已完成，真实推送验收 7 项通过，页面错误 0，退出后 Redis 订阅数归零；证据为 `artifacts/quote-stream-validation.json`、`backend-sse-tests.xml` 和 `frontend-sse-tests.json`。前端生产依赖审计零问题；测试工具间接依赖仍有 4 项 moderate，另保留一条 Starlette/httpx 测试弃用提示。

观察报价金额采用十进制字符串；归一化时间带明确时区，未知源端时区保留原文。注释说明职责、边界和设计原因；模块按复杂度分层，不预建空 Domain。阶段 0 的时效、额度、主备和授权验证通过后，再启用实时行情与风控。
