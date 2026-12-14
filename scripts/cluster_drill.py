"""Rehearse on a newly created Docker-internal network, never on an existing project."""
import argparse
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

if __package__:
    from .database_cluster import generate, require, write
else:
    from database_cluster import generate, require, write


NODES = ("one", "two", "three", "remote")
VOTERS = NODES[:3]


def run(*args, timeout=120):
    return subprocess.run(args, text=True, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout).stdout.strip()


def wait(fn, message, seconds=100):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            result = fn()
            if result:
                return result
        except (subprocess.SubprocessError, ValueError):
            pass
        time.sleep(1)
    raise RuntimeError(message)


class Lab:
    def __init__(self, root, image):
        self.root = root
        self.image = image
        self.file = root / "compose.json"
        self.project = "mfdrill-" + root.name
        self.net = self.project + "_lab"
        self.prefix = ["docker", "compose", "-p", self.project, "-f", str(self.file)]

    def prepare(self, subnet):
        net = ipaddress.IPv4Network(subnet)
        require(net.prefixlen == 24, "Use an unused private /24")
        nodes = [dict(name=name, ip=str(net[11+i]), site="away" if i == 3 else "main", zone=name)
                 for i, name in enumerate(NODES)]
        raw = dict(scope="drill", primary=nodes[:3], remote=nodes[-1], clients=[str(net)])
        generate(raw, self.root / "bundles", dict(type="posix", cipher_pass=secrets.token_hex(32)), lab=True)
        volumes = {"repository": {}, "point": {}, "latest": {}}
        services = {}
        for node in nodes:
            name = node["name"]
            services[name] = dict(image=self.image, entrypoint=["sleep", "infinity"],
                                  networks=dict(lab=dict(ipv4_address=node["ip"])))
            directory = str(self.root / "bundles" / name)
            for role in (["etcd", "proxy", "db"] if name in VOTERS else ["db", "point", "latest"]):
                recovery = role in ("point", "latest")
                source = str(self.root / "restore") if recovery else directory
                mounts = [source + ":/bundle:ro"]
                job = dict(image=self.image, command=["recovery" if recovery else role], volumes=mounts,
                           network_mode="none" if recovery else "service:" + name,
                           environment=dict(MF_CLUSTER_LAB="1", MF_INITIALIZE_DCS="yes"),
                           read_only=True, security_opt=["no-new-privileges:true"],
                           tmpfs=["/tmp", "/etc/cluster", "/run/cluster", "/var/run/postgresql"])
                if role == "db":
                    mounts.append("repository:/repository")
                if recovery:
                    mounts.extend(["repository:/repository:ro", role + ":/recovery"])
                if role in ("db", "etcd"):
                    volume = name + "-" + role
                    volumes[volume] = {}
                    mounts.append(volume + (":/var/lib/postgresql/data" if role == "db" else ":/var/lib/etcd"))
                services[name + "-" + role] = job
        restore = self.root / "restore"
        restore.mkdir(mode=0o700)
        for file in ("role", "archive.json"):
            write(restore / file, (self.root / "bundles" / "remote" / file).read_text())
        write(self.file, dict(services=services, volumes=volumes,
                              networks=dict(lab=dict(internal=True, ipam=dict(config=[dict(subnet=str(net))])))))

    def compose(self, *args, **kwargs):
        return run(*self.prefix, *args, **kwargs)

    def ensure_unused(self):
        # A removed project may have left just the volumes. Compose also
        # accepts an existing volume with no project label but the same name.
        label = "label=com.docker.compose.project=" + self.project
        require(not run("docker", "ps", "-aq", "--filter", label), "Existing drill containers")
        containers = run("docker", "ps", "-a", "--format", "{{.Names}}").splitlines()
        require(not any(name.startswith((self.project + "-", self.project + "_")) for name in containers),
                "Drill name collision for container")
        for resource in ("network", "volume"):
            require(not run("docker", resource, "ls", "-q", "--filter", label),
                    "Existing drill " + resource)
            names = run("docker", resource, "ls", "--format", "{{.Name}}").splitlines()
            require(not any(name.startswith(self.project + "_") for name in names),
                    "Drill name collision for " + resource)

    def execute(self, service, *args, **kwargs):
        return self.compose("exec", "-T", "-u", "postgres", service, *args, **kwargs)

    def sql(self, name, statement):
        return self.execute(name + "-db", "psql", "-XAtqw", "-U", "postgres", "-d", "postgres", "-h",
                            "/var/run/postgresql", "-v", "ON_ERROR_STOP=1", "-c", statement, timeout=6)

    def archive(self, name, *args):
        service = "remote-" + name if name in ("point", "latest") else name + "-db"
        return self.execute(service, "python", "/opt/cluster/archive.py", *args, timeout=240)

    def ready(self):
        for name in VOTERS:
            try:
                if self.sql(name, "SELECT NOT pg_is_in_recovery()") == "t":
                    if self.sql(name, "SELECT count(*),count(*) FILTER (WHERE sync_state='sync' AND "
                                "application_name!='remote') FROM pg_stat_replication WHERE state='streaming'") == "3|1":
                        return name
            except subprocess.SubprocessError:
                continue
        return None

    def down(self):
        self.compose("down", "-v", "--timeout", "6")

    def gateway(self, client, sql, database="postgres"):
        # Exercise the actual TLS proxy, including hostname checks. The disposable
        # superuser password stays inside this client's private configuration.
        script = """
import json, os, subprocess, sys
config = json.load(open('/etc/cluster/patroni.yml'))
auth = config['postgresql']['authentication']['superuser']
os.environ.update(PGPASSWORD=auth['password'], PGSSLMODE='verify-full',
                  PGSSLROOTCERT=auth['sslrootcert'], PGCONNECT_TIMEOUT='3')
host = config['postgresql']['connect_address'].split(':')[0]
subprocess.run(['psql', '-XAtqw', '-h', host, '-p', '6432', '-U', 'postgres',
                '-d', sys.argv[2], '-v', 'ON_ERROR_STOP=1', '-c', sys.argv[1]], check=True)
"""
        return self.execute(client + "-db", "python", "-c", script, sql, database, timeout=12)

    def partition(self, old, expected):
        require(run("docker", "network", "inspect", "-f",
                    '{{.Internal}} {{index .Labels "com.docker.compose.project"}}', self.net)
                == "true " + self.project, "Refusing a non-lab network")
        host = self.compose("ps", "-q", old)
        address = json.loads((self.root / "bundles" / old / "patroni.yml").read_text())[
            "postgresql"]["connect_address"].split(":")[0]
        began = time.monotonic()
        run("docker", "network", "disconnect", self.net, host)
        try:
            wait(lambda: self.sql(expected, "SELECT NOT pg_is_in_recovery()") == "t", "Election timed out")
            # A failed docker exec is not evidence of fencing. Probe the local
            # PostgreSQL socket from the old host independently of its network.
            self.verify_fenced(old)
            wait(lambda: self.gateway(expected, "SELECT NOT pg_is_in_recovery(), count(*) FROM cluster_witness")
                 == "t|3", "New TLS writer missing committed rows")
            self.gateway(expected, "INSERT INTO cluster_witness VALUES(4)")
            print(f"Partition: committed through new primary after {time.monotonic() - began:.1f}s", flush=True)
        finally:
            run("docker", "network", "connect", "--ip", address, self.net, host)
        require(wait(self.ready, "Old primary did not rejoin") == expected, "Unexpected leader after rejoin")
        for node in (old, "remote"):
            wait(lambda: self.sql(node, "SELECT pg_is_in_recovery(), count(*) FROM cluster_witness") == "t|4",
                 "Rejoined or DR standby did not catch up")

    def verify_fenced(self, old):
        # The postmaster may be waiting for the archiver after the shutdown
        # checkpoint. Require a positive rejection and the clean control state
        # together in that case. A timeout or missing tool proves nothing.
        check = """
d=/var/lib/postgresql/data/pgdata
if pg_ctl -D "$d" status >/dev/null; then
    if pg_isready -q -h /var/run/postgresql; then
        exec psql -XAtqw -h /var/run/postgresql -d postgres -c 'SELECT pg_is_in_recovery()'
    else
        test "$?" = 1 || exit 1
    fi
else
    test "$?" = 3 && test -r "$d/PG_VERSION" && test ! -e "$d/postmaster.pid" || exit 1
    test ! -S /var/run/postgresql/.s.PGSQL.5432 || exit 1
fi
state=$(LC_ALL=C pg_controldata "$d") || exit 1
echo "$state" | grep -Eq '^Database cluster state:[[:space:]]+shut down$' && echo stopped
"""
        require(self.execute(old + "-db", "sh", "-c", check, timeout=8) in ("t", "stopped"),
                "Old writer not fenced")

    def lose_majority(self):
        self.compose("stop", "-t", "10", "one-etcd", "three-etcd")
        try:
            time.sleep(40)
            for name in NODES:
                wait(lambda: self.sql(name, "SELECT pg_is_in_recovery()") == "t",
                     "Unable to verify read-only state without majority", 30)
        finally:
            self.compose("start", "one-etcd", "three-etcd")
        print("Lost quorum: all four members in recovery", flush=True)
        return wait(self.ready, "Consensus failed to recover")

    def recover(self, label, system, target, expected):
        self.archive(label, "restore", "--confirm", system, *(["--target", target] if target else []))
        name = "remote-" + label
        self.execute(name, "pg_ctl", "-D", "/recovery/pgdata", "-l", "/recovery/replay.log", "-w", "-t", "60", "start")
        sql = ("SELECT pg_is_in_recovery(), CASE WHEN pg_is_in_recovery() THEN pg_get_wal_replay_pause_state() "
               "ELSE 'done' END, current_setting('transaction_read_only'), array_agg(id ORDER BY id) FROM cluster_witness")
        wait(lambda: self.execute(name, "psql", "-XAtqw", "-h", "/recovery/socket", "-d", "postgres",
                                  "-c", sql) == expected, "Recovery state or rows did not match", 55)
        print(f"Verified {label}: {expected}", flush=True)

    def rebuild_site(self, subnet, original):
        # This rehearsal transports a synthetic test database only. The two
        # sites have no shared network, TLS identities, credentials or DCS.
        self.compose("stop", "-t", "12", *[name + "-proxy" for name in VOTERS],
                     *[name + "-db" for name in NODES], *[name + "-etcd" for name in VOTERS])
        require(not any(item.endswith(("-db", "-proxy", "-etcd"))
                        for item in self.compose("ps", "--services", "--status", "running").splitlines()),
                "Old site still active")
        other = Lab(self.root.parent / secrets.token_hex(7), self.image)
        other.root.mkdir(mode=0o700)
        other.prepare(subnet)
        other.ensure_unused()
        try:
            other.compose("up", "-d", timeout=180)
            leader = wait(other.ready, "New site could not elect a writer")
            require(other.sql(leader, "SELECT system_identifier FROM pg_control_system()") != original,
                    "Recovery cluster identity collision")
            other.archive(leader, "init")
            other.sql(leader, "CREATE DATABASE recovered_drill TEMPLATE template0")
            source = [*self.prefix, "exec", "-T", "-u", "postgres", "remote-latest", "pg_dump",
                      "-h", "/recovery/socket", "-d", "postgres", "-Fc", "--no-owner", "--no-acl"]
            target = [*other.prefix, "exec", "-T", "-u", "postgres", leader + "-db", "pg_restore",
                      "-h", "/var/run/postgresql", "-d", "recovered_drill", "--single-transaction",
                      "--exit-on-error", "--no-owner", "--no-acl", "--no-tablespaces"]
            with subprocess.Popen(source, stdout=subprocess.PIPE) as export:
                try:
                    subprocess.run(target, stdin=export.stdout, check=True, timeout=120)
                finally:
                    export.stdout.close()
                require(export.wait(timeout=10) == 0, "Incomplete database export")
            require(other.gateway(leader, "SELECT array_agg(id ORDER BY id) FROM cluster_witness",
                                  "recovered_drill") == "{1,2,3,4}", "New site contents mismatch")
            other.gateway(leader, "INSERT INTO cluster_witness VALUES(5)", "recovered_drill")
            other.archive(leader, "scheduled")
            require(other.execute("remote-db", "psql", "-XAtqw", "-h", "/var/run/postgresql",
                                  "-d", "recovered_drill", "-c", "SELECT count(*) FROM cluster_witness") == "5",
                    "New DR replica not caught up")
            print("Old site offline: new identities, restored rows, TLS write, DR replay and new full backup verified",
                  flush=True)
        finally:
            other.down()

    def exercise(self, recovery_subnet):
        self.ensure_unused()
        try:
            self.compose("up", "-d", timeout=180)
            writer = wait(self.ready, "Initial election or replication failed")
            sync = self.sql(writer, "SELECT application_name FROM pg_stat_replication WHERE sync_state='sync'")
            require(sync in VOTERS and sync != writer, "Unexpected synchronous member")
            system = self.sql(writer, "SELECT system_identifier FROM pg_control_system()")
            print(f"Primary {writer}, synchronous {sync}, DR streaming", flush=True)
            self.archive(writer, "init")
            self.gateway(writer, "CREATE TABLE cluster_witness(id int PRIMARY KEY); INSERT INTO cluster_witness VALUES(1)")
            self.archive(writer, "scheduled")
            self.gateway(writer, "INSERT INTO cluster_witness VALUES(2)")
            self.archive(writer, "diff")
            time.sleep(1.2)
            target = self.sql(writer, """SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC',
                              'YYYY-MM-DD"T"HH24:MI:SS"Z"')""")
            time.sleep(1.2)
            self.gateway(writer, "INSERT INTO cluster_witness VALUES(3)")
            self.archive(writer, "check")
            self.partition(writer, sync)
            self.archive(sync, "check")
            self.archive("point", "verify")
            self.recover("point", system, target, "t|paused|on|{1,2}")
            self.recover("latest", system, None, "f|done|on|{1,2,3,4}")
            leader = self.lose_majority()
            wait(lambda: self.gateway(leader, "SELECT count(*) FROM cluster_witness") == "4",
                 "Missing rows after quorum recovery")
            self.rebuild_site(recovery_subnet, system)
            print("Drill passed", flush=True)
        finally:
            self.down()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--subnet", required=True, help="Unused private /24, internal to Docker")
    parser.add_argument("--recovery-subnet", required=True, help="Second unused private /24 to rehearse site loss")
    args = parser.parse_args()
    require(not ipaddress.IPv4Network(args.subnet).overlaps(ipaddress.IPv4Network(args.recovery_subnet)),
            "Recovery environment must use a separate subnet")
    with tempfile.TemporaryDirectory() as temporary:
        lab = Lab(Path(temporary) / secrets.token_hex(7), args.image)
        lab.root.mkdir(mode=0o700)
        lab.prepare(args.subnet)
        lab.exercise(args.recovery_subnet)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Drill step failed with exit {exc.returncode}. Check Docker, image, ports and subnet.")
