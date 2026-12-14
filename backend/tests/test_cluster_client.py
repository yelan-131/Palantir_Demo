"""Client-side HA tests with synthetic endpoints. No external hosts or databases."""
import asyncio
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from app.core.postgres_client import CONNECT_TIMEOUT, open_writer, postgres_url, writer_hosts


class GatewayFixture(unittest.TestCase):
    def setUp(self):
        # The driver is mocked. A regular file is enough to check TLS settings.
        self.ca = str(Path(__file__).resolve())
        self.settings = SimpleNamespace(POSTGRES_USER="app@user", POSTGRES_DB="fixture",
                                        POSTGRES_PASSWORD="p%/?:", POSTGRES_HOST="edge-a,edge-b,edge-c",
                                        POSTGRES_PORT=6432)
        self.enterContext(patch.dict(os.environ, PGSSLROOTCERT=self.ca, PGSSLMODE="verify-full"))
        for key in ("PGHOSTADDR", "PGSERVICE"):
            os.environ.pop(key, None)


class GatewayTests(GatewayFixture):
    def test_legacy_url_unchanged(self):
        self.settings.POSTGRES_HOST = "postgres"
        for sync, driver in ((True, "psycopg2"), (False, "asyncpg")):
            self.assertEqual(postgres_url(self.settings, sync=sync),
                             f"postgresql+{driver}://app%40user:p%25%2F%3F%3A@postgres:6432/fixture")

    def test_driver_specific_tls_and_writer_selection(self):
        for sync in (False, True):
            opts = parse_qs(urlsplit(postgres_url(self.settings, sync=sync)).query)
            self.assertEqual(opts["host"], ["edge-a,edge-b,edge-c"])
            self.assertEqual(opts["port"], ["6432,6432,6432"])
            self.assertEqual(opts["target_session_attrs"], ["read-write"])
            if sync:
                self.assertEqual(opts["sslmode"], ["verify-full"])
                self.assertEqual(opts["sslrootcert"], [self.ca])
                self.assertEqual(opts["gssencmode"], ["disable"])
                self.assertNotIn("ssl", opts)
            else:
                self.assertEqual(opts["ssl"], ["verify-full"])
                self.assertNotIn("sslmode", opts)
                self.assertNotIn("sslrootcert", opts)

    def test_invalid_or_ambiguous_configuration(self):
        for raw in ("a,,b", "a,", "a,A.", "a,b:6432", "/var/run/postgresql,b", "a,b?ssl=disable", "a,.."):
            with self.subTest(host=raw), self.assertRaises(ValueError):
                writer_hosts(raw)
        self.assertEqual(writer_hosts("A.example., 2001:db8::1"), ("a.example", "2001:db8::1"))
        for key, value in (("PGSSLMODE", "require"), ("PGSSLROOTCERT", "relative"),
                           ("PGSSLROOTCERT", self.ca + ".missing"), ("PGSERVICE", "shadow"),
                           ("PGHOSTADDR", "127.0.0.1")):
            with self.subTest(key=key), patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                postgres_url(self.settings, sync=False)
        self.settings.POSTGRES_DB = "fixture?ssl=disable"
        with self.assertRaises(ValueError):
            postgres_url(self.settings, sync=True)

    def connect(self, responses):
        connect = AsyncMock(side_effect=responses)
        errors = SimpleNamespace(PostgresConnectionError=ConnectionError, CannotConnectNowError=TimeoutError,
                                 TargetServerAttributeNotMatched=LookupError)
        self.enterContext(patch.dict(sys.modules, asyncpg=SimpleNamespace(connect=connect, exceptions=errors)))
        self.calls = connect
        return asyncio.run(open_writer(self.settings, server_settings={"search_path": "members,public"}))

    def test_connect_only_retries_before_returning_new_connection(self):
        conn = Mock()
        self.assertIs(self.connect([TimeoutError(), LookupError(), conn]), conn)
        self.assertEqual([call.kwargs["host"] for call in self.calls.await_args_list],
                         ["edge-a", "edge-b", "edge-c"])
        for call in self.calls.await_args_list:
            self.assertEqual(call.kwargs["ssl"], "verify-full")
            self.assertEqual(call.kwargs["timeout"], CONNECT_TIMEOUT)
            self.assertEqual(call.kwargs["target_session_attrs"], "read-write")
            self.assertEqual(call.kwargs["server_settings"]["search_path"], "members,public")
        self.assertEqual(conn.mock_calls, [])

    def test_auth_error_and_cancellation_do_not_retry(self):
        for failure in (ValueError(), asyncio.CancelledError()):
            with self.assertRaises(type(failure)):
                self.connect([failure, Mock()])
            self.calls.assert_awaited_once()

    def test_all_offline_and_missing_ca(self):
        with self.assertRaisesRegex(ConnectionError, "No writable PostgreSQL"):
            self.connect([ConnectionRefusedError(), TimeoutError(), ConnectionResetError()])
        self.assertEqual(self.calls.await_count, 3)
        os.environ.pop("PGSSLROOTCERT")
        with self.assertRaises(ValueError):
            self.connect([Mock()])
        self.calls.assert_not_awaited()


