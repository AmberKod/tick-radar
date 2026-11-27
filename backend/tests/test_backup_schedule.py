import hashlib
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

pytest.importorskip("cryptography", reason="备份回归需要安装 backend[backup]")

from test_backup import DUMP, IMAGE, RestoreRunner, SourceRunner  # noqa: E402

from cross_market.operations import backup as b  # noqa: E402
from cross_market.operations import backup_schedule as s  # noqa: E402

NOW = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)


class Runner:
    """定时备份同时用到源库导出与隔离恢复；按命令特征分派给已有的两个模拟器。"""

    def __init__(self, *, fail_restore=None, source=None):
        self.source = source or SourceRunner()
        self.restore = RestoreRunner(fail_at=fail_restore)

    @property
    def restores(self):
        return sum(args[0] == "create" for args, _ in self.restore.calls)

    def run(self, args, **kwargs):
        restore = (
            args[0] in {"create", "start", "rm"}
            or (args[0] == "ps" and "-a" in args)
            or (args[0] == "inspect" and b.OWNER_LABEL in args[2])
            or args[-1] in (b.RESTORE_SQL, b.RESTORE_DUMP)
        )
        return (self.restore if restore else self.source).run(args, **kwargs)


def make_key(tmp_path):
    path = tmp_path / "secret" / "key"
    b.init_key(path)
    return path


def put(directory, key_path, when, *, created=None, corrupt=False, claim=True):
    """写入一个按约定命名的归档；created 用于制造文件名与内部时间不一致的情况。

    claim=False 模拟不是由定时备份管理的目录（例如迁移前恢复点所在目录）。
    """
    if claim:
        s.claim_directory(directory)
    header = {
        "format": "TRBK001",
        "created_at": (created or when).isoformat(),
        "source_database": "tick_radar",
        "mysql_image_id": IMAGE,
        "schema_revision": "0002",
        "dump_sha256": hashlib.sha256(DUMP).hexdigest(),
    }
    data = bytearray(b.encrypt_archive(b.load_key(key_path), header, DUMP))
    if corrupt:
        data[-1] ^= 1
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (when.strftime("%Y%m%dT%H%M%S_%fZ") + ".trbk")
    target.write_bytes(bytes(data))
    return target.name


def names_in(directory):
    return {path.name for path in directory.iterdir()}


def test_claim_directory_marks_directories_without_archives_only(tmp_path):
    fresh = tmp_path / "a" / "b"
    s.claim_directory(fresh)
    marker = fresh / s.MARKER_NAME
    assert "自动删除" in marker.read_text(encoding="utf-8")
    # 幂等：已有标记不改写。
    marker.write_text("用户备注", encoding="utf-8")
    s.claim_directory(fresh)
    assert marker.read_text(encoding="utf-8") == "用户备注"
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "readme.txt").write_text("x", encoding="utf-8")
    s.claim_directory(notes)
    assert (notes / s.MARKER_NAME).is_file()
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    with pytest.raises(b.BackupError):
        s.claim_directory(blocked)


def test_retention_keeps_latest_per_day_and_month_and_deletes_the_rest(tmp_path):
    key_path, directory = make_key(tmp_path), tmp_path / "scheduled"
    names = {}
    for label, when in {
        "today_late": NOW,
        "today_early": NOW - timedelta(hours=2),
        "yesterday": NOW - timedelta(days=1),
        "two_days": NOW - timedelta(days=2),
        "october_late": datetime(2026, 10, 31, 3, tzinfo=UTC),
        "october_early": datetime(2026, 10, 1, 3, tzinfo=UTC),
        "september": datetime(2026, 9, 15, 3, tzinfo=UTC),
        "august": datetime(2026, 8, 15, 3, tzinfo=UTC),
    }.items():
        names[label] = put(directory, key_path, when)
    plan = s.plan_retention(b.load_key(key_path), directory, keep_daily=2, keep_monthly=3)
    # 日：今天与昨天各取最新；月：11、10、9 月各取最新。
    assert set(plan["kept"]) == {
        names["today_late"],
        names["yesterday"],
        names["october_late"],
        names["september"],
    }
    assert set(plan["delete"]) == {
        names["today_early"],
        names["two_days"],
        names["october_early"],
        names["august"],
    }
    # 计划本身不删除任何文件。
    assert plan["unverified"] == [] and names_in(directory) == {*names.values(), s.MARKER_NAME}
    assert s.apply_retention(directory, plan) == 4
    assert names_in(directory) == {*plan["kept"], s.MARKER_NAME}
    # 幂等：再次计算不再有可删除项。
    again = s.plan_retention(b.load_key(key_path), directory, keep_daily=2, keep_monthly=3)
    assert again["delete"] == [] and set(again["kept"]) == set(plan["kept"])


