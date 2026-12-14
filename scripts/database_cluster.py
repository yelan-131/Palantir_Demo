"""Render a new, private Patroni deployment. No SSH, Docker, or live store access."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import stat
import sys

if __package__:
    from .cluster_pki import issue
else:
    from cluster_pki import issue


PKI = "/etc/cluster/pki"
BACKREST = "pgbackrest --config=/run/cluster/pgbackrest.conf --stanza=main"
DATA = "/var/lib/postgresql/data/pgdata"
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def require(test, message):
    if not test:
        raise ValueError(message)


def inventory(raw):
    """The first three are local voters, the last is an asynchronous DR member."""
    require(set(raw) == {"scope", "primary", "remote", "clients"}, "Unexpected inventory fields")
    require(re.fullmatch(r"[a-z][a-z0-9-]{2,31}", raw["scope"]), "Invalid cluster scope")
    require(isinstance(raw["primary"], list) and len(raw["primary"]) == 3, "Need three local voters")
    nodes, zones = {}, set()
    for host in [*raw["primary"], raw["remote"]]:
        require(set(host) == {"name", "ip", "zone", "site"}, "Invalid server record")
        name, address = host["name"], ipaddress.IPv4Address(host["ip"])
        require(all(re.fullmatch(r"[a-z](?:[a-z0-9-]{0,29}[a-z0-9])?", host[k]) for k in ("name", "zone", "site")),
                "Invalid server or failure-domain label")
        require(name not in {"authority", "clients"} and name not in nodes and str(address) not in nodes.values(),
                "Duplicate or reserved server")
        require(any(address in net for net in PRIVATE), "Use a private IPv4 network")
        require((host["site"], host["zone"]) not in zones, "Require distinct local failure domains")
        zones.add((host["site"], host["zone"]))
        nodes[name] = str(address)
    sites = {host["site"] for host in raw["primary"]}
    require(len(sites) == 1 and raw["remote"]["site"] not in sites, "Remote site must be independent")
    require(isinstance(raw["clients"], list) and raw["clients"], "List trusted application networks")
    for item in raw["clients"]:
        cidr = ipaddress.IPv4Network(item)
        require(str(cidr) == item and any(cidr.subnet_of(net) for net in PRIVATE), "Invalid client CIDR")
    return nodes


def consensus(name, voters, token):
    ip = voters[name]
    return {
        "name": name, "data-dir": "/var/lib/etcd/data",
        "initial-cluster-state": "new", "initial-cluster-token": token,
        "initial-cluster": ",".join(f"{key}=https://{host}:2380" for key, host in voters.items()),
        "listen-peer-urls": f"https://{ip}:2380", "initial-advertise-peer-urls": f"https://{ip}:2380",
        "listen-client-urls": f"https://{ip}:2379", "advertise-client-urls": f"https://{ip}:2379",
        "auto-compaction-mode": "periodic", "auto-compaction-retention": "1h",
        "client-transport-security": {
            "cert-file": f"{PKI}/etcd-server.crt", "key-file": f"{PKI}/etcd-server.key",
            "trusted-ca-file": f"{PKI}/etcd-ca.crt", "client-cert-auth": True,
        },
        "peer-transport-security": {
            "cert-file": f"{PKI}/peer.crt", "key-file": f"{PKI}/peer.key",
            "trusted-ca-file": f"{PKI}/peer-ca.crt", "client-cert-auth": True,
        },
    }


def patroni(scope, name, nodes, voters, credentials, *, lab):
    ip = nodes[name]
    remote = name not in voters
    auth = {}
    for key, role in (("superuser", "postgres"), ("replication", "stream_repl"), ("rewind", "rewind_user")):
        auth[key] = dict(username=role, password=credentials[key], sslmode="verify-full",
                         sslrootcert=f"{PKI}/postgres-ca.crt")
    rest = dict(certfile=f"{PKI}/rest.crt", keyfile=f"{PKI}/rest.key", cafile=f"{PKI}/rest-ca.crt")
    hba = ["local all postgres peer", "local all all reject"]
    for addr in nodes.values():
        hba.append(f"hostssl replication stream_repl {addr}/32 scram-sha-256")
        hba.append(f"hostssl all all {addr}/32 scram-sha-256")
    # DCS is shared across members. No passwords, private keys or repository credentials here.
    policy = dict(ttl=30, loop_wait=3, retry_timeout=5, primary_start_timeout=10,
                  synchronous_mode=True, synchronous_mode_strict=True, synchronous_node_count=1,
                  maximum_lag_on_failover=16 << 20, check_timeline=True, failsafe_mode=False,
                  postgresql=dict(use_pg_rewind=True, use_slots=True, parameters=dict(
                      wal_level="replica", hot_standby="on", max_wal_senders=16, max_replication_slots=16,
                      wal_log_hints="on", wal_keep_size="256MB", max_slot_wal_keep_size="4GB",
                      synchronous_commit="on", full_page_writes="on", fsync="on",
                      password_encryption="scram-sha-256", shared_preload_libraries="pg_stat_statements",
                      archive_mode="on", archive_timeout="60s", archive_command=BACKREST+' archive-push "%p"')))
    return dict(
        scope=scope, namespace="/mf/", name=name,
        restapi=dict(listen=f"{ip}:8008", connect_address=f"{ip}:8008", verify_client="required", **rest),
        ctl=dict(insecure=False, cacert=rest["cafile"], certfile=rest["certfile"], keyfile=rest["keyfile"]),
        etcd3=dict(hosts=[f"{addr}:2379" for addr in voters.values()], protocol="https",
                   cacert=f"{PKI}/etcd-ca.crt", cert=f"{PKI}/etcd-client.crt", key=f"{PKI}/etcd-client.key"),
        bootstrap=dict(dcs=policy, initdb=["data-checksums", {"encoding": "UTF8"}, {"locale": "C"},
                                          {"auth-host": "scram-sha-256"}, {"auth-local": "peer"}]),
        tags=dict(nofailover=remote, nosync=remote, noloadbalance=remote),
        watchdog=dict(mode="off" if lab else "required", device="/dev/watchdog", safety_margin=-1),
        postgresql=dict(
            listen=f"{ip}:5432", connect_address=f"{ip}:5432", data_dir=DATA, bin_dir="/usr/local/bin",
            use_unix_socket=True, pgpass="/run/cluster/pgpass", authentication=auth, pg_hba=hba,
            remove_data_directory_on_rewind_failure=False, remove_data_directory_on_diverged_timelines=False,
            parameters=dict(unix_socket_directories="/var/run/postgresql", ssl="on",
                            ssl_cert_file=f"{PKI}/postgres.crt", ssl_key_file=f"{PKI}/postgres.key",
                            ssl_min_protocol_version="TLSv1.2",
                            restore_command=BACKREST+' archive-get "%f" "%p"')))


def proxy(ip, voters, clients):
    out = f"""global
    maxconn 1024
