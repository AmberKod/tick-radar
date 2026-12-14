"""uSMART 盈立 OpenAPI 行情探针；只读，不涉及任何交易接口。

用途是回答三个问题：**这个账号能不能拿到行情、拿到的行情延迟多少秒、历史 K 线能拉多少根**。
这三个数字决定了它能不能当 TickRadar 的行情源。

与富途那套的关键差异（也是本脚本要额外处理的部分）：

1. **鉴权不是应用凭证，而是登录态**。`Authorization` 是「手机号 + 密码登录」换来的 JWT，
   而 `X-Sign` 是另一套 RSA 私钥对请求内容做 MD5withRSA 签名。两套密钥**不能混用**。
2. **密码不落盘**。登录时用 `getpass` 当场输入，只在内存里 RSA 加密一次；换到的 token
   存文件，后续只用 token。这样避免把券商登录密码写进磁盘。
3. **签名原文没有公开分隔符**。文档只说「按序拼接」，所以本脚本把原文完整打印出来，
   签名失败时可以直接对照。

用法：

    # 1. 先登录（交互输入密码），token 存到 .local-secrets/usmart_token.json
    python scripts/probe_usmart.py --login

    # 2. 再测行情（默认读上面那个 token 文件）
    python scripts/probe_usmart.py

    # 3. 期权行情可达性诊断（证券池 / 对照实验 / optionchain 参数试探）
    python scripts/probe_usmart.py --options

配置 `.local-secrets/usmart.json`（不进版本库）：

    {
      "channel": "你的渠道号",
      "private_key": ".local-secrets/usmart_private.pem",
      "public_key": ".local-secrets/usmart_public.pem",
      "phone": "登录手机号"
    }
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import getpass
import json
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# 行情与交易是两套域名：行情走 8443 端口，交易走 443。
# 注意 SG 与香港是**两套网关**：open-jy.yxzq.com（香港）对登录要求 Authorization，
# 而 open-jy.usmartsg.com（新加坡）只要求 X-Sign + X-Channel。用错域名会一直报
# 「Token 不能为空」，看起来像缺凭证，其实是走错了网关。
ENDPOINTS = {
    "prod": {
        "trade": "https://open-jy.usmartsg.com",
        "quote": "https://open-hz.usmartsg.com:8443",
    },
    "uat": {
        "trade": "https://open-jy-uat.usmartsg.com",
        "quote": "https://open-hz-uat.usmartsg.com",
    },
}
LOGIN_PATH = "/user-server-sg/open-api/login"
REALTIME_PATH = "/quotes-openservice/api/v1/realtime"
MARKETSTATE_PATH = "/quotes-openservice/api/v1/marketstate"
KLINE_PATH = "/quotes-openservice/api/v1/kline"
ORDERBOOK_PATH = "/quotes-openservice/api/v1/orderbook"
BASICINFO_PATH = "/quotes-openservice/api/v1/basicinfo"
OPTIONCHAIN_PATH = "/quotes-openservice/api/v1/optionchain"

# 沪深港美各取一个代表标的；港股四位码要补零（00700 而不是 700）。
PROBES = ["hk00700", "sh600519", "sz000001", "usAAPL"]

# 期权代码探测：正股（对照）、权证（同为衍生证券 type1=5 的对照）、以及几种期权写法。
# 6 位行权价 `350000` 是唯一被 K 线接口接受的形状（8 位 `00350000` 直接报 code invalid）。
OPTION_PROBES = [
    "usAAPL",
    "usRZLVW",
    "usAAPL261218C350000",
    "usAAPL261218P350000",
    "usAAPL261218C250000",
]
MARKET_TZ = {
    "hk": ZoneInfo("Asia/Hong_Kong"),
    "sh": ZoneInfo("Asia/Shanghai"),
    "sz": ZoneInfo("Asia/Shanghai"),
    "us": ZoneInfo("America/New_York"),
}
TIMEOUT = 15


def mask(value: str, keep: int = 6) -> str:
    """渠道号本身就是短数字（文档示例 1001），短值直接显示，只有长值才截断。"""
    if not value:
        return "（空）"
    if len(value) <= keep:
        return f"{value}（{len(value)} 位）"
    return f"{value[:keep]}…（{len(value)} 位）"


def load_private_key(path: Path) -> rsa.RSAPrivateKey:
    """先按 PEM 读，失败再按 base64(DER) 读——券商下发的私钥常见是裸 base64 串。"""
    data = path.read_bytes()
    try:
        key = serialization.load_pem_private_key(data, password=None)
    except ValueError:
        try:
            key = serialization.load_der_private_key(
                base64.b64decode(b"".join(data.split())), password=None
            )
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"{path} 既不是 PEM 也不是 base64(DER) 私钥：{exc}") from exc
    if not isinstance(key, rsa.RSAPrivateKey):
        raise SystemExit(f"{path} 不是 RSA 私钥（当前是 {type(key).__name__}）")
    return key


def load_public_key(path: Path) -> rsa.RSAPublicKey:
    data = path.read_bytes()
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError:
        try:
            key = serialization.load_der_public_key(base64.b64decode(b"".join(data.split())))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"{path} 既不是 PEM 也不是 base64(DER) 公钥：{exc}") from exc
    if not isinstance(key, rsa.RSAPublicKey):
        raise SystemExit(f"{path} 不是 RSA 公钥（当前是 {type(key).__name__}）")
    return key


def safe_b64(raw: bytes) -> str:
    """RFC4648 URL_SAFE_BASE64；保留 padding，服务端若不接受再改成去 padding。"""
    return base64.urlsafe_b64encode(raw).decode("ascii")


def request_id() -> str:
    """19 位数字的唯一请求号（时间戳前 13 位 + 6 位随机），满足文档的长度要求。"""
    return f"{int(time.time() * 1000)}{random.randint(100000, 999999)}"


def sign_body(private_key: rsa.RSAPrivateKey, row_content: bytes) -> str:
    """MD5withRSA：对拼接后的原文签名，再做 safeBase64。"""
    signature = private_key.sign(row_content, padding.PKCS1v15(), hashes.MD5())
    return safe_b64(signature)


def sign_body_std(private_key: rsa.RSAPrivateKey, content: str) -> str:
    """交易接口的签名：**只签 body**，且用标准 base64（不是 urlsafe）。

    这一条来自官方 Python demo 的 `post_with_sign_by_trade`，与行情接口是两套口径。
    用行情的拼接口径去签交易接口，网关一律回 `107012 非法OPEN请求`。
    """
    signature = private_key.sign(content.encode(), padding.PKCS1v15(), hashes.MD5())
    return base64.b64encode(signature).decode("ascii")


def build_row(auth: str, channel: str, lang: str, req_id: str, ts: str, body: str) -> bytes:
    """按文档顺序拼接签名原文：Authorization、X-Channel、X-Lang、X-Request-Id、X-Time、body。

    文档没有说明分隔符，这里用直接相连。若服务端返回签名错误，先把打印出来的原文
    交给对方核对——比反复猜分隔符快。
    """
    return f"{auth}{channel}{lang}{req_id}{ts}{body}".encode()


async def call(
    client: httpx.AsyncClient,
    *,
    base: str,
    path: str,
    payload: dict,
    private_key: rsa.RSAPrivateKey,
    channel: str,
    token: str = "",
    debug: bool = False,
    mode: str = "quote",
) -> dict:
    """发一次带签名的 POST；body 用自己序列化的字符串，保证签名与发送内容完全一致。

    `mode="quote"` 走行情口径：签 `Authorization+X-Channel+X-Lang+X-Request-Id+X-Time+body`
    的 urlsafe base64；`mode="trade"` 走交易口径：**只签 body** 的标准 base64，且不带
    X-Request-Id / X-Time。两套口径由官方 demo 确认，不能混用。
    """
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    lang = "1"
    if mode == "trade":
        headers = {
            "Content-type": "application/json; charset=utf-8",
            "X-Lang": lang,
            "X-Channel": channel,
            "X-Sign": sign_body_std(private_key, body),
        }
        if token:
            headers["Authorization"] = token
        if debug:
            print("  [交易签名原文]", body)
    else:
        req_id = request_id()
        ts = str(int(time.time()))
        row = build_row(token, channel, lang, req_id, ts, body)
        headers = {
            "Content-Type": "application/json",
            "X-Channel": channel,
            "X-Lang": lang,
            "X-Request-Id": req_id,
            "X-Time": ts,
            "X-Sign": sign_body(private_key, row),
        }
        if token:
            headers["Authorization"] = token
        if debug:
            print("  [行情签名原文]", row.decode("utf-8", "replace"))
    if debug:
        print("  [X-Sign]", headers["X-Sign"][:40] + "…")
    response = await client.post(
        f"{base}{path}",
        content=body.encode(),
        headers=headers,
        timeout=httpx.Timeout(TIMEOUT, connect=6),
    )
    try:
        parsed = response.json()
    except ValueError:
        return {"_http_status": response.status_code, "_body": response.text[:300]}
    parsed["_http_status"] = response.status_code
    return parsed


def parse_latest_time(value: int, market: str) -> datetime | None:
    """`latestTime` 形如 20191226103118000：前 14 位是本地时间，后 3 位是毫秒。"""
    text = str(value)
    if len(text) < 14:
        return None
    try:
        naive = datetime.strptime(text[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    tz = MARKET_TZ.get(market)
    if tz is None:
        return naive.replace(tzinfo=UTC)
    return naive.replace(tzinfo=tz).astimezone(UTC)


def describe_age(value: int, market: str) -> str:
    moment = parse_latest_time(value, market)
    if moment is None:
        return f"无法解析（{value}）"
    age = (datetime.now(UTC) - moment).total_seconds()
    local = moment.astimezone(MARKET_TZ.get(market, UTC)).strftime("%m-%d %H:%M:%S")
    # 文档没有说明 latestTime 用的是交易所本地时区还是统一北京时间。美股若按北京
    # 时间返回，这里会算出约 -13 小时的负数——显式标出来，避免被当成「未来时间」。
    if age < -60:
        return f"{age:.0f} 秒（负数：口径可能不是交易所本地时区）  源时间 {local}"
    note = "（疑似休市，非行情延迟）" if age > 3600 else ""
    return f"{age:.0f} 秒{note}  源时间 {local}"


# 错误码含义：107xxx 来自网关（说明请求还没进业务层），300xxx 来自业务层。
# 区分这两段很关键——前者是「连错了或头不全」，后者才是「凭证/参数不对」。
DIAGNOSIS = {
    107003: "走错网关：香港 open-jy.yxzq.com 要求 Authorization；SG 应使用 open-jy.usmartsg.com",
    107008: "网关没收到签名头：检查 X-Sign 与 X-Channel 是否发出",
    107012: (
        "网关在来源层拒绝。按可能性排查：①密钥与环境的匹配——UAT 密钥不能用于生产网关，"
        "这是最常见原因；②渠道号是否已开通 OpenAPI 对接权限；③出口 IP 是否已报备"
    ),
    300100: "非法请求：签名原文的拼接顺序或加密口径不符，加 --debug 看原文",
    300309: "手机号格式错误：检查 areaCode 与号码是否匹配",
    300701: "该手机号没有注册",
    300702: "密码错误次数过多，账号已锁定",
    300703: "密码错误",
    300705: "该账户未设置登录密码",
    300809: "需要短信验证码：可能触发了新设备校验",
}


def diagnose(code: object) -> None:
    text = DIAGNOSIS.get(code) if isinstance(code, int) else None
    if text:
        print(f"诊断：{text}")
    else:
        print("诊断：未收录的错误码，加 --debug 看签名原文后向平台确认。")
    if code == 107012:
        print(f"当前出口 IP：{public_ip()}（报备白名单时用这个）")


def public_ip() -> str:
    """取公网出口 IP，供报备白名单使用；失败不影响主流程。"""
    try:
        response = httpx.get("https://ifconfig.me/all.json", timeout=6)
        return str(response.json().get("ip_addr") or "未知")
    except Exception:  # noqa: BLE001
        return "获取失败，可在浏览器访问 ifconfig.me 查看"


async def do_login(client: httpx.AsyncClient, cfg: dict, env: str, debug: bool) -> int:
    phone = str(cfg.get("phone") or "").strip()
    if not phone:
        raise SystemExit("配置里缺少 phone")
    password = getpass.getpass("uSMART 登录密码（不会落盘）：").strip()
    if not password:
        raise SystemExit("密码为空")

    # 隐私字段加密用的是「另一套公钥」，与 X-Sign 的私钥不是一对；没有单独给就用同一份。
    privacy_path = Path(cfg.get("privacy_public_key") or cfg["public_key"])
    public_key = load_public_key(privacy_path)
    private_key = load_private_key(Path(cfg["private_key"]))

    def encrypt(text: str) -> str:
        """隐私字段用公钥 RSA 加密后 safeBase64；与 X-Sign 的私钥不是同一套。"""
        return safe_b64(public_key.encrypt(text.encode(), padding.PKCS1v15()))

    # 登录体必须带区域号：86 中国、852 香港、65 新加坡、853 中国澳门、886 中国台湾。
    # 官方 demo 传的是字符串，这里跟随，避免服务端按类型做严格校验。
    payload = {
        "areaCode": str(cfg.get("area_code") or 65),
        "phoneNumber": encrypt(phone),
        "password": encrypt(password),
    }
    print(f"登录环境：{env}  渠道号：{mask(str(cfg['channel']))}  区号：{payload['areaCode']}")
    result = await call(
        client,
        base=ENDPOINTS[env]["trade"],
        path=LOGIN_PATH,
        payload=payload,
        private_key=private_key,
        channel=str(cfg["channel"]),
        debug=debug,
        mode="trade",
    )
    code = result.get("code")
    print(f"HTTP {result.get('_http_status')}  code={code}  msg={result.get('msg')}")
    data = result.get("data") or {}
    token = str(data.get("token") or "").strip()
    if code != 0 or not token:
        diagnose(code)
        if env == "uat":
            print("提示：UAT 域名通常只对登记 IP 开放，未登记时会卡在 TLS 握手超时。")
        return 1
    expiration = data.get("expiration")
    record = {
        "env": env,
        "channel": str(cfg["channel"]),
        "token": token,
        "expiration": expiration,
        "obtained_at": int(time.time()),
    }
    path = Path(cfg.get("token_file") or ".local-secrets/usmart_token.json")
    save_token(path, record)
    print(f"已保存：{path}")
    print(f"token：{mask(token)}  过期时间：{expiration}")
    return 0


def load_session(cfg: dict) -> tuple[str, str, rsa.RSAPrivateKey, str]:
    """读 token 文件并组装后续调用要用的四件套：环境、渠道号、私钥、行情地址。"""
    token_file = Path(cfg.get("token_file") or ".local-secrets/usmart_token.json")
    record = load_token(token_file)
    token = str(record.get("token") or "").strip()
    if not token:
        raise SystemExit(f"{token_file} 里没有 token，先跑 --login")
    env = str(record.get("env") or "prod")
    channel = str(record.get("channel") or cfg.get("channel") or "")
    private_key = load_private_key(Path(cfg["private_key"]))
    return token, env, private_key, channel


async def do_options(client: httpx.AsyncClient, cfg: dict, debug: bool) -> int:
    """期权行情可达性诊断；结论靠对照实验而不是猜代码格式。

    三层证据，缺一层就不能下结论：

    1. **证券池**：`basicinfo` 拉全市场清单，看期权合约是否在册（`type1=5` 是衍生证券）。
    2. **对照**：正股（`usAAPL`）与权证（`usRZLVW`，同为 `type1=5`）都能取到报价，
       证明「衍生证券没有行情」这个假设不成立，问题只可能出在期权本身。
    3. **判定**：`orderbook` 对期权回 `104 get secu failed`——这是「代码不在证券主数据里」，
       与 `806109 权限错误` 是两件事，不能混为一谈。
    """
    token, env, private_key, channel = load_session(cfg)
    base = ENDPOINTS[env]["quote"]
    print(f"环境：{env}  行情地址：{base}  渠道号：{mask(channel)}")

    async def post(path: str, payload: dict) -> dict:
        return await call(
            client,
            base=base,
            path=path,
            payload=payload,
            private_key=private_key,
            channel=channel,
            token=token,
            debug=debug,
        )

    print("\n[1/3] 证券池：basicinfo 里有没有期权合约")
    info = await post(BASICINFO_PATH, {"market": "us"})
    rows = (info.get("data") or {}).get("list") or []
    print(f"  美股证券总数 {len(rows)}  code={info.get('code')} msg={info.get('msg')}")
    by_type: dict[object, int] = {}
    for row in rows:
        key = row.get("type1")
        by_type[key] = by_type.get(key, 0) + 1
    print(f"  type1 分布：{by_type}（5=衍生证券，1=股票，2=基金，6=指数）")
    # 期权代码形如「正股代码 + 6 位到期日 + C/P + 6 位行权价」，在清单里会以正股开头。
    # 只按正股前缀找是不够的：这里直接找「像期权」的条目，避免把权证误当期权。
    option_like = [
        row
        for row in rows
        if len(str(row.get("symbol") or "")) > 12
        and str(row.get("symbol") or "")[-7:-6] in ("C", "P")
        and str(row.get("symbol") or "")[-6:].isdigit()
    ]
    print(f"  形似期权的条目：{len(option_like)} 条")
    if option_like:
        for row in option_like[:5]:
            print("   ", row)
    print(
        "  type1=5 样例："
        + ", ".join(str(r.get("symbol")) for r in rows if r.get("type1") == 5)[:160]
        + "（美股 5 类是权证/单位，不是期权）"
    )

    print("\n[2/3] 对照：正股 / 权证 / 期权 三种标的的 orderbook 与 realtime")
    for code in OPTION_PROBES:
        book = await post(ORDERBOOK_PATH, {"secuId": code})
        quote = await post(REALTIME_PATH, {"secuIds": [code]})
        row = ((quote.get("data") or {}).get("list") or [{}])[0]
        print(
            f"  {code:<22} orderbook code={book.get('code')!s:<4} msg={book.get('msg')!s:<18}"
            f" | realtime price={row.get('latestPrice')!s:<8} bid={row.get('bidPrice')!s:<8}"
            f" status={row.get('trdStatus')}"
        )

    print("\n[3/3] optionchain 参数试探（路径存在，但参数未知）")
    guesses = [
        {"market": "us", "symbol": "AAPL"},
        {"market": "us", "secuId": "usAAPL"},
        {"market": "us", "symbol": "AAPL", "expiry": "20261218"},
        {"market": "us", "secuId": "usAAPL", "expiryDate": "20261218"},
        {"market": "us", "secuId": "usAAPL", "expireDate": "2026-12-18"},
    ]
    for payload in guesses:
        result = await post(OPTIONCHAIN_PATH, payload)
        shown = json.dumps(payload, ensure_ascii=False)
        print(f"  {shown:<58} code={result.get('code')} msg={result.get('msg')}")

    print(
        "\n结论读法：\n"
        "  · 期权 orderbook 回 `104 get secu failed` 而权证能出价 → 合约不在证券主数据里，\n"
        "    不是代码格式问题；\n"
        "  · `basicinfo` 无任何期权合约、`optionchain` 全参数回 806000 →\n"
        "    期权行情服务未对该渠道开放；\n"
        "  · 与 `806109 权限错误` 区分：后者才是「有接口但账号没权限」，这里连证券都查不到。\n"
        "  下一步只能向平台要「期权 secuId 编码规则 + optionchain 请求参数」或确认是否需单独开通。"
    )
    return 0


async def do_probe(client: httpx.AsyncClient, cfg: dict, debug: bool) -> int:
    token, env, private_key, channel = load_session(cfg)
    base = ENDPOINTS[env]["quote"]
    print(f"环境：{env}  行情地址：{base}  渠道号：{mask(channel)}")

    print("\n[1/3] 实时快照（看源端年龄）")
    result = await call(
        client,
        base=base,
        path=REALTIME_PATH,
        payload={"secuIds": PROBES},
        private_key=private_key,
        channel=channel,
        token=token,
        debug=debug,
    )
    if result.get("code") != 0:
        code = result.get("code")
        msg = result.get("msg")
        status = result.get("_http_status")
        print(f"  失败：code={code} msg={msg}（HTTP {status}）")
    else:
        rows = (result.get("data") or {}).get("list") or []
        print(f"  请求 {len(PROBES)} 只 → 返回 {len(rows)} 只")
        for item in rows:
            market = str(item.get("market") or "")
            age = describe_age(item.get("latestTime") or 0, market)
            print(
                f"  {market}{item.get('symbol'):<8} 价 {item.get('latestPrice')!s:<10}"
                f" 昨收 {item.get('preClose')!s:<10} {age}"
            )

    print("\n[2/3] 市场状态")
    for market in ("hk", "sh", "us"):
        state = await call(
            client,
            base=base,
            path=MARKETSTATE_PATH,
            payload={"market": market},
            private_key=private_key,
            channel=channel,
            token=token,
        )
        data = state.get("data") or {}
        print(
            f"  {market}: code={state.get('code')} status={data.get('status')}"
            f" tradingDayType={data.get('tradingDayType')} desc={data.get('desc')}"
        )

    print("\n[3/3] 历史 K 线（探测 count 上限与复权）")
    for count in (100, 400, 1000):
        result = await call(
            client,
            base=base,
            path=KLINE_PATH,
            payload={"secuId": "hk00700", "type": 7, "start": 0, "right": 0, "count": count},
            private_key=private_key,
            channel=channel,
            token=token,
        )
        rows = (result.get("data") or {}).get("list") or []
        first = rows[0].get("latestTime") if rows else None
        last = rows[-1].get("latestTime") if rows else None
        print(
            f"  请求 count={count:<5} code={result.get('code')} 返回 {len(rows):<4} 根"
            f" 区间 {first} ~ {last}"
        )
    return 0


def load_config(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"读取配置失败：{exc}\n请先创建 {path}") from exc


def load_token(path: Path) -> dict:
    """读 token 文件；放在同步函数里，避免在事件循环内做阻塞 IO。"""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"读取 token 失败（先跑 --login）：{exc}") from exc


def save_token(path: Path, record: dict) -> None:
    """写 token 并收紧权限；失败只影响下次启动，不影响本次调用。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        path.chmod(0o600)
    except OSError as exc:
        print(f"警告：token 写入 {path} 失败：{exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(".local-secrets/usmart.json"))
    parser.add_argument("--login", action="store_true", help="交互登录并把 token 存文件")
    parser.add_argument(
        "--options", action="store_true", help="期权行情可达性诊断（证券池/对照/接口试探）"
    )
    parser.add_argument("--env", choices=["prod", "uat"], default="prod")
    parser.add_argument("--debug", action="store_true", help="打印签名原文与签名值")
    args = parser.parse_args()

    cfg = load_config(args.config)
    cfg.setdefault("env", args.env)

    async def runner() -> int:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            if args.login:
                return await do_login(client, cfg, args.env, args.debug)
            if args.options:
                return await do_options(client, cfg, args.debug)
            return await do_probe(client, cfg, args.debug)

    raise SystemExit(asyncio.run(runner()))


if __name__ == "__main__":
    main()
