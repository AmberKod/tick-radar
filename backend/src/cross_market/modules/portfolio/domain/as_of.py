import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from .replay import Fact, Result, formatted, replay


class AsOfAuditError(ValueError):
    pass


@dataclass(frozen=True)
class FrozenFactEvent:
    id: str
    account_id: str
    sequence: int
    kind: str
    occurred_at: datetime
    created_at: datetime
    status: str
    reversal_of_id: str | None
    reversed_by_id: str | None
    fact: Fact


@dataclass(frozen=True)
class ResultSelection:
    result: Result
    included_entry_ids: list[str]
    reversed_entry_ids: list[str]
    excluded_late_entry_count: int
    audit_sha256: str


def _utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("历史重放要求带时区的时间")
    return value.astimezone(UTC)


def _audit_payload(event: FrozenFactEvent) -> dict:
    fact = event.fact
    return {
        "id": event.id,
        "sequence": event.sequence,
        "kind": event.kind,
        "occurred_at": _utc(event.occurred_at).isoformat(timespec="microseconds"),
        "created_at": _utc(event.created_at).isoformat(timespec="microseconds"),
        "security_id": fact.security_id,
        **(
            {
                "split_new_shares": fact.split_new_shares,
                "split_old_shares": fact.split_old_shares,
                "split_quantity_step": formatted(fact.split_quantity_step),
            }
            if fact.split_new_shares is not None
            else {}
        ),
        **{
            key: formatted(getattr(fact, key))
            for key in ("quantity", "price", "amount", "fee", "tax")
        },
    }


def _resolve_audit(
    original: FrozenFactEvent, refs: list[FrozenFactEvent]
) -> FrozenFactEvent | None:
    if original.reversal_of_id is None:
        if original.status == "ACTIVE" and original.reversed_by_id is None and not refs:
            return None
        if original.status == "REVERSED" and len(refs) == 1:
            audit = refs[0]
            if (
                audit.id == original.reversed_by_id
                and audit.account_id == original.account_id
                and audit.kind == "REVERSAL"
                and audit.status == "ACTIVE"
                and audit.reversed_by_id is None
            ):
                return audit
    raise AsOfAuditError("原流水与冲正记录的关联缺失、重复或不一致")


def select_records(
    records: Iterable[FrozenFactEvent],
    *,
    account_id: str,
    cutoff: datetime,
    known_at: datetime,
    view: Literal["RECORDED", "RESTATED"],
) -> ResultSelection:
    cutoff, known_at = _utc(cutoff), _utc(known_at)
    records = list(records)
    if (
        len({event.id for event in records}) != len(records)
        or len({event.sequence for event in records}) != len(records)
        or any(event.account_id != account_id for event in records)
    ):
        raise AsOfAuditError("账户流水的账户、标识或序号不一致")

    refs: dict[str, list[FrozenFactEvent]] = defaultdict(list)
    for event in records:
        if event.reversal_of_id is not None:
            refs[event.reversal_of_id].append(event)

    included, reversed_ids, payload = [], [], []
    excluded_late = 0
    for event in sorted(records, key=lambda event: event.sequence):
        if event.kind == "REVERSAL" or _utc(event.occurred_at) > cutoff:
            continue
        if _utc(event.created_at) > known_at:
            excluded_late += 1
            continue
        audit = _resolve_audit(event, refs.get(event.id, []))
        effective = (
            audit is not None
            and _utc(audit.created_at) <= known_at
            and (view == "RESTATED" or _utc(audit.occurred_at) <= known_at)
        )
        if effective:
            reversed_ids.append(event.id)
        else:
            included.append(event)
        # 摘要只纳入知悉窗口内的事实及已生效的冲正关系。
        payload.append(
            {
                **_audit_payload(event),
                "effective_status": "REVERSED" if effective else "ACTIVE",
                "reversal": _audit_payload(audit) if effective else None,
            }
        )

    ordered = sorted(included, key=lambda event: (_utc(event.occurred_at), event.sequence))
    result = replay(event.fact for event in ordered)
    canonical = json.dumps(
        {"policy_version": "as-of-v1", "account_id": account_id, "entries": payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    return ResultSelection(
        result=result,
        included_entry_ids=[event.id for event in included],
        reversed_entry_ids=reversed_ids,
        excluded_late_entry_count=excluded_late,
        audit_sha256=sha256(canonical.encode("utf-8")).hexdigest(),
    )
