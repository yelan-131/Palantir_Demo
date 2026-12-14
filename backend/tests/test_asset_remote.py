"""Offline transport tests. No SDK, application credentials, service or database."""
import hashlib
import io
import sys
import tempfile
import unittest
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.services import asset_remote as remote

KEY = "tenants/3/forms/17/" + "a" * 24 + "/" + "b" * 32
SECRET = "never-print-this"


class ClientError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code, "Message": SECRET}}
        super().__init__(SECRET)


class IncompleteReadError(Exception):
    pass


class Body(io.BytesIO):
    def read(self, size=-1):
        if not 0 < size <= 1024 * 1024:
            raise AssertionError("Expected a bounded read")
        return super().read(min(size, 32768))


def response(data):
    return {"Body": Body(data), "ContentLength": len(data)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(
            ASSET_S3_ENDPOINT="http://127.0.0.1:9000", ASSET_S3_REGION="us-east-1",
            ASSET_S3_BUCKET="private-assets", ASSET_S3_PREFIX="/manufoundry/",
            ASSET_S3_ACCESS_KEY="test-user", ASSET_S3_SECRET_KEY=SECRET, IS_PRODUCTION=False,
        )
        self.client = Mock()
        self.session = Mock()
        self.session.return_value.client.return_value = self.client
        sdk = {
            "boto3": SimpleNamespace(Session=self.session),
            "botocore": SimpleNamespace(),
            "botocore.config": SimpleNamespace(Config=SimpleNamespace),
            "botocore.exceptions": SimpleNamespace(ClientError=ClientError, IncompleteReadError=IncompleteReadError),
        }
        self.enterContext(patch.dict(sys.modules, sdk))
        self.enterContext(patch.object(remote, "_settings", return_value=self.settings))
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "input"
        self.data = b"abc"
        self.path.write_bytes(self.data)

    def put(self):
        remote.put_verified(KEY, self.path, len(self.data), digest(self.data))

    def test_lazy_settings_check_and_production_endpoint(self):
        with patch.dict(sys.modules, {"boto3": None, "botocore": None}):
            remote.validate_settings()
            self.settings.IS_PRODUCTION = True
            with self.assertRaises(remote.RemoteError):
                remote.validate_settings(self.settings)
            self.settings.ASSET_S3_ENDPOINT = "https://objects.example.invalid"
            remote.validate_settings(self.settings)
        self.session.assert_not_called()

    def test_invalid_scope_or_credentials_never_creates_session(self):
        for field, value in [
            ("ASSET_S3_ACCESS_KEY", " "), ("ASSET_S3_SECRET_KEY", ""),
            ("ASSET_S3_BUCKET", "bad/bucket"), ("ASSET_S3_PREFIX", "a/../b"),
            ("ASSET_S3_ENDPOINT", "http://external.example.invalid"),
            ("ASSET_S3_ENDPOINT", "https://user:pass@objects.example.invalid"),
            ("ASSET_S3_ENDPOINT", "https://objects.example.invalid?token=bad"),
        ]:
            with self.subTest(field=field), patch.object(self.settings, field, value):
                with self.assertRaises(remote.RemoteError):
                    self.put()
        for key in ("", "/tenants/1/file", "tenants/1/../file", "tenants/3/a\\b", "not-tenant"):
            with self.assertRaises(remote.RemoteError):
                remote.fetch_verified(key, None, 0, digest(b""))
        for size, expected in ((-1, digest(b"")), (False, digest(b"")), (0, "not-a-hash")):
            with self.assertRaises(remote.IntegrityError):
                remote.fetch_verified(KEY, None, size, expected)
        self.session.assert_not_called()

    def test_conditional_file_body_and_verified_readback(self):
        uploaded = []
        self.client.put_object.side_effect = lambda **kw: uploaded.append(kw["Body"].read(16))
        result = response(self.data)
        self.client.get_object.return_value = result
        self.put()
        self.session.assert_called_once_with(aws_access_key_id="test-user", aws_secret_access_key=SECRET,
                                             region_name="us-east-1")
        options = self.session.return_value.client.call_args.kwargs["config"]
        self.assertEqual(options.signature_version, "s3v4")
        args = self.client.put_object.call_args.kwargs
        self.assertEqual(uploaded, [self.data])
        self.assertEqual(args["IfNoneMatch"], "*")
        self.assertEqual(args["ContentLength"], len(self.data))
        self.assertEqual(args["ChecksumSHA256"], b64encode(hashlib.sha256(self.data).digest()).decode())
        self.assertNotIn("ACL", args)
        self.assertTrue(args["Body"].closed)
        self.client.get_object.assert_called_once_with(Bucket="private-assets", Key="manufoundry/" + KEY)
        self.assertTrue(result["Body"].closed)
        self.client.close.assert_called_once()

    def test_refuses_changed_local_source_and_corrupt_readback(self):
        self.path.write_bytes(b"xyz")
        with self.assertRaises(remote.IntegrityError):
            self.put()
        self.client.put_object.assert_not_called()
        self.path.write_bytes(self.data)
        self.client.get_object.return_value = response(b"xyz")
        with self.assertRaises(remote.IntegrityError):
            self.put()
        self.client.put_object.assert_called_once()
        self.client.delete_object.assert_not_called()

    def test_conflict_requires_identical_bytes_without_overwrite(self):
        self.client.put_object.side_effect = ClientError("PreconditionFailed")
        self.client.get_object.side_effect = [response(self.data), response(b"def")]
        self.put()
        with self.assertRaises(remote.IntegrityError):
            self.put()
        self.assertEqual(self.client.put_object.call_count, 2)
        self.assertTrue(all(c.kwargs["IfNoneMatch"] == "*" for c in self.client.put_object.call_args_list))
        self.client.delete_object.assert_not_called()

    def test_competing_deletion_retries_conditionally_from_start(self):
        def put(**kwargs):
            self.assertEqual(kwargs["Body"].read(8), self.data)
            self.assertEqual(kwargs["IfNoneMatch"], "*")
            if self.client.put_object.call_count == 1:
                raise ClientError("ConditionalRequestConflict")

        self.client.put_object.side_effect = put
        self.client.get_object.side_effect = [ClientError("NoSuchKey"), response(self.data)]
        self.put()
        self.assertEqual(self.client.put_object.call_count, 2)

    def test_large_download_and_empty_verification_only(self):
        class PartialWriter(io.BytesIO):
            def write(self, data):
                return super().write(data[:4096])

        data = b"0123456789" * 130000
        result, empty = response(data), response(b"")
        self.client.get_object.side_effect = [result, empty]
        key = "tenants/3/knowledge/" + digest(data)
        with PartialWriter() as target:
            remote.fetch_verified(key, target, len(data), digest(data))
            self.assertEqual(target.getvalue(), data)
        remote.fetch_verified(KEY, None, 0, digest(b""))
        self.assertTrue(result["Body"].closed and empty["Body"].closed)

    def test_strict_length_digest_and_resource_cleanup(self):
        for payload, length in ((b"abc", 0), (b"abc", None), (b"ab", 3), (b"abcd", 3), (b"xyz", 3)):
            body = Body(payload)
            self.client.get_object.return_value = {"Body": body, "ContentLength": length}
            with self.subTest(length=length), self.assertRaises(remote.IntegrityError):
                remote.fetch_verified(KEY, None, 3, digest(b"abc"))
            self.assertTrue(body.closed)
        self.assertEqual(self.client.close.call_count, 5)

    def test_missing_is_distinct_from_denied_and_sdk_errors_are_sanitized(self):
        for code, expected in (("NoSuchKey", remote.ObjectMissing), ("404", remote.ObjectMissing),
                               ("AccessDenied", remote.RemoteError), ("NoSuchBucket", remote.RemoteError)):
            self.client.get_object.side_effect = ClientError(code)
            with self.assertRaises(remote.RemoteError) as raised:
                remote.fetch_verified(KEY, None, 0, digest(b""))
            self.assertIs(type(raised.exception), expected)
            self.assertNotIn(SECRET, str(raised.exception))
            self.assertTrue(raised.exception.__suppress_context__)
        self.session.side_effect = RuntimeError(SECRET)
        with self.assertRaises(remote.RemoteError) as raised:
            self.put()
        self.assertNotIn(SECRET, str(raised.exception))

    def test_midstream_failures_close_body_and_client(self):
        for failure, expected in ((IncompleteReadError(SECRET), remote.IntegrityError),
                                  (OSError(SECRET), remote.RemoteError)):
            body = Mock()
            body.read.side_effect = [b"a", failure]
            self.client.get_object.return_value = {"Body": body, "ContentLength": 3}
            with self.assertRaises(expected) as raised:
                remote.fetch_verified(KEY, None, 3, digest(self.data))
            self.assertNotIn(SECRET, str(raised.exception))
            body.close.assert_called_once()
        self.assertEqual(self.client.close.call_count, 2)
