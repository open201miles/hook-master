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
    guard.KEIMLING_HANDOVER_PATH = str(tmp_path / Path(guard.KEIMLING_HANDOVER_PATH).name)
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

    def complete(role=None, handover_text="Übergabe"):
        argv = prepare.call_args.args[0]
        folder = Path(argv[argv.index("--seed-dir") + 1])
        folder.mkdir(parents=True, exist_ok=True)
        state = b'{"test": true}'
        handover = (handover_text + "\r\n").encode()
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

    def handover():
        return guard._read_json(guard.KEIMLING_HANDOVER_PATH)

    return SimpleNamespace(guard=guard, prompt=prompt, handover=handover, config=config, cfg=cfg, available=available,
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
    assert not Path(hook.guard.KEIMLING_HANDOVER_PATH).exists()
    assert "NOTAUS" in msg
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()


def test_prepare_refresh_and_launch_once_across_transitions(hook):
    hook.telemetry()
    hook.prompt(94)
    hook.prepare.assert_not_called()
    state, hint = hook.prompt(95)
    assert "keimling" not in state
    seed = hook.handover()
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
    assert hook.handover()["ready"] and state["mode"] == "auto-spar"
    assert "--resume" in hint and "--seed-dir" in hint and hook.seed in hint
    assert "usmc recent" in hook.prepare.call_args.args[0][-1]
    for week in (95, 97, 98.9):
        assert hook.prompt(week)[0]["mode"] == "auto-spar"
    hook.spawn.assert_not_called()
    state, hint = hook.prompt(99)
    assert "verify" in hint and "accepted" in hint and hook.seed in hint
    assert state["mode"] == "notaus" and hook.handover()["launched"]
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
    hook.clock.return_value = hook.now + 3999
    hook.prompt(95, reset=hook.now + 9000)
    hook.prepare.assert_called_once()
    hook.clock.return_value += 1
    hook.prompt(95, reset=hook.now + 9000)
    assert hook.prepare.call_count == 2


def test_prepared_week_survives_short_only_launch_and_reset(hook):
    hook.prompt(98, short=96)
    hook.complete()
    hook.prompt(None, short=99, reset=None)
    reserved = hook.handover()
    hook.clock.return_value += 901
    hook.prompt(99)
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()
    assert reserved["windows"] == {"seven_day": hook.now + 4000, "five_hour": hook.now + 900}
    assert reserved["hold_until"] == hook.handover()["hold_until"] == hook.now + 4000


@pytest.mark.parametrize("reset", [3000, 5000])
def test_hold_uses_later_reset_from_preparation_and_launch(hook, reset):
    hook.prompt(98, short=96)
    hook.complete()
    hook.prompt(99, short=96, reset=hook.now + reset)
    assert hook.handover()["hold_until"] == hook.now + max(4000, reset)
    hook.spawn.assert_called_once()


@pytest.mark.parametrize("week", [96, 97, 98, 99])
def test_existing_packet_claim_blocks_readiness_and_launch(hook, week):
    hook.prompt(95)
    hook.complete()
    hook.prompt(96)
    assert hook.handover()["ready"]
    claim = Path(hook.seed) / "LAUNCH.claimed"
    claim.write_bytes(b"previous")
    state, msg = hook.prompt(week)
    assert "Paket bereits gestartet" in msg
    assert state["mode"] == ("notaus" if week >= 97 else "auto-spar")
    assert claim.read_bytes() == b"previous"
    assert not hook.handover()["launched"] and not hook.handover()["ready"]
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("elapsed", [1, 901], ids=["within-ack-window", "after-five-hour-reset"])
def test_failed_spawn_keeps_weekly_notaus_across_missing_week(hook, elapsed):
    hook.prompt(98, short=96)
    hook.complete()
    hook.spawn.side_effect = OSError("fake")
    assert hook.prompt(None, short=99, reset=None)[0]["mode"] == "notaus"
    hook.clock.return_value += elapsed
    assert hook.prompt(None, short=0, reset=None)[0]["mode"] == "auto-spar"
    assert hook.prompt(98)[0]["mode"] == "notaus"
    hook.prompt(99)
    seed = hook.handover()
    assert seed["launched"] and seed["launch_failed"] and not seed["ready"]
    assert seed["hold_until"] == hook.now + 4000
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


def test_claim_creation_error_prevents_launch(hook, monkeypatch):
    hook.prompt(95)
    hook.complete()
    original = os.open

    def deny_claim(path, flags, *args, **kwargs):
        if Path(path).name == "LAUNCH.claimed":
            raise PermissionError
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny_claim)
    state, msg = hook.prompt(99)
    assert "Paket bereits gestartet" in msg and state["mode"] == "notaus"
    assert not hook.handover()["launched"]
    hook.spawn.assert_not_called()


