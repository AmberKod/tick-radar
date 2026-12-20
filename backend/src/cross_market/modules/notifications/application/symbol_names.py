"""合约代码 → 中文名称映射。

Bitget / 币安官方接口只返回 symbol / baseAsset，不提供中文名，因此这里维护一份
内置映射（常见加密货币、美股 / 港股 / A 股 RWA 指数与杠杆 ETF），并支持通过
system_settings（key=notifications.symbol_names）追加或覆盖，无需改代码即可维护。
未命中时调用方回退为只显示代码。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from cross_market.modules.system.infrastructure.models import SystemSetting

SYMBOL_NAMES_SETTING_KEY = "notifications.symbol_names"
QUOTE_SUFFIXES = ("USDT", "USDC", "BUSD", "USD")
MAX_SYMBOL_NAME_ENTRIES = 2000
MAX_SYMBOL_NAME_LENGTH = 40

# 键为去掉计价币后缀的 baseAsset（如 ZHIPUUSDT -> ZHIPU）。
DEFAULT_SYMBOL_NAMES: dict[str, str] = {
    # 加密货币主流
    "BTC": "比特币",
    "ETH": "以太坊",
    "BNB": "币安币",
    "SOL": "Solana",
    "XRP": "瑞波币",
    "DOGE": "狗狗币",
    "ADA": "艾达币",
    "TRX": "波场",
    "TON": "Toncoin",
    "AVAX": "雪崩",
    "DOT": "波卡",
    "LTC": "莱特币",
    "BCH": "比特币现金",
    "SHIB": "柴犬币",
    "LINK": "Chainlink",
    "SUI": "Sui",
    "APT": "Aptos",
    "ARB": "Arbitrum",
    "OP": "Optimism",
    "PEPE": "Pepe",
    "UNI": "Uniswap",
    "NEAR": "NEAR",
    "FIL": "Filecoin",
    "ETC": "以太经典",
    "XLM": "恒星币",
    "ATOM": "Cosmos",
    "AAVE": "Aave",
    "WLD": "Worldcoin",
    "FET": "Fetch.ai",
    "TAO": "Bittensor",
    "ENA": "Ethena",
    "ONDO": "Ondo",
    "SEI": "Sei",
    "TIA": "Celestia",
    "INJ": "Injective",
    "LDO": "Lido",
    "CRV": "Curve",
    "PENDLE": "Pendle",
    "JUP": "Jupiter",
    "WIF": "dogwifhat",
    # 贵金属 / 商品
    "XAU": "黄金",
    "XAG": "白银",
    "XPT": "铂金",
    "XPD": "钯金",
    # 美股 / 港股 / A 股 RWA 指数与杠杆 ETF（中文名取自腾讯/东方财富行情）
    "AAPL": "苹果",
    "AAOI": "应用光电",
    "ABBV": "艾伯维",
    "ACN": "埃森哲",
    "ADBE": "Adobe",
    "AMD": "超威半导体",
    "AMGN": "安进",
    "AMZN": "亚马逊",
    "ANT": "Anthropic",
    "ARM": "Arm",
    "ASML": "阿斯麦",
    "AVGO": "博通",
    "AXTI": "AXT",
    "BABA": "阿里巴巴",
    "BAC": "美国银行",
    "BRKB": "伯克希尔",
    "BYD": "比亚迪",
    "CAT": "卡特彼勒",
    "COIN": "Coinbase",
    "COST": "开市客",
    "CRCL": "Circle",
    "CRM": "赛富时",
    "CRWD": "CrowdStrike",
    "CSCO": "思科",
    "DIS": "迪士尼",
    "GEV": "GE Vernova",
    "GGLL": "2倍做多谷歌ETF",
    "GOOGL": "谷歌",
    "GS": "高盛",
    "HD": "家得宝",
    "IBM": "IBM",
    "IBIT": "比特币ETF",
    "INTC": "英特尔",
    "INTW": "2倍做多英特尔ETF",
    "IREN": "IREN",
    "IVV": "标普500ETF",
    "IWM": "罗素2000ETF",
    "JNJ": "强生",
    "JPM": "摩根大通",
    "KLAC": "科磊",
    "KO": "可口可乐",
    "KORU": "3倍做多韩国ETF",
    "KSTR": "中国科技ETF",
    "LEN": "莱纳建筑",
    "LITE": "朗美通",
    "LLY": "礼来",
    "LRCX": "泛林集团",
    "MARA": "MARA",
    "MCD": "麦当劳",
    "MDB": "MongoDB",
    "MELI": "美客多",
    "META": "Meta",
    "MINIMAX": "稀宇科技",
    "MRNA": "莫德纳",
    "MRK": "默沙东",
    "MRVL": "迈威尔科技",
    "MSFT": "微软",
    "MSTR": "微策略",
    "MU": "美光科技",
    "MUU": "2倍做多美光ETF",
    "NBIS": "Nebius",
    "NET": "Cloudflare",
    "NFLX": "奈飞",
    "NKE": "耐克",
    "NOW": "ServiceNow",
    "NVDA": "英伟达",
    "NVDL": "2倍做多英伟达ETF",
    "NVO": "诺和诺德",
    "ORCL": "甲骨文",
    "PANW": "Palo Alto",
    "PDD": "拼多多",
    "PEP": "百事",
    "PFE": "辉瑞",
    "PLTR": "Palantir",
    "POPMART": "泡泡玛特",
    "PYPL": "PayPal",
    "QCOM": "高通",
    "QQQ": "纳指100ETF",
    "RIO": "力拓",
    "RIVN": "Rivian",
    "SHOP": "Shopify",
    "SMCI": "超微电脑",
    "SNDK": "闪迪",
    "SNXX": "2倍做多闪迪ETF",
    "SNOW": "Snowflake",
    "SOFI": "SoFi",
    "SOXL": "3倍做多半导体ETF",
    "SOXS": "3倍做空半导体ETF",
    "SOXX": "半导体ETF",
    "SPY": "标普500ETF",
    "SQQQ": "3倍做空纳指ETF",
    "TEAM": "Atlassian",
    "TENCENTHKD": "腾讯控股",
    "TQQQ": "3倍做多纳指ETF",
    "TSLA": "特斯拉",
    "TSM": "台积电",
    "UBER": "优步",
    "UNH": "联合健康",
    "UNITREE": "宇树科技",
    "VRT": "Vertiv",
    "VST": "Vistra",
    "WDC": "西部数据",
    "WMT": "沃尔玛",
    "XIAOMIHKD": "小米集团",
    "XOM": "埃克森美孚",
    "ZHIPU": "智谱",
    "ZHONGJI": "中际旭创",
    "ZM": "Zoom",
    "ZS": "Zscaler",
}


def normalize_symbol_code(symbol: str) -> str:
    """把合约代码归一化为 baseAsset：ZHIPUUSDT -> ZHIPU。"""
    text = str(symbol or "").strip().upper()
    for suffix in QUOTE_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


def _clean_overrides(raw: object) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    items = raw.get("items")
    if not isinstance(items, dict):
        return {}
    cleaned: dict[str, str] = {}
    for code, name in items.items():
        key = normalize_symbol_code(str(code))
        value = str(name or "").strip()[:MAX_SYMBOL_NAME_LENGTH]
        if key and value:
            cleaned[key] = value
    return cleaned


async def _load_row(session) -> SystemSetting | None:
    return await session.scalar(
        select(SystemSetting).where(SystemSetting.key == SYMBOL_NAMES_SETTING_KEY)
    )


async def load_symbol_names(session) -> dict[str, str]:
    """返回内置默认 + 数据库覆盖后的映射；读取失败时回退到内置默认。"""
    names = dict(DEFAULT_SYMBOL_NAMES)
    try:
        row = await _load_row(session)
    except Exception:  # noqa: BLE001 - 映射读取失败不应阻断播报
        return names
    if row is not None:
        names.update(_clean_overrides(row.value))
    return names


class SymbolNamesPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: dict[str, str] = Field(default_factory=dict, max_length=MAX_SYMBOL_NAME_ENTRIES)

    @field_validator("items")
    @classmethod
    def clean_items(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for code, name in value.items():
            key = normalize_symbol_code(code)
            text = str(name or "").strip()
            if not key or not text:
                raise ValueError("合约代码与中文名均不能为空")
            if len(text) > MAX_SYMBOL_NAME_LENGTH:
                raise ValueError(f"中文名长度不能超过 {MAX_SYMBOL_NAME_LENGTH} 个字符")
            cleaned[key] = text
        return cleaned


class SymbolNamesResponse(BaseModel):
    items: dict[str, str]


async def get_symbol_names(session) -> SymbolNamesResponse:
    return SymbolNamesResponse(items=await load_symbol_names(session))


async def update_symbol_names(session, items: dict[str, str]) -> SymbolNamesResponse:
    """用给定映射替换数据库中的覆盖项（内置默认仍然生效）。"""
    payload = {"items": dict(items)}
    row = await _load_row(session)
    if row is None:
        session.add(SystemSetting(key=SYMBOL_NAMES_SETTING_KEY, value=payload))
    else:
        row.value = payload
    await session.flush()
    return await get_symbol_names(session)


def short_symbol(symbol: str, names: dict[str, str]) -> str:
    """优先返回中文名（用于紧凑标签 / 摘要），未命中回退为代码。"""
    return names.get(normalize_symbol_code(symbol)) or symbol


def display_symbol(symbol: str, names: dict[str, str]) -> str:
    """中文名 + 代码（如 智谱 ZHIPUUSDT），未命中回退为代码。"""
    name = names.get(normalize_symbol_code(symbol))
    return f"{name} {symbol}" if name else symbol
