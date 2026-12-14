"""Minute samples and alert transitions kept outside the monitored database."""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
import stat
from statistics import median

from . import monitor_delivery
from .capacity_forecast import forecast


_STEPS = {1: 1, 24: 15, 168: 60}
_KEEP = 8 * 24 * 60
_COLUMNS = ("database_bytes", "disk_available_bytes", "disk_free_percent", "pool_percent",
            "active", "slow_count", "lock_count", "scan_percent", "slow_mean_ms")


@dataclass(frozen=True)
class _Rule:
    level: str
    hits: int
    title: str
    condition: str
    advice: str


_RULES = {
    "probe": _Rule("critical", 2, "健康采样失败", "连续 2 次未能读取数据库",
                   "检查服务可用性、连接池与统计权限。"),
    "disk": _Rule("critical", 2, "数据卷空间不足", "连续 2 次可用空间低于 10%",
                  "确认共用卷、日志和备份占用，安排扩容。"),
    "capacity": _Rule("warning", 2, "数据卷可用空间预计降至 10%", "连续 2 次预测 7 天内可用空间将降至 10%",
                      "查看容量预测，确认共享卷占用并提前扩容。"),
    "replication": _Rule("critical", 2, "主从复制未达目标", "连续 2 次发现写入口只读、有效备库不足或回放积压超限",
                         "在性能诊断中核实主从角色、流复制状态与回放差距。切换前必须隔离旧主库。"),
    "visibility": _Rule("warning", 2, "无法核实复制状态", "连续 2 次无法读取完整复制指标",
                        "检查统计权限和复制连接的回放位置。"),
    "sync_standby": _Rule("critical", 2, "同步备库不可用", "连续 2 次未发现正在流复制的同步备库或仲裁候选备库",
                          "检查同步备库连接、复制状态和 Patroni 同步模式。"),
    "dr_replay": _Rule("critical", 2, "异地备库复制异常", "连续 2 次发现指定异地备库未流复制或回放差距超限",
                       "检查异地备库连接、跨站网络和 WAL 回放进度。"),
    "wal_archive": _Rule("critical", 2, "WAL 归档异常", "连续 2 次发现归档关闭或最近一次归档失败后尚未成功",
                         "检查归档进程、仓库连通性和写入权限，确认后续归档成功。"),
    "cluster_visibility": _Rule("warning", 2, "无法核实容灾状态", "连续 2 次无法确认同步备库、异地回放或归档状态",
                                "核实主库连接、统计权限、异地节点名称唯一性和回放位置。"),
    "growth": _Rule("warning", 2, "数据库容量快速增长", "连续 2 次较约一小时前增长至少 20% 且增加至少 100 MiB",
                    "检查大表排行、批量导入与索引变动。"),
    "pool": _Rule("warning", 3, "连接池持续繁忙", "连续 3 次借出比例达到 80%",
                  "核对长事务、请求并发与连接归还情况。"),
    "locks": _Rule("warning", 2, "连续出现锁等待", "连续 2 次观测到等待中的锁",
                   "在锁等待页检查阻塞进程及其事务。"),
    "slow": _Rule("warning", 3, "慢查询积压", "连续 3 次至少有 3 条执行中的慢查询",
                  "检查慢查询指纹、执行计划和锁等待。"),
    "spike": _Rule("warning", 2, "活动连接突增", "连续 2 次活动客户端数至少为 5，且达到此前一小时中位数的 3 倍",
                   "核对流量高峰、任务并发与慢查询。"),
    "offline": _Rule("critical", 2, "备份服务离线", "连续 2 次心跳异常或控制目录不可用",
                     "检查进程心跳、共享目录和访问权限。"),
    "job": _Rule("critical", 1, "备份或恢复任务异常", "最近一次任务失败、中断、失效或仅部分完成",
                 "查看任务记录，核对密钥、存储与隔离恢复环境。"),
    "overdue": _Rule("critical", 2, "每日备份超期", "计划启用或更新后超过 26 小时没有新的成功备份，连续 2 次确认",
                     "检查计划时间、进程状态和最近的成功备份。"),
    "remote": _Rule("critical", 1, "异地仓库异常", "异地同步或回读失败，或复制计划缺少仓库配置",
                    "检查远端连通性、权限和密文完整性，保留本地副本。"),
    "prune": _Rule("warning", 1, "保留策略执行异常", "备份保留处理失败",
                   "检查本地空间、文件权限和异地核验结果。"),
}


