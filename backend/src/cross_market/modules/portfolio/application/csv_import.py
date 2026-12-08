"""标准 CSV 账本导入：解析/预览纯只读，确认后在单一保存点内全部写入。"""
from __future__ import annotations

import csv
import io
from uuid import UUID, uuid5

from pydantic import ValidationError
from sqlalchemy import select

from cross_market.modules.portfolio.application.accounts import account
from cross_market.modules.portfolio.application.ledger import create_entry
from cross_market.modules.portfolio.application.schemas import PortfolioEntryCreate
from cross_market.modules.securities.infrastructure.models import Security
from cross_market.shared.exceptions import AppError

CSV_HEADERS = (
    "occurred_at",
    "kind",
    "symbol",
    "quantity",
    "price",
    "amount",
    "fee",
    "tax",
    "split_new_shares",
    "split_old_shares",
    "note",
)
MAX_CSV_CHARS = 1_000_000
MAX_IMPORT_ROWS = 200


def _parse_csv(csv_text: str) -> list[tuple[int, dict[str, str]]]:
    if not csv_text or len(csv_text) > MAX_CSV_CHARS:
        raise AppError(422, "CSV_SIZE_INVALID", "CSV不能为空且不能超过1MB")
    try:
        reader = csv.DictReader(io.StringIO(csv_text, newline=""))
        if tuple(reader.fieldnames or ()) != CSV_HEADERS:
            raise AppError(422, "CSV_HEADER_INVALID", "CSV表头不匹配，请下载并使用标准模板")
        parsed: list[tuple[int, dict[str, str]]] = []
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                parsed.append((line_number, {}))
            elif not all(not (value or "").strip() for value in row.values()):
                normalized = {key: (value or "").strip() for key, value in row.items()}
                parsed.append((line_number, normalized))
            if len(parsed) > MAX_IMPORT_ROWS:
                raise AppError(422, "CSV_ROW_LIMIT", f"CSV最多导入{MAX_IMPORT_ROWS}条流水")
    except csv.Error as exc:
        raise AppError(422, "CSV_PARSE_ERROR", "CSV格式无效") from exc
    if not parsed:
        raise AppError(422, "CSV_EMPTY", "CSV中没有可导入的流水")
    return parsed


def _entry_payload(row: dict[str, str], request_id: str, securities: dict[str, Security]):
    kind = row.get("kind", "").upper()
    symbol = row.get("symbol", "").upper()
    security = securities.get(symbol) if symbol else None
    if symbol and security is None:
        raise ValueError(f"证券 {symbol} 尚未登记，请先登记证券后重新预览")
    if security is not None and (security.status != "ACTIVE" or security.asset_class != "EQUITY"):
        raise ValueError(f"证券 {symbol} 已停用或不可用于法币账本")
    body = {
        "request_id": request_id,
        "kind": kind,
        "occurred_at": row.get("occurred_at", ""),
        "security_id": security.id if security else None,
        "quantity": row.get("quantity") or "0",
        "price": row.get("price") or "0",
        "amount": row.get("amount") or "0",
        "fee": row.get("fee") or "0",
        "tax": row.get("tax") or "0",
        "split_new_shares": row.get("split_new_shares") or None,
        "split_old_shares": row.get("split_old_shares") or None,
        "note": row.get("note", ""),
    }
    return PortfolioEntryCreate.model_validate(body)


async def preview_import(session, account_id: str, batch_id: str, csv_text: str):
    owner = await account(session, account_id)
    parsed = _parse_csv(csv_text)
    symbols = sorted({row.get("symbol", "").upper() for _, row in parsed if row.get("symbol")})
    records = (
        await session.scalars(select(Security).where(Security.symbol.in_(symbols)))
        if symbols
        else []
    )
    securities = {row.symbol: row for row in records}
    results = []
    seen_rows: dict[tuple[tuple[str, str], ...], int] = {}
    namespace = UUID(batch_id)
    for line_number, row in parsed:
        errors: list[str] = []
        entry = None
        if not row:
            errors.append("列数与模板不一致")
        else:
            try:
                entry = _entry_payload(row, str(uuid5(namespace, str(line_number))), securities)
                if entry.security_id:
                    security = next(
                        item for item in securities.values() if item.id == entry.security_id
                    )
                    if security.currency != owner.currency:
                        errors.append(f"账户币种为{owner.currency}，证券{security.symbol}币种为{security.currency}")
                row_key = tuple(sorted(row.items()))
                if row_key in seen_rows:
                    errors.append(f"与第{seen_rows[row_key]}行内容完全重复；如为不同流水，请修正发生时间、备注或交易字段")
                else:
                    seen_rows[row_key] = line_number
            except (ValidationError, ValueError) as exc:
                if isinstance(exc, ValidationError):
                    errors.append("流水字段与类型不匹配，请检查必填字段、日期时间和数值格式")
                else:
                    errors.append(str(exc))
        results.append({
            "line_number": line_number,
            "valid": not errors,
            "errors": errors,
            "entry": entry.model_dump(mode="json") if entry and not errors else None,
            "symbol": row.get("symbol", "") if row else "",
        })
    return {
        "account_id": account_id,
        "account_currency": owner.currency,
        "batch_id": batch_id,
        "total_rows": len(results),
        "valid_rows": sum(item["valid"] for item in results),
        "invalid_rows": sum(not item["valid"] for item in results),
        "items": results,
    }


async def commit_import(session, account_id: str, batch_id: str, csv_text: str):
    preview = await preview_import(session, account_id, batch_id, csv_text)
    if preview["invalid_rows"]:
        return {"committed": False, "imported": 0, "preview": preview}
    imported = []
    try:
        async with session.begin_nested():
            for item in preview["items"]:
                body = PortfolioEntryCreate.model_validate(item["entry"])
                imported.append(await create_entry(session, account_id, body))
    except Exception:
        # 任意一行失败，保存点回滚整个批次，不能留下半批事实。
        raise
    return {"committed": True, "imported": len(imported), "preview": preview}
