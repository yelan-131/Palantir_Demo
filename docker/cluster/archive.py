"""Physical backups of the Patroni leader and network-isolated recovery of a new copy."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import http.client
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path("/etc/cluster")
RUN = Path("/run/cluster")
CONFIG = RUN / "pgbackrest.conf"
DATA = Path("/var/lib/postgresql/data/pgdata")
RECOVERY = Path("/recovery")


def require(valid, message):
    if not valid:
        raise RuntimeError(message)


def settings(data, lab):
    """Constrain all interpolated values to single, unambiguous pgBackRest options."""
    def field(key, pattern):
        value = data.get(key)
        require(isinstance(value, str) and re.fullmatch(pattern, value), "invalid " + key)
        return value

    def count(key, default, minimum):
        value = data.get(key, default)
        require(type(value) is int and minimum <= value <= 365, "invalid " + key)
        return value

    allowed = {"type", "cipher_pass", "retention_full", "retention_diff"}
    kind = field("type", "s3|posix")
    values = {
        "repo1-type": kind,
        "repo1-cipher-type": "aes-256-cbc",
        "repo1-cipher-pass": field("cipher_pass", "[A-Fa-f0-9]{48,128}"),
        "repo1-retention-full": count("retention_full", 4, 2),
        "repo1-retention-diff": count("retention_diff", 14, 1),
        # Retain WAL with the corresponding full backup, including after a failover.
        "repo1-retention-archive-type": "full",
        "lock-path": RUN / "locks",
        "log-path": RUN,
        "log-level-file": "off",
        "log-level-console": "error",
        "archive-timeout": 180,
        "process-max": 2,
    }
    if kind == "posix":
        require(lab, "local repository requires lab mode")
        values["repo1-path"] = "/repository"
    else:
        allowed.update({"endpoint", "region", "bucket", "path", "key", "secret"})
        endpoint = field("endpoint", "[a-z0-9.-]{3,253}")
        require("." in endpoint and all(re.fullmatch("[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", label)
                                        for label in endpoint.split(".")), "invalid endpoint")
        path = field("path", "/[A-Za-z0-9_./-]{1,511}")
        require(all(part not in ("", ".", "..") for part in path.split("/")[1:]), "invalid path")
        values.update({
            "repo1-path": path,
            "repo1-s3-endpoint": endpoint,
            "repo1-s3-region": field("region", "[a-z0-9-]{1,80}"),
            "repo1-s3-bucket": field("bucket", "[a-z0-9][a-z0-9-]{1,61}[a-z0-9]"),
            "repo1-s3-key": field("key", "[A-Za-z0-9_-]{8,128}"),
            "repo1-s3-key-secret": field("secret", "[A-Za-z0-9_+/=-]{16,256}"),
            "repo1-s3-uri-style": "path",
            "repo1-storage-verify-tls": "y",
        })
    require(set(data) <= allowed, "unexpected archive settings")
    options = "".join(f"{k}={v}\n" for k, v in values.items())
    return f"[global]\n{options}\n[main]\npg1-path={DATA}\npg1-socket-path=/var/run/postgresql\npg1-port=5432\n"


def atomic(path, text):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def private(path):
    mode = path.lstat()
    require(stat.S_ISREG(mode.st_mode) and mode.st_uid == os.geteuid() and not mode.st_mode & 0o077,
            "archive credentials must be private")


def configure(lab):
    source = ROOT / "archive.json"
    private(source)
    text = settings(json.loads(source.read_text()), lab)
    (RUN / "locks").mkdir(mode=0o700, exist_ok=True)
    atomic(CONFIG, text)


def invoke(*args, timeout=None):
    env = {"PATH": os.environ.get("PATH") or os.defpath, "LC_ALL": "C",
           "TZ": "UTC", "PGCONNECT_TIMEOUT": "5"}
    proc = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, timeout=timeout)
    require(proc.returncode == 0, f"{args[0]} failed ({proc.returncode})")
    return proc.stdout.strip()


def backrest(command, *options):
    return invoke("pgbackrest", f"--config={CONFIG}", "--stanza=main", *options, command)


def primary():
    """Require both the local PostgreSQL role and the local Patroni leader lease."""
    row = invoke("psql", "-XAtqw", "-h", "/var/run/postgresql", "-U", "postgres", "-p", "5432",
                 "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c",
                 "SELECT system_identifier, pg_is_in_recovery(), current_setting('transaction_read_only'),"
                 " current_setting('archive_mode') FROM pg_catalog.pg_control_system()", timeout=10)
    identity, standby, readonly, archive = row.split("|")
    if standby == "t":
        return None
    require(standby == "f" and readonly == "off" and archive == "on", "invalid writer or archive state")
    address = json.loads((ROOT / "patroni.yml").read_text())["restapi"]["connect_address"]
    host, port = address.split(":")
    require(port == "8008" and str(IPv4Address(host)) == host, "invalid local Patroni address")
    certs = ROOT / "pki"
    context = ssl.create_default_context(cafile=certs / "rest-ca.crt")
    context.load_cert_chain(certs / "rest.crt", certs / "rest.key")
    with closing(http.client.HTTPSConnection(host, 8008, timeout=5, context=context)) as conn:
        conn.request("GET", "/primary")
        require(conn.getresponse().status == 200, "local node has no leader lease")
    return identity


def catalog():
    stanza, = json.loads(backrest("info", "--output=json"))
    require(stanza["name"] == "main" and stanza["status"]["code"] in (0, 2), "repository unavailable")
    database, = stanza["db"]
    require(str(database["version"]) == "16", "repository major version mismatch")
    system = str(database["system-id"])
    require(re.fullmatch("[0-9]{1,20}", system), "invalid database identity")
    items = []
    for backup in stanza["backup"]:
        require(backup["database"]["id"] == database["id"] and not backup.get("error"),
                "inconsistent backup chain")
        label, kind, stop = backup["label"], backup["type"], backup["timestamp"]["stop"]
        require(re.fullmatch(r"\d{8}-\d{6}F(?:_\d{8}-\d{6}[DI])?", label)
                and kind in ("full", "diff", "incr") and type(stop) is int and stop > 0, "bad manifest")
        items.append(dict(label=label, type=kind, stop=stop))
    return system, sorted(items, key=lambda b: b["stop"])


def due(items, now):
    require(not items or items[-1]["stop"] <= now, "check scheduler clock")
    full = [b for b in items if b["type"] == "full"]
    if not full or now - full[-1]["stop"] >= 7 * 86400:
        return "full"
    if now - items[-1]["stop"] >= 86400:
        return "diff"
    return None


def backup(action):
    system = primary()
    if action == "scheduled" and not system:
        return "standby"
    require(system, "not on the primary")
    if action == "init":
        backrest("stanza-create")
    if action in ("init", "check"):
        require(primary() == system, "leadership changed")
        backrest("check")
        return "checked"
    recorded, items = catalog()
    require(recorded == system, "stanza belongs to a different database")
    kind = due(items, time.time()) if action == "scheduled" else action
    if not kind:
        return "not due"
    require(kind != "diff" or any(b["type"] == "full" for b in items), "first backup must be full")
    require(primary() == system, "leadership changed")
    backrest("backup", "--type=" + kind)
    require(primary() == system, "leadership changed during backup; inspect status")
    recorded, after = catalog()
    require(recorded == system and after and after[-1]["type"] == kind and after[-1] not in items,
            "new backup could not be verified")
    return kind


def select(items, target):
    if target:
        require(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", target), "UTC target required")
        stamp = datetime.strptime(target, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        require(stamp.timestamp() <= time.time(), "target is in the future")
        # Never rely on the default fallback to the latest backup when no match exists.
        items = [b for b in items if b["stop"] < stamp.timestamp()]
    require(items, "no retained backup before the requested recovery point")
    return items[-1]["label"]


def isolated_config(directory, system, target):
    control = invoke("pg_controldata", str(directory))
    params = {k: v.strip() for k, v in (line.split(":", 1) for line in control.splitlines() if ":" in line)}
    require(params["Database system identifier"] == system, "restored cluster identity mismatch")
    require((directory / "PG_VERSION").read_text().strip() == "16" and
            (directory / "recovery.signal").is_file() and not (directory / "standby.signal").exists(),
            "not an isolated recovery copy")
    # Do not load the backed-up Patroni config, SSL keys, includes, replication
    # connection strings, ALTER SYSTEM settings or background workers.
    lines = [
        "listen_addresses=''", f"unix_socket_directories='{RECOVERY}/socket'",
        "unix_socket_permissions=0700", "default_transaction_read_only=on",
        "max_logical_replication_workers=0", "shared_preload_libraries=''",
        "primary_conninfo=''", "primary_slot_name=''", "archive_mode=off", "archive_command=''",
        "hot_standby=on", "recovery_target_timeline='latest'",
        # pgBackRest resolves relative WAL destinations against pg1-path.
        # Missing WAL returns 1. Treat any other fetch failure as a shell
        # failure so recovery cannot mistake an outage for end-of-archive.
        (f"restore_command='pgbackrest --config={CONFIG} --stanza=main --pg1-path={RECOVERY}/pgdata "
         """archive-get "%f" "%p"; rc=$?; test "$rc" -le 1 || exit 126; exit "$rc"'"""),
    ]
    for setting in ("max_connections", "max_worker_processes", "max_wal_senders",
                    "max_prepared_xacts", "max_locks_per_xact"):
        value = int(params[setting + " setting"])
        lines.append(f"{setting.replace('xact', 'transaction')}={value}")
    if target:
        # PG16 parses its GUC with PostgreSQL timestamp syntax, not RFC 3339 Z.
        stamp = datetime.strptime(target, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%d %H:%M:%S+00")
        lines.extend([f"recovery_target_time='{stamp}'", "recovery_target_action='pause'"])
    atomic(directory / "postgresql.auto.conf", "")
    atomic(directory / "pg_hba.conf", "local all postgres peer\n")
    atomic(directory / "postgresql.conf", "\n".join(lines) + "\n")


def restore(confirm, target):
    require(not DATA.exists() and RECOVERY.resolve() == RECOVERY and os.path.ismount(RECOVERY),
            "restore requires a separate mounted recovery volume without source PGDATA")
    require(RECOVERY.stat().st_uid == os.geteuid() and not RECOVERY.stat().st_mode & 0o077 and
            not any(RECOVERY.iterdir()), "recovery volume must be private and empty")
    system, entries = catalog()
    require(system == confirm, "confirm the original cluster identifier")
    label = select(entries, target)
    # Use a staging name so even an interrupted restore cannot leave a runnable
    # PGDATA containing the source's network and recovery configuration.
    destination = RECOVERY / ".restore"
    destination.mkdir(mode=0o700)
    (RECOVERY / "socket").mkdir(mode=0o700)
    options = [f"--pg1-path={destination}", f"--tablespace-map-all={RECOVERY}/tablespaces",
               f"--set={label}", "--archive-mode=off", "--target-timeline=latest"]
    if target:
        options.extend(["--type=time", f"--target={target}", "--target-action=pause"])
    backrest("restore", *options)
    isolated_config(destination, system, target)
    destination.rename(RECOVERY / "pgdata")
    return "restored files only; start isolated PostgreSQL to replay and verify"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("configure").add_argument("--lab", action="store_true")
    recovery = actions.add_parser("restore")
    recovery.add_argument("--confirm", required=True)
    recovery.add_argument("--target")
    for action in ("init", "full", "diff", "scheduled", "check", "status", "verify"):
        actions.add_parser(action)
    args = parser.parse_args()
    require(os.geteuid() != 0, "run as postgres")
    os.umask(0o077)
    if args.action == "configure":
        configure(args.lab)
        return
    private(CONFIG)
    if args.action == "status":
        system, entries = catalog()
        print(json.dumps({"system_id": system, "backups": entries}))
    elif args.action == "verify":
        backrest("verify")
        print("verified")
    elif args.action == "restore":
        print(restore(args.confirm, args.target))
    else:
        with (RUN / "backup.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print(backup(args.action))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("archive operation failed; inspect local identity, private settings and repository")