def _minute(now):
    if now.utcoffset() is None:
        raise ValueError("Timezone required")
    return int(now.timestamp() // 60)


def _stamp(minute):
    if minute is not None:
        return datetime.fromtimestamp(60 * minute, timezone.utc).isoformat()
    return None


@contextmanager
def _store(root: Path, *, write: bool):
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError("Invalid monitor location")
    directory = root.stat()
    if (not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o700
            or directory.st_uid != os.geteuid()):
        raise ValueError("Private monitor directory required")
    path = root / "monitor.sqlite"
    # Do not open and close an existing SQLite file outside SQLite. Closing a
    # second descriptor can release process-wide POSIX locks held by other threads.
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o077
            or info.st_uid != os.geteuid()):
        raise ValueError("Private monitor file required")
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS samples (
                minute INTEGER PRIMARY KEY, database_bytes INTEGER, disk_available_bytes INTEGER,
                disk_free_percent REAL, pool_percent REAL, active INTEGER, slow_count INTEGER,
                lock_count INTEGER, scan_percent REAL, slow_mean_ms REAL
            );
            CREATE TABLE IF NOT EXISTS streaks (code TEXT PRIMARY KEY, count INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                code TEXT NOT NULL, opened INTEGER NOT NULL, seen INTEGER NOT NULL, resolved INTEGER,
                PRIMARY KEY (code, opened)
            );
            CREATE INDEX IF NOT EXISTS by_resolution ON events(resolved);
        """)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db


def _number(value):
    return value if type(value) in (int, float) and 0 <= value < 2**63 else None


def _percent(part, total):
    if _number(part) is not None and _number(total) and part <= total:
        return 100 * part / total
    return None


def _metrics(sample):
    # Explicit allowlist. Never serialize a health response, identifier or SQL string.
    disk, pool = sample.get("disk") or {}, sample.get("pool") or {}
    available = _number(disk.get("available_bytes"))
    means = (_number(item.get("mean_ms")) for item in (sample.get("statements") or {}).get("top", []))
    return dict(
        database_bytes=_number((sample.get("storage") or {}).get("database_bytes")),
        disk_available_bytes=available,
        disk_free_percent=_percent(available, disk.get("total_bytes")),
        pool_percent=_percent(pool.get("checked_out"), pool.get("capacity")),
        active=_number((sample.get("connections") or {}).get("active")),
        slow_count=_number((sample.get("slow") or {}).get("count")),
        lock_count=_number((sample.get("locks") or {}).get("count")),
        scan_percent=_number((sample.get("indexes") or {}).get("scan_percent")),
        slow_mean_ms=max((value for value in means if value is not None), default=None),
    )


def _overdue(report, minute):
    plan = report.get("plan") or {}
    if plan.get("enabled") is not True:
        return None
    # Allow two hours beyond the daily interval, including the first scheduled run.
    times = [plan.get("updated_at")]
    if report.get("last_success_at") is not None:
        times.append(report["last_success_at"])
    try:
        latest = max(_minute(datetime.fromisoformat(t)) for t in times)
    except (TypeError, ValueError):
        return None
    return minute - latest >= 26 * 60 if latest <= minute else None


def _backup_flags(backup, minute):
    if not backup or backup.get("mode") not in {"managed", "unavailable"}:
        return {}
    report = backup.get("report") or {}
    plan = report.get("plan") or {}
    misconfigured = (plan.get("enabled") is True and plan.get("replicate") is True
                      and report.get("remote_enabled") is False)
    if backup["mode"] == "unavailable" or backup.get("online") is False:
        return {"offline": True, "remote": True if misconfigured else None}
    if not report or backup.get("online") is not True:
        return {}
    latest = next((j["status"] for j in report.get("history", []) if j["status"] != "running"), None)
    remote = report.get("remote_error") if report.get("remote_enabled") else None
    return dict(offline=False, job=latest != "ok" if latest else None, overdue=_overdue(report, minute),
                remote=True if misconfigured else remote,
                prune=report.get("prune_error"))


def _flags(db, minute, values, sample):
    rows = db.execute("SELECT minute, active, database_bytes FROM samples WHERE minute BETWEEN ? AND ?",
                      (minute - 65, minute - 1)).fetchall()
    baseline = [r["active"] for r in rows if r["minute"] >= minute - 60 and r["active"] is not None]
    sizes = [r for r in rows if r["minute"] <= minute - 55 and r["database_bytes"]]
    flags = _backup_flags(sample.get("backup"), minute)
    flags.update({k: sample.get(k) for k in ("replication", "visibility", "sync_standby",
                                              "dr_replay", "wal_archive", "cluster_visibility")})
    flags["probe"] = sample.get("failed") is True or all(v is None for v in values.values())
    if sizes and values["database_bytes"] is not None:
        old = min(sizes, key=lambda r: abs(minute - r["minute"] - 60))["database_bytes"]
        increase = values["database_bytes"] - old
        flags["growth"] = increase >= 100 * 1024**2 and increase * 5 >= old
    if len(baseline) >= 15 and values["active"] is not None:
        flags["spike"] = values["active"] >= max(5, 3 * median(baseline))
    for code, key, limit in (("pool", "pool_percent", 80), ("locks", "lock_count", 1), ("slow", "slow_count", 3)):
        if values[key] is not None:
            flags[code] = values[key] >= limit
    if values["disk_free_percent"] is not None:
        flags["disk"] = values["disk_free_percent"] < 10
    return flags


def _transition(db, minute, flags, consecutive):
    # Positive streaks count violations, negative streaks count clean observations.
    # A missing value or a gap breaks a streak but cannot clear an open incident.
    previous = dict(db.execute("SELECT code, count FROM streaks")) if consecutive else {}
    opened = {r[0] for r in db.execute("SELECT code FROM events WHERE resolved IS NULL")}
    db.execute("DELETE FROM streaks")
    for code, rule in _RULES.items():
        if flags.get(code) is None:
            continue
        count = previous.get(code, 0)
        changed = False
        if flags[code]:
            count = min(max(0, count) + 1, rule.hits)
            if code in opened:
                db.execute("UPDATE events SET seen=? WHERE code=? AND resolved IS NULL", (minute, code))
            elif count == rule.hits:
                db.execute("INSERT INTO events VALUES(?,?,?,NULL)", (code, minute, minute))
                changed = True
        elif code in opened:
            count = min(0, count) - 1
            if count == -2:
                db.execute("UPDATE events SET resolved=? WHERE code=? AND resolved IS NULL", (minute, code))
                changed = True
        else:
            continue
        if changed:
            row = db.execute("SELECT * FROM events WHERE code=? ORDER BY opened DESC LIMIT 1", (code,)).fetchone()
            monitor_delivery.enqueue(db, minute, _event(row))
        db.execute("INSERT INTO streaks VALUES(?,?)", (code, count))


def record(root: Path, sample: dict, now: datetime) -> None:
    """Serialize writers. Only the first reading for a minute may advance alarm state."""
    minute = _minute(now)
    with _store(root, write=True) as db:
        latest = db.execute("SELECT max(minute) FROM samples").fetchone()[0]
        if latest is not None and minute <= latest:
            return
        values = _metrics(sample)
        flags = _flags(db, minute, values, sample)
        db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?)", (minute, *(values[k] for k in _COLUMNS)))
        if values["disk_free_percent"] is not None:
            disk = forecast(db, now)["disk"]
            flags["capacity"] = disk["risk"]
        _transition(db, minute, flags, latest == minute - 1)
        db.execute("DELETE FROM samples WHERE minute < ?", (minute - _KEEP + 1,))
        db.execute("DELETE FROM events WHERE resolved < ?", (minute - _KEEP + 1,))


def _event(row):
    rule = _RULES[row["code"]]
    return dict(code=row["code"], level=rule.level, title=rule.title, condition=rule.condition,
                advice=rule.advice, opened_at=_stamp(row["opened"]), last_seen_at=_stamp(row["seen"]),
                resolved_at=_stamp(row["resolved"]))


def overview(root: Path, hours: int, now: datetime) -> dict:
    """Return rolling windows ending at the current minute. Keep unobserved buckets empty."""
    if type(hours) is not int or hours not in _STEPS:
        raise ValueError("Unsupported monitoring window")
    end, step = _minute(now), _STEPS[hours]
    start = end - hours * 60 + 1
    points = [dict(at=_stamp(i), samples=0, **dict.fromkeys(_COLUMNS)) for i in range(start, end + 1, step)]
    with _store(root, write=False) as db:
        estimates = forecast(db, now)
        last = db.execute("SELECT max(minute) FROM samples WHERE minute <= ?", (end,)).fetchone()[0]
        rows = db.execute("SELECT * FROM samples WHERE minute BETWEEN ? AND ? ORDER BY minute",
                          (start, end)).fetchall()
        active = [_event(r) for r in db.execute("SELECT * FROM events WHERE resolved IS NULL ORDER BY opened DESC")]
        history = [_event(r) for r in db.execute(
            "SELECT * FROM events WHERE resolved BETWEEN ? AND ? ORDER BY resolved DESC LIMIT 40", (start, end))]
    for row in rows:
        point = points[(row["minute"] - start) // step]
        point["samples"] += 1
        for key in _COLUMNS:
            value = row[key]
            if value is None:
                continue
            if point[key] is None or key in ("database_bytes", "scan_percent"):
                point[key] = value
            elif key in ("disk_available_bytes", "disk_free_percent"):
                point[key] = min(point[key], value)
            else:
                point[key] = max(point[key], value)
    return dict(hours=hours, step_minutes=step, last_sample_at=_stamp(last), sample_count=len(rows),
                forecast=estimates, points=points, active=sorted(active, key=lambda item: item["level"]), history=history)
