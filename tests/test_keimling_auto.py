from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def write(path, data):
    Path(path).write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def hook(tmp_path, monkeypatch, capsys):
    path = Path(__file__).resolve().parents[1] / "library" / "token_budget_guard.py"
    spec = importlib.util.spec_from_file_location("budget_guard", path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    for key in ("BRIDGE_PATH", "GUARD_STATE_PATH", "SPARMODUS_STATE_PATH", "CONFIG_PATH"):
        setattr(guard, key, str(tmp_path / key))
    guard.CODEX_SESSIONS = tmp_path / "sessions"
    guard.CODEX_SESSIONS.mkdir()
    script = tmp_path / "fake keimling.py"
    script.touch()
    cfg = {"enabled": True, "script": str(script)}
    config = {"thresholds": {"notaus_used_pct": 99}, "keimling": cfg}
    write(guard.SPARMODUS_STATE_PATH, {"mode": "auto-spar", "paused_goals": ["goal"]})
    available = {"coma", "agy", "codex"}
    guard.shutil = SimpleNamespace(which=lambda name: name in available)
    now = int(time.time())
    clock = Mock(return_value=now)
    elapsed = Mock(return_value=0.0)

    def advance(seconds):
        elapsed.return_value += seconds

    guard.time = SimpleNamespace(time=clock, strftime=time.strftime, localtime=time.localtime,
                                 monotonic=elapsed, sleep=Mock(side_effect=advance))
    guard.KEIMLING_DIR = tmp_path / "Übergabe 1"
    seed = guard.KEIMLING_DIR / f"auto-seven_day-{now + 4000}"
    prepare, spawn = Mock(), Mock()

    def popen(argv, **kwargs):
        return {"prepare": prepare, "launch": spawn}[argv[4]](argv, **kwargs)

    # Neither phase may start a real child. The manifest arrives independently.
    guard.subprocess = SimpleNamespace(Popen=popen, DEVNULL=subprocess.DEVNULL,
                                       CREATE_NO_WINDOW=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def complete(role=None):
        argv = prepare.call_args.args[0]
        folder = Path(argv[argv.index("--seed-dir") + 1])
        folder.mkdir(parents=True, exist_ok=True)
        state = b'{"test": true}'
        handover = "Übergabe\r\n".encode()
        (folder / "state.json").write_bytes(state)
        (folder / "UEBERGABE.md").write_bytes(handover)
        combined = f"{hashlib.sha256(state).hexdigest()}:{hashlib.sha256(handover).hexdigest()}"
        write(folder / "manifest.json", {"seed_dir": str(folder), "role": role or cfg.get("role", "TICKET-MASTER"),
                                         "packet_sha256": hashlib.sha256(combined.encode()).hexdigest()})

    def telemetry(short=70, week=80, age=0, reset=now + 900, week_reset=now + 8000):
        event = {"timestamp": datetime.fromtimestamp(now - age, timezone.utc).isoformat(),
                 "payload": {"rate_limits": {
                     "primary": None if week is None else {
                         "used_percent": week, "window_minutes": 10080, "resets_at": week_reset},
                     "secondary": None if short is None else {
                         "used_percent": short, "window_minutes": 300, "resets_at": reset},
                 }}}
        write(guard.CODEX_SESSIONS / "rollout-fake.jsonl", event)

    def prompt(week, short=0, reset=now + 4000):
        write(guard.CONFIG_PATH, config)
        write(guard.BRIDGE_PATH, {"written_at": clock(),
                                  "five_hour": {"used_percentage": short, "resets_at": now + 900},
                                  "seven_day": {"used_percentage": week, "resets_at": reset}})
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"test"}'))
        assert guard.main() == 0
        out = capsys.readouterr().out
        hint = json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""
        return guard._read_json(guard.SPARMODUS_STATE_PATH), hint

    return SimpleNamespace(guard=guard, prompt=prompt, config=config, cfg=cfg, available=available,
                           telemetry=telemetry, seed=str(seed), now=now,
                           prepare=prepare, spawn=spawn, complete=complete, clock=clock)


@pytest.mark.parametrize("case", ["absent", "disabled", "missing-script", "no-coma", "no-cli"])
def test_original_weekly_notaus(hook, case):
    if case == "absent":
        del hook.config["keimling"]
    elif case == "disabled":
        hook.cfg["enabled"] = False
    elif case == "missing-script":
        hook.cfg["script"] += ".missing"
    elif case == "no-coma":
        hook.available.remove("coma")
    else:
        hook.available.intersection_update({"coma"})
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "keimling" not in state
    assert "NOTAUS" in msg
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()


def test_prepare_refresh_and_launch_once_across_transitions(hook):
    hook.telemetry()
    hook.prompt(94)
    hook.prepare.assert_not_called()
    state, hint = hook.prompt(95)
    seed = state["keimling"]
    assert seed["provider"] == "codex" and seed["resets_at"] == hook.now + 4000
    assert seed["seed_dir"] == hook.seed and not seed["launched"]
    assert seed["prepare_started_at"] == hook.now and not seed["ready"]
    assert "angefordert" in hint and "--resume" not in hint
    argv = hook.prepare.call_args.args[0]
    assert argv[argv.index("--seed-dir") + 1] == hook.seed
    assert hook.prepare.call_args.kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert hook.prepare.call_args.kwargs["start_new_session"] == (os.name != "nt")
    hook.prepare.return_value.wait.assert_not_called()
    hook.prepare.return_value.communicate.assert_not_called()
    hook.complete()
    state, hint = hook.prompt(97)
    assert state["keimling"]["ready"] and state["mode"] == "auto-spar"
    assert "--resume" in hint and "--seed-dir" in hint and hook.seed in hint
    assert "usmc recent" in hook.prepare.call_args.args[0][-1]
    for week in (95, 97, 98.9):
        assert hook.prompt(week)[0]["mode"] == "auto-spar"
    hook.spawn.assert_not_called()
    state, hint = hook.prompt(99)
    assert "verify" in hint and "accepted" in hint and hook.seed in hint
    assert state["mode"] == "notaus" and state["keimling"]["launched"]
    assert state["paused_goals"] == ["goal"]
    hook.prompt(100)
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()
    argv = hook.spawn.call_args.args[0]
    start = argv.index("launch")
    assert argv[start:start + 8] == [
        "launch", "--yes", "--provider", "codex", "--model", "gpt-6.3-astra", "--name", "TICKET-MASTER-CODEX"]
    assert argv[argv.index("--seed-dir") + 1] == hook.seed
    assert hook.spawn.call_args.kwargs["start_new_session"] == (os.name != "nt")
    hook.prompt(0)
    hook.prompt(95, reset=hook.now + 9000)
    assert hook.prepare.call_count == 2


@pytest.mark.parametrize("short,week", [(70.1, 50), (25, 80.1)])
def test_recheck_reserves_at_launch_and_reuse_seed(hook, short, week):
    hook.telemetry()
    assert hook.prompt(96, 95)[0]["keimling"]["provider"] == "codex"
    hook.complete()
    hook.telemetry(short, week)
    state, hint = hook.prompt(97, 99)
    assert state["mode"] == "notaus" and state["resets_at"] == hook.now + 900
    assert state["keimling"]["provider"] == "agy" and "unknown" in hint
    assert "Gemini 4 Carbon (High)" in hook.spawn.call_args.args[0]
    hook.prepare.assert_called_once()


@pytest.mark.parametrize("short,week,age,expected", [
    (None, 62, 0, "ok"), (None, 80, 600, "ok"), (None, 80.1, 0, "low"),
    (70, None, 0, "ok"), (70.1, None, 0, "low"), (None, None, 0, "unknown"),
    (None, 62, 601, "unknown"), (None, 81, 601, "low"), (71, 20, 601, "low"),
    (70, 80, 601, "unknown"), (70, True, 0, "unknown"), (None, 90, -1, "unknown"),
])
def test_codex_budget_uses_available_windows_and_age(hook, short, week, age, expected):
    hook.telemetry(short, week, age)
    assert hook.guard._codex_budget(hook.now) == expected


def test_expired_low_window_no_longer_excludes_codex(hook):
    hook.telemetry(short=None, week=99, age=900, week_reset=hook.now)
    assert hook.guard._codex_budget(hook.now) == "unknown"
    hook.telemetry(short=99, week=81, age=900, reset=hook.now)
    assert hook.guard._codex_budget(hook.now) == "low"


def test_unknown_recipients_follow_configured_order(hook):
    state, _ = hook.prompt(95)
    assert state["keimling"]["provider"] == "codex" and state["keimling"]["budget"] == "unknown"
    hook.complete()
    hook.cfg["providers"] = list(reversed(hook.guard.DEFAULT_KEIMLING["providers"]))
    assert hook.prompt(98)[0]["keimling"]["provider"] == "agy"
    hook.cfg.pop("providers")
    state, hint = hook.prompt(99)
    assert "unknown" in hint and "TICKET-MASTER-CODEX" in hook.spawn.call_args.args[0]


def test_pending_manifest_keeps_notaus_and_retries_only_once(hook):
    state, _ = hook.prompt(97)
    assert state["mode"] == "notaus" and not state["keimling"]["ready"]
    hook.clock.return_value += 119
    state, msg = hook.prompt(99)
    assert "ausstehend" in msg and state["keimling"]["prepare_started_at"] == hook.now
    hook.prepare.assert_called_once()
    hook.clock.return_value += 1
    state, _ = hook.prompt(99)
    assert state["keimling"]["prepare_started_at"] == hook.now + 120
    assert hook.prepare.call_args_list[0] == hook.prepare.call_args_list[1]
    hook.clock.return_value += 120
    assert "manuell" in hook.prompt(99)[1]
    assert hook.prepare.call_count == 2
    hook.spawn.assert_not_called()
    hook.complete()
    assert "verify" in hook.prompt(99)[1]
    hook.spawn.assert_called_once()


@pytest.mark.parametrize("initially_ready", [False, True])
def test_other_role_manifest_never_enables_or_launches(hook, initially_ready):
    hook.prompt(95)
    if initially_ready:
        hook.complete()
        assert hook.prompt(96)[0]["keimling"]["ready"]
    hook.complete("OTHER")
    state, msg = hook.prompt(97)
    assert "andere Rolle" in msg and state["mode"] == "notaus"
    assert not state["keimling"]["ready"]
    hook.prompt(99)
    hook.prepare.assert_called_once()
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("damage", ["state.json", "UEBERGABE.md", "wrong_hash", "changed_content"])
def test_invalid_packet_restores_weekly_notaus_and_prevents_launch(hook, damage):
    hook.prompt(95)
    hook.complete()
    assert hook.prompt(96)[0]["keimling"]["ready"]
    folder = Path(hook.seed)
    if damage == "wrong_hash":
        write(folder / "manifest.json", {"role": "TICKET-MASTER", "packet_sha256": "0" * 64})
    elif damage == "changed_content":
        (folder / "UEBERGABE.md").write_bytes(b"changed")
    else:
        (folder / damage).unlink()
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "NOTAUS" in msg
    assert not state["keimling"]["ready"]
    hook.prompt(99)
    hook.spawn.assert_not_called()


def test_unknown_agy_is_fallback_only_and_old_astra_is_excluded(hook):
    hook.telemetry(short=None)
    hook.cfg["providers"] = list(reversed(hook.guard.DEFAULT_KEIMLING["providers"]))
    assert hook.prompt(95)[0]["keimling"]["provider"] == "codex"
    hook.complete()
    hook.cfg["providers"][1]["model"] = "gpt-6.2-astra"
    assert hook.prompt(99)[0]["keimling"]["provider"] == "agy"


@pytest.mark.parametrize("failure", ["prepare", "spawn", "config"])
def test_failure_preserves_ordinary_notaus(hook, failure):
    if failure == "prepare":
        hook.prepare.side_effect = OSError("fake")
    elif failure == "spawn":
        hook.prompt(95)
        hook.complete()
        hook.spawn.side_effect = OSError("fake")
    else:
        hook.cfg["trigger_used_pct"] = 101
    state, hint = hook.prompt(99 if failure == "spawn" else 97)
    assert "Keimling-Fehler" in hint and "NOTAUS" in hint
    assert state["mode"] == "notaus" and not state.get("keimling", {}).get("launched")


def test_missing_recipient_after_prepare_restores_weekly_threshold(hook):
    hook.prompt(95)
    hook.complete()
    hook.telemetry(short=None, week=81, age=900)
    hook.available.remove("agy")
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "low" in msg
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("status", [None, "pending", "accepted"])
def test_launch_requires_acceptance_after_ten_minutes_without_relaunch(hook, status):
    hook.prompt(95)
    hook.complete()
    hook.clock.return_value += 20
    state, _ = hook.prompt(99)
    assert state["keimling"]["launched_at"] == hook.now + 20
    # Recover first so the next 97% reading actually tests the weekly threshold.
    assert hook.prompt(0)[0]["mode"] == "auto-spar"
    hook.clock.return_value += 599
    if status:
        write(Path(hook.seed) / "ACK.json", {"status": status})
    hook.clock.return_value += 1
    state, msg = hook.prompt(97)
    assert state["keimling"]["ready"] and state["mode"] == "auto-spar"
    assert "Keimling-Start ohne Annahme" not in msg
    hook.clock.return_value += 1
    state, msg = hook.prompt(97)
    accepted = status == "accepted"
    assert state["keimling"]["ready"] is accepted
    assert state["mode"] == ("auto-spar" if accepted else "notaus")
    assert ("Keimling-Start ohne Annahme" in msg) is not accepted
    assert hook.prompt(99)[0]["keimling"]["launched"]
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


def test_concurrent_prompt_cannot_prepare_or_launch_again(hook):
    nested = []

    def concurrent(*args, **kwargs):
        hook.prepare.side_effect = None
        nested.append(hook.prompt(97))

    hook.prepare.side_effect = concurrent
    hook.prompt(95)
    state, msg = nested[0]
    assert "gesperrt" in msg and "NOTAUS" in msg and state["mode"] == "notaus"
    assert 0 < hook.guard.time.monotonic() <= 2
    assert "bereits gesetzt" in msg
    assert not state["keimling"]["ready"]
    hook.complete()
    assert "verify" in hook.prompt(99)[1]
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


def test_prompt_retries_after_short_lock_conflict(hook):
    guard = hook.guard
    with open(guard.SPARMODUS_STATE_PATH + ".lock", "a+b") as lock:
        assert guard._acquire_lock(lock)
        guard.time.sleep.side_effect = lambda seconds: lock.close()
        state, _ = hook.prompt(95)
    guard.time.sleep.assert_called_once()
    assert state["keimling"]["prepare_attempts"] == 1
    hook.prepare.assert_called_once()


def test_persistent_lock_error_still_writes_notaus(hook, monkeypatch):
    guard = hook.guard
    monkeypatch.setattr(guard, "_acquire_lock", Mock(side_effect=PermissionError))
    for week, mode in [(97, "notaus"), (0, "auto-spar"), (99, "notaus")]:
        state, msg = hook.prompt(week)
        assert "PermissionError" in msg and state["mode"] == mode
        assert guard._read_json(guard.GUARD_STATE_PATH)["sessions"]["test"]["last_mode"] == mode
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()


def test_slow_recipient_check_keeps_concurrent_notaus(hook, monkeypatch):
    guard = hook.guard
    recipient = guard._recipient

    def delayed_recipient(*args):
        assert hook.prompt(97)[0]["mode"] == "notaus"
        return recipient(*args)

    monkeypatch.setattr(guard, "_recipient", delayed_recipient)
    state, _ = hook.prompt(95)
    assert state["mode"] == "notaus" and state["keimling"]["prepare_attempts"] == 1


@pytest.mark.parametrize("lock_error", [False, True], ids=["timeout", "error"])
def test_timed_out_prompt_cannot_overwrite_concurrent_launch(hook, monkeypatch, lock_error):
    hook.prompt(95)
    hook.complete()
    guard = hook.guard
    read = guard._read_json
    reserved = {}
    with open(guard.SPARMODUS_STATE_PATH + ".lock", "a+b") as lock:
        assert guard._acquire_lock(lock)
        acquire = guard._acquire_lock
        if lock_error:
            monkeypatch.setattr(guard, "_acquire_lock", Mock(side_effect=OSError))

        def finish_a_after_b_reads(path):
            snapshot = read(path)
            if path == guard.SPARMODUS_STATE_PATH and not lock.closed:
                # B skipped handover. A reserves before B can write its stale snapshot.
                assert not snapshot["keimling"]["launched"]
                lock.close()
                monkeypatch.setattr(guard, "_acquire_lock", acquire)
                reserved.update(hook.prompt(99)[0]["keimling"])
                assert reserved["launched"]
            return snapshot

        monkeypatch.setattr(guard, "_read_json", finish_a_after_b_reads)
        state, msg = hook.prompt(97)
    assert ("OSError" if lock_error else "gesperrt") in msg and "NOTAUS" in msg
    assert state["mode"] == "notaus" and "97%" in state["reason"]
    assert state["keimling"] == reserved
    assert guard._read_json(guard.GUARD_STATE_PATH)["sessions"]["test"]["last_stage"] == 3
    hook.prompt(99)
    hook.spawn.assert_called_once()


def test_custom_role_and_trigger_on_five_hour_window(hook):
    hook.cfg.update(role="ROUTER", prepare_at_used_pct=93, trigger_used_pct=96)
    assert hook.prompt(0, 93)[0]["keimling"]["window"] == "five_hour"
    hook.complete()
    state, msg = hook.prompt(0, 96)
    assert state["mode"] == "notaus" and "ROUTER" in msg
    assert "ROUTER-CODEX" in hook.spawn.call_args.args[0]


def test_no_dispatch_without_a_valid_window_id(hook):
    state, hint = hook.prompt(99, reset=None)
    assert "Budgetfenster" in hint and state["mode"] == "notaus"
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()
