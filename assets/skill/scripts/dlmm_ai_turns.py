#!/usr/bin/env python3
"""Outcome-aware AI route health: did the Hermes agent's turns actually reach the pipeline?

The pre-dispatch probe (dlmm_ai_health.py) used to prove only that inference answered. On
2026-11-23..26 the agent route took 181 batches with 0 deploys while that probe stayed green:
retyped records failed to parse, pools were mangled, turns ended without a pipeline call. This
module is the evidence the probe now also reads.

Journal (memories/dlmm_ai_turns.jsonl), one row per --from-pool / --from-signal pipeline run that
carries DLMM_REPORT_SESSION (the report guard injects it into every agent pipeline call):

    {"ts", "session_id", "mode", "entry": "from_pool"|"from_signal", "outcome", "duration_s"}

outcome is "deployed", "gate:<reason>", "executor:<code>", "wallet:<reason>" or
"abort:<parse|missing_field|not_delivered>", read from the run's own stdout and exit code.
A gate reject is labelled with the canonical gate id the pipeline passed to
record_pipeline_reject (the same id dlmm_reject_brackets.jsonl carries, e.g.
"gate:momentum_m5_dump", "gate:entry_timing" for the indicator gate); the last one wins.
Without one, the reject text is slugged with every number removed, so no price or
indicator value lands in an outcome. Gate outcomes are never faults.

Verdict: the turns of the last 6h (one per session, the union of these rows and the report
guard's dlmm_report_guard.jsonl turn rows, joined on session_id), at least 10 of them.
  - simulation refusal (executor:entry_refused:simulation_failed / _unmeasured): the executor's
    unsigned entry simulation failed or could not be read. Neither a wallet nor an AI fault.
  - wallet fault: a turn whose pipeline run ended in a wallet-level refusal (ENTRY REFUSED,
    ENTRY PENDING, native reserve, the wallet SOL floor). Never an AI fault: rerouting to the
    deterministic pipeline would meet the same refusal. If wallet faults are >= 50% of turns the
    route stays healthy and the verdict sets wallet_refusal (dashboard alert entry_starved).
  - AI fault: a turn with an abort:* outcome, a run over 300s, or no pipeline call at all.
  - faulty when AI faults are >= 30% of turns: the probe exits 17 (ai_route_faulty) and the
    daemon routes batches deterministically for 2h. After that cool-off only turns since its end
    are judged, so the next AI batch is allowed and the next window re-judges.
"""
import json
import os
import re
import time

TURNS_FILE = "dlmm_ai_turns.jsonl"
GUARD_FILE = "dlmm_report_guard.jsonl"
VERDICT_FILE = "dlmm_ai_route_verdict.json"
WINDOW_S = 6 * 3600
MIN_TURNS = 10
AI_FAULT_RATE = 0.30
WALLET_SHARE = 0.50
SLOW_RUN_S = 300
COOLOFF_S = 2 * 3600
EXIT_FAULTY = 17


def _slug(text, limit=40):
    return re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")[:limit] or "unknown"


_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)*(?:e[-+]?\d+)?%?", re.I)


def _gate_slug(text):
    """A reject reason as a slug without numbers: "close 0.00085 rsi 55.7 st bearish" ->
    "close_rsi_st_bearish". Prices and indicator values never become part of an outcome."""
    return _slug(_NUMBER.sub(" ", text or ""))


def classify_outcome(stdout, exit_code, reject_gates=None):
    """The turn outcome of one pipeline run, from what it printed and how it exited.
    `reject_gates` are the canonical gate ids the run's record_pipeline_reject calls saw."""
    text = stdout or ""
    if "🚀 DEPLOYED" in text or "🧪 DRY RUN DEPLOY" in text:
        return "deployed"
    if "--from-signal record missing required fields" in text:
        return "abort:missing_field"
    if "not in a delivered" in text or "Aborting: --from-pool: no " in text:
        return "abort:not_delivered"
    if re.search(r"Aborting: --from-(signal|pool)\b", text):
        return "abort:parse"
    m = re.search(r"ENTRY (REFUSED|PENDING):\s*([^\n(;]*)", text)
    if m:
        reason = m.group(2).lower()
        # The executor's unsigned simulation failed or could not be read: a pool/RPC event,
        # not the wallet (dlmm_executor.js assertNativeReserve, 2026-12-05).
        if "entry simulation failed" in reason:
            return "executor:entry_refused:simulation_failed"
        if "simulation unmeasured" in reason:
            return "executor:entry_refused:simulation_unmeasured"
        if "would breach" in reason and "reserve" in reason:
            return "wallet:native_reserve"
        return f"executor:entry_{m.group(1).lower()}:{_slug(m.group(2))}"
    if re.search(r"native (SOL )?reserve", text, re.I):
        return "wallet:native_reserve"
    if "[SKIP] Wallet" in text or "Insufficient SOL balance" in text or "below 0.10 SOL minimum" in text:
        return "wallet:floor"
    if "Deployment failed:" in text:
        return "executor:deploy_failed"
    if exit_code not in (0, None):
        return f"executor:exit_{exit_code}"
    if reject_gates:
        return "gate:" + reject_gates[-1]
    for pattern in (r"REJECT(?:ED)?[:\s—-]+([^\n]+)", r"Aborting: ([^\n]+)", r"\[SKIP\] ([^\n]+)"):
        m = re.search(pattern, text)
        if m:
            return "gate:" + _gate_slug(m.group(1))
    if "failed conviction gates" in text:
        return "gate:conviction_floor"
    return "gate:unknown"


