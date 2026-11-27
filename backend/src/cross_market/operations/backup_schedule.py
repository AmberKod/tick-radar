"""定时备份编排：创建、校验、周期性隔离恢复、镜像副本与保留策略。

保留策略会删除文件，因此只作用于由本入口初始化、带有标记文件的目录；
按需备份（迁移前恢复点等）所在的目录不会被接管。
只删除“文件名符合约定、且能用当前密钥认证”的归档；认证失败的文件一律保留并报告。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cross_market.operations import backup as b

ARCHIVE_NAME = re.compile(r"(\d{8}T\d{6})_(\d{6})Z\.trbk")
DEFAULT_SCHEDULED = Path("artifacts/backups/scheduled")
STATUS_NAME = "last-run.json"
STATUS_SCHEMA = "backup-schedule-status/1"
MARKER_NAME = ".tickradar-scheduled-backups"
MARKER_TEXT = (
    "本目录由 TickRadar 定时备份管理：保留策略会自动删除其中过期的 .trbk 归档。\n"
    "不要把需要长期保留的按需备份放在这里。\n"
)
# 文件名时间与归档内认证过的创建时间允许的最大偏差。
NAME_TOLERANCE_SECONDS = 60

Clock = Callable[[], datetime]


def _now() -> datetime:
    return datetime.now(UTC)


def archive_time(path: Path) -> datetime | None:
    match = ARCHIVE_NAME.fullmatch(path.name)
    if not match:
        return None
    try:
        return datetime.strptime(match[1] + match[2], "%Y%m%dT%H%M%S%f").replace(tzinfo=UTC)
    except ValueError:
        return None


def claim_directory(directory: Path, *, create: bool = True) -> None:
    """把目录登记为定时备份目录；已有归档但没有标记的目录拒绝接管。

    create=False 用于镜像目录：目录必须已存在。盘或挂载点不可用时应当失败，
    而不是在本机磁盘上悄悄建出一个同名目录。
    """
    marker = directory / MARKER_NAME
    try:
        if marker.is_file():
            return
        if create:
            directory.mkdir(parents=True, exist_ok=True)
        elif not directory.is_dir():
            raise b.BackupError("镜像目录不存在或不可访问；请先手动创建，程序不会自动创建")
        occupied = any(archive_time(path) is not None for path in directory.iterdir())
    except OSError:
        raise b.BackupError("无法访问或创建定时备份目录") from None
    if occupied:
        raise b.BackupError(
            "目录中已有不是由定时备份写入的归档，拒绝接管；请改用独立的空目录"
        )
    try:
        marker.write_text(MARKER_TEXT, encoding="utf-8")
    except OSError:
        raise b.BackupError("无法写入定时备份目录标记") from None


def _authentic(key: bytes, path: Path, stamp: datetime) -> bool:
    """能用当前密钥解密，且认证过的创建时间与文件名一致，才视为本工具的有效归档。"""
    try:
        archive = b.decrypt_archive(key, b._read_archive(path))
        created = datetime.fromisoformat(archive.header["created_at"])
    except (b.BackupError, ValueError):
        return False
    return abs((stamp - created).total_seconds()) <= NAME_TOLERANCE_SECONDS


def _validate_keep(keep_daily, keep_monthly) -> None:
    for name, value, minimum, maximum in (
        ("keep_daily", keep_daily, 1, 3660),
        ("keep_monthly", keep_monthly, 0, 600),
    ):
        if type(value) is not int or not minimum <= value <= maximum:
            raise b.BackupError(f"{name} 须为 {minimum} 至 {maximum} 的整数")


def plan_retention(
    key: bytes, directory: Path, keep_daily: int = 30, keep_monthly: int = 12
) -> dict:
    """计算保留计划，不删除任何文件。

    按文件名的 UTC 时间从新到旧：最近 keep_daily 个“有备份的日期”各保留当日最新的有效归档，
    最近 keep_monthly 个月份各保留当月最新的有效归档；其余有效归档列入删除。
    """
    _validate_keep(keep_daily, keep_monthly)
    try:
        entries = list(directory.iterdir())
    except OSError:
        raise b.BackupError("无法读取备份目录") from None
    stamped = []
    ignored = 0
    for path in entries:
        stamp = archive_time(path)
        # 符号链接与子目录不属于本工具写入的归档。
        if stamp is None or path.is_symlink() or not path.is_file():
            ignored += 1
            continue
        stamped.append((stamp, path))
    stamped.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    kept, delete, unverified = [], [], []
    days: set = set()
    months: set = set()
    for stamp, path in stamped:
        if not _authentic(key, path, stamp):
            unverified.append(path.name)
            continue
        day, month = stamp.date(), (stamp.year, stamp.month)
        daily = day not in days and len(days) < keep_daily
        monthly = month not in months and len(months) < keep_monthly
        if daily:
            days.add(day)
        if monthly:
            months.add(month)
        (kept if daily or monthly else delete).append(path.name)
    return {"kept": kept, "delete": delete, "unverified": unverified, "ignored": ignored}


def apply_retention(directory: Path, plan: dict) -> int:
    if not (directory / MARKER_NAME).is_file():
        raise b.BackupError("该目录不是定时备份目录，拒绝删除其中的备份")
    removed = 0
    for name in plan["delete"]:
        if not ARCHIVE_NAME.fullmatch(name):
            raise b.BackupError("保留计划包含非归档文件名，拒绝删除")
        try:
            (directory / name).unlink(missing_ok=True)
        except OSError:
            raise b.BackupError("保留策略删除旧备份失败") from None
        removed += 1
    return removed


def _retention_summary(plan: dict, removed: int) -> dict:
    return {
        "kept": len(plan["kept"]),
        "deleted": removed,
        "unverified": plan["unverified"],
        "ignored": plan["ignored"],
    }


def _read_status(path: Path) -> dict:
    try:
        with path.open("rb") as stream:
            value = json.loads(stream.read(1_048_577))
    except (OSError, ValueError, UnicodeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_status(path: Path, status: dict) -> None:
    stage = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".status-", delete=False
        ) as stream:
            stage = Path(stream.name)
            json.dump(status, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stage, path)
        stage = None
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)


def _parse_time(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _mirror_copy(source: Path, mirror: Path) -> None:
    """把归档原样复制到镜像目录并回读比对；不依赖硬链接，便于移动盘或网络盘。"""
    data = b._read_archive(source)
    target = mirror / source.name
    try:
        descriptor = os.open(
            target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
        )
    except FileExistsError:
        raise b.BackupError("镜像目录已存在同名备份，拒绝覆盖") from None
    except OSError:
        raise b.BackupError("无法写入镜像目录") from None
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if b._read_archive(target) != data:
            raise b.BackupError("镜像副本内容不一致")
    except (OSError, b.BackupError):
        # 只清理本次新建的不完整副本。
        target.unlink(missing_ok=True)
        raise b.BackupError("镜像副本写入或校验失败") from None


def _check_layout(key_path: Path, output_dir: Path, mirror: Path | None) -> None:
    output = output_dir.resolve()
    if key_path.resolve().is_relative_to(output):
        raise b.BackupError("密钥不得与备份文件放在同一目录树")
    if mirror is None:
        return
    target = mirror.resolve()
    if target == output or target.is_relative_to(output) or output.is_relative_to(target):
        raise b.BackupError("镜像目录不得与备份目录相同或互相包含")
    if key_path.resolve().is_relative_to(target):
        raise b.BackupError("密钥不得放在镜像目录树内")


def run_scheduled(
    key_path: Path,
    output_dir: Path = DEFAULT_SCHEDULED,
    *,
    keep_daily: int = 30,
    keep_monthly: int = 12,
    restore_check_days: int = 7,
    mirror: Path | None = None,
    runner=None,
    clock: Clock = _now,
) -> dict:
    """执行一次定时备份并写入运行状态；返回状态，是否成功见 last_run.success。

    参数、目录布局错误，以及首次初始化时密钥不可读，都直接抛出且不写任何文件。
    运行中任一步失败都记入状态且不执行保留策略：宁可多留，也不在新备份可疑或镜像未完成时删除旧备份。
    """
    if type(restore_check_days) is not int or not 0 <= restore_check_days <= 365:
        raise b.BackupError("restore_check_days 须为 0 至 365 的整数")
    _validate_keep(keep_daily, keep_monthly)
    _check_layout(key_path, output_dir, mirror)
    if not (output_dir / MARKER_NAME).is_file():
        # 首次初始化前先确认密钥可读：工作目录填错时直接报错，不在错误的位置建目录。
        b.load_key(key_path)
        claim_directory(output_dir)
    status_path = output_dir / STATUS_NAME
    previous = _read_status(status_path)
    started = clock()
    run: dict = {"started_at": started.isoformat(), "success": False, "stage": "prepare"}
    restore_at = previous.get("last_restore_check_at")
    try:
        key = b.load_key(key_path)
        run["stage"] = "create"
        archive = b.create_backup(key_path, output_dir, runner)
        run["archive"] = archive.name
        run["stage"] = "verify"
        info = b.inspect_archive(key_path, archive)
        run["schema_revision"] = info["header"]["schema_revision"]
        run["dump_bytes"] = info["dump_bytes"]
        last_restore = _parse_time(restore_at)
        due = restore_check_days > 0 and (
            last_restore is None or started - last_restore >= timedelta(days=restore_check_days)
        )
        run["restore_check"] = False
        if due:
            run["stage"] = "restore_check"
            b.restore_check(key_path, archive, runner)
            run["restore_check"] = True
            restore_at = clock().isoformat()
        run["mirror"] = False
        if mirror is not None:
            # 镜像盘不可用属于运行期故障：本地备份已完成，这里只把本次运行记为失败。
            run["stage"] = "mirror"
            claim_directory(mirror, create=False)
            _mirror_copy(archive, mirror)
            run["mirror"] = True
        run["stage"] = "retention"
        plan = plan_retention(key, output_dir, keep_daily, keep_monthly)
        if archive.name not in plan["kept"]:
            raise b.BackupError("保留计划未包含本次新备份，拒绝删除")
        run["retention"] = _retention_summary(plan, apply_retention(output_dir, plan))
        if mirror is not None:
            mirror_plan = plan_retention(key, mirror, keep_daily, keep_monthly)
            if archive.name not in mirror_plan["kept"]:
                raise b.BackupError("镜像保留计划未包含本次新备份，拒绝删除")
            run["mirror_retention"] = _retention_summary(
                mirror_plan, apply_retention(mirror, mirror_plan)
            )
        run["stage"] = "done"
        run["success"] = True
    except b.BackupError as exc:
        run["error"] = str(exc)
    except OSError:
        run["error"] = "文件操作失败"
    finally:
        run.setdefault("error", None if run["success"] else "未预期的内部错误")
        run["finished_at"] = clock().isoformat()
        failures = previous.get("consecutive_failures", 0)
        status = {
            "schema": STATUS_SCHEMA,
            "last_run": run,
            "last_success_at": run["finished_at"]
            if run["success"]
            else previous.get("last_success_at"),
            "last_success_archive": run.get("archive")
            if run["success"]
            else previous.get("last_success_archive"),
            "last_restore_check_at": restore_at,
            "consecutive_failures": 0
            if run["success"]
            else (failures if type(failures) is int else 0) + 1,
        }
        try:
            _write_status(status_path, status)
        except OSError:
            # 状态写不进去不能掩盖备份本身的结果，由调用方决定退出码。
            status["status_write_failed"] = True
    return status


def check_status(directory: Path, max_age_hours: float = 36, clock: Clock = _now) -> dict:
    """供外部监控调用：最近一次成功的定时备份是否仍在时限内。"""
    if not 0 < max_age_hours <= 24 * 366:
        raise b.BackupError("max_age_hours 超出范围")
    status = _read_status(directory / STATUS_NAME)
    if not status:
        raise b.BackupError("没有可读的定时备份运行记录")
    last = _parse_time(status.get("last_success_at"))
    age = None if last is None else round((clock() - last).total_seconds() / 3600, 2)
    last_run = status.get("last_run") if isinstance(status.get("last_run"), dict) else {}
    return {
        "fresh": age is not None and 0 <= age <= max_age_hours,
        "age_hours": age,
        "max_age_hours": max_age_hours,
        "last_success_at": status.get("last_success_at"),
        "last_success_archive": status.get("last_success_archive"),
        "last_restore_check_at": status.get("last_restore_check_at"),
        "consecutive_failures": status.get("consecutive_failures"),
        "last_run_success": last_run.get("success"),
        "last_run_error": last_run.get("error"),
    }