defaults
    mode tcp
    timeout connect 3s
    timeout client 1h
    timeout server 1h
    timeout check 2s
listen writer
    bind {ip}:6432
    acl allowed src {' '.join(clients)}
    tcp-request connection reject if !allowed
    tcp-request connection reject unless {{ nbsrv(writer) eq 1 }}
    option httpchk GET /primary
    http-check expect status 200
    default-server init-state fully-down inter 1s fall 2 rise 2 on-marked-down shutdown-sessions
"""
    for key, addr in voters.items():
        out += (f"    server {key} {addr}:5432 check port 8008 check-ssl verify required "
                f"ca-file {PKI}/rest-ca.crt crt {PKI}/rest.pem verifyhost {key}\n")
    return out


def write(path, data):
    content = data if isinstance(data, str) else json.dumps(data, indent=2) + "\n"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as target:
        target.write(content)


def generate(raw, output: Path, archive, *, lab=False):
    nodes = inventory(raw)
    voters = dict(list(nodes.items())[:3])
    require(archive["type"] == ("posix" if lab else "s3"), "Wrong archive backend")
    validator = Path(__file__).resolve().parents[1] / "docker/cluster/archive.py"
    runpy.run_path(str(validator))["settings"](archive, lab)
    credentials = {k: secrets.token_hex(32) for k in ("superuser", "replication", "rewind")}
    token = secrets.token_hex(24)
    output.mkdir(mode=0o700, exist_ok=False)
    issue(output, nodes, list(voters.values()))
    write(output / "authority" / "accounts.json", credentials)
    write(output / "inventory.json", raw)
    for name, ip in nodes.items():
        directory = output / name
        write(directory / "patroni.yml", patroni(raw["scope"], name, nodes, voters, credentials, lab=lab))
        write(directory / "archive.json", archive)
        write(directory / "role", ("lab" if lab else "production") + ("-voter" if ip in voters.values() else "-dr"))
        if name in voters:
            write(directory / "etcd.yml", consensus(name, voters, token))
            write(directory / "haproxy.cfg", proxy(ip, voters, raw["clients"]))
    clients = output / "clients"
    clients.mkdir(mode=0o700)
    write(clients / "postgres-ca.crt", (output / next(iter(voters)) / "pki/postgres-ca.crt").read_text())
    # Docker file-based secrets keep the source file mode. The unprivileged
    # dump worker needs the public trust anchor, never the signing key.
    (clients / "postgres-ca.crt").chmod(0o644)
    write(clients / "client.env", "CLUSTER_WRITERS=" + ",".join(voters.values()) +
          "\nCLUSTER_REMOTE=" + raw["remote"]["name"] + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    secure = args.archive.lstat()
    require(stat.S_ISREG(secure.st_mode) and secure.st_uid == os.geteuid() and not secure.st_mode & 0o077,
            "Archive secrets must be in a private, owner-controlled file")
    checkout = Path(__file__).resolve().parents[1]
    require(not args.out.resolve().is_relative_to(checkout), "Keep private bundles outside the repository")
    generate(json.loads(args.inventory.read_text()), args.out, json.loads(args.archive.read_text()))
    print("New private bundles generated. Keep authority/ offline. Never deploy the parent directory.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        sys.exit("Generation refused. Check inventory, credentials, OpenSSL and unused output path.")
