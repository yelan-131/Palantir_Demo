"""Offline delivery tests using synthetic events and a stub HTTPS transport."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from app.services import database_monitor as monitor
from app.services import monitor_delivery as delivery


BASE = datetime(2026, 12, 1, tzinfo=timezone.utc)
WECOM = {"DATABASE_WECOM_KEY": "fake-wecom-key"}
DINGTALK = {"DATABASE_DINGTALK_TOKEN": "fake-ding-token", "DATABASE_DINGTALK_SECRET": "SEC-test-only"}


def at(offset):
    return BASE + timedelta(minutes=offset)


def response(status=200, body=b'{"errcode":0}'):
    result = Mock(status=status)
    result.read.return_value = body
    return result


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.store = self.root / "monitor.sqlite"
        self.settings = dict(WECOM)
        self.enterContext(patch.object(delivery, "os", SimpleNamespace(path=os.path, getenv=self.settings.get)))
        self.https = self.enterContext(patch.object(delivery.http.client, "HTTPSConnection"))
        self.connection = self.https.return_value
        self.connection.getresponse.return_value = response()

    def queue(self, offset=0, code="disk", recovered=False, **untrusted):
        minute = monitor._minute(at(offset))
        event = dict(code=code, opened_at=(BASE if recovered else at(offset)).isoformat(),
                     resolved_at=at(offset).isoformat() if recovered else None, **untrusted)
        with monitor._store(self.root, write=True) as db:
            delivery.enqueue(db, minute, event)

    def send(self, offset):
        delivery.dispatch(self.root, at(offset))

    def content(self, i=0):
        data = json.loads(self.connection.request.call_args_list[i].args[2])
        self.assertEqual(data["msgtype"], "text")
        return data["text"]["content"]

    def test_unconfigured_and_bad_settings_are_off(self):
        self.settings.clear()
        for channel in delivery.status(self.root).values():
            self.assertFalse(channel["enabled"] or channel["misconfigured"])
        self.assertFalse(self.store.exists())
        self.queue()
        self.settings.update(DATABASE_WECOM_KEY="https://example.invalid", DATABASE_DINGTALK_TOKEN="token")
        self.queue(1)
        self.send(1)
        for channel in delivery.status(self.root).values():
            self.assertFalse(channel["enabled"])
            self.assertTrue(channel["misconfigured"])
            self.assertEqual(channel["pending"], 0)
        self.https.assert_not_called()

    def test_rollback_and_event_deduplication(self):
        with self.assertRaisesRegex(RuntimeError, "rollback"), monitor._store(self.root, write=True) as db:
            delivery.enqueue(db, monitor._minute(BASE), dict(code="disk", opened_at=BASE.isoformat()))
            self.assertTrue(db.in_transaction)
            raise RuntimeError("rollback")
        self.assertEqual(delivery.status(self.root)["wecom"]["pending"], 0)
        self.queue(code="unknown")
        self.queue()
        self.queue()
        self.assertEqual(delivery.status(self.root)["wecom"]["pending"], 1)
        self.send(0)
        self.queue()
        self.send(1)
        self.https.assert_called_once()

    def test_sampler_enqueues_only_open_and_recovery(self):
        for offset, count in enumerate((1, 1, 1, 1, 0, 0, 0)):
            monitor.record(self.root, {"locks": {"count": count}}, at(offset))
            self.send(offset)
        self.assertEqual(self.https.call_count, 2)
        self.assertIn(monitor._RULES["locks"].title, self.content())
        self.assertIn(at(1).isoformat(), self.content())
        self.assertIn("告警已恢复", self.content(1))
        self.assertIn(at(5).isoformat(), self.content(1))

    def test_interrupted_claim_is_retried_on_next_tick(self):
        self.queue()
        with patch.object(delivery, "_post", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.send(0)
        self.send(0)
        self.https.assert_not_called()
        self.send(1)
        self.https.assert_called_once()
        self.assertEqual(delivery.status(self.root)["wecom"]["pending"], 0)

    def test_fixed_endpoints_signature_and_redaction(self):
        self.settings.update(DINGTALK)
        self.queue(title="private-db", condition="private-sql", advice="private-user", query="private-query")
        self.send(0)
        self.assertEqual([call.args[0] for call in self.https.call_args_list],
                         ["qyapi.weixin.qq.com", "oapi.dingtalk.com"])
        wecom, ding = self.connection.request.call_args_list
        self.assertEqual(wecom.args[:2], ("POST", "/cgi-bin/webhook/send?key=fake-wecom-key"))
        self.assertEqual(ding.args[0], "POST")
        url = urlsplit(ding.args[1])
        self.assertEqual(url.path, "/robot/send")
        self.assertEqual(parse_qs(url.query), dict(access_token=["fake-ding-token"], timestamp=["1796083200000"],
                                                   sign=["UgasffFsnyhTz2gDS/iXZFfs2A1anNl16d6CsJikreM="]))
        self.assertEqual(self.content(), self.content(1))
        self.assertIn(monitor._RULES["disk"].advice, self.content())
        state = delivery.status(self.root)
        for channel in state.values():
            self.assertEqual(channel, dict(enabled=True, misconfigured=False, pending=0, failed=0,
                                           last_sent_at=BASE.isoformat(), last_error_at=None))
        public = (self.content() + json.dumps(state)).encode() + self.store.read_bytes()
        for value in ("private-", *self.settings.values()):
            self.assertNotIn(value.encode(), public)

    def test_independent_channels_and_ordered_recovery(self):
        self.settings.update(DINGTALK)
        self.queue()
        self.connection.getresponse.side_effect = [response(body=b'{"errcode":310000}'), response(),
                                                   response(), response()]
        self.send(0)
        state = delivery.status(self.root)
        self.assertEqual(state["wecom"]["pending"], 1)
        self.assertEqual(state["dingtalk"]["pending"], 0)
        self.queue(1, recovered=True)
        self.send(1)
        self.assertTrue(self.content(2).startswith("【数据库告警】"))
        self.assertIn("告警已恢复", self.content(2))
        self.assertTrue(self.content(3).startswith("【数据库告警已恢复】"))
        state = delivery.status(self.root)["wecom"]
        self.assertEqual(state["last_error_at"], BASE.isoformat())
        self.assertEqual(state["last_sent_at"], at(1).isoformat())
        self.assertEqual(state["pending"], 0)

    def test_throttle_and_retry_limit_without_leaking_errors(self):
        self.queue()
        self.connection.getresponse.side_effect = [
            TimeoutError("private-url"), response(status=302), response(body=b'{"errcode":false}'),
            response(body=b'{"errcode":0}' + b" " * 8192),
        ]
        with self.assertNoLogs():
            for offset in (0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
                self.send(offset)
        self.assertEqual(self.https.call_count, 4)
        state = delivery.status(self.root)["wecom"]
        self.assertEqual((state["pending"], state["failed"], state["last_sent_at"]), (0, 1, None))
        self.assertEqual(state["last_error_at"], at(7).isoformat())
        self.assertNotIn(b"private-url", self.store.read_bytes())

    def test_rotation_expiry_and_pruning(self):
        self.queue()
        self.settings["DATABASE_WECOM_KEY"] = "new-fake-key"
        self.send(0)
        self.queue(1)
        self.send(1 + 24 * 60)
        self.https.assert_not_called()
        self.assertEqual(delivery.status(self.root)["wecom"]["failed"], 2)
        self.send(1 + 8 * 24 * 60)
        self.assertEqual(delivery.status(self.root)["wecom"]["failed"], 0)

    def test_concurrent_workers_release_locks_before_http(self):
        self.queue()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.send, [0] * 6))
        self.https.assert_called_once()
        self.queue(1)

        def accept():
            with closing(sqlite3.connect(self.store, timeout=0)) as db:
                db.execute("BEGIN EXCLUSIVE")
            return response()

        self.connection.getresponse.side_effect = accept
        self.send(1)
        self.assertEqual(delivery.status(self.root)["wecom"]["last_sent_at"], at(1).isoformat())

    def test_utf8_batch_limit_with_one_request_per_minute(self):
        for code in monitor._RULES:
            self.queue(code=code)
        self.send(0)
        self.send(0)
        self.https.assert_called_once()
        self.assertGreater(delivery.status(self.root)["wecom"]["pending"], 0)
        for offset in range(1, 6):
            self.send(offset)
        self.assertEqual(delivery.status(self.root)["wecom"]["pending"], 0)
        for index in range(self.https.call_count):
            self.assertLessEqual(len(self.content(index).encode()), 2048)

    def test_reject_links(self):
        target = self.root / "other.sqlite"
        target.touch(mode=0o600)
        for link in (self.store.symlink_to, self.store.hardlink_to):
            link(target)
            with self.assertRaises(ValueError):
                self.send(0)
            with self.assertRaises(ValueError):
                delivery.status(self.root)
            self.store.unlink()
        self.https.assert_not_called()

    def test_ack_failure_cannot_consume_another_channels_last_attempt(self):
        self.settings.update(DINGTALK)
        self.queue()
        with monitor._store(self.root, write=True) as db:
            db.execute("UPDATE monitor_outbox SET attempts=3 WHERE channel='dingtalk'")
            db.execute("""CREATE TRIGGER fail_ack BEFORE UPDATE OF sent ON monitor_outbox
                          WHEN OLD.channel='wecom' BEGIN SELECT RAISE(ABORT, 'unavailable'); END""")
        with self.assertRaises(sqlite3.Error):
            self.send(0)
        self.assertEqual(self.https.call_count, 2)
        status = delivery.status(self.root)
        self.assertEqual(status["wecom"]["pending"], 1)
        self.assertEqual(status["dingtalk"]["last_sent_at"], at(0).isoformat())
