"""Private PostgreSQL backup I/O. Only the backup worker runs these functions.

The dump is staged in an unnamed file, never exposed through the exchange.
A per-file key and numbered GCM records authenticate the ID, order and an
explicit end record, including for archives larger than one GCM message.
"""
from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.postgres_client import CONNECT_TIMEOUT, cluster_ca, writer_hosts
from scripts.audit_bundle import publish_new


_MAGIC = b"MFPG\x01"
_CHUNK = 1024 * 1024
_TIMEOUT = 3600


class BackupError(RuntimeError):
    """Fixed diagnostic codes only. Never relay client output or OS errors."""


@contextmanager
def _safe(code):
    try:
        yield
        return
    except BackupError:
        raise
    except Exception:
        pass
    raise BackupError(code) from None


def _destination(root, backup_id):
    info = root.lstat()
    if (not re.fullmatch(r"[0-9a-f]{32}", backup_id) or root.resolve(strict=True) != root
            or not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid()):
        raise BackupError("invalid_backup_location")
    return root / f"{backup_id}.dump.enc"


@contextmanager
def _regular(path, *, private):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode)
                or private and (info.st_mode & 0o077 or info.st_uid != os.geteuid() or info.st_nlink != 1)):
            raise BackupError("unsafe_file")
        yield source


def _cipher(root, backup_id, salt):
    with _safe("invalid_backup_key"):
        path = Path(os.environ["BACKUP_KEY_FILE"])
        if not path.is_absolute() or path.resolve(strict=True).is_relative_to(root):
            raise BackupError("invalid_backup_key")
        with _regular(path, private=False) as key_file:
            key = key_file.read(33)
        if len(key) != 32:
            raise BackupError("invalid_backup_key")
        kdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=_MAGIC + backup_id.encode())
        return AESGCM(kdf.derive(key))


def _crypt(source, output, cipher, *, encrypt):
    counter = 0
    while True:
        nonce = counter.to_bytes(12, "big")
        if encrypt:
            data = source.read(_CHUNK)
            length = len(data).to_bytes(4, "big")
            output.write(length)
            output.write(cipher.encrypt(nonce, data, length))
        else:
            length = source.read(4)
            size = int.from_bytes(length, "big")
            if len(length) != 4 or size > _CHUNK:
                raise BackupError("invalid_backup")
            data = cipher.decrypt(nonce, source.read(size + 16), length)
            if len(data) != size:
                raise BackupError("invalid_backup")
            output.write(data)
        if not data:
            if not counter or source.read(1):
                raise BackupError("invalid_backup")
            return
        counter += 1


def _client_env(*, recovery):
    # In particular, PGHOSTADDR, PGSERVICE, PGOPTIONS and client startup files
    # must never redirect a recovery or supply the server-side target flag.
    with _safe("invalid_connection"):
        prefix = "RESTORE_" if recovery else "PG"
        env = {"PG" + name: os.environ[prefix + name] for name in ("HOST", "PORT", "USER", "PASSWORD")}
        env["PGDATABASE"] = "postgres" if recovery else os.environ["PGDATABASE"]
        if (not all(env.values())
                or not re.fullmatch(r"[0-9]{1,5}", env["PGPORT"]) or not 1 <= int(env["PGPORT"]) <= 65535
                or not re.fullmatch(r"[A-Za-z0-9_.-]+", env["PGDATABASE"])):
            raise BackupError("invalid_connection")
        hosts = writer_hosts(env["PGHOST"])
        env["PGHOST"] = ",".join(hosts)
        timeout = "10"
        if recovery:
            if len(hosts) != 1 or hosts[0] in writer_hosts(os.environ["PGHOST"]):
                raise BackupError("invalid_recovery_host")
        else:
            env["PGOPTIONS"] = "-c default_transaction_read_only=on"
            if len(hosts) > 1 or os.getenv("PGSSLMODE") == "verify-full" or os.getenv("PGSSLROOTCERT"):
                env.update(PGSSLMODE="verify-full", PGSSLROOTCERT=cluster_ca(), PGGSSENCMODE="disable")
            if len(hosts) > 1:
                # Source is intentionally read-only. Check recovery state
                # rather than requiring a writable session for pg_dump.
                env["PGTARGETSESSIONATTRS"] = "primary"
                timeout = str(CONNECT_TIMEOUT)
        return dict(env, PATH=os.environ["PATH"], PGCONNECT_TIMEOUT=timeout)


