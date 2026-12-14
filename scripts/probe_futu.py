"""富途 OpenAPI 权限与时效探针；只读，不涉及任何交易接口。

用途是回答一个具体问题：**当前这个账号，对港股、美股、A 股各自拿到了什么行情权限，
拿到的报价源端延迟是多少秒**。这两件事决定了它能不能替代现有的腾讯/新浪源。

用法：

    python scripts/probe_futu.py --token <access_token>
    TR_FUTU_ACCESS_TOKEN=<access_token> python scripts/probe_futu.py

Token 从富途 OAuth 2.0 换取；本脚本只在内存里使用，输出时只显示前 6 位。

判断口径：

- `level` 为 `NONE` 时，可能是「无权限」，也可能是「只有延时权限」——富途文档明确
  延时权限也会映射成 `NONE`，所以 `NONE` 不等于「查不到」，要以快照能否返回为准。
- 源端年龄 = 接收时刻 - `update_time`。这是**实测证据**，不是供应商声明：
  港股若在 900 秒上下，说明拿到的是 15 分钟延迟档；在个位数则是实时档。
- `open_api_granted=false` 或额度为 0 时，接口仍返回 `ret_code=0`，但一切权限都是
  `NONE`。这种情况是「授权没开」，不是「没权限」，两者要分开看。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

# 复用后端的 Token 续期实现（含超时、失败回退、写回文件），避免脚本内再写一份。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))
from cross_market.modules.market_data.infrastructure.futu_token import (  # noqa: E402
    FutuTokenStore,
)

PERMISSIONS_URL = "https://webapi.futunn.com/api/v1.0/quote/permissions"
SNAPSHOT_URL = "https://webapi.futunn.com/api/v1.0/quote/snapshot"
# 每个市场取一个代表标的：茅台、腾讯、苹果。
PROBES = [("CN", "SH.600519"), ("HK", "HK.00700"), ("US", "US.AAPL")]
TIMEOUT = 15


def mask(token: str) -> str:
    return f"{token[:6]}…（{len(token)} 位）" if len(token) > 6 else "（过短）"


async def get(client: httpx.AsyncClient, token: str, url: str, **kwargs) -> dict:
    response = await client.request(
        kwargs.pop("method", "GET"),
        url,
        headers={"Authorization": f"Bearer {token}"},
        timeout=httpx.Timeout(TIMEOUT, connect=5),
        **kwargs,
    )
    try:
        payload = response.json()
    except ValueError:
        return {"_http_status": response.status_code, "_body": response.text[:200]}
    payload["_http_status"] = response.status_code
    return payload


def describe_permissions(payload: dict) -> None:
    if payload.get("ret_code") != 0:
        print(
            f"  权限查询失败：ret_code={payload.get('ret_code')} {payload.get('ret_msg')}"
            f"（HTTP {payload.get('_http_status')}）"
        )
        return
    data = payload.get("data") or {}
    granted = data.get("open_api_granted")
    quotas = data.get("quotas") or {}
    print(f"  OpenAPI 授权：{'已开通' if granted else '未开通'}")
    print(
        f"  额度上限：订阅 {quotas.get('sub_limit')} / 历史K线 {quotas.get('history_kline_limit')}"
    )
    if not granted:
        print("  → 未开通时所有权限都会是 NONE，下面的等级不代表真实能力")
    wanted = {"HK", "US", "CN"}
    for group in data.get("markets") or []:
        if group.get("market") not in wanted:
            continue
        items = [item for item in group.get("items") or [] if item.get("category") == "stock"]
        summary = ", ".join(
            f"{item.get('exchange') or item.get('key')}={item.get('level')}" for item in items
        )
        print(f"  {group.get('market')} 证券：{summary or '（无条目）'}")


def describe_snapshots(payload: dict) -> None:
    if payload.get("ret_code") != 0:
        print(
            f"  快照失败：ret_code={payload.get('ret_code')} {payload.get('ret_msg')}"
            f"（HTTP {payload.get('_http_status')}）"
        )
        for skipped in payload.get("skipped") or []:
            print(f"    skipped {skipped.get('code')}: {skipped.get('reason')}")
        return
    received_at = datetime.now(UTC)
    for item in (payload.get("data") or {}).get("snapshot_list") or []:
        update_ms = item.get("update_time") or 0
        if update_ms:
            age = (received_at - datetime.fromtimestamp(update_ms / 1000, tz=UTC)).total_seconds()
            age_text = f"{age:.1f} 秒"
        else:
            age_text = "无 update_time"
        print(
            f"  {item.get('code'):<12} {str(item.get('sc_name') or item.get('name'))[:12]:<14}"
            f" 价 {item.get('last_price')!s:<10} 昨收 {item.get('prev_close_price')!s:<10}"
            f" 源端年龄 {age_text}"
        )
    for skipped in payload.get("skipped") or []:
        print(f"  skipped {skipped.get('code')}: {skipped.get('reason')}")


async def run(token: str, *, refresh_path: Path | None = None) -> int:
    async with httpx.AsyncClient(follow_redirects=False) as client:
        if refresh_path is not None:
            token = await renew(client, token, refresh_path)
        print(f"Token：{mask(token)}")
        print("\n[1/2] 行情权限")
        permissions = await get(client, token, PERMISSIONS_URL)
        describe_permissions(permissions)

        print("\n[2/2] 快照与源端时效")
        snapshots = await get(
            client,
            token,
            SNAPSHOT_URL,
            method="POST",
            json={"code_list": [code for _, code in PROBES]},
        )
        describe_snapshots(snapshots)

        failed = permissions.get("ret_code") != 0 or snapshots.get("ret_code") != 0
        print("\n结论：" + ("存在失败项，见上" if failed else "两项均返回成功"))
        return 1 if failed else 0


async def renew(client: httpx.AsyncClient, token: str, path: Path) -> str:
    """用文件里的 refresh_token 换新 AccessToken；失败时沿用原 Token。

    失败不中断：上层拿到 401 会给出明确原因，比在这里直接退出更有信息量。
    """
    store = FutuTokenStore(client, path=path)
    if not store.refreshable:
        print("Token 已过期，且文件里没有 refresh_token：需要重新运行 scripts/futu_login.py")
        return token
    renewed = await store.refresh()
    if renewed and renewed != token:
        print(f"已用 refresh_token 续期：{mask(renewed)}")
        return renewed
    print("续期失败，沿用原 Token（下面大概率返回 401）：请重新运行 scripts/futu_login.py")
    return token


def load_token(path: Path) -> tuple[str, int | None]:
    """从 futu_login.py 保存的文件里取 Token 与过期时刻。"""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"读取 Token 文件失败：{exc}") from exc
    token = str(record.get("access_token") or "").strip()
    if not token:
        raise SystemExit(f"{path} 里没有 access_token")
    expires_at = record.get("expires_at")
    return token, expires_at if isinstance(expires_at, int) else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--token", default=os.environ.get("TR_FUTU_ACCESS_TOKEN", ""))
    parser.add_argument(
        "--token-file",
        type=Path,
        default=None,
        help="读取 scripts/futu_login.py 保存的 Token 文件（过期时自动用 refresh_token 续期）",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="强制用 refresh_token 续期一次，即使当前 Token 尚未过期",
    )
    args = parser.parse_args()

    refresh_path: Path | None = None
    if args.token_file:
        token, expires_at = load_token(args.token_file)
        expired = expires_at is not None and expires_at <= int(time.time())
        if expired:
            print("Token 已过期，尝试用 refresh_token 续期……")
            refresh_path = args.token_file
        elif args.refresh:
            refresh_path = args.token_file
    else:
        token = (args.token or "").strip()

    if not token:
        parser.error(
            "缺少 AccessToken：用 --token / --token-file 传入，或设置 TR_FUTU_ACCESS_TOKEN"
        )
    raise SystemExit(asyncio.run(run(token, refresh_path=refresh_path)))


if __name__ == "__main__":
    main()
