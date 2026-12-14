"""Transactional outbox for database alarm and recovery notifications."""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlencode


_RETRY = (1, 2, 4, 1)  # Minutes to retry or reclaim an interrupted final attempt.
_DAY = 24 * 60


def _settings():
    return {
        "wecom": (os.getenv("DATABASE_WECOM_KEY", ""),),
        "dingtalk": (os.getenv("DATABASE_DINGTALK_TOKEN", ""), os.getenv("DATABASE_DINGTALK_SECRET", "")),
    }


def _enabled(credentials):
    return all(re.fullmatch(r"[A-Za-z0-9_-]{1,256}", item) for item in credentials)


def _recipient(credentials):
    # Never forward a backlog to a different group after a webhook rotation.
    return hashlib.sha256(credentials[0].encode()).digest()


def enqueue(db: sqlite3.Connection, minute: int, event: dict) -> None:
    """Called by the sampler inside its existing event transition transaction."""
    from . import database_monitor as monitor

    channels = {k: v for k, v in _settings().items() if _enabled(v)}
    if not channels or event.get("code") not in monitor._RULES:
        return
    opened = monitor._minute(datetime.fromisoformat(event["opened_at"]))
    recovered = event.get("resolved_at") is not None
    # Only a rule identifier and transition timestamps are needed to render.
    # Never persist the event payload, provider responses, URLs or exceptions.
    db.execute("""
        CREATE TABLE IF NOT EXISTS monitor_outbox (
            channel TEXT NOT NULL, recipient BLOB NOT NULL, code TEXT NOT NULL,
            opened INTEGER NOT NULL, recovered INTEGER NOT NULL, occurred INTEGER NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, due INTEGER, last_try INTEGER,
            sent INTEGER, last_error INTEGER,
            PRIMARY KEY (channel, code, opened, recovered)
        )
    """)
    for channel, credentials in channels.items():
        db.execute("""
            INSERT INTO monitor_outbox (channel, recipient, code, opened, recovered, occurred, due)
            VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """, (channel, _recipient(credentials), event["code"], opened, recovered, minute, minute))


def _post(channel, credentials, content, now):
    # Fixed HTTPS endpoints, no redirects or proxy environment. Keep exceptions
    # inside this boundary because the request target contains a credential.
    try:
        if channel == "wecom":
            host = "qyapi.weixin.qq.com"
            path = "/cgi-bin/webhook/send?" + urlencode({"key": credentials[0]})
        elif channel == "dingtalk":
            token, secret = credentials
            stamp = int(now.timestamp() * 1000)
            signature = hmac.digest(secret.encode(), f"{stamp}\n{secret}".encode(), "sha256")
            host = "oapi.dingtalk.com"
            path = "/robot/send?" + urlencode({
                "access_token": token, "timestamp": stamp, "sign": base64.b64encode(signature),
            })
        else:
            return False
        payload = json.dumps({"msgtype": "text", "text": {"content": content}}, ensure_ascii=False).encode()
        with closing(http.client.HTTPSConnection(host, timeout=4)) as connection:
            connection.set_debuglevel(0)
            connection.request("POST", path, payload, {"Content-Type": "application/json; charset=utf-8"})
            response = connection.getresponse()
            if response.status != 200:
                return False
            body = response.read(8193)
            if len(body) > 8192:
                return False
            code = json.loads(body).get("errcode")
            return type(code) is int and code == 0
    except Exception:
        return False


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_outbox'").fetchone()