def test_claim_precedes_spawn_and_survives_failed_start_and_lost_state(hook):
    hook.prompt(95)
    hook.complete()
    claim = Path(hook.seed) / "LAUNCH.claimed"
    observed = []

    def fail_spawn(*args, **kwargs):
        observed.append(json.loads(claim.read_text(encoding="utf-8")))
        raise OSError

    hook.spawn.side_effect = fail_spawn
    hook.clock.return_value += 10
    hook.prompt(99)
    assert observed == [{"timestamp": hook.now + 10, "source": "claude:test"}]
    Path(hook.guard.KEIMLING_HANDOVER_PATH).unlink()
    assert "Paket bereits gestartet" in hook.prompt(99)[1]
    hook.spawn.assert_called_once()


def test_missing_week_cannot_replace_launch_reservation(hook):
    hook.prompt(95)
    hook.complete()
    hook.prompt(99)
    reserved = hook.handover()
    hook.prompt(None, short=96, reset=None)
    hook.prompt(99)
    hook.spawn.assert_called_once()
    hook.prepare.assert_called_once()
    assert hook.handover() == reserved


def test_hold_covers_longest_active_window_even_after_role_change(hook):
    hook.prompt(96, short=99)
    hook.complete()
    hook.prompt(96, short=99)
    reserved = hook.handover()
    assert reserved["hold_until"] == hook.now + 4000
    hook.clock.return_value += 901
    hook.cfg["role"] = "ROUTER"
    hook.prompt(99)
    assert hook.handover() == reserved
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


