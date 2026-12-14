"""Protect existing Docker resources and avoid false positives in the site-loss drill."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import patch

import pytest


scripts = Path(__file__).resolve().parents[2] / "scripts"
spec = spec_from_file_location("cluster_drill", scripts / "cluster_drill.py")
drill = module_from_spec(spec)
with patch.object(sys, "path", [str(scripts), *sys.path]):
    spec.loader.exec_module(drill)


def test_requires_distinct_recovery_site(monkeypatch):
    options = ["drill", "--image", "fixture", "--subnet", "10.8.0.0/24"]
    monkeypatch.setattr(sys, "argv", options)
    with pytest.raises(SystemExit) as error:
        drill.main()
    assert error.value.code == 2
    monkeypatch.setattr(sys, "argv", options + ["--recovery-subnet", options[-1]])
    with pytest.raises(ValueError, match="separate subnet"):
        drill.main()


@pytest.mark.parametrize("resource,mode", [("volume", "label"), ("network", "name"), ("volume", "name"),
                                           ("ps", "name")])
def test_collision_never_calls_up_or_down(tmp_path, resource, mode):
    lab = drill.Lab(tmp_path / "fixture", "fixture")

    def inspect(*args):
        assert args[1] in ("ps", "network", "volume")
        if args[1] == resource and ("--filter" if mode == "label" else "--format") in args:
            return lab.project + ("-one-1" if resource == "ps" else "_one-db")
        return ""

    with patch.object(drill, "run", inspect), patch.object(lab, "compose") as compose:
        with pytest.raises(ValueError):
            lab.exercise("10.9.0.0/24")
        compose.assert_not_called()


@pytest.mark.parametrize("suffix", ["-one-1", "_one_1"])
def test_rebuild_also_refuses_foreign_container_before_up_or_down(tmp_path, suffix):
    old = drill.Lab(tmp_path / "old", "fixture")

    def inspect(*args):
        if "--format" in args and args[1] == "ps":
            return "mfdrill-fresh" + suffix
        return ""

    with patch.object(old, "compose", return_value=""), patch.object(drill.secrets, "token_hex", return_value="fresh"), \
            patch.object(drill.Lab, "prepare"), patch.object(drill, "run", inspect), \
            patch.object(drill.Lab, "compose") as compose:
        with pytest.raises(ValueError, match="collision for container"):
            old.rebuild_site("10.9.0.0/24", "1")
        compose.assert_not_called()


@pytest.mark.parametrize("control,ready,state,probe,accepted", [
    (0, 0, "in production", "f", False),
    (0, 0, "in production", "error", False),
    (2, 0, "shut down", "t", False),
    (127, 0, "shut down", "t", False),
    (0, 2, "shut down", "f", False),
    (0, 127, "shut down", "f", False),
    (0, 1, "in production", "f", False),
    (3, 0, "in production", "f", False),
    (3, 2, "shut down", "error", True),
    (3, 2, "shut down", "socket", False),
    (0, 1, "shut down", "error", True),
    (0, 0, "in archive recovery", "t", True),
])
def test_old_writer_status_requires_evidence(tmp_path, monkeypatch, control, ready, state, probe, accepted):
    lab = drill.Lab(tmp_path / "fixture", "fixture")
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty/PG_VERSION").write_text("16")
    if probe == "socket":
        # A stale socket is still ambiguous even after a shutdown checkpoint.
        monkeypatch.chdir(tmp_path)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind("empty/.s.PGSQL.5432")

    def execute(service, shell, flag, check, timeout):
        assert service == "one-db"
        # Only synthetic commands can run. An unavailable probe cannot be taken
        # as proof that the old server is not accepting writes.
        script = f"pg_ctl() {{ return {control}; }}\n"
        script += f"pg_isready() {{ return {ready}; }}\n"
        script += f"pg_controldata() {{ echo 'Database cluster state:  {state}'; }}\n"
        # Preserve exec so a successful probe terminates the shell.
        fake = "exit 2" if probe == "error" else "echo " + probe
        script += check.replace("exec psql", f"exec sh -c '{fake}' --").replace(
            "/var/lib/postgresql/data/pgdata", "empty")
        script = script.replace("/var/run/postgresql", "empty")
        return subprocess.run([shell, flag, script], check=True, capture_output=True,
                              cwd=tmp_path, text=True, timeout=timeout).stdout.strip()

    with patch.object(lab, "execute", execute):
        if accepted:
            lab.verify_fenced("one")
        else:
            with pytest.raises((ValueError, subprocess.CalledProcessError)):
                lab.verify_fenced("one")
