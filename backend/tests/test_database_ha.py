"""Host control logic with no Docker access. Real pair drills are documented separately."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import Mock

import pytest


spec = spec_from_file_location("ha", Path(__file__).parents[2] / "scripts/database_ha.py")
ha = module_from_spec(spec)
spec.loader.exec_module(ha)


def pair():
    db = ha.Pair("mfha-local-test")
    db.compose = Mock()
    db.container = Mock()
    db.stopped = Mock(side_effect=[False, True, True, True, True])
    db.node_sql = Mock(side_effect=["t", "streaming|pg-a", "1", "t"])
    db.role = Mock(side_effect=["t", "f", "f"])
    db.wait_for = Mock()
    db.route = Mock()
    db.publish = Mock()
    db.state = Mock(return_value=("blocked-a", "77", 2))
    db.meta = Mock(return_value={"Database system identifier": "77", "Database cluster state": "shut down",
                                 "Latest checkpoint location": "0/4ED"})
    return db


@pytest.mark.parametrize("project", ["default", "production", "mfha-", "mfha-other;cmd", ""])
def test_reject_unscoped_projects(project):
    with pytest.raises(RuntimeError):
        ha.Pair(project)


@pytest.mark.parametrize("failure", ["peer", "paused", "fence", "checkpoint", "source", "replay", "state"])
def test_fail_closed(failure):
    db = pair()
    if failure == "peer":
        db.node_sql.side_effect = ["t", "streaming|other"]
    elif failure == "paused":
        db.node_sql.side_effect = ["f"]
    elif failure == "fence":
        db.stopped.side_effect = [False, False]
    elif failure == "checkpoint":
        db.meta.return_value["Database cluster state"] = "in production"
    elif failure == "source":
        db.meta.return_value["Database system identifier"] = "99"
    elif failure == "replay":
        db.wait_for.side_effect = RuntimeError("not caught up")
    else:
        db.state.return_value = ("a", "77", 2)
    with pytest.raises(RuntimeError):
        db.switch("a", "77", 2, False, False)
    assert all("pg_promote" not in call.args[1] for call in db.node_sql.call_args_list)
    db.route.assert_not_called()
    assert all(call.args[0] == "blocked-a" for call in db.publish.call_args_list)


def test_fence_replay_then_publish():
    db = pair()
    trace = Mock()
    for name in ("publish", "compose", "wait_for", "route", "node_sql"):
        trace.attach_mock(getattr(db, name), name)
    db.switch("a", "77", 2, False, False)
    assert [call[0] for call in trace.mock_calls[-8:]] == [
        "publish", "compose", "compose", "wait_for", "publish", "node_sql", "publish", "route"]
    assert db.publish.call_args_list[0].args == ("blocked-a", "77", 2)
    assert "> '0/4ED'" in db.wait_for.call_args.args[1]
    assert "pg_promote" in db.node_sql.call_args.args[1]
    db.route.assert_called_once_with("b", "77", 3)


def test_interrupted_after_promotion_can_finish_routing():
    db = pair()
    db.stopped.side_effect = [True, True, True, True]
    db.state.return_value = ("promoting-a", "77", 2)
    db.role.side_effect = ["f", "f"]
    db.switch("a", "77", 2, True, False)
    db.node_sql.assert_not_called()
    db.route.assert_called_once_with("b", "77", 3)


@pytest.mark.parametrize("offline, accept", [(True, False), (False, True)])
def test_emergency_requires_both_stopped_and_explicit_consent(offline, accept):
    db = pair()
    db.stopped.side_effect = [offline]
    with pytest.raises(RuntimeError):
        db.switch("a", "77", 2, False, accept)
    db.publish.assert_not_called()
    db.route.assert_not_called()

def test_missing_router_is_recreated_only_after_verified_promotion():
    db = pair()
    db.compose.return_value = ""
    db.switch("a", "77", 2, False, False)
    assert all("ha-writer" not in call.args for call in db.compose.call_args_list if call.args[0] == "stop")
    db.route.assert_called_once_with("b", "77", 3)


def test_unverified_writer_during_fencing_is_not_routed():
    db = pair()
    db.stopped.side_effect = [True]
    db.role.side_effect = ["f"]
    with pytest.raises(RuntimeError):
        db.switch("a", "77", 2, True, False)
    db.route.assert_not_called()

def test_fresh_clone_requires_stopped_standby_and_explicit_flag():
    db = pair()
    db.role.side_effect = ["f", "f", "t"]
    db.stopped.side_effect = [False, True]
    db.prepare = Mock()
    with pytest.raises(RuntimeError):
        db.seed("a", "77", 2, fresh=True)
    db.prepare.assert_not_called()
    db.seed("a", "77", 2, fresh=True)
    db.prepare.assert_called_once_with("b", "reseed")

def test_publication_is_fenced_by_the_same_session():
    db = ha.Pair("mfha-test")
    db.control = Mock(return_value="a 77 1")
    with pytest.raises(RuntimeError):
        db.publish("a", "77", 1)
    db.lease = Mock()
    db.lease.poll.return_value = None
    db.lease.stdout.readline.return_value = "committed\n"
    db.publish("a", "77", 1)
    db.lease.stdin.write.assert_called_once_with("a 77 1\n")
    db.control.assert_called_once_with("cat /ha/state")
    db.lease.poll.return_value = 1
    with pytest.raises(RuntimeError):
        db.publish("blocked-a", "77", 1)
    db.lease.stdin.write.assert_called_once()