# Executor refusals that are neither the wallet nor the AI: the entry's own simulation.
SIMULATION_REFUSALS = ("executor:entry_refused:simulation_failed", "executor:entry_refused:simulation_unmeasured")


def is_wallet_fault(outcome):
    if outcome in SIMULATION_REFUSALS:
        return False
    return outcome.startswith("wallet:") or outcome.startswith("executor:entry_refused") \
        or outcome.startswith("executor:entry_pending")


def record_turn(profile_dir, session_id, mode, entry, outcome, duration_s, now=None):
    path = os.path.join(profile_dir, "memories", TURNS_FILE)
    row = {"ts": int(time.time() if now is None else now), "session_id": session_id, "mode": mode,
           "entry": entry, "outcome": outcome, "duration_s": round(float(duration_s), 1)}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    except OSError as e:
        print(f"Warning: AI turn not journaled: {e}")


class _Tee:
    def __init__(self, stream):
        self.stream, self.parts = stream, []

    def write(self, s):
        self.parts.append(s)
        return self.stream.write(s)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _arg(argv, flag):
    for i, a in enumerate(argv):
        if a == flag and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def run_recorded(main, argv, profile_dir, env=None):
    """Run the pipeline's main(); journal one turn when it is an agent pipeline call."""
    import sys
    env = os.environ if env is None else env
    session = env.get("DLMM_REPORT_SESSION", "").strip()
    entry = "from_pool" if "--from-pool" in argv else "from_signal" if "--from-signal" in argv else None
    if not session or not entry:
        return main()
    try:
        from dlmm_candidate_watch import reset_turn_reject_gates, turn_reject_gates
    except ImportError:  # labelling falls back to the stdout text
        reset_turn_reject_gates = turn_reject_gates = lambda: []
    reset_turn_reject_gates()
    tee = _Tee(sys.stdout)
    sys.stdout, started, code = tee, time.monotonic(), 0
    try:
        main()
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        raise
    except BaseException:
        code = 1
        raise
    finally:
        sys.stdout = tee.stream
        record_turn(profile_dir, session, _arg(argv, "--mode") or "unknown", entry,
                    classify_outcome("".join(tee.parts), code, turn_reject_gates()),
                    time.monotonic() - started)


def _rows(path):
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        pass
    return out


def _num(v):
    return type(v) in (int, float) and v == v


def verdict(memories_dir, now, judge_from=0):
    """The route verdict over the window [max(now - 6h, judge_from), now]."""
    start = max(now - WINDOW_S, judge_from or 0)
    sessions = {}
    for r in _rows(os.path.join(memories_dir, GUARD_FILE)):
        sid = r.get("session_id")
        if isinstance(sid, str) and sid and _num(r.get("ts")) and start <= r["ts"] <= now:
            sessions.setdefault(sid, [])
    for r in _rows(os.path.join(memories_dir, TURNS_FILE)):
        sid = r.get("session_id")
        if isinstance(sid, str) and sid and _num(r.get("ts")) and start <= r["ts"] <= now \
                and isinstance(r.get("outcome"), str):
            sessions.setdefault(sid, []).append(r)
    ai = wallet = 0
    for runs in sessions.values():
        if any(is_wallet_fault(r["outcome"]) for r in runs):
            wallet += 1
        elif not runs or any(r["outcome"].startswith("abort:")
                             or (_num(r.get("duration_s")) and r["duration_s"] > SLOW_RUN_S) for r in runs):
            ai += 1
    n = len(sessions)
    out = {"ts": int(now), "window_start": int(start), "turns": n, "ai_faults": ai, "wallet_faults": wallet,
           "ai_fault_rate": ai / n if n else None, "wallet_share": wallet / n if n else None,
           "wallet_refusal": False}
    if n < MIN_TURNS:
        out["state"] = "insufficient"
    elif wallet / n >= WALLET_SHARE:
        out.update(state="healthy", wallet_refusal=True)  # rerouting would meet the same refusal
    elif ai / n >= AI_FAULT_RATE:
        out["state"] = "faulty"
    else:
        out["state"] = "healthy"
    return out


def judge(profile_dir, now=None):
    """Probe entry point: compute, persist and return the verdict, honouring the 2h cool-off."""
    now = int(time.time() if now is None else now)
    memories = os.path.join(profile_dir, "memories")
    path = os.path.join(memories, VERDICT_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            prev = json.load(f)
        prev = prev if isinstance(prev, dict) else {}
    except (OSError, ValueError):
        prev = {}
    cooloff = prev.get("cooloff_until") if _num(prev.get("cooloff_until")) else None
    if cooloff and now < cooloff:
        out = dict(prev, ts=now)  # still inside the cool-off: the faulty verdict stands
    else:
        judge_from = prev.get("judge_from") if _num(prev.get("judge_from")) else 0
        if cooloff:
            judge_from = max(judge_from, cooloff)  # turns before the cool-off ended were judged already
        out = verdict(memories, now, judge_from)
        out["judge_from"] = judge_from
        if out["state"] == "faulty":
            out["cooloff_until"] = now + COOLOFF_S
    try:
        os.makedirs(memories, exist_ok=True)
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f)
        os.replace(tmp, path)
    except OSError:
        pass
    return out