def test_transient_handover_read_error_preserves_reservation(hook, monkeypatch):
    hook.prompt(95)
    hook.complete()
    hook.prompt(99)
    hook.prompt(0)
    guard = hook.guard
    path = Path(guard.KEIMLING_HANDOVER_PATH)
    before = path.read_bytes()
    save = Mock(wraps=guard._save_seed)
    monkeypatch.setattr(guard, "_save_seed", save)

    def deny_read(filename, *args, **kwargs):
        if filename == guard.KEIMLING_HANDOVER_PATH:
            raise PermissionError
        return open(filename, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(guard, "open", deny_read, raising=False)
        state, msg = hook.prompt(97)
        assert state["mode"] == "notaus" and "PermissionError" in msg
        hook.prompt(99)
    assert path.read_bytes() == before
    save.assert_not_called()
    hook.prompt(99)
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


@pytest.mark.parametrize("content", ["{", "[]", "{}", '{"launched": true}'])
def test_invalid_handover_is_never_replaced(hook, content):
    path = Path(hook.guard.KEIMLING_HANDOVER_PATH)
    path.write_text(content, encoding="utf-8")
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "Keimling-Fehler" in msg
    assert path.read_text(encoding="utf-8") == content
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("missing", [False, True])
def test_invalid_deadline_does_not_release_reservation(hook, missing):
    hook.prompt(95)
    hook.complete()
    hook.prompt(99)
    reserved = hook.handover()
    if missing:
        del reserved["hold_until"]
    else:
        reserved["hold_until"] = hook.now + 1
    write(hook.guard.KEIMLING_HANDOVER_PATH, reserved)
    hook.clock.return_value += 2
    assert "Keimling-Fehler" in hook.prompt(99)[1]
    assert hook.handover() == reserved
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


@pytest.mark.parametrize("short,week", [(70.1, 50), (25, 80.1)])
def test_recheck_reserves_at_launch_and_reuse_seed(hook, short, week):
    hook.telemetry()
    hook.prompt(96, 95)
    assert hook.handover()["provider"] == "codex"
    hook.complete()
    hook.telemetry(short, week)
    state, hint = hook.prompt(97, 99)
    assert state["mode"] == "notaus" and state["resets_at"] == hook.now + 900
    assert hook.handover()["provider"] == "agy" and "unknown" in hint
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
    hook.prompt(95)
    seed = hook.handover()
    assert seed["provider"] == "codex" and seed["budget"] == "unknown"
    hook.complete()
    hook.cfg["providers"] = list(reversed(hook.guard.DEFAULT_KEIMLING["providers"]))
    hook.prompt(98)
    assert hook.handover()["provider"] == "agy"
    hook.cfg.pop("providers")
    state, hint = hook.prompt(99)
    assert "unknown" in hint and "TICKET-MASTER-CODEX" in hook.spawn.call_args.args[0]


def test_pending_manifest_keeps_notaus_and_retries_only_once(hook):
    state, _ = hook.prompt(97)
    assert state["mode"] == "notaus" and not hook.handover()["ready"]
    hook.clock.return_value += 119
    state, msg = hook.prompt(99)
    assert "ausstehend" in msg and hook.handover()["prepare_started_at"] == hook.now
    hook.prepare.assert_called_once()
    hook.clock.return_value += 1
    hook.prompt(99)
    assert hook.handover()["prepare_started_at"] == hook.now + 120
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
        hook.prompt(96)
        assert hook.handover()["ready"]
    hook.complete("OTHER")
    state, msg = hook.prompt(97)
    assert "andere Rolle" in msg and state["mode"] == "notaus"
    assert not hook.handover()["ready"]
    hook.prompt(99)
    hook.prepare.assert_called_once()
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("damage", ["state.json", "UEBERGABE.md", "wrong_hash", "changed_content"])
def test_invalid_packet_restores_weekly_notaus_and_prevents_launch(hook, damage):
    hook.prompt(95)
    hook.complete()
    hook.prompt(96)
    assert hook.handover()["ready"]
    folder = Path(hook.seed)
    if damage == "wrong_hash":
        write(folder / "manifest.json", {"role": "TICKET-MASTER", "packet_sha256": "0" * 64})
    elif damage == "changed_content":
        (folder / "UEBERGABE.md").write_bytes(b"changed")
    else:
        (folder / damage).unlink()
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "NOTAUS" in msg
    assert not hook.handover()["ready"]
    hook.prompt(99)
    hook.spawn.assert_not_called()


def test_unknown_agy_is_fallback_only_and_old_astra_is_excluded(hook):
    hook.telemetry(short=None)
    hook.cfg["providers"] = list(reversed(hook.guard.DEFAULT_KEIMLING["providers"]))
    hook.prompt(95)
    assert hook.handover()["provider"] == "codex"
    hook.complete()
    hook.cfg["providers"][1]["model"] = "gpt-6.2-astra"
    hook.prompt(99)
    assert hook.handover()["provider"] == "agy"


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
    assert state["mode"] == "notaus"
    seed = hook.handover()
    if failure == "spawn":
        assert seed["launched"] and seed["launch_failed"] and not seed["ready"]
    else:
        assert not seed.get("launched")


def test_missing_recipient_after_prepare_restores_weekly_threshold(hook):
    hook.prompt(95)
    hook.complete()
    hook.telemetry(short=None, week=81, age=900)
    hook.available.remove("agy")
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "low" in msg
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("status,role", [
    (None, None), ("pending", "TICKET-MASTER"), ("accepted", "TICKET-MASTER"),
    ("accepted", "OTHER"), ("accepted", None),
])
def test_launch_requires_acceptance_after_ten_minutes_without_relaunch(hook, status, role):
    hook.prompt(95)
    hook.complete()
    hook.clock.return_value += 20
    hook.prompt(99)
    assert hook.handover()["launched_at"] == hook.now + 20
    # Recover first so the next 97% reading actually tests the weekly threshold.
    assert hook.prompt(0)[0]["mode"] == "auto-spar"
    hook.clock.return_value += 599
    if status:
        folder = Path(hook.seed)
        manifest = hook.guard._read_json(folder / "manifest.json")
        ack = {"status": status, "packet_hash": manifest["packet_sha256"]}
        if role:
            ack["role"] = role
        write(folder / "ACK.json", ack)
    hook.clock.return_value += 1
    state, msg = hook.prompt(97)
    assert hook.handover()["ready"] and state["mode"] == "auto-spar"
    assert "Keimling-Start ohne Annahme" not in msg
    hook.clock.return_value += 1
    state, msg = hook.prompt(97)
    accepted = status == "accepted" and role == "TICKET-MASTER"
    assert hook.handover()["ready"] is accepted
    assert state["mode"] == ("auto-spar" if accepted else "notaus")
    assert ("Keimling-Start ohne Annahme" in msg) is not accepted
    hook.prompt(99)
    assert hook.handover()["launched"]
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


@pytest.mark.parametrize("old_hash", [False, True], ids=["missing-hash", "stale-hash"])
def test_refresh_requires_ack_for_current_packet(hook, old_hash):
    hook.prompt(95)
    hook.complete()
    hook.prompt(99)
    folder = Path(hook.seed)
    original = hook.guard._read_json(folder / "manifest.json")["packet_sha256"]
    ack = {"status": "accepted", "role": "TICKET-MASTER"}
    if old_hash:
        ack["packet_hash"] = original
    write(folder / "ACK.json", ack)
    hook.complete(handover_text="Aktualisierte Übergabe")
    assert hook.guard._read_json(folder / "manifest.json")["packet_sha256"] != original
    assert hook.prompt(0)[0]["mode"] == "auto-spar"
    hook.clock.return_value += 600
    assert hook.prompt(97)[0]["mode"] == "auto-spar"
    hook.clock.return_value += 1
    state, msg = hook.prompt(97)
    assert state["mode"] == "notaus" and "Keimling-Start ohne Annahme" in msg
    assert not hook.handover()["ready"] and hook.handover()["launched"]
    hook.prompt(99)
    hook.spawn.assert_called_once()


def test_legacy_seed_ignored_and_dropped_on_mode_change(hook):
    legacy = {"role": "TICKET-MASTER", "windows": {"seven_day": hook.now + 4000},
              "seed_dir": hook.seed, "launched": True}
    write(hook.guard.SPARMODUS_STATE_PATH, {"mode": "auto-spar", "keimling": legacy})
    state, _ = hook.prompt(97)
    hook.prepare.assert_called_once()
    assert not hook.handover()["launched"]
    assert state["mode"] == "notaus" and "keimling" not in state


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
    assert not hook.handover()["ready"]
    hook.complete()
    assert "verify" in hook.prompt(99)[1]
    hook.prepare.assert_called_once()
    hook.spawn.assert_called_once()


def test_prompt_retries_after_short_lock_conflict(hook):
    guard = hook.guard
    with open(guard.SPARMODUS_STATE_PATH + ".lock", "a+b") as lock:
        assert guard._acquire_lock(lock)
        guard.time.sleep.side_effect = lambda seconds: lock.close()
        hook.prompt(95)
    guard.time.sleep.assert_called_once()
    assert hook.handover()["prepare_attempts"] == 1
    hook.prepare.assert_called_once()


@pytest.mark.parametrize("lock_error", [False, True], ids=["timeout", "error"])
def test_persistent_lock_failure_writes_notaus_without_handover_access(hook, monkeypatch, lock_error):
    guard = hook.guard
    write(guard.KEIMLING_HANDOVER_PATH, {"launched": True})
    load_seed = Mock(wraps=guard._load_seed)
    monkeypatch.setattr(guard, "_load_seed", load_seed)
    read = Mock(wraps=guard._read_json)
    save = Mock(wraps=guard._atomic_write_json)
    monkeypatch.setattr(guard, "_read_json", read)
    monkeypatch.setattr(guard, "_atomic_write_json", save)
    acquire = Mock(return_value=False, side_effect=PermissionError if lock_error else None)
    monkeypatch.setattr(guard, "_acquire_lock", acquire)
    for week, mode in [(97, "notaus"), (0, "auto-spar"), (99, "notaus")]:
        state, msg = hook.prompt(week)
        assert ("PermissionError" if lock_error else "gesperrt") in msg and state["mode"] == mode
        assert guard._read_json(guard.GUARD_STATE_PATH)["sessions"]["test"]["last_mode"] == mode
    load_seed.assert_not_called()
    for call in read.call_args_list + save.call_args_list:
        assert call.args[0] != guard.KEIMLING_HANDOVER_PATH
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()


@pytest.mark.parametrize("delay_at", ["_recipient", "_atomic_write_json"])
def test_slow_preparation_keeps_concurrent_notaus(hook, monkeypatch, delay_at):
    guard = hook.guard
    original = getattr(guard, delay_at)

    def delayed(*args):
        monkeypatch.setattr(guard, delay_at, original)
        assert hook.prompt(97)[0]["mode"] == "notaus"
        return original(*args)

    monkeypatch.setattr(guard, delay_at, delayed)
    state, _ = hook.prompt(95)
    assert state["mode"] == "notaus" and hook.handover()["prepare_attempts"] == 1


@pytest.mark.parametrize("lock_error", [False, True], ids=["timeout", "error"])
@pytest.mark.parametrize("timing", ["after_read", "before_write"])
def test_timed_out_prompt_cannot_overwrite_concurrent_launch(hook, monkeypatch, lock_error, timing):
    hook.prompt(95)
    hook.complete()
    guard = hook.guard
    read = guard._read_json
    save = guard._atomic_write_json
    reserved = {}
    with open(guard.SPARMODUS_STATE_PATH + ".lock", "a+b") as lock:
        assert guard._acquire_lock(lock)
        acquire = guard._acquire_lock
        if lock_error:
            monkeypatch.setattr(guard, "_acquire_lock", Mock(side_effect=OSError))

        def reserve_launch():
            # A gets the lock after B has read the mode, before B replaces it.
            lock.close()
            monkeypatch.setattr(guard, "_acquire_lock", acquire)
            hook.prompt(99)
            reserved.update(hook.handover())
            assert reserved["launched"]

        def observe_read(path):
            snapshot = read(path)
            if not lock.closed and path == guard.SPARMODUS_STATE_PATH and timing == "after_read":
                reserve_launch()
            return snapshot

        def observe_write(path, data):
            if not lock.closed and path == guard.SPARMODUS_STATE_PATH and timing == "before_write":
                reserve_launch()
            return save(path, data)

        monkeypatch.setattr(guard, "_read_json", observe_read)
        monkeypatch.setattr(guard, "_atomic_write_json", observe_write)
        state, msg = hook.prompt(97)
    assert "keimling" not in state
    assert ("OSError" if lock_error else "gesperrt") in msg and "NOTAUS" in msg
    assert state["mode"] == "notaus" and "97%" in state["reason"]
    assert hook.handover() == reserved
    assert guard._read_json(guard.GUARD_STATE_PATH)["sessions"]["test"]["last_stage"] == 3
    hook.prompt(99)
    hook.spawn.assert_called_once()


def test_custom_role_and_trigger_on_five_hour_window(hook):
    hook.cfg.update(role="ROUTER", prepare_at_used_pct=93, trigger_used_pct=96)
    hook.prompt(0, 93)
    assert hook.handover()["window"] == "five_hour"
    hook.complete()
    state, msg = hook.prompt(0, 96)
    assert state["mode"] == "notaus" and "ROUTER" in msg
    assert "ROUTER-CODEX" in hook.spawn.call_args.args[0]


@pytest.mark.parametrize(
    ("covered", "expected_5h", "expected_week"),
    [
        ({"five_hour": 99}, 99, 97),
        ({"seven_day": 99}, 99, 99),
        ({"five_hour": 99, "seven_day": 99}, 99, 99),
    ],
    ids=["five-hour-only", "seven-day-only", "both-windows"],
)
def test_handover_thresholds_apply_only_to_covered_windows(
    hook, monkeypatch, covered, expected_5h, expected_week
):
    monkeypatch.setattr(hook.guard, "_handover", Mock(return_value=(True, "")))
    monkeypatch.setattr(hook.guard, "_load_seed", Mock(return_value={"windows": covered}))
    stages = []

    def stage_for(used, thresholds):
        stages.append(thresholds["notaus_used_pct"])
        return 0

    monkeypatch.setattr(hook.guard, "_stage_for", stage_for)
    hook.prompt(0)
    assert stages == [expected_5h, expected_week]


def test_no_dispatch_without_a_valid_window_id(hook):
    state, hint = hook.prompt(99, reset=None)
    assert "Budgetfenster" in hint and state["mode"] == "notaus"
    hook.prepare.assert_not_called()
    hook.spawn.assert_not_called()