def _claim(db, channel, credentials, minute):
    """Atomically reserve one ordered batch per channel and minute, across workers."""
    from . import database_monitor as monitor

    db.execute("""
        UPDATE monitor_outbox SET due=NULL, last_error=?
        WHERE channel=? AND due IS NOT NULL AND recipient<>?
    """, (minute, channel, _recipient(credentials)))
    if db.execute("SELECT 1 FROM monitor_outbox WHERE channel=? AND last_try>=? LIMIT 1",
                  (channel, minute)).fetchone():
        return None
    rows = db.execute("""
        SELECT rowid, * FROM monitor_outbox WHERE channel=? AND due IS NOT NULL
        ORDER BY occurred, rowid LIMIT 12
    """, (channel,)).fetchall()
    reservations = []
    content = ""
    for row in rows:
        # FIFO keeps a recovery behind its corresponding alarm during backoff.
        if row["due"] > minute:
            break
        rule = monitor._RULES.get(row["code"])
        if rule is None:
            db.execute("UPDATE monitor_outbox SET due=NULL, last_error=? WHERE rowid=?", (minute, row["rowid"]))
            continue
        stamp = monitor._stamp(row["occurred"])
        if row["recovered"]:
            text = f"【数据库告警已恢复】{rule.title}\n{stamp}（触发于 {monitor._stamp(row['opened'])}）"
        else:
            text = f"【数据库告警】{rule.title}\n{stamp}\n{rule.condition}\n{rule.advice}"
        candidate = f"{content}\n\n{text}" if content else text
        if len(candidate.encode()) > 2048:
            break
        content = candidate
        reservations.append((minute, minute + _RETRY[row["attempts"]], row["rowid"]))
    if not reservations:
        return None
    db.executemany("""
        UPDATE monitor_outbox SET attempts=attempts+1, last_try=?, due=? WHERE rowid=?
    """, reservations)
    return content, [r[2] for r in reservations]


def dispatch(root: Path, now: datetime) -> None:
    """Release the private SQLite store before doing any network I/O."""
    from . import database_monitor as monitor

    minute = monitor._minute(now)
    if not os.path.lexists(root / "monitor.sqlite"):
        return
    settings = _settings()
    with monitor._store(root, write=True) as db:
        if not _exists(db):
            return
        db.execute("DELETE FROM monitor_outbox WHERE occurred<=?", (minute - 8 * _DAY,))
        db.execute("""
            UPDATE monitor_outbox SET due=NULL, last_error=?
            WHERE due IS NOT NULL AND (occurred<=? OR (attempts>=? AND due<=?))
        """, (minute, minute - _DAY, len(_RETRY), minute))

    failure = None
    for channel, credentials in settings.items():
        if not _enabled(credentials):
            continue
        try:
            # Reserve each batch only when ready to send. A failed update or
            # crash on the first provider must not consume the second's retry.
            with monitor._store(root, write=True) as db:
                batch = _claim(db, channel, credentials, minute)
            if not batch:
                continue
            content, ids = batch
            sent = _post(channel, credentials, content, now)
            with monitor._store(root, write=True) as db:
                # A delayed response cannot acknowledge a newer attempt.
                db.executemany("""
                    UPDATE monitor_outbox SET
                        sent=CASE WHEN ? THEN ? ELSE NULL END,
                        last_error=CASE WHEN ? THEN last_error ELSE ? END,
                        due=CASE WHEN ? OR attempts>=? THEN NULL ELSE due END
                    WHERE rowid=? AND last_try=? AND due IS NOT NULL
                """, [(sent, minute, sent, minute, sent, len(_RETRY), rowid, minute) for rowid in ids])
        except (OSError, sqlite3.Error) as exc:
            failure = exc
    if failure:
        raise failure


def status(root: Path) -> dict:
    """Read only delivery counters and timestamps, including disabled channels."""
    from . import database_monitor as monitor

    result = {}
    for channel, credentials in _settings().items():
        enabled = _enabled(credentials)
        result[channel] = dict(enabled=enabled, misconfigured=any(credentials) and not enabled,
                               pending=0, failed=0, last_sent_at=None, last_error_at=None)
    if not os.path.lexists(root / "monitor.sqlite"):
        return result
    with monitor._store(root, write=False) as db:
        if not _exists(db):
            return result
        for channel, pending, failed, sent, error in db.execute("""
            SELECT channel, SUM(due IS NOT NULL), SUM(due IS NULL AND sent IS NULL),
                   MAX(sent), MAX(last_error) FROM monitor_outbox GROUP BY channel
        """):
            if channel in result:
                result[channel].update(pending=pending, failed=failed,
                                       last_sent_at=monitor._stamp(sent), last_error_at=monitor._stamp(error))
    return result