class BackupGatewayTests(GatewayFixture):
    def test_dump_matches_primary_but_restore_remains_isolated(self):
        from scripts.database_backup import BackupError, _client_env

        with patch.dict(os.environ, PGHOST="edge-a,edge-b", PGPORT="6432", PGDATABASE="fixture",
                        PGUSER="reader", PGPASSWORD="synthetic", PGHOSTADDR="ignored", PGSERVICE="ignored",
                        RESTORE_HOST="recovery", RESTORE_PASSWORD="synthetic", RESTORE_PORT="5432",
                        RESTORE_USER="operator"):
            source = _client_env(recovery=False)
            self.assertEqual(source["PGHOST"], "edge-a,edge-b")
            self.assertEqual(source["PGTARGETSESSIONATTRS"], "primary")
            self.assertIn("default_transaction_read_only=on", source["PGOPTIONS"])
            self.assertEqual(source["PGSSLMODE"], "verify-full")
            self.assertEqual(source["PGSSLROOTCERT"], self.ca)
            target = _client_env(recovery=True)
            self.assertEqual(target["PGHOST"], "recovery")
            for name in ("PGSSLROOTCERT", "PGSSLMODE", "PGTARGETSESSIONATTRS", "PGOPTIONS", "PGGSSENCMODE"):
                self.assertNotIn(name, target)
            for name in ("PGHOSTADDR", "PGSERVICE"):
                self.assertNotIn(name, target)
                self.assertNotIn(name, source)
            for host in ("EDGE-B.", "edge-a", "x,y"):
                with patch.dict(os.environ, RESTORE_HOST=host), self.assertRaises(BackupError):
                    _client_env(recovery=True)
            with patch.dict(os.environ, PGSSLMODE="disable"), self.assertRaises(BackupError):
                _client_env(recovery=False)


class SQLAlchemyGatewayTests(GatewayFixture):
    def test_actual_dialects_decode_all_addresses(self):
        from app.config import Settings
        from sqlalchemy.engine import make_url
        from sqlalchemy.dialects.postgresql import asyncpg, psycopg2

        config = Settings(_env_file=None, **vars(self.settings))
        for url, dialect, hosts, ports in (
            (config.DATABASE_URL, asyncpg.dialect, ["edge-a", "edge-b", "edge-c"], [6432, 6432, 6432]),
            (config.DATABASE_URL_SYNC, psycopg2.dialect, "edge-a,edge-b,edge-c", "6432,6432,6432"),
        ):
            args, options = dialect().create_connect_args(make_url(url))
            self.assertFalse(args)
            self.assertEqual(options["host"], hosts)
            self.assertEqual(options["port"], ports)
            self.assertEqual(options["user"], self.settings.POSTGRES_USER)
            self.assertEqual(options["password"], self.settings.POSTGRES_PASSWORD)
            self.assertEqual(options["target_session_attrs"], "read-write")

    def test_pool_creation_failure_uses_existing_database_error_path(self):
        from app import database
        from sqlalchemy.exc import OperationalError

        failed = AsyncMock(side_effect=ConnectionError("private driver detail"))
        with patch.object(database, "open_writer", failed), self.assertRaises(OperationalError) as caught:
            asyncio.run(database._cluster_connection({}))
        self.assertNotIn("private driver detail", str(caught.exception))

    def test_checkout_invalidates_readonly_and_broken_sessions(self):
        from app import database
        from sqlalchemy.exc import DisconnectionError

        client = Mock()
        for result in (False, None, ConnectionError("lost")):
            client.run_async.side_effect = [result]
            with self.assertRaises(DisconnectionError):
                database._require_writer(client, None, None)
        client.run_async.side_effect = [True]
        database._require_writer(client, None, None)