def _check_archive(staging):
    staging.seek(0)
    with _safe("invalid_dump"):
        subprocess.run(["pg_restore", "--list"], stdin=staging, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=_TIMEOUT, env={"PATH": os.environ["PATH"]})
    staging.seek(0)


def create(root: Path, backup_id: str) -> None:
    with _safe("backup_failed"):
        path = _destination(root, backup_id)
        salt = os.urandom(32)
        cipher = _cipher(root, backup_id, salt)
        with publish_new(path) as pending, tempfile.TemporaryFile(dir=root) as staging:
            subprocess.run(["pg_dump", "--no-password", "--format=custom", "--lock-wait-timeout=10s"],
                           env=_client_env(recovery=False), stdin=subprocess.DEVNULL, stdout=staging,
                           stderr=subprocess.DEVNULL, check=True, timeout=_TIMEOUT)
            _check_archive(staging)
            with pending.open("wb") as output:
                output.write(_MAGIC + salt)
                _crypt(staging, output, cipher, encrypt=True)
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


@contextmanager
def _authenticated(root, backup_id):
    path = _destination(root, backup_id)
    with tempfile.TemporaryFile(dir=root) as staging:
        with _regular(path, private=True) as source:
            if source.read(len(_MAGIC)) != _MAGIC:
                raise BackupError("invalid_backup")
            cipher = _cipher(root, backup_id, source.read(32))
            _crypt(source, staging, cipher, encrypt=False)
        _check_archive(staging)
        yield staging


def verify(root: Path, backup_id: str) -> None:
    with _safe("verification_failed"), _authenticated(root, backup_id):
        pass


def _psql(env, script):
    completed = subprocess.run(["psql", "-X", "--no-password", "-Atq", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                               input=script.encode(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               env=env, check=True, timeout=60)
    return completed.stdout.strip()


def _guarded(env, sql, *, condition="true"):
    # Check and execute on the same maintenance connection. Require a positive
    # match, including for cleanup after a failed drill.
    result = _psql(env, f"""
        SELECT coalesce(pg_catalog.current_setting('manufoundry.recovery_target', true) = 'on', false)
               AND ({condition}) AS permitted \\gset
        \\if :permitted
            {sql}
        \\else
            SELECT 'denied';
        \\endif
    """)
    if result == b"denied":
        raise BackupError("invalid_recovery_target")
    return result


def restore(root: Path, backup_id: str, *, drill: bool) -> dict:
    """Restore into a fresh database on a dedicated, explicitly marked server."""
    if type(drill) is not bool:
        raise BackupError("invalid_drill")
    with _safe("recovery_failed"), _authenticated(root, backup_id) as staging:
        admin = _client_env(recovery=True)
        database = "recovery_" + uuid4().hex
        oid = int(_guarded(admin, f"""
            CREATE DATABASE {database} TEMPLATE template0;
            SELECT oid FROM pg_catalog.pg_database WHERE datname = '{database}';
        """))
        target = dict(admin, PGDATABASE=database)
        try:
            subprocess.run(["pg_restore", "--no-password", "--single-transaction", "--exit-on-error",
                            "--no-owner", "--no-privileges", "--no-tablespaces", "--dbname", database],
                           stdin=staging, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=target, check=True, timeout=_TIMEOUT)
            tables = int(_psql(target, "SELECT count(*) FROM pg_catalog.pg_stat_user_tables;"))
            if tables <= 0:
                raise BackupError("empty_restore")
            return {"database": database, "tables": tables}
        finally:
            if drill:
                with _safe("drill_cleanup_failed"):
                    _guarded(admin, f"DROP DATABASE {database};", condition=(
                        f"EXISTS (SELECT 1 FROM pg_catalog.pg_database WHERE oid={oid} AND datname='{database}')"
                    ))
