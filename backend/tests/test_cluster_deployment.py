"""Production rendering policy without any Docker or network access."""
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import shutil
import sys
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[2]
scripts = ROOT / "scripts"
spec = spec_from_file_location("database_cluster", scripts / "database_cluster.py")
cluster = module_from_spec(spec)
with patch.object(sys, "path", [str(scripts), *sys.path]):
    spec.loader.exec_module(cluster)
RAW = json.loads((ROOT / "docker/cluster/inventory.example.json").read_text())
S3 = dict(type="s3", bucket="fixture", path="/fixture/prefix", endpoint="example.invalid", region="fixture",
          key="synthetic-id", secret="synthetic-secret-value", cipher_pass="f" * 64)


@pytest.mark.parametrize("failure", ["cidr", "addresses", "remote", "zone", "size", "duplicate", "unsafe"])
def test_wrong_topology_is_refused(failure):
    cfg = deepcopy(RAW)
    voters = cfg["primary"]
    if failure == "cidr":
        cfg["clients"] = ["0.0.0.0/0"]
    elif failure == "addresses":
        voters[1]["ip"] = voters[2]["ip"]
    elif failure == "remote":
        cfg["remote"]["site"] = voters[1]["site"]
    elif failure == "zone":
        voters[0]["zone"] = voters[1]["zone"]
    elif failure == "size":
        voters.pop()
    elif failure == "duplicate":
        cfg["remote"]["name"] = voters[2]["name"]
    else:
        cfg["remote"]["name"] = "../outside"
    with pytest.raises(ValueError):
        cluster.inventory(cfg)


def test_policy_never_gives_remote_a_vote_or_sync_commit():
    entries = cluster.inventory(RAW)
    local = dict(list(entries.items())[:3])
    roles = dict(superuser="fixture", replication="replica", rewind="rewind-test")
    for name in entries:
        config = cluster.patroni("fixture", name, entries, local, roles, lab=False)
        assert config["watchdog"] == dict(mode="required", device="/dev/watchdog", safety_margin=-1)
        assert config["restapi"]["verify_client"] == "required"
        assert config["tags"]["nofailover"] == config["tags"]["nosync"] == (name not in local)
        assert config["etcd3"]["hosts"] == [ip + ":2379" for ip in local.values()]
        assert config["etcd3"]["protocol"] == "https"
        dcs = config["bootstrap"]["dcs"]
        assert dcs["synchronous_mode_strict"] and dcs["synchronous_mode"] and dcs["check_timeline"]
        assert not dcs["failsafe_mode"] and dcs["ttl"] // 2 > dcs["loop_wait"] + dcs["retry_timeout"]
        assert "rewind-test" not in json.dumps(dcs)
        assert config["postgresql"]["authentication"]["replication"]["sslmode"] == "verify-full"
        assert all("trust" not in line for line in config["postgresql"]["pg_hba"])
        if name in local:
            etcd = cluster.consensus(name, local, "nonce")
            for kind in ("peer", "client"):
                assert etcd[kind + "-transport-security"]["client-cert-auth"]
            text = cluster.proxy(entries[name], local, RAW["clients"])
            assert "nbsrv(writer) eq 1" in text and "init-state fully-down" in text
            assert text.count("check-ssl verify required") == 3
            assert "GET /primary" in text and RAW["remote"]["ip"] not in text


@pytest.mark.skipif(not shutil.which("openssl"), reason="Requires the offline signing tool")
def test_fresh_private_output_only(tmp_path):
    out = tmp_path / "bundles"
    cluster.generate(RAW, out, S3)
    assert (out / "db-dr/role").read_text() == "production-dr"
    assert not (out / "db-dr/etcd.yml").exists()
    assert (out / "clients/postgres-ca.crt").stat().st_mode & 0o777 == 0o644
    assert "CLUSTER_REMOTE=db-dr" in (out / "clients/client.env").read_text()
    for name in cluster.inventory(RAW):
        assert (out / name / "patroni.yml").stat().st_mode & 0o777 == 0o600
        assert (out / name / "archive.json").stat().st_mode & 0o777 == 0o600
        assert not any((out / name).rglob("*-ca.key"))
    with pytest.raises(FileExistsError):
        cluster.generate(RAW, out, S3)


def test_production_blocks_local_backup_and_invalid_keys(tmp_path):
    for cfg in [dict(S3, type="posix"), dict(S3, cipher_pass=""), dict(S3, path="/../other")]:
        with pytest.raises((ValueError, RuntimeError)):
            cluster.generate(RAW, tmp_path / "out", cfg)
        assert not (tmp_path / "out").exists()
