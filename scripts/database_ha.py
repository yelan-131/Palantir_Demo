"""Guarded operations for the standalone two-node PostgreSQL Compose project."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
import time


COMPOSE = Path(__file__).resolve().parents[1] / "docker/docker-compose.ha.yml"
BASE = "/var/lib/postgresql/data"
OTHER = {"a": "b", "b": "a"}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args, timeout=90):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, text=True, timeout=timeout).stdout.strip()


# Publish inside the same lock-holding session. EOF drains already submitted
# transitions before releasing the lock. No orphaned docker exec can write state.
_AUTHORITY = """
set -eu
echo locked
while read -r writer system generation; do
    echo "$writer $system $generation" > /ha/state.new
    sync
    mv /ha/state.new /ha/state
    sync
    date -u >> /ha/history
    cat /ha/state >> /ha/history
    echo committed
done
"""


class Pair:
    def __init__(self, project):
        require(re.fullmatch(r"mfha-[a-z0-9-]{1,35}", project), "Use a dedicated mfha- project")
        self.project = project
        self.prefix = ["docker", "compose", "-p", project, "-f", str(COMPOSE)]
        self.lease = None

    def compose(self, *args, **options):
        require(not self.lease or self.lease.poll() is None, "Control lease lost")
        return command(*self.prefix, *args, **options)

    def control(self, script, *args):
        return self.compose("exec", "-T", "ha-control", "sh", "-eu", "-c", script, "ha", *args)

    @contextmanager
    def locked(self):
        # EOF releases the kernel lock even if the host controller is killed.
        args = [*self.prefix, "exec", "-T", "ha-control", "flock", "-n", "/ha/control.lock",
                "sh", "-c", _AUTHORITY]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as lease:
            require(lease.stdout.readline().strip() == "locked", "Control busy or unavailable")
            self.lease = lease
            try:
                yield
            finally:
                self.lease = None
                lease.stdin.close()

    def state(self):
        values = self.control("cat /ha/state").split()
        require(len(values) == 3 and re.fullmatch(r"(?:(?:blocked|promoting)-)?[ab]", values[0])
                and values[1].isdigit() and values[2].isdigit(), "Invalid authority record")
        return values[0], values[1], int(values[2])

    def publish(self, writer, system, generation):
        # A crash leaves either the old or the new complete state on disk.
        require(self.lease and self.lease.poll() is None, "Publish requires an active lease")
        require(re.fullmatch(r"(?:(?:blocked|promoting)-)?[ab]", writer)
                and system.isdigit() and type(generation) is int and generation > 0, "Invalid transition")
        self.lease.stdin.write(f"{writer} {system} {generation}\n")
        self.lease.stdin.flush()
        require(self.lease.stdout.readline().strip() == "committed", "State commit interrupted")
        require(self.state() == (writer, system, generation), "State publication failed")

    def container(self, name):
        cid = self.compose("ps", "-aq", name)
        require(re.fullmatch("[0-9a-f]{12,64}", cid), "Need exactly one container for " + name)
        labels = command("docker", "inspect", "-f",
                         '{{index .Config.Labels "com.docker.compose.project"}} '
                         '{{index .Config.Labels "com.docker.compose.service"}}', cid)
        require(labels == f"{self.project} {name}", "Unexpected project or service")
        return cid

    def stopped(self, name):
        return command("docker", "inspect", "-f", "{{.State.Status}}", self.container(name)) == "exited"

    def node_sql(self, node, sql):
        return self.compose("exec", "-T", "-u", "postgres", "pg-" + node, "psql", "-XAtq",
                            "-v", "ON_ERROR_STOP=1", "-d", "postgres", "-c", sql, timeout=45)

    def wait_for(self, node, sql, value="t", attempts=25):
        for _ in range(attempts):
            try:
                if self.node_sql(node, sql) == value:
                    return
            except subprocess.CalledProcessError:
                pass
            time.sleep(1)
        raise RuntimeError("Readiness or WAL barrier failed for pg-" + node)

    def meta(self, node, generation):
        rows = self.control('LC_ALL=C pg_controldata "/$1/db-$2"', node, str(generation)).splitlines()
        return {key: value.strip() for key, value in (line.split(":", 1) for line in rows if ":" in line)}

    def role(self, node, system, generation):
        query = ("SELECT system_identifier, current_setting('data_directory'), pg_is_in_recovery() "
                 "FROM pg_control_system()")
        fields = self.node_sql(node, query).split("|")
        require(fields[:2] == [system, f"{BASE}/db-{generation}"] and len(fields) == 3,
                "Unexpected cluster or data generation")
        return fields[2]

    def prepare(self, node, task):
        keys = ["HA_REPLICATION_PASSWORD"]
        if task == "init":
            keys.append("HA_ADMIN_PASSWORD")
            require(os.getenv(keys[0]) != os.getenv(keys[1]), "Use independent credentials")
        for key in keys:
            require(re.fullmatch(r"[a-fA-F0-9]{48,128}", os.environ.get(key, "")), "Set " + key + " (48–128 hex)")
        self.compose("run", "--rm", "--no-deps", "-T", *(arg for k in keys for arg in ("-e", k)),
                     "pg-" + node, task, timeout=None)

    def initialize(self):
        self.control('[ ! -e /ha/state ] && [ -z "$(ls -A /a)" ] && [ -z "$(ls -A /b)" ]')
        self.prepare("a", "init")
        system = self.meta("a", 1)["Database system identifier"]
        require(system.isdigit(), "Invalid cluster identity")
        self.publish("a", system, 1)
        self.compose("up", "-d", "--no-recreate", "pg-a")
        self.wait_for("a", "SELECT NOT pg_is_in_recovery()")
        self.route("a", system, 1)
        print(f"Initialized {self.project}. Confirm system {system} to seed its standby.")

    def route(self, node, system, generation):
        require(self.state() == (node, system, generation) and self.role(node, system, generation) == "f",
                "Refusing to route to an unverified writer")
        self.compose("up", "-d", "--force-recreate", "ha-writer")

    def seed(self, source, system, generation, *, fresh=False):
        target = OTHER[source]
        require(self.role(source, system, generation) == "f", "Source is not primary")
        if self.compose("ps", "-aq", "pg-" + target):
            require(self.stopped("pg-" + target), "Stop the standby before cloning")
        self.prepare(target, "reseed" if fresh else "seed")
        self.compose("up", "-d", "--no-recreate", "pg-" + target)
        self.wait_for(target, "SELECT pg_is_in_recovery() AND EXISTS "
                              "(SELECT FROM pg_stat_wal_receiver WHERE status='streaming')")
        require(self.role(target, system, generation + 1) == "t", "Standby identity mismatch")
        print(f"pg-{target} streaming from pg-{source}")

    def status(self):
        writer, system, generation = self.state()
        print(f"project={self.project} writer={writer} system={system} generation={generation}")
        for node in OTHER:
            if not self.compose("ps", "-q", "pg-" + node):
                print(f"pg-{node} offline")
                continue
            print(f"pg-{node}", self.node_sql(node, """
                SELECT CASE WHEN pg_is_in_recovery() THEN 'standby' ELSE 'primary' END,
                  coalesce((SELECT status FROM pg_stat_wal_receiver), '-'),
                  (SELECT count(*) FROM pg_stat_replication WHERE state='streaming'),
                  CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn() ELSE pg_current_wal_lsn() END
            """))

    def switch(self, source, system, generation, blocked, allow_loss):
        target = OTHER[source]
        primary, standby = "pg-" + source, "pg-" + target
        stopped = self.stopped(primary)
        require(not allow_loss or stopped, "Emergency failover requires a proven stopped source")
        require(not stopped or blocked or allow_loss, "Offline source requires explicit loss acceptance")
        phase = self.state()[0] if blocked else source
        promoting = phase == "promoting-" + source
        require(not promoting or stopped, "Promotion without a proven fence")
        role = self.role(target, system, generation + 1)
        require(role == "t" or (promoting and role == "f"), "Target is not a standby")
        if role == "t":
            require(self.node_sql(target, "SELECT pg_get_wal_replay_pause_state() = 'not paused'") == "t",
                    "WAL replay paused or unknown")
        if not stopped:
            require(self.role(source, system, generation) == "f", "Wrong source role")
            require(self.node_sql(target, "SELECT status||'|'||sender_host FROM pg_stat_wal_receiver")
                    == "streaming|" + primary, "Replication not streaming from expected peer")
            require(self.node_sql(source, "SELECT count(*) FROM pg_stat_replication WHERE state='streaming' "
                                  f"AND application_name='{standby}' AND replay_lsn IS NOT NULL") == "1",
                    "No unique replaying standby")
        router = bool(self.compose("ps", "-aq", "ha-writer"))
        if router:
            self.container("ha-writer")
        if not blocked:
            phase = "blocked-" + source
            self.publish(phase, system, generation)
        if router:
            self.compose("stop", "-t", "5", "ha-writer")
        if not stopped:
            self.compose("stop", "-t", "60", primary)
        require(self.stopped(primary) and (not router or self.stopped("ha-writer")), "Fence not proven")
        meta = self.meta(source, generation)
        require(meta["Database system identifier"] == system, "Old data volume mismatch")
        if role == "t":
            if not allow_loss:
                checkpoint = meta["Latest checkpoint location"]
                require(meta["Database cluster state"] == "shut down"
                        and re.fullmatch("[0-9A-F]+/[0-9A-F]+", checkpoint), "No clean shutdown checkpoint")
                # Control data gives the start of the shutdown record. The replay
                # position must advance beyond it, not merely reach that boundary.
                self.wait_for(target, f"SELECT pg_last_wal_replay_lsn() > '{checkpoint}'::pg_lsn")
            else:
                self.wait_for(target, "SELECT pg_last_wal_replay_lsn() >= pg_last_wal_receive_lsn()")
            require(self.stopped(primary) and self.state() == (phase, system, generation),
                    "Lost fence, refusing promotion")
            if not promoting:
                self.publish("promoting-" + source, system, generation)
            require(self.node_sql(target, "SELECT pg_promote(true, 30)") == "t", "Promotion pending")
        require(self.role(target, system, generation + 1) == "f" and self.stopped(primary),
                "Unverified promotion. Writer remains fenced.")
        self.publish(target, system, generation + 1)
        self.route(target, system, generation + 1)
        print(f"Writer pg-{target}. Reconnect clients and seed a replacement standby.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "seed", "status", "switch", "route"])
    parser.add_argument("--project", required=True)
    parser.add_argument("--confirm", help="system identifier from status")
    parser.add_argument("--source", choices=OTHER)
    parser.add_argument("--accept-data-loss", action="store_true")
    parser.add_argument("--fresh", action="store_true", help="Seed from scratch, retain the previous standby")
    args = parser.parse_args()
    require(not args.fresh or args.action == "seed", "--fresh is only valid for seed")
    require(not args.accept_data_loss or args.action == "switch", "Loss acceptance is only valid for switch")
    pair = Pair(args.project)
    if args.action == "status":
        return pair.status()
    if args.action == "init":
        pair.compose("up", "-d", "--no-recreate", "ha-control")
    with pair.locked():
        if args.action == "init":
            return pair.initialize()
        writer, system, generation = pair.state()
        source = writer.split("-")[-1]
        require(args.confirm == system and args.source == source, "Confirm current system and source node")
        if args.action == "switch":
            return pair.switch(source, system, generation, writer != source, args.accept_data_loss)
        require(writer == source and not args.accept_data_loss, "Operation unavailable while fenced")
        if args.action == "seed":
            return pair.seed(source, system, generation, fresh=args.fresh)
        pair.route(source, system, generation)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, KeyError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"Stopped: {exc}. Check status before retrying.")