def test_retention_counts_days_with_backups_not_calendar_age(tmp_path):
    # 机器长期停用后，旧备份不会仅因为时间流逝而被删除：只有更新的备份把它挤出名额才删。
    key_path, directory = make_key(tmp_path), tmp_path / "scheduled"
    names = [put(directory, key_path, datetime(2021, 1, day, 3, tzinfo=UTC)) for day in (1, 2, 3)]
    plan = s.plan_retention(b.load_key(key_path), directory, keep_daily=30, keep_monthly=12)
    assert set(plan["kept"]) == set(names) and plan["delete"] == []


def test_retention_never_deletes_or_trusts_unverifiable_files(tmp_path):
    key_path, directory = make_key(tmp_path), tmp_path / "scheduled"
    corrupt = put(directory, key_path, NOW, corrupt=True)
    renamed = put(directory, key_path, NOW - timedelta(hours=1), created=NOW - timedelta(days=9))
    good = put(directory, key_path, NOW - timedelta(hours=2))
    older = put(directory, key_path, NOW - timedelta(hours=3))
    other_key = tmp_path / "other" / "key"
    b.init_key(other_key)
    foreign = put(directory, other_key, NOW - timedelta(hours=4))
    (directory / "negative-abc.trbk").write_bytes(b"x")
    (directory / "20261126T030000_000000Z.trbk.bak").write_bytes(b"x")
    (directory / s.STATUS_NAME).write_text("{}", encoding="utf-8")
    (directory / "20261101T030000_000000Z.trbk").mkdir()
    before = names_in(directory)
    plan = s.plan_retention(b.load_key(key_path), directory, keep_daily=1, keep_monthly=0)
    # 损坏、文件名与内部时间不符、其他密钥加密的文件都不算数，也都不删除。
    assert plan["kept"] == [good] and plan["delete"] == [older]
    # 忽略项：两个不合约定的文件名、状态文件、同名子目录和目录标记。
    assert set(plan["unverified"]) == {corrupt, renamed, foreign} and plan["ignored"] == 5
    s.apply_retention(directory, plan)
    assert names_in(directory) == before - {older}


