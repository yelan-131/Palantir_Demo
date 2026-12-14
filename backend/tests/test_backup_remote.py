"""Worker-only offsite tests with synthetic dumps and a memory-backed S3 double."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import backup_remote as remote, database_backup


ID = "a" * 32
NAME = ID + ".dump.enc"
SOURCE = b"PGDMP" + bytes(range(256))


class Missing(Exception):
    response = {"Error": {"Code": "404"}}


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / NAME
        key = self.root.parent / (self.root.name + ".key")
        self.enterContext(patch.dict(os.environ, dict(
            BACKUP_KEY_FILE=str(key), PGHOST="source", PGPORT="5432",
            PGUSER="reader", PGPASSWORD="fake", PGDATABASE="db",
            BACKUP_S3_ENDPOINT="https://example.invalid", BACKUP_S3_BUCKET="test",
            BACKUP_S3_PREFIX="site/db", BACKUP_S3_ACCESS_KEY="fake",
            BACKUP_S3_SECRET_KEY="fake-key", BACKUP_S3_ALLOW_HTTP="false",
        )))
        with key.open("xb") as stream:
            self.addCleanup(key.unlink)
            stream.write(os.urandom(32))

        def fake_pg(argv, **kwargs):
            if argv[0] == "pg_dump":
                kwargs["stdout"].write(SOURCE)
            else:
                self.assertEqual(argv, ["pg_restore", "--list"])
                self.assertEqual(kwargs["stdin"].read(), SOURCE)

        self.enterContext(patch.object(database_backup.subprocess, "run", side_effect=fake_pg))
        database_backup.create(self.root, ID)
        self.data = self.path.read_bytes()
        self.assertNotIn(SOURCE, self.data)
        self.object = None

        @contextmanager
        def store():
            yield self.client, "test", "site/db/"

        def head(**kwargs):
            if self.object is None:
                raise Missing()
            return dict(ContentLength=len(self.object))

        def get(**kwargs):
            return dict(Body=io.BytesIO(self.object), **head())

        def put(*, Bucket, Key, Body, ContentLength, IfNoneMatch):
            self.assertEqual((Bucket, Key, IfNoneMatch), ("test", "site/db/" + NAME, "*"))
            self.assertIsNone(self.object)
            self.object = Body.read(ContentLength)

        self.client = Mock()
        self.client.head_object.side_effect = head
        self.client.get_object.side_effect = get
        self.client.put_object.side_effect = put
        self.enterContext(patch.object(remote, "_store", store))

    def test_fixed_destination_and_explicit_credentials(self):
        self.assertTrue(remote.configured())
        for name, value in [
            ("ENDPOINT", "https://user@example.invalid"), ("ENDPOINT", "http://minio:9000"),
            ("BUCKET", "/tmp/db"), ("PREFIX", "site/../db"), ("ACCESS_KEY", ""), ("SECRET_KEY", ""),
        ]:
            with patch.dict(os.environ, {"BACKUP_S3_" + name: value}):
                self.assertFalse(remote.configured())

    def test_round_trip_readback_and_idempotent_replay(self):
        self.assertFalse(remote.matches(self.root, ID))
        remote.replicate(self.root, ID)
        remote.replicate(self.root, ID)
        self.client.put_object.assert_called_once()
        self.assertEqual(self.object, self.data)
        self.assertTrue(remote.matches(self.root, ID))
        self.assertEqual(self.client.get_object.call_count, 3)
        self.path.unlink()
        remote.fetch(self.root, ID)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(remote.RemoteError):
            remote.fetch(self.root, ID)
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_different_object_of_equal_size_or_truncated_object_is_never_replaced(self):
        for blob in (self.data[:-1], bytes(len(self.data))):
            self.object = blob
            self.assertFalse(remote.matches(self.root, ID))
            with self.assertRaises(remote.RemoteError):
                remote.replicate(self.root, ID)
        self.client.put_object.assert_not_called()

    def test_corruption_and_wrong_object_id_never_reach_the_vault(self):
        self.path.unlink()
        for blob, backup_id in [(self.data[:-1], ID), (self.data, "b" * 32)]:
            self.object = blob
            with self.assertRaises(remote.RemoteError):
                remote.fetch(self.root, backup_id)
            self.assertEqual(list(self.root.iterdir()), [])

    def test_corrupt_local_dump_unsafe_permissions_and_invalid_id_rejected_before_network(self):
        self.path.write_bytes(self.data[:-1])
        with self.assertRaises(remote.RemoteError):
            remote.replicate(self.root, ID)
        self.path.chmod(0o644)
        with self.assertRaises(remote.RemoteError):
            remote.matches(self.root, ID)
        with self.assertRaises(remote.RemoteError):
            remote.fetch(self.root, "../" + ID)
        self.assertFalse(self.client.mock_calls)

    def test_post_upload_corruption_and_access_errors_fail_closed(self):
        self.client.get_object.side_effect = lambda **kw: dict(
            Body=io.BytesIO(bytes(len(self.data))), ContentLength=len(self.data))
        with self.assertRaises(remote.RemoteError):
            remote.replicate(self.root, ID)
        self.client.head_object.side_effect = PermissionError("private details")
        with self.assertRaisesRegex(remote.RemoteError, "^remote_operation_failed$"):
            remote.matches(self.root, ID)
        self.client.put_object.assert_called_once()

    @patch.object(remote, "_PART", 64)
    def test_multipart_requires_conditional_completion_and_aborts_errors(self):
        self.client.create_multipart_upload.return_value = dict(UploadId="upload")
        self.client.upload_part.return_value = dict(ETag="tag")
        self.client.complete_multipart_upload.side_effect = PermissionError("private details")
        with self.assertRaises(remote.RemoteError):
            remote.replicate(self.root, ID)
        self.client.abort_multipart_upload.assert_called_once()
        self.assertEqual(self.client.complete_multipart_upload.call_args.kwargs["IfNoneMatch"], "*")
        self.assertEqual(b"".join(c.kwargs["Body"] for c in self.client.upload_part.call_args_list), self.data)
        self.client.put_object.assert_not_called()

    def test_catalog_limits_pages_and_filters_irrelevant_or_malformed_keys(self):
        stamp = datetime.now(timezone.utc)
        objects = [dict(Key=f"site/db/{n:032x}.dump.enc", Size=n + 1, LastModified=stamp + timedelta(seconds=n))
                   for n in range(120)]
        invalid = [dict(objects[-1], Key=key) for key in (NAME, "site/db/wrong", "site/db/inner/" + NAME)]
        self.client.get_paginator.return_value.paginate.return_value = [
            dict(Contents=objects[:80]), {}, dict(Contents=objects[80:] + invalid)]
        items = remote.catalog()
        self.assertEqual([i["id"] for i in items], [f"{n:032x}" for n in reversed(range(20, 120))])
        self.assertEqual(set(items[0]), {"id", "size", "created_at"})
