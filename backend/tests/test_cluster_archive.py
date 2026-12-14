"""No database or remote storage. Synthetic controls, certificates and catalogs only."""
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch


spec = spec_from_file_location("cluster_archive", Path(__file__).parents[2] / "docker/cluster/archive.py")
archive = module_from_spec(spec)
spec.loader.exec_module(archive)
RUN_COMMAND = archive.invoke
BACKREST = archive.backrest
SYSTEM = "9876543210987654321"
FULL = "20261201-001500F"
DIFF = FULL + "_20261202-001500D"
T = int(datetime(2026, 12, 1, 0, 16, tzinfo=timezone.utc).timestamp())
ITEM = dict(label=FULL, type="full", stop=T)
DAY = 86400
S3 = dict(type="s3", endpoint="objects.example.invalid", key="synthetic", secret="synthetic-only-value",
          bucket="backups-1", region="example-1", path="/cluster/main", cipher_pass="1a" * 32)


def report():
    return [dict(name="main", status={"code": 0}, db=[{"id": 1, "version": "16", "system-id": int(SYSTEM)}],
                 backup=[dict(type="full", label=FULL, database={"id": 1}, timestamp={"stop": T}, error=False)])]


class ClusterArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.recovery = self.root / "recovery"
        self.recovery.mkdir(mode=0o700)
        self.config = self.root / "backrest.conf"
        self.enterContext(patch.multiple(archive, ROOT=self.root, DATA=self.root / "source", RUN=self.root,
                                         CONFIG=self.config, RECOVERY=self.recovery))
        self.invoke = self.enterContext(patch.object(archive, "invoke"))
        self.info = self.enterContext(patch.object(archive, "backrest"))

    def test_posix_requires_lab_and_s3_requires_canonical_private_fields(self):
        local = dict(type="posix", cipher_pass="9" * 48)
        with self.assertRaises(RuntimeError):
            archive.settings(local, False)
        self.assertIn("repo1-path=/repository", archive.settings(local, True))
        for changes in (dict(cipher_pass="short"), dict(path="/test/../other"), dict(path="/"),
                        dict(endpoint="http://example.org"), dict(endpoint="a..b"), dict(region="cn\nforce=y"),
                        dict(bucket="bucket."), dict(secret="a" * 16 + "\x00"), dict(retention_diff=True),
                        dict(retention_full=1), dict(verify_tls=False)):
            with self.subTest(change=next(iter(changes))), self.assertRaises(RuntimeError):
                archive.settings(dict(S3, **changes), False)

    def test_private_atomic_s3_settings_and_no_credentials_in_arguments(self):
        source = self.root / "archive.json"
        source.write_text(json.dumps(S3))
        source.chmod(0o644)
        with self.assertRaises(RuntimeError):
            archive.configure(False)
        source.chmod(0o400)
        archive.configure(False)
        config = self.config.read_text()
        for option in ("repo1-retention-full=4", "repo1-retention-diff=14", "repo1-storage-verify-tls=y",
                       "repo1-cipher-type=aes-256-cbc", "repo1-retention-archive-type=full"):
            self.assertIn(option, config)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        BACKREST("backup", "--type=full")
        self.assertEqual(self.invoke.call_args.args, (
            "pgbackrest", "--config=" + str(self.config), "--stanza=main", "--type=full", "backup"))

    def test_drop_environment_overrides_and_hide_tool_failures(self):
        result = Mock(returncode=73, stdout="private", stderr="private")
        with patch.dict(os.environ, {"PGBACKREST_REPO1_PATH": "private", "PGPASSWORD": "private"}), \
                patch.object(archive.subprocess, "run", return_value=result) as runner, \
                self.assertRaisesRegex(RuntimeError, r"^pgbackrest failed \(73\)$"):
            RUN_COMMAND("pgbackrest", "check")
        self.assertNotIn("private", str(runner.call_args.kwargs))

    def test_local_leader_requires_role_and_https_no_redirect(self):
        (self.root / "patroni.yml").write_text(json.dumps({"restapi": {"connect_address": "10.0.0.1:8008"}}))
        with patch.object(archive.ssl, "create_default_context") as tls, \
                patch.object(archive.http.client, "HTTPSConnection") as https:
            self.invoke.return_value = SYSTEM + "|t|on|on"
            self.assertIsNone(archive.primary())
            https.assert_not_called()
            self.invoke.return_value = SYSTEM + "|f|off|off"
            with self.assertRaises(RuntimeError):
                archive.primary()
            self.invoke.return_value = SYSTEM + "|f|off|on"
            https.return_value.getresponse.return_value.status = 302
            with self.assertRaises(RuntimeError):
                archive.primary()
            https.return_value.getresponse.return_value.status = 200
            self.assertEqual(archive.primary(), SYSTEM)
            https.return_value.request.assert_called_with("GET", "/primary")
            paths = self.root / "pki"
            tls.assert_called_with(cafile=paths / "rest-ca.crt")
            tls.return_value.load_cert_chain.assert_called_with(paths / "rest.crt", paths / "rest.key")

    def test_catalog_validates_identity_and_strips_repository_response(self):
        entries = report()
        entries[0]["secret"] = "private"
        self.info.return_value = json.dumps(entries)
        self.assertEqual(archive.catalog(), (SYSTEM, [ITEM]))
        for field, value in (("status", {"code": 99}), ("name", "other"), ("db", []),
                             ("backup", [dict(entries[0]["backup"][0], error=True)]),
                             ("backup", [dict(entries[0]["backup"][0], label="--bad")])):
            self.info.return_value = json.dumps([dict(entries[0], **{field: value})])
            with self.assertRaises((ValueError, RuntimeError)):
                archive.catalog()

    def test_schedule_from_successful_backups(self):
        self.assertEqual(archive.due([], T), "full")
        self.assertIsNone(archive.due([ITEM], T + DAY - 1))
        self.assertEqual(archive.due([ITEM], T + DAY), "diff")
        recent_diff = dict(type="diff", stop=T + DAY * 6 + 1)
        self.assertEqual(archive.due([ITEM, recent_diff], T + DAY * 7), "full")
        with self.assertRaises(RuntimeError):
            archive.due([ITEM], T - 1)

    def test_standby_denied_and_lease_rechecked(self):
        with patch.object(archive, "primary", return_value=None):
            self.assertEqual(archive.backup("scheduled"), "standby")
            for action in ("check", "full", "init", "diff"):
                with self.assertRaises(RuntimeError):
                    archive.backup(action)
        self.info.assert_not_called()
        for identities in ([SYSTEM, None], [SYSTEM, SYSTEM + "1"]):
            with patch.object(archive, "primary", side_effect=identities), \
                    patch.object(archive, "catalog", return_value=(SYSTEM, [ITEM])), \
                    self.assertRaises(RuntimeError):
                archive.backup("diff")
        self.info.assert_not_called()

    def test_creation_and_full_backup_require_new_receipt(self):
        with patch.object(archive, "primary", return_value=SYSTEM):
            archive.backup("init")
            self.assertEqual(self.info.call_args_list, [call("stanza-create"), call("check")])
            self.info.reset_mock()
            with patch.object(archive, "catalog", side_effect=[(SYSTEM, []), (SYSTEM, [ITEM])]):
                self.assertEqual(archive.backup("scheduled"), "full")
            self.info.assert_called_once_with("backup", "--type=full")
            with patch.object(archive, "catalog", return_value=(SYSTEM, [ITEM])), self.assertRaises(RuntimeError):
                archive.backup("full")
            self.info.reset_mock()
            with patch.object(archive, "catalog", return_value=("other", [ITEM])), self.assertRaises(RuntimeError):
                archive.backup("full")
            self.info.assert_not_called()

    def test_pitr_explicitly_selects_older_backup_and_rejects_unsafe_fallback(self):
        entries = [ITEM, dict(label=DIFF, type="diff", stop=T + DAY)]
        self.assertEqual(archive.select(entries, None), DIFF)
        with patch.object(archive.time, "time", return_value=T + DAY * 3):
            self.assertEqual(archive.select(entries, "2026-12-01T12:00:00Z"), FULL)
            for invalid in ("2026-12-01T00:16:00Z", "2026-12-01 02:00", "2026-12-05T00:00:00Z",
                            "2026-12-02T00:00:00Z\narchive_mode=on"):
                with self.assertRaises(RuntimeError):
                    archive.select(entries, invalid)

    def test_recovery_refuses_active_database_nonempty_volume_and_wrong_identity(self):
        with patch.object(archive.os.path, "ismount", return_value=True), \
                patch.object(archive, "catalog", return_value=(SYSTEM, [ITEM])):
            with self.assertRaises(RuntimeError):
                archive.restore("wrong", None)
            archive.DATA.mkdir()
            with self.assertRaises(RuntimeError):
                archive.restore(SYSTEM, None)
            archive.DATA.rmdir()
            (self.recovery / "existing").write_text("keep")
            with self.assertRaises(RuntimeError):
                archive.restore(SYSTEM, None)
            self.assertEqual((self.recovery / "existing").read_text(), "keep")
        self.info.assert_not_called()

    def test_interrupted_restore_never_exposes_source_configuration_at_pgdata(self):
        with patch.object(archive.os.path, "ismount", return_value=True), \
                patch.object(archive, "catalog", return_value=(SYSTEM, [ITEM])):
            self.info.side_effect = RuntimeError("interrupted")
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    archive.restore(SYSTEM, None)
        self.assertFalse((self.recovery / "pgdata").exists())
        self.info.assert_called_once()

    def test_restore_removes_primary_connection_and_does_not_start_postgres(self):
        target = "2026-12-01T12:00:00Z"

        def fixture(action, *args):
            self.assertEqual(action, "restore")
            for item in ("--archive-mode=off", "--set=" + FULL, "--target=" + target,
                         "--target-action=pause", "--tablespace-map-all=" + str(self.recovery / "tablespaces")):
                self.assertIn(item, args)
            data = self.recovery / ".restore"
            (data / "recovery.signal").touch()
            (data / "PG_VERSION").write_text("16")
            for config in ("pg_hba.conf", "postgresql.conf", "postgresql.auto.conf"):
                (data / config).write_text("primary_conninfo='secret'")

        self.info.side_effect = fixture
        self.invoke.return_value = f"""Database system identifier: {SYSTEM}
max_connections setting: 123
max_wal_senders setting: 18
max_worker_processes setting: 12
max_prepared_xacts setting: 32
max_locks_per_xact setting: 456
"""
        with patch.object(archive.os.path, "ismount", return_value=True), \
                patch.object(archive, "catalog", return_value=(SYSTEM, [ITEM])), \
                patch.object(archive.time, "time", return_value=T + DAY):
            archive.restore(SYSTEM, target)
        self.invoke.assert_called_once_with("pg_controldata", str(self.recovery / ".restore"))
        directory = self.recovery / "pgdata"
        self.assertEqual((directory / "postgresql.auto.conf").read_text(), "")
        self.assertEqual((directory / "pg_hba.conf").read_text(), "local all postgres peer\n")
        config = (directory / "postgresql.conf").read_text()
        self.assertNotIn("secret", config)
        for option in ("primary_conninfo=''", "archive_mode=off", "listen_addresses=''",
                       "max_prepared_transactions=32", "max_locks_per_transaction=456",
                       "default_transaction_read_only=on", "max_logical_replication_workers=0",
                       "recovery_target_time='2026-12-01 12:00:00+00'",
                       "recovery_target_action='pause'", "archive-get", "exit 126",
                       "--pg1-path=" + str(directory)):
            self.assertIn(option, config)
