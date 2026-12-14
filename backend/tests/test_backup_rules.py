"""Local temporary vault only. No cloud client, PostgreSQL or production data."""
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import backup_rules as rules
from scripts import database_backup


NOW = datetime(2026, 12, 12, 19, tzinfo=timezone.utc)  # 13 Dec 03:00 UTC+8


def plan(**changes):
    return SimpleNamespace(**{
        "enabled": True, "time": "03:00", "updated_at": None,
        "retention_days": 7, "keep_latest": 2, "replicate": True, "prune": True,
        **changes,
    })


def test_daily_slot_does_not_replay_or_backfill_earlier_days():
    tomorrow = NOW + timedelta(days=1)
    assert rules.slot(plan(enabled=False), NOW, None) == (None, None)
    assert rules.slot(plan(), NOW - timedelta(seconds=1), None) == (None, NOW)
    assert rules.slot(plan(), NOW, None) == ("2026-12-13", tomorrow)
    assert rules.slot(plan(), NOW + timedelta(hours=11), "2026-11-27") == ("2026-12-13", tomorrow)
    assert rules.slot(plan(), NOW + timedelta(hours=11), "2026-12-13") == (None, tomorrow)
    assert rules.slot(plan(), NOW, "2026-12-14") == (None, NOW + timedelta(days=2))
    assert rules.slot(plan(), NOW + timedelta(hours=21), "2026-12-12") == (None, tomorrow)


def test_plan_update_and_clock_rollback():
    later = NOW + timedelta(minutes=10)
    updated = plan(updated_at=later)
    assert rules.slot(updated, later, None) == (None, NOW + timedelta(days=1))
    assert rules.slot(updated, NOW - timedelta(days=2), None) == (None, NOW + timedelta(days=1))
    assert rules.slot(plan(time="03:10"), later, "2026-12-13") == (None, later + timedelta(days=1))
    with pytest.raises(ValueError):
        rules.slot(plan(time="24:00"), NOW, None)
    with pytest.raises(ValueError):
        rules.slot(plan(), NOW.replace(tzinfo=None), None)


@pytest.fixture
def vault(tmp_path):
    if os.name != "posix":
        pytest.skip("The backup worker requires POSIX file permissions")
    path = tmp_path.resolve() / "vault"
    path.mkdir(mode=0o700)
    return path


def add(root, number, age, *, automatic=True):
    key = f"{number:032x}"
    file = root / f"{key}.dump.enc"
    file.write_bytes(b"synthetic")
    file.chmod(0o600)
    stamp = (NOW - timedelta(days=age)).timestamp()
    os.utime(file, (stamp, stamp))
    if automatic:
        rules.mark_automatic(root, key)
    return key


def test_preview_protects_manual_newest_future_and_exact_age_boundary(vault):
    add(vault, 5, 60, automatic=False)
    expired = add(vault, 4, 10)
    add(vault, 3, 7)
    add(vault, 2, 6)
    add(vault, 1, -1)
    assert rules.candidates(vault, plan(prune=False), NOW) == [expired]
    assert rules.candidates(vault, plan(keep_latest=3), NOW) == []
    for policy in (plan(prune=False), plan(enabled=False), plan(replicate=False),
                   plan(keep_latest=1), plan(retention_days=6)):
        assert rules.prune(vault, policy, NOW, None) == 0
    assert len(list(vault.glob("*.dump.enc"))) == 5


def test_only_five_oldest_automatic_copies_removed_after_full_preflight(vault, monkeypatch):
    keys = [add(vault, i, 30 - i) for i in range(9)]
    manual = add(vault, 10, 90, automatic=False)
    verify, matches = Mock(), Mock(return_value=True)
    monkeypatch.setattr(database_backup, "verify", verify)
    assert rules.candidates(vault, plan(), NOW) == keys[:-2]
    assert rules.prune(vault, plan(), NOW, matches) == 5
    assert [call.args[1] for call in matches.call_args_list] == keys[:5]
    assert {call.args[1] for call in verify.call_args_list} == set(keys[:5] + keys[-2:])
    assert rules.prune(vault, plan(), NOW, matches) == 2
    assert rules.prune(vault, plan(), NOW, matches) == 0
    assert {p.name[:32] for p in vault.glob("*.dump.enc")} == {manual, *keys[-2:]}
    assert len(list(vault.glob(".*.scheduled"))) == 2


@pytest.mark.parametrize("error", ["missing", "network", "corruption", "retained", "swap"])
def test_one_failed_check_blocks_the_whole_batch(vault, monkeypatch, error):
    keys = [add(vault, i, 30 - i) for i in range(4)]

    def verify(root, key):
        if (error == "corruption" and key == keys[1]) or (error == "retained" and key == keys[-1]):
            raise ValueError("private diagnostic")

    def matches(root, key):
        if key == keys[1]:
            if error == "network":
                raise OSError("private diagnostic")
            if error == "missing":
                return False
            if error == "swap":
                first = root / f"{keys[0]}.dump.enc"
                first.rename(root / "old")
                add(root, 0, 30, automatic=False)  # same name, size, mtime and contents
        return True

    monkeypatch.setattr(database_backup, "verify", verify)
    with pytest.raises(database_backup.BackupError) as exc:
        rules.prune(vault, plan(), NOW, matches)
    assert "private diagnostic" not in str(exc.value)
    assert len(list(vault.glob("*.dump.enc"))) == 4


def test_scheduled_marker_cannot_be_reused_or_forged_on_another_copy(vault):
    key = add(vault, 1, 90)
    manual = add(vault, 2, 100, automatic=False)
    for candidate in (key, "../bad"):
        with pytest.raises(database_backup.BackupError):
            rules.mark_automatic(vault, candidate)
    origin = vault / f".{key}.scheduled"
    copied = vault / f".{manual}.scheduled"
    copied.write_bytes(origin.read_bytes())
    copied.chmod(0o600)
    add(vault, 3, 8)
    add(vault, 4, 1)
    assert rules.candidates(vault, plan(), NOW) == [key]
    origin.rename(vault / "detached")
    origin.symlink_to(vault / "detached")
    with pytest.raises(database_backup.BackupError):
        rules.prune(vault, plan(), NOW, None)


def test_submicrosecond_cutoff_never_selects_an_equal_or_newer_file(vault, monkeypatch):
    instant = datetime(2026, 1, 7, 16, 0, 0, 1, tzinfo=timezone.utc)
    boundary = 1_767_196_800_000_001_000
    keys = []
    for index, offset in enumerate((-1, 0, 1, 10**9, 2 * 10**9)):
        key = add(vault, index, 12, automatic=False)
        path = vault / f"{key}.dump.enc"
        os.utime(path, ns=(boundary + offset,) * 2)
        if path.stat().st_mtime_ns != boundary + offset:
            pytest.skip("Filesystem does not retain nanosecond timestamps")
        rules.mark_automatic(vault, key)
        keys.append(key)
    assert rules.candidates(vault, plan(), instant) == keys[:1]
    monkeypatch.setattr(database_backup, "verify", Mock())
    assert rules.prune(vault, plan(), instant, lambda *_: True) == 1
    assert all((vault / f"{key}.dump.enc").is_file() for key in keys[1:])