def test_retention_rejects_bad_arguments_tampered_plans_and_unmarked_directories(tmp_path):
    key_path, directory = make_key(tmp_path), tmp_path / "scheduled"
    put(directory, key_path, NOW)
    key = b.load_key(key_path)
    for arguments in ((0, 12), (True, 12), (30, -1), (30, "12"), (3661, 12)):
        with pytest.raises(b.BackupError):
            s.plan_retention(key, directory, *arguments)
    with pytest.raises(b.BackupError):
        s.plan_retention(key, tmp_path / "missing")
    (directory / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(b.BackupError):
        s.apply_retention(directory, {"delete": ["keep.txt"]})
    with pytest.raises(b.BackupError):
        s.apply_retention(directory, {"delete": ["../20261126T030000_000000Z.trbk"]})
    assert (directory / "keep.txt").exists()
    # 没有标记的目录（例如迁移前恢复点所在目录）可以看计划，但拒绝删除。
    unmarked = tmp_path / "on-demand"
    put(unmarked, key_path, NOW, claim=False)
    older = put(unmarked, key_path, NOW - timedelta(hours=1), claim=False)
    plan = s.plan_retention(key, unmarked, keep_daily=1, keep_monthly=0)
    assert plan["delete"] == [older]
    with pytest.raises(b.BackupError, match="不是定时备份目录"):
        s.apply_retention(unmarked, plan)
    assert (unmarked / older).exists()


def test_scheduled_run_creates_verifies_restores_mirrors_and_prunes(tmp_path):
    key_path = make_key(tmp_path)
    output, mirror = tmp_path / "scheduled", tmp_path / "offsite"
    mirror.mkdir()
    old = put(output, key_path, datetime(2020, 1, 1, 5, tzinfo=UTC))
    older_same_day = put(output, key_path, datetime(2020, 1, 1, 4, tzinfo=UTC))
    runner = Runner()
    status = s.run_scheduled(
        key_path, output, keep_daily=2, keep_monthly=0, mirror=mirror, runner=runner
    )
    run = status["last_run"]
    assert run["success"] and run["stage"] == "done" and run["error"] is None
    assert run["restore_check"] and run["mirror"] and run["schema_revision"] == "0002"
    # 首次运行时状态文件尚未写出：被忽略的只有目录标记。
    assert run["retention"] == {"kept": 2, "deleted": 1, "unverified": [], "ignored": 1}
    assert run["mirror_retention"]["kept"] == 1 and run["mirror_retention"]["deleted"] == 0
    archive = output / run["archive"]
    assert archive.exists() and (output / old).exists() and not (output / older_same_day).exists()
    assert (mirror / run["archive"]).read_bytes() == archive.read_bytes()
    assert (mirror / s.MARKER_NAME).is_file()
    assert DUMP not in archive.read_bytes()
    assert status["last_success_archive"] == run["archive"] and status["consecutive_failures"] == 0
    assert status["last_restore_check_at"] and runner.restores == 1
    assert json.loads((output / s.STATUS_NAME).read_text(encoding="utf-8")) == status
    assert s.check_status(output)["fresh"]

    # 七天内再次运行不重复做隔离恢复；到期后才再做。
    second = s.run_scheduled(key_path, output, keep_daily=5, keep_monthly=0, runner=runner)
    assert second["last_run"]["success"] and not second["last_run"]["restore_check"]
    assert runner.restores == 1
    assert second["last_restore_check_at"] == status["last_restore_check_at"]
    later = s.run_scheduled(
        key_path,
        output,
        keep_daily=5,
        keep_monthly=0,
        runner=runner,
        clock=lambda: datetime.now(UTC) + timedelta(days=8),
    )
    assert later["last_run"]["restore_check"] and runner.restores == 2
    never = s.run_scheduled(
        key_path, output, keep_daily=5, keep_monthly=0, restore_check_days=0, runner=Runner()
    )
    assert never["last_run"]["success"] and not never["last_run"]["restore_check"]


@pytest.mark.parametrize("stage", ["create", "restore_check", "mirror"])
def test_failed_run_records_stage_keeps_old_backups_and_previous_success(tmp_path, stage):
    key_path = make_key(tmp_path)
    output, mirror = tmp_path / "scheduled", tmp_path / "offsite"
    first = s.run_scheduled(key_path, output, restore_check_days=0, runner=Runner())
    assert first["last_run"]["success"]
    doomed = put(output, key_path, datetime(2020, 1, 1, tzinfo=UTC))
    before = names_in(output)
    runner = Runner(
        fail_restore="import" if stage == "restore_check" else None,
        source=SourceRunner("MyISAM") if stage == "create" else None,
    )
    if stage == "mirror":
        # 镜像位置不可用（这里用同名文件模拟未挂载的盘）。
        mirror.write_text("不是目录", encoding="utf-8")
    status = s.run_scheduled(
        key_path,
        output,
        keep_daily=1,
        keep_monthly=0,
        restore_check_days=7 if stage == "restore_check" else 0,
        mirror=mirror if stage == "mirror" else None,
        runner=runner,
    )
    run = status["last_run"]
    assert not run["success"] and run["stage"] == stage and run["error"]
    assert "retention" not in run and (output / doomed).exists()
    # 失败不改写上次成功的记录，也不删除任何旧备份。
    assert status["last_success_at"] == first["last_success_at"]
    assert status["last_success_archive"] == first["last_success_archive"]
    assert status["consecutive_failures"] == 1
    assert before <= names_in(output)
    again = s.run_scheduled(
        key_path, output, restore_check_days=0, runner=Runner(source=SourceRunner("MyISAM"))
    )
    assert again["consecutive_failures"] == 2
    recovered = s.run_scheduled(key_path, output, restore_check_days=0, runner=Runner())
    assert recovered["last_run"]["success"] and recovered["consecutive_failures"] == 0


def test_scheduled_rejects_bad_layout_and_arguments_without_writing_anything(tmp_path):
    key_path, output = make_key(tmp_path), tmp_path / "scheduled"
    runner = Mock()
    for mirror in (output, output / "inner", tmp_path, tmp_path / "secret"):
        with pytest.raises(b.BackupError):
            s.run_scheduled(key_path, output, mirror=mirror, runner=runner)
    for options in (
        {"keep_daily": 0},
        {"keep_monthly": -1},
        {"restore_check_days": -1},
        {"restore_check_days": 366},
        {"restore_check_days": True},
    ):
        with pytest.raises(b.BackupError):
            s.run_scheduled(key_path, output, runner=runner, **options)
    assert not output.exists()
    # 密钥放在备份目录树内同样在动手前拒绝。
    nested = tmp_path / "nested"
    b.init_key(nested / "keys" / "key")
    with pytest.raises(b.BackupError, match="同一目录树"):
        s.run_scheduled(nested / "keys" / "key", nested, runner=runner)
    assert not (nested / s.MARKER_NAME).exists()
    runner.run.assert_not_called()


def test_scheduled_refuses_to_adopt_directories_with_existing_archives(tmp_path):
    key_path, restore_points = make_key(tmp_path), tmp_path / "backups"
    for days in range(3):
        put(restore_points, key_path, NOW - timedelta(days=days), claim=False)
    existing = names_in(restore_points)
    runner = Mock()
    with pytest.raises(b.BackupError, match="拒绝接管"):
        s.run_scheduled(key_path, restore_points, keep_daily=1, keep_monthly=0, runner=runner)
    runner.run.assert_not_called()
    assert names_in(restore_points) == existing
    # 镜像目录同理：本次运行记为失败，镜像目录里的文件一个不动。
    output = tmp_path / "scheduled"
    status = s.run_scheduled(
        key_path,
        output,
        keep_daily=1,
        keep_monthly=0,
        restore_check_days=0,
        mirror=restore_points,
        runner=Runner(),
    )
    assert not status["last_run"]["success"] and status["last_run"]["stage"] == "mirror"
    assert "拒绝接管" in status["last_run"]["error"]
    assert names_in(restore_points) == existing
    assert (output / status["last_run"]["archive"]).exists()


def test_missing_key_raises_before_first_use_and_is_recorded_afterwards(tmp_path):
    output, runner = tmp_path / "scheduled", Mock()
    # 目录尚未初始化（例如计划任务的工作目录填错）：直接报错，不建目录、不写状态。
    with pytest.raises(b.BackupError, match="无法读取备份密钥"):
        s.run_scheduled(tmp_path / "no-key", output, runner=runner)
    assert not output.exists()
    # 已在使用的目录：密钥后来读不到属于运行期故障，记入状态供监控发现。
    key_path = make_key(tmp_path)
    first = s.run_scheduled(key_path, output, restore_check_days=0, runner=Runner())
    key_path.unlink()
    status = s.run_scheduled(key_path, output, runner=runner)
    run = status["last_run"]
    assert not run["success"] and run["stage"] == "prepare"
    assert run["error"] == "无法读取备份密钥"
    assert status["consecutive_failures"] == 1
    assert status["last_success_archive"] == first["last_success_archive"]
    assert json.loads((output / s.STATUS_NAME).read_text(encoding="utf-8")) == status
    runner.run.assert_not_called()


def test_missing_mirror_directory_fails_the_run_without_creating_it(tmp_path):
    key_path = make_key(tmp_path)
    output, mirror = tmp_path / "scheduled", tmp_path / "unmounted" / "tickradar"
    doomed = put(output, key_path, datetime(2020, 1, 1, tzinfo=UTC))
    put(output, key_path, datetime(2020, 1, 1, tzinfo=UTC) + timedelta(hours=1))
    status = s.run_scheduled(
        key_path,
        output,
        keep_daily=1,
        keep_monthly=0,
        restore_check_days=0,
        mirror=mirror,
        runner=Runner(),
    )
    run = status["last_run"]
    assert not run["success"] and run["stage"] == "mirror" and "程序不会自动创建" in run["error"]
    # 不在本机磁盘上悄悄建出镜像目录；本地备份已完成，旧备份因镜像失败而全部保留。
    assert not mirror.exists() and not mirror.parent.exists()
    assert (output / run["archive"]).exists() and (output / doomed).exists()


def test_status_write_failure_is_reported_without_hiding_backup_result(tmp_path, monkeypatch):
    key_path, output = make_key(tmp_path), tmp_path / "scheduled"
    monkeypatch.setattr(s, "_write_status", Mock(side_effect=OSError("disk full")))
    status = s.run_scheduled(key_path, output, restore_check_days=0, runner=Runner())
    assert status["last_run"]["success"] and status["status_write_failed"] is True
    assert (output / status["last_run"]["archive"]).exists()
    assert not (output / s.STATUS_NAME).exists()


def test_mirror_refuses_to_overwrite_and_cleans_partial_copy(tmp_path, monkeypatch):
    key_path, output, mirror = make_key(tmp_path), tmp_path / "scheduled", tmp_path / "offsite"
    name = put(output, key_path, NOW)
    with pytest.raises(b.BackupError, match="程序不会自动创建"):
        s.claim_directory(mirror, create=False)
    assert not mirror.exists()
    mirror.mkdir()
    s.claim_directory(mirror, create=False)
    s._mirror_copy(output / name, mirror)
    original = (mirror / name).read_bytes()
    assert original == (output / name).read_bytes()
    with pytest.raises(b.BackupError, match="拒绝覆盖"):
        s._mirror_copy(output / name, mirror)
    assert (mirror / name).read_bytes() == original
    other = put(output, key_path, NOW - timedelta(days=1))
    real = b._read_archive
    monkeypatch.setattr(
        b, "_read_archive", lambda path: real(path) if path.parent == output else b"damaged"
    )
    with pytest.raises(b.BackupError, match="校验失败"):
        s._mirror_copy(output / other, mirror)
    assert not (mirror / other).exists() and (mirror / name).exists()


def test_status_reports_stale_missing_and_failed_runs(tmp_path):
    key_path, output = make_key(tmp_path), tmp_path / "scheduled"
    with pytest.raises(b.BackupError):
        s.check_status(output)
    s.run_scheduled(key_path, output, restore_check_days=0, runner=Runner())
    fresh = s.check_status(output, 36)
    assert fresh["fresh"] and fresh["age_hours"] < 1 and fresh["last_run_success"]
    stale = s.check_status(output, 36, clock=lambda: datetime.now(UTC) + timedelta(hours=37))
    assert not stale["fresh"] and stale["age_hours"] > 36
    s.run_scheduled(
        key_path, output, restore_check_days=0, runner=Runner(source=SourceRunner("MyISAM"))
    )
    failed = s.check_status(output, 36)
    # 仍在时限内算新鲜，但最近一次失败与连续失败次数必须可见。
    assert failed["fresh"] and failed["last_run_success"] is False
    assert failed["consecutive_failures"] == 1 and failed["last_run_error"]
    (output / s.STATUS_NAME).write_text("not json", encoding="utf-8")
    with pytest.raises(b.BackupError):
        s.check_status(output)
    with pytest.raises(b.BackupError):
        s.check_status(output, 0)


def test_cli_prune_is_dry_run_by_default_and_status_exit_code(tmp_path, capsys):
    key_path, output = make_key(tmp_path), tmp_path / "scheduled"
    keep = put(output, key_path, NOW)
    drop = put(output, key_path, NOW - timedelta(hours=1))
    base = ["--key", str(key_path), "prune", "--keep-daily", "1", "--keep-monthly", "0"]
    assert b.main([*base, "--dir", str(output)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["delete"] == [drop] and plan["applied"] is False and plan["deleted"] == 0
    assert (output / drop).exists()
    assert b.main([*base, "--dir", str(output), "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] == 1
    assert not (output / drop).exists() and (output / keep).exists()
    # 对没有标记的目录执行 --apply：退出码 2，文件原样保留。
    unmarked = tmp_path / "on-demand"
    stay = [put(unmarked, key_path, NOW - timedelta(hours=n), claim=False) for n in range(2)]
    with pytest.raises(SystemExit) as error:
        b.main([*base, "--dir", str(unmarked), "--apply"])
    assert error.value.code == 2 and "不是定时备份目录" in capsys.readouterr().err
    assert all((unmarked / name).exists() for name in stay)
    with pytest.raises(SystemExit) as error:
        b.main(["--key", str(key_path), "status", "--dir", str(output)])
    assert error.value.code == 2
    assert "备份操作失败" in capsys.readouterr().err


def test_cli_scheduled_passes_options_and_maps_outcomes_to_exit_codes(
    tmp_path, capsys, monkeypatch
):
    calls = []
    success = {"last_run": {"success": True, "error": None}}
    outcomes = [success]

    def fake(key, output, **options):
        calls.append((key, output, options))
        return outcomes[-1]

    monkeypatch.setattr(s, "run_scheduled", fake)
    mirror = tmp_path / "offsite"
    arguments = ["scheduled", "--output", str(tmp_path), "--keep-daily", "7"]
    assert b.main([*arguments, "--mirror", str(mirror)]) == 0
    assert json.loads(capsys.readouterr().out) == success
    assert calls[0][1] == tmp_path
    assert calls[0][2] == {
        "keep_daily": 7,
        "keep_monthly": 12,
        "restore_check_days": 7,
        "mirror": mirror,
    }
    for outcome, message in (
        ({"last_run": {"success": False, "error": "导出失败"}}, "导出失败"),
        ({**success, "status_write_failed": True}, "运行状态未能写入"),
    ):
        outcomes.append(outcome)
        with pytest.raises(SystemExit) as error:
            b.main(arguments)
        assert error.value.code == 2 and message in capsys.readouterr().err


def test_module_entrypoint_reports_schedule_errors_without_traceback(tmp_path):
    # 文档中的调用方式是 python -m：必须和包内模块共用同一个 BackupError，才能干净退出。
    result = subprocess.run(
        [sys.executable, "-m", "cross_market.operations.backup", "status", "--dir", str(tmp_path)],
        capture_output=True,
        timeout=60,
        # Windows 默认按系统代码页输出；固定为 UTF-8 才能稳定断言中文错误信息。
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    stderr = result.stderr.decode("utf-8", "replace")
    assert result.returncode == 2 and "Traceback" not in stderr
    assert "没有可读的定时备份运行记录" in stderr
