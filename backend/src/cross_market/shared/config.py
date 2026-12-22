from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    # 启动校验失败时也禁止回显原始环境变量，SecretStr 只保护已解析值。
    model_config = SettingsConfigDict(env_prefix="TR_", extra="ignore", hide_input_in_errors=True)

    api_token: SecretStr = SecretStr("")
    # 单用户账号密码登录（与 api_token 二选一或同时配置）；签发 HttpOnly Cookie 会话。
    auth_username: str = ""
    auth_password: SecretStr = SecretStr("")
    auth_session_ttl_seconds: int = Field(default=7 * 24 * 3600, ge=300, le=30 * 24 * 3600)
    auth_cookie_secure: bool = False
    environment: str = "local"
    log_level: str = "INFO"
    version: str = "0.1.0"
    mysql_host: str = "127.0.0.1"
    mysql_port: int = Field(default=3306, ge=1, le=65535)
    mysql_database: str = "tick_radar"
    mysql_user: str = "tick_radar"
    mysql_password: SecretStr = SecretStr("")
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    probe_timeout_seconds: float = Field(default=1, gt=0)
    cors_origins: list[str] = ["http://127.0.0.1:15173"]
    market_observation_enabled: bool = True
    alert_observation_enabled: bool = True
    schedule_reminders_enabled: bool = True
    schedule_scan_interval_seconds: int = Field(default=5, ge=1, le=30)
    alert_scan_interval_seconds: int = Field(default=5, ge=1, le=60)
    notification_dispatch_interval_seconds: int = Field(default=2, ge=1, le=60)
    quote_refresh_interval_seconds: int = Field(default=30, ge=10, le=300)
    quote_max_symbols: int = Field(default=50, ge=1, le=50)
    # 主源技术失败时按标的降级到备用源；关闭后维持单源行为。
    quote_fallback_enabled: bool = True
    # 备用源选择：sina（新浪公开行情，默认）或 tdx（通达信二进制协议）。
    # 逻辑上两者都实现同一份源契约，但**可达性随网络出口而变**：实测本机网络的应用管控
    # 丢弃了 hq.sinajs.cn 的 TLS 握手（HTTP 返回 Application Control Violation），新浪
    # 与东方财富都不可用，而通达信可达，因此部署侧显式改成 tdx。默认值保持 sina 是为了
    # 不让已有部署在无提示的情况下换源。
    quote_fallback_source: str = Field(default="sina", pattern=r"^(sina|tdx)$")
    # 通达信美股报价的固定延迟（秒），实测值而非估计值：2026-12-05 用 20 秒采样把
    # 通达信价格与腾讯历史价按不同滞后对齐，lag=900 时偏差中位 0.31bps、逐标的 0.00bps，
    # 而 780/980 秒分别为 6.19/5.50bps——极小值很尖锐，且 900 秒正是交易所对免费行情
    # 的 15 分钟延迟规则。该源不带源端时间戳，若不声明这个延迟，接收时刻就是当前时刻，
    # 报价会被当成实时价；声明后 age≈900 秒自动落入 STALE，告警与归因不会误用。
    # 设为 0 表示不做延迟折算，仅在确认该源已改为实时行情时使用。
    tdx_us_delay_seconds: int = Field(default=900, ge=0, le=3600)
    # 通达信港股报价的固定延迟（秒），2026-12-07 开盘时段用滞后对齐扫描实测：三个标的
    # 的最佳滞后都是 0 秒，而腾讯自身源龄 P50 为 906.75 秒，故通达信港股 ≈ 907 秒，
    # 与腾讯同慢——中国香港在现有免费源里没有实时路径，只能作延迟行情监视。
    # 若不声明，降级到通达信后港股会被当成实时价，这正是 No-Go 最怕的情形。
    tdx_hk_delay_seconds: int = Field(default=900, ge=0, le=3600)
    # 通达信沪深报价的固定延迟（秒），同日实测：最佳滞后 0 秒、中位偏差 0.0 bps、价格
    # 变动 184–259 次，相对腾讯 4.59 秒的源龄，绝对源龄约 4.6 秒，即沪深是实时的。
    # 按 5 秒声明，折算后仍远低于 180 秒阈值。设为 0 表示不声明（age 记 UNKNOWN）。
    tdx_cn_delay_seconds: int = Field(default=5, ge=0, le=3600)
    # Finnhub 美股实时行情（仅覆盖 US:* 标的；留空时不启用，保持腾讯→新浪链路不变）。
    finnhub_api_key: SecretStr = SecretStr("")
    finnhub_ws_enabled: bool = True
    finnhub_budget_per_minute: int = Field(default=50, ge=1, le=300)
    # 仅 Finnhub 使用的 HTTP(S) 代理；留空直连。容器内填 http://host.docker.internal:7890。
    finnhub_proxy_url: SecretStr = SecretStr("")
    # Alpaca 美股历史 15 分钟 K 线（可选，免费 IEX 档即支持；留空时 US 分钟线显式返回未配置提示）。
    alpaca_api_key: SecretStr = SecretStr("")
    alpaca_api_secret: SecretStr = SecretStr("")
    alpaca_data_feed: str = Field(default="iex", pattern=r"^(iex|sip)$")
    alpaca_proxy_url: SecretStr = SecretStr("")
    # 富途 OpenAPI 历史 K 线（可选）。持牌券商下发，是「开户即授权」路径，与腾讯公开源
    # 的性质不同。留空且未配置 token 文件时整体不启用，历史查询保持腾讯单源不变。
    futu_access_token: SecretStr = SecretStr("")
    # OAuth 令牌文件（scripts/futu_login.py 的产物）。富途要求 Token 不落环境变量，
    # 因此优先读文件；access_token 2 小时过期，由 FutuTokenStore 用 refresh_token 续期。
    futu_token_file: str = ""
    # 富途历史作为主源；失败（额度、权限、网络）自动按标的降级到腾讯公开源。
    futu_history_enabled: bool = True
    # 富途快照作为行情主源（沪深/港股/美股三市场统一）。关闭后链路与接入前完全一致；
    # 未配置 Token 时也自动不启用——主链路不能因为「配了但拿不到 Token」而整体失败。
    futu_quote_enabled: bool = True
    # uSMART SG OpenAPI 只读行情（登录态令牌 + RSA 签名）。令牌与私钥文件路径留空、
    # 文件不可读或令牌过期时自动不启用；当前仅覆盖港股/美股/深市，沪市实测停更暂不接入。
    usmart_quote_enabled: bool = True
    usmart_token_file: str = ""
    usmart_private_key_file: str = ""
    # 通达信扩展市场（TCP 7727）港美 15 分钟 K 线；只读观察源，可整体关闭。
    tdx_ex_enabled: bool = True
    tdx_ex_hosts: str = "121.37.232.167,116.205.135.205"
    # 分钟线宽限期（秒）：只呈现时间标签不晚于「当前 UTC - 本值」的 Bar。
    # 上游时间标签为区间结束时刻（实证），默认 900 秒相当于额外等一根；
    # 切到 60 可让最后一根提前约 14 分钟出现，代价是可能读到尚未确定的 Bar。
    minute_bar_grace_seconds: int = Field(default=900, ge=0, le=3600)
    # 全市场均处于休市状态且已有缓存时的降频采集间隔（秒）；设为 0 关闭休市降频。
    quote_closed_refresh_interval_seconds: int = Field(default=300, ge=0, le=1800)
    # 日终自动快照：每个交易日次日按北京时间整点冻结一次，供回撤/归因/风险旗标使用。
    # 放在早上是因为三地收盘时间不同，次日早上各市场都已收盘、A 股尚未开盘。
    daily_snapshot_enabled: bool = True
    daily_snapshot_hour: int = Field(default=8, ge=0, le=23)
    # 快照任务只在整点那一小时内真正冻结，其余时间每 10 分钟空转一次，开销可忽略。
    daily_snapshot_scan_seconds: int = Field(default=600, ge=60, le=3600)

    @field_validator("finnhub_proxy_url", "alpaca_proxy_url")
    @classmethod
    def validate_finnhub_proxy(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw:
            return value
        try:
            url = urlsplit(raw)
            valid = (
                url.scheme in {"http", "https"}
                and bool(url.hostname)
                and not url.query
                and not url.fragment
                and url.path in {"", "/"}
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("行情源代理必须是不含路径、查询或片段的 HTTP(S) 地址")
        return value
    # 加密平台股票类标的独立观察域：独立上限、独立刷新间隔与独立预算，不挤占现有 50 标的槽位。
    exchange_quote_enabled: bool = True
    exchange_quote_ws_enabled: bool = True
    exchange_quote_refresh_interval_seconds: int = Field(default=60, ge=30, le=300)
    exchange_quote_max_symbols: int = Field(default=20, ge=1, le=50)
    exchange_quote_budget_per_minute: int = Field(default=30, ge=1, le=300)
    exchange_quote_stale_seconds: int = Field(default=180, ge=10, le=3600)
    # 仅加密平台观察域使用的 HTTP(S) 代理；不设全局代理，腾讯/新浪主备链路始终直连
    # （新浪经代理实测 403）。容器内填 http://host.docker.internal:7890，留空直连。
    exchange_quote_proxy_url: SecretStr = Field(
        default=SecretStr(""),
        # 显式字段名保留代码构造方式；环境优先规范名，兼容已存在的旧配置。
        validation_alias=AliasChoices(
            "exchange_quote_proxy_url", "TR_EXCHANGE_QUOTE_PROXY_URL", "TR_EXCHANGE_QUOTE_PROXY"
        ),
    )

    @field_validator("exchange_quote_proxy_url")
    @classmethod
    def validate_exchange_proxy(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw:
            return value
        try:
            url = urlsplit(raw)
            valid = (
                url.scheme in {"http", "https"}
                and bool(url.hostname)
                and not url.query
                and not url.fragment
                and url.path in {"", "/"}
                and (url.port is None or 1 <= url.port <= 65535)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("币股代理必须是不含路径、查询或片段的 HTTP(S) 地址")
        return value

    # Bitget 合约账户只读持仓观察：凭据在系统设置页加密保存（不在环境变量中），
    # 复用 exchange_quote_proxy_url 专用代理；仅只读查询持仓与账户摘要，不含交易能力。
    exchange_account_enabled: bool = True
    exchange_account_refresh_interval_seconds: int = Field(default=60, ge=15, le=3600)
    exchange_account_stale_seconds: int = Field(default=180, ge=30, le=3600)

    # Bitget 全量 USDT 永续合约趋势观察：公开行情 + 1 小时/7 天锚点，复用加密观察域专用代理。
    exchange_trends_enabled: bool = True
    exchange_trends_refresh_interval_seconds: int = Field(default=60, ge=15, le=3600)
    exchange_trends_stale_seconds: int = Field(default=180, ge=30, le=3600)
    exchange_trends_bootstrap_concurrency: int = Field(default=6, ge=1, le=16)
    # 持仓与候选定时趋势播报调度开关（具体规则在系统设置页维护，默认无启用规则时不发消息）。
    trend_digest_enabled: bool = True
    # 标的池实时阈值监控（池与规则存数据库，默认无启用规则时不发消息）。
    symbol_pool_enabled: bool = True
    symbol_pool_scan_interval_seconds: int = Field(default=15, ge=5, le=300)

    # 飞书交互机器人：独立进程用长连接接收消息与卡片回调，凭据在通知渠道页加密维护。
    feishu_bot_enabled: bool = True
    feishu_bot_config_poll_seconds: int = Field(default=15, ge=5, le=300)
    feishu_bot_dedupe_ttl_seconds: int = Field(default=86400, ge=60, le=7 * 86400)
    # 逗号分隔的 open_id 白名单；留空表示允许企业内所有能给机器人发消息的用户。
    feishu_bot_allowed_open_ids: str = ""
    # 本地大模型（Ollama /api/chat）。容器内访问宿主机 Ollama 用 host.docker.internal。
    llm_base_url: str = "http://127.0.0.1:11434"
    llm_model: str = "qwen3.5:9b"
    llm_timeout_seconds: float = Field(default=120, gt=0, le=600)
    llm_max_tool_rounds: int = Field(default=6, ge=1, le=8)
    llm_context_turns: int = Field(default=4, ge=0, le=20)

    # 按交易所本地日期配置临时全日闭市；不用于单证券停牌。
    calendar_closed_dates: dict[str, str] = Field(default_factory=dict, max_length=100)
    # 飞书 / Bark / Telegram / SMTP 通知渠道均由「系统设置」页面维护，凭据加密存储；
    # API 与 Worker 共用此持久化密钥文件。
    system_settings_key_file: str = ".local-secrets/system-settings.key"
    worker_name: str = "main"
    worker_lock_key: str = "lock:worker:main"
    worker_heartbeat_key: str = "health:worker:main"
    worker_heartbeat_interval_seconds: float = Field(default=10, gt=0)
    worker_heartbeat_ttl_seconds: int = Field(default=30, ge=1)
    worker_lock_ttl_seconds: int = Field(default=30, ge=1)

    @model_validator(mode="after")
    def validate_worker_timing(self):
        if self.worker_heartbeat_interval_seconds >= min(
            self.worker_heartbeat_ttl_seconds, self.worker_lock_ttl_seconds
        ):
            raise ValueError("心跳间隔必须小于心跳和锁的 TTL")
        return self

    @property
    def finnhub_enabled(self) -> bool:
        """是否已配置 Finnhub API Key（不含密钥，可安全用于状态判断）。"""
        return bool(self.finnhub_api_key.get_secret_value().strip())

    @property
    def tdx_ex_host_list(self) -> list[str]:
        hosts = [item.strip() for item in self.tdx_ex_hosts.split(",") if item.strip()]
        return hosts[:5] or ["121.37.232.167"]

    @property
    def alpaca_enabled(self) -> bool:
        """是否已完整配置 Alpaca API Key 与 Secret（用于美股 15m K 线）。"""
        return bool(
            self.alpaca_api_key.get_secret_value().strip()
            and self.alpaca_api_secret.get_secret_value().strip()
        )

    @property
    def database_url(self) -> URL:
        return URL.create(
            "mysql+asyncmy",
            username=self.mysql_user,
            password=self.mysql_password.get_secret_value(),
            host=self.mysql_host,
            port=self.mysql_port,
            database=self.mysql_database,
            query={"charset": "utf8mb4"},
        )
