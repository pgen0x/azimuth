#!/usr/bin/env python3
import sys
import json
import uuid
import time
import subprocess
import urllib.request
import urllib.parse
import os
import re
import math
import shlex
from pathlib import Path
from dlmm_node_env import cap_node_heap

cap_node_heap(os.environ)  # node children get a bounded heap
from dlmm_pool_cash_gate import negative_pool_cash
from dlmm_signal_record import parse_signal_record, SignalRecordError, load_delivered_record
from local_indicators import check_local_indicators
from tz_util import local_time_str
from dlmm_card import md_table
from dlmm_monitor import position_live_onchain, load_soul_dlmm_params as load_exit_params
from dlmm_weights import ranking_weight_context
from dlmm_candidate_watch import record_pipeline_candidates, record_pipeline_reject, record_thin_liquidity_shadow
from dlmm_reentry_shadow import record_reentry_blocked
from dlmm_geometry_shadow import record_entry as record_geometry_shadow
from dlmm_bot_band import bots_penalty, audit_tag as bot_audit_tag
from dlmm_entry_fields import entry_fields, pair_volumes
from dlmm_fee_gate import pulse_fee_bar, fee_gate_tag, batch_fee_bar
from dlmm_downtrend_gate import h24_bar as downtrend_h24_bar, waiver_tag as downtrend_waiver_tag
from dlmm_downtrend_gate import h6_bar as downtrend_h6_bar, h6_waiver_tag as downtrend_h6_waiver_tag
import dlmm_relaxed_gates as relaxed_gates
import dlmm_exit_profile as exit_profile
from dlmm_reentry_tag import reentry_tag

CASH_POLICY = json.loads(Path(__file__).with_name('dlmm_cash_policy.json').read_text())
if (type(CASH_POLICY.get('version')) is not int or CASH_POLICY['version'] != 1
        or any(type(CASH_POLICY.get(key)) is not int or not 0 <= CASH_POLICY[key] <= 2**53-1
               for key in ('native_reserve_lamports', 'entry_rent_allowance_lamports', 'minimum_entry_lamports'))
        or CASH_POLICY['native_reserve_lamports'] <= 0 or CASH_POLICY['minimum_entry_lamports'] <= 0
        or sum(CASH_POLICY[key] for key in ('native_reserve_lamports', 'entry_rent_allowance_lamports',
                                          'minimum_entry_lamports')) > 2**53-1):
    raise ValueError('Invalid native cash policy')

def render_deploy_card(status_label, ts_str, verified, winner, position_address, strategy, deploy_sol,
                       active_bin, bins_below, bins_above, active_price, timeframe, tx_hash):
    """Deploy card: marker line, header lines, a valid GFM table, then the TX link.

    The first line starts with the exact marker (`🚀 DEPLOYED` / `🧪 DRY RUN DEPLOY`):
    internal/deploy and the agent prompt key on it. Telegram renders the table only
    when every row sits inside it with leading and trailing pipes."""
    head = [f"{status_label} — {ts_str}"]
    if not verified:
        head.append("⚠️ UNVERIFIED — not found via on-chain query after 3 retries")
    head.append(f"{' '.join(str(winner['name']).splitlines())} {position_address}")
    rows = [
        ("Pool", winner["pool"]),
        ("Strategy", strategy),
        ("Position Size", f"{float(deploy_sol):.4f} SOL"),
        ("Entry Bin", active_bin),
        ("Bins Below", bins_below),
        ("Bins Above", bins_above),
        ("Entry Price", f"{active_price:.8f}"),
        (f"Fee/TVL ({timeframe})", f"{winner['fee_tvl_ratio']:.2f}%"),
        ("TVL", f"${winner['tvl']:,.0f}"),
        ("Volatility", f"{winner['volatility']:.2f}"),
        ("Organic Score", f"{winner['organic_score']:.1f}"),
        ("Mcap", f"${winner['mcap']:,.0f}"),
        ("Holders", f"{winner['holders']:,}"),
    ]
    return "\n".join(head + [""] + md_table(rows) + ["", f"TX: https://solscan.io/tx/{tx_hash}"]) + "\n"


def emit_execution_receipt(report, position, signature, dry_run, verified):
    """Optional Hermes proof marker; failure must never turn a landed tx into a retry."""
    nonce = os.environ.get("DLMM_REPORT_NONCE", "")
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return
    try:
        print("DLMM_EXECUTION_RECEIPT=" + json.dumps({
            "nonce": nonce, "session_id": os.environ.get("DLMM_REPORT_SESSION", ""),
            "position": position, "signature": signature, "dry_run": bool(dry_run),
            "execution_verified": bool(verified and not dry_run), "report": report,
        }, ensure_ascii=False))
    except Exception:
        print("Warning: execution receipt unavailable; inspect transaction evidence.", file=sys.stderr)


# Configuration
MIN_TVL_USD = 10000
MIN_FEE_TVL_24H = 1.0
MIN_ORGANIC_SCORE = 60
MIN_MCAP_USD = 150000
MIN_HOLDERS = 100
DEFAULT_DEPLOY_SOL = 0.5

# Mode defaults (overridden by SOUL.md per-mode blocks)
# MIN_HOLDERS recalibrated 2026-07-15 from the 14d close journal: big losers
# entered at median ~7.8k holders vs winners ~13.6k; casual >=10k and multiday
# >=5k each flipped their mode's journal PnL positive. Keep in sync with
# internal/meteora/screen.go (daemon-side prefilter) and SOUL.md section 9.
MODE_DEFAULTS = {
    "casual": {
        "MIN_TVL_USD": 5000.0,
        "MIN_FEE_TVL_24H": 0.3,
        "MIN_MCAP_USD": 250000.0,
        "MIN_HOLDERS": 10000,
        "TIMEFRAME": "30m",
        "MAX_POSITIONS": 2,
    },
    "multiday": {
        "MIN_TVL_USD": 50000.0,
        "MIN_FEE_TVL_24H": 1.0,
        "MIN_MCAP_USD": 1000000.0,
        "MIN_HOLDERS": 5000,
        "TIMEFRAME": "24h",
        "MAX_POSITIONS": 2,
    },
    # Fee-capture mode: small high-base-fee (1%+) pools with fast TVL turnover.
    # Signals come from the Go daemon's turnover screen (internal/meteora/screen.go);
    # the 30m-window fee_tvl_ratio floor 0.15 ~= 7.2%/day pace.
    "turnover": {
        # 2026-07-28: kept in sync with internal/meteora/screen.go Turnover —
        # TVL floor 10k and mcap floor 150k, matching the pulse band.
        "MIN_TVL_USD": 10000.0,
        "MIN_FEE_TVL_24H": 0.15,
        "MIN_MCAP_USD": 150000.0,
        "MIN_HOLDERS": 500,
        "TIMEFRAME": "30m",
        "MAX_POSITIONS": 2,
    },
    # Mirrors the daemon's pulse screen (internal/meteora/screen.go
    # Pulse). Same TVL/mcap/holder band as turnover, but sampled through a
    # 5m trending window instead of a 30m fee-sorted one, so it surfaces pools
    # turnover never sees. Its fee bar is fee/ACTIVE-tvl >= PULSE_MIN_FEE_ACTIVE_TVL
    # (default 0.025 since 2026-11-30, was 0.05) for that 5m window; MIN_FEE_TVL_24H
    # carries the same number (dlmm_fee_gate.pulse_fee_bar, same parse as the Go
    # config) so the printed header and the 5m entry of TIMEFRAME_SCREENING_SCALES agree.
    # Signals arrive via --from-batch, which skips discovery/screen entirely —
    # these values only drive the header, the timeframe and the slot budget.
    "pulse": {
        "MIN_TVL_USD": 10000.0,
        "MIN_FEE_TVL_24H": pulse_fee_bar(),
        "MIN_MCAP_USD": 150000.0,
        "MIN_HOLDERS": 500,
        "TIMEFRAME": "5m",
        "MAX_POSITIONS": 4,
    },
}

# Deployable bid-side depth, in bins below the active bin. Narrowed 40-100 ->
# 35-53 on 2026-08-14. The old ceiling was not a ceiling: all 23
# deploys in the preceding 48h printed "Bins Below | 100", i.e. every single one
# clamped. At bin step 100 that is 63% of downside covered, and bid-ask weights
# liquidity toward the FAR end of the ladder — so the majority of each ticket sat
# 30-60% below spot, in bins the market never reached.
#
# Three measured consequences, all of which the narrower band attacks:
#   1. Fee share is our liquidity in the ACTIVE bin over the pool's. Spread over
#      100 bins only a handful ever earn — this book was never short of
#      funds, only of concentration.
#   2. The 5m OOR fuse is the churn engine, and a 63% range disarms it — the
#      18-24%/h dumps observed on 2026-08-13/14 never left the range, so no rule
#      could speak until the downtrend floor. This book held MARIO64 170m to
#      -5.21%, cc 56.7m to -4.57% and OnlyMarms 93.3m to -2.80%, where an exit
#      inside the first 6-16 minutes was near flat.
#   3. Fewer bins span fewer 70-bin bin arrays, so fewer candidates are refused
#      on bin-array rent (~0.071 SOL/array, non-refundable) — 12 such rejections
#      in the 24h to 2026-08-14.
#
# This is the Robinhood ladder verdict applied to Solana: 104 rung closes, zero
# fee-positive, on-chain fee meter showing the rung nearest spot earning while
# outer rungs read exactly 0. Concentration is the fix on both venues.
MIN_BINS_BELOW = 35
MAX_BINS_BELOW = 53

# Pre-deploy depth gate: refuse entry if SOL->base impact at our size exceeds this,
# since a thin pool means the eventual exit swap would strand the token. Matches executor default.
MAX_PRICE_IMPACT_PCT = 5.0

SOL_MINT = "So11111111111111111111111111111111111111112"

# Resolved from this file's own location (<profile>/skills/solana-dlmm/scripts/) so the
# script works whether it's a copy or a symlink into a Hermes profile — no install-time
# path rewrite needed.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(SCRIPT_DIR)))
from dlmm_redis_env import ensure_redis_auth  # noqa: E402
ensure_redis_auth(PROFILE_DIR)  # redis-cli children authenticate even outside the monitor loop
EXECUTOR_PATH = os.path.join(SCRIPT_DIR, "dlmm_executor.js")

def load_soul_dlmm_params(mode="multiday"):
    mode_def = MODE_DEFAULTS.get(mode, MODE_DEFAULTS["multiday"])
    params = {
        "MIN_TVL_USD": mode_def["MIN_TVL_USD"],
        "MIN_FEE_TVL_24H": mode_def["MIN_FEE_TVL_24H"],
        "MIN_ORGANIC_SCORE": float(MIN_ORGANIC_SCORE),
        "MIN_MCAP_USD": mode_def["MIN_MCAP_USD"],
        "MIN_HOLDERS": mode_def["MIN_HOLDERS"],
        "TIMEFRAME": mode_def["TIMEFRAME"],
        "MAX_POSITIONS": mode_def["MAX_POSITIONS"],
        "STRATEGY": "stage_aware",
        "INDICATORS_ENABLED": False,
        "INDICATORS_PRESET": "supertrend_or_rsi",
        "SLIPPAGE_BPS": 1000,
        "MODE": mode,
    }
    
    soul_path = os.path.join(PROFILE_DIR, "SOUL.md")
    if not os.path.exists(soul_path):
        return params
        
    try:
        with open(soul_path, "r", encoding="utf-8") as f:
            content = f.read()
            
        lines = content.splitlines()
        sec9_lines = []
        in_section = False
        for line in lines:
            if line.strip().startswith("## 9."):
                in_section = True
                continue
            elif in_section and line.strip().startswith("## "):
                break
            if in_section:
                sec9_lines.append(line.strip())
                
        mode_prefix = mode.capitalize()  # "Casual" or "Multiday"
        for line in sec9_lines:
            if not line.startswith("*"):
                continue
            if ":" not in line:
                continue
            parts = line.split(":", 1)
            name = parts[0].replace("*", "").strip()
            value_part = parts[1].strip()

            # Mode-specific numeric params (e.g. "Casual Min TVL", "Multiday Min Mcap")
            if name.startswith(mode_prefix):
                num_match = re.search(r'(-?\d[\d,.]*)', value_part)
                if not num_match:
                    continue
                val_str = num_match.group(1).replace(",", "")
                try:
                    val = float(val_str)
                except ValueError:
                    continue
                if "Min TVL" in name:
                    params["MIN_TVL_USD"] = val
                elif "Min Fee" in name:
                    params["MIN_FEE_TVL_24H"] = val
                elif "Min Mcap" in name or "Min Market Cap" in name:
                    params["MIN_MCAP_USD"] = val
                elif "Min Holders" in name:
                    params["MIN_HOLDERS"] = int(val)
                elif "Max Positions" in name:
                    params["MAX_POSITIONS"] = int(val)
                continue

            # Shared string/boolean params (no mode prefix)
            if "Timeframe" in name and not any(name.startswith(p) for p in ("Casual", "Multiday")):
                continue  # ignore legacy shared timeframe — mode drives it
            elif "Strategy" in name and not any(name.startswith(p) for p in ("Casual", "Multiday")):
                token = re.split(r'[\s(]', value_part)[0].strip().lower()
                params["STRATEGY"] = token
                continue
            elif "Indicators Enabled" in name:
                params["INDICATORS_ENABLED"] = "true" in value_part.lower()
                continue
            elif "Indicators Preset" in name:
                token = re.split(r'[\s(]', value_part)[0].strip()
                params["INDICATORS_PRESET"] = token
                continue

            num_match = re.search(r'(-?\d[\d,.]*)', value_part)
            if not num_match:
                continue
            val_str = num_match.group(1).replace(",", "")
            try:
                val = float(val_str)
            except ValueError:
                continue

            if "Minimum Base Organic Score" in name:
                params["MIN_ORGANIC_SCORE"] = val
            elif "Slippage" in name:
                params["SLIPPAGE_BPS"] = int(val)
    except Exception as e:
        print(f"Error parsing SOUL.md parameters: {e}")
        
    return params

def run_command(cmd, timeout=120):
    try:
        res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return res.stdout.strip(), res.stderr.strip(), res.returncode
    except Exception as e:
        return "", str(e), -1

def run_command_json(cmd):
    out, err, code = run_command(cmd)
    if code != 0 or not out:
        return None, err or "No output from command execution"
    try:
        json_line = None
        for line in reversed(out.split('\n')):
            stripped = line.strip()
            if (stripped.startswith('{') and stripped.endswith('}')) or (stripped.startswith('[') and stripped.endswith(']')):
                json_line = stripped
                break
        if not json_line:
            return None, f"No JSON object or array found in output. Raw: {out}"
        return json.loads(json_line), None
    except Exception as e:
        return None, f"JSON parse error: {e}. Raw: {out}"


def ai_pick_context(mode):
    """Read advisory ranking context locally; live entry gates still run at deploy."""
    def redis_json(*args):
        data, error = run_command_json(shlex.join(["redis-cli", "-e", "--json", *args]))
        if error or not isinstance(data, list):
            raise ValueError("Redis context unavailable")
        return data

    addresses = redis_json("SMEMBERS", "sol:dlmm:active_positions")
    # ponytail: context is capped at 64 positions; paginate if portfolios outgrow it.
    if len(addresses) > 64 or any(not isinstance(a, str) or not re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", a) for a in addresses):
        raise ValueError("Invalid active position context")
    values = redis_json("MGET", "sol:dlmm:signal_weights",
                        *("sol:dlmm:position:" + a for a in addresses))
    if len(values) != len(addresses) + 1:
        raise ValueError("Incomplete Redis context")
    weights = None
    if values[0] is not None:
        try:
            stored = json.loads(values[0])
            if isinstance(stored, dict):
                weights = ranking_weight_context(stored, mode)
        except (ValueError, TypeError):
            pass
    positions = []
    complete = True
    for value in values[1:]:
        try:
            record = json.loads(value)
            if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in ("pool", "mode")):
                raise ValueError("Missing position metadata")
            positions.append({k: record[k] for k in ("pool", "mode")})
        except (ValueError, TypeError):
            complete = False
    return dict(observed_at=int(time.time()), time=local_time_str(), mode=mode,
                open_mode_positions=sum(p["mode"] == mode for p in positions) if complete else None,
                positions=positions, positions_complete=complete, signal_weights=weights,
                basis="Redis ranking context only; pipeline rechecks live entry gates")

def get_wallet_sol_balance():
    # NOTE: this used to short-circuit to a hardcoded 10.0 under DRY_RUN, which made
    # every dry-run soak log fictional ticket sizes ((10.0-0.2)*0.45 = 4.41 SOL) and
    # hid the fact that the real wallet funds roughly a tenth of that. Reading the
    # balance is a read-only RPC call and spends nothing, so dry runs read it too and
    # the soak reports the sizes a live run would actually deploy. The fallbacks below
    # still return 10.0 so offline local testing keeps working.
    try:
        data, err = run_command_json(f"node {EXECUTOR_PATH} spl-balance SOL")
        if data and "balance" in data:
            return float(data.get("balance", 0.0))
    except Exception as e:
        print(f"Warning: Error fetching SOL balance via executor: {e}")
        
    try:
        out, _, _ = run_command("solana balance")
        if out:
            return float(out.split()[0])
    except:
        pass
    return 10.0 # Fallback for local testing

def get_open_positions():
    # Primary: Meteora Portfolio API (handles wide-range positions SDK misses)
    try:
        env_path = os.path.join(PROFILE_DIR, ".env")
        wallet = None
        with open(env_path) as f:
            for line in f:
                if line.startswith("SOLANA_PUBLIC_KEY="):
                    wallet = line.split("=", 1)[1].strip().strip('"\'')
                    break
        if wallet:
            url = f"https://dlmm.datapi.meteora.ag/portfolio/open?user={wallet}"
            req = urllib.request.Request(url, headers={"User-Agent": "dlmm-lp/1.0"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
            positions = []
            for pool_data in (data.get("pools") or []):
                pool_addr = pool_data.get("poolAddress")
                for pos_addr in (pool_data.get("listPositions") or []):
                    positions.append({"position": pos_addr, "pool": pool_addr})
            # Enrich with Redis metadata (base_mint etc)
            for pos in positions:
                meta_raw, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{pos['position']}\"")
                if meta_raw and meta_raw != "(nil)":
                    try:
                        meta = json.loads(meta_raw)
                        pos.update({k: meta[k] for k in ("base_mint", "base_symbol", "pair") if k in meta})
                    except Exception:
                        pass
            if positions:
                return positions
    except Exception as e:
        print(f"Warning: Portfolio API failed in get_open_positions: {e}")
    # Fallback: SDK
    data, err = run_command_json(f"node {EXECUTOR_PATH} positions")
    return data if isinstance(data, list) else []

def fetch_top_pools(timeframe="24h", page_size=50):
    url = f"https://pool-discovery-api.datapi.meteora.ag/pools?page_size={page_size}&timeframe={timeframe}&category=trending"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
            return data.get("data", [])
    except Exception as e:
        print(f"Error fetching pools: {e}")
        return []

# local indicators are imported and check_local_indicators is used directly below.

def check_smart_wallets_on_pool(pool_address):
    path = os.path.join(PROFILE_DIR, "smart_wallets.json")
    if not os.path.exists(path):
        return 0
    try:
        with open(path, "r") as f:
            data = json.load(f)
        wallets = data.get("wallets", [])
        present_count = 0
        # Check top 3 wallets for performance reasons
        for w in wallets[:3]:
            addr = w.get("address")
            if not addr:
                continue
            out, err, code = run_command(f"node {EXECUTOR_PATH} positions {addr}")
            if code == 0 and out:
                pos_list = json.loads(out)
                for pos in pos_list:
                    if pos.get("pool") == pool_address:
                        present_count += 1
                        break
        if present_count > 0:
            print(f"👥 Smart Wallets: found {present_count} tracked wallet(s) active in pool {pool_address[:8]}")
        return present_count
    except Exception as e:
        print(f"Warning: Failed to check smart wallets: {e}")
        return 0


def get_current_active_positions_count():
    out, _, _ = run_command("redis-cli scard sol:dlmm:active_positions")
    try:
        return int(out) if out else 0
    except:
        return 0

def active_positions_for_mode(mode):
    """Active-set members tagged with the given mode. Untagged positions count as multiday."""
    out, _, _ = run_command("redis-cli smembers sol:dlmm:active_positions")
    if not out or out == "(empty set)":
        return []
    addresses = [a.strip() for a in out.strip().split('\n') if a.strip()]
    members = []
    for addr in addresses:
        data_out, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{addr}\"")
        if data_out and data_out != "(nil)":
            try:
                d = json.loads(data_out)
                pos_mode = d.get("mode", "multiday")
                if pos_mode == mode:
                    members.append(addr)
            except Exception:
                pass
        else:
            # No Redis metadata — treat as multiday (legacy positions)
            if mode == "multiday":
                members.append(addr)
    return members


def get_active_positions_count_for_mode(mode):
    """Count only positions tagged with the given mode. Untagged positions count as multiday."""
    return len(active_positions_for_mode(mode))


RECONCILE_UNKNOWN_FILE = "dlmm_reconcile_unknown.json"
RECONCILE_PRUNED_FILE = "dlmm_reconcile_pruned.jsonl"
UNKNOWN_PRUNE_AFTER_S = 24 * 3600   # RPC "unknown" + absent from the portfolio API this long
UNKNOWN_PRUNE_MIN_CHECKS = 3        # ... over at least this many reconcile runs
UNKNOWN_MAX_GAP_S = 6 * 3600        # a longer gap between observations restarts the clock


def _read_unknown_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_unknown_state(path, state):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[reconcile] Warning: unknown-state not saved: {e}")


def unknown_absence_verdict(state, addr, now, rpc_live):
    """Update one position's unknown-absence record; True means prune.

    Called only for positions the portfolio API omits and that are >= 2h old. rpc_live is
    position_live_onchain's answer: False is proved absence (the caller prunes at once), True
    proves it is live (record dropped), None is unknown. Only an UNBROKEN run of unknowns, at
    least UNKNOWN_PRUNE_MIN_CHECKS observations no more than UNKNOWN_MAX_GAP_S apart spanning
    UNKNOWN_PRUNE_AFTER_S, prunes: a position that RPC cannot read for a day and that the
    portfolio API never lists is a phantom holding a slot (audit row 9), not a live position."""
    if rpc_live is not None:
        state.pop(addr, None)
        return False
    rec = state.get(addr)
    if (not isinstance(rec, dict) or not all(isinstance(rec.get(k), (int, float)) for k in ("first", "last", "checks"))
            or now - rec["last"] > UNKNOWN_MAX_GAP_S or now < rec["last"]):
        rec = {"first": now, "last": now, "checks": 0}
    rec["last"] = now
    rec["checks"] += 1
    state[addr] = rec
    return now - rec["first"] >= UNKNOWN_PRUNE_AFTER_S and rec["checks"] >= UNKNOWN_PRUNE_MIN_CHECKS


def reconcile_redis_vs_meteora():
    """Prune only after RPC proves absence; API omissions are merely candidates.

    Also prunes a position RPC has reported "unknown" for an unbroken day while the portfolio
    API never listed it (unknown_absence_verdict), logged and journaled to
    memories/dlmm_reconcile_pruned.jsonl. Returns the portfolio API's open-position set, or
    None when it could not be read."""
    try:
        env_path = os.path.join(PROFILE_DIR, ".env")
        wallet = None
        with open(env_path) as f:
            for line in f:
                if line.startswith("SOLANA_PUBLIC_KEY="):
                    wallet = line.split("=", 1)[1].strip().strip('"\'')
                    break
        if not wallet:
            return
        url = f"https://dlmm.datapi.meteora.ag/portfolio/open?user={wallet}"
        req = urllib.request.Request(url, headers={"User-Agent": "dlmm-lp/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())
        on_chain = set()
        for pool_data in (data.get("pools") or []):
            for pos_addr in (pool_data.get("listPositions") or []):
                on_chain.add(pos_addr)

        out, _, _ = run_command("redis-cli smembers sol:dlmm:active_positions")
        active_set = set(a.strip() for a in out.strip().split('\n') if a.strip()) if out and out != "(empty set)" else set()
        now = int(time.time())
        rpc_answer = {}
        def live(addr):
            if addr not in rpc_answer:
                rpc_answer[addr] = position_live_onchain(addr)
            return rpc_answer[addr]
        def confirmed_absent(addr):
            return live(addr) is False
        unknown_path = os.path.join(PROFILE_DIR, "memories", RECONCILE_UNKNOWN_FILE)
        unknown = _read_unknown_state(unknown_path)
        before_unknown = json.dumps(unknown, sort_keys=True)
        # A position the API lists, or that left the active set, has no unknown-absence record.
        for addr in list(unknown):
            if addr in on_chain or addr not in active_set:
                unknown.pop(addr, None)

        # Remove from active set any position not on-chain (with grace period)
        for addr in active_set - on_chain:
            meta_raw, _, _ = run_command(f"redis-cli get \"sol:dlmm:position:{addr}\"")
            deployed_at = 0
            if meta_raw and meta_raw != "(nil)":
                try:
                    deployed_at = json.loads(meta_raw).get("deployed_at", 0)
                except Exception:
                    pass
            if now - deployed_at < 7200:
                print(f"[reconcile] {addr[:20]}... not on-chain but deployed <2h ago — skipping")
                continue
            if not confirmed_absent(addr):
                if not unknown_absence_verdict(unknown, addr, now, live(addr)):
                    print(f"[reconcile] Retaining {addr[:20]}: RPC has not confirmed absence")
                    continue
                rec = unknown.pop(addr)
                hours = (now - rec["first"]) / 3600
                print(f"[reconcile] Pruning {addr[:20]}...: RPC unknown and absent from the portfolio API "
                      f"for {hours:.1f}h ({rec['checks']} checks)")
                try:
                    with open(os.path.join(PROFILE_DIR, "memories", RECONCILE_PRUNED_FILE), "a", encoding="utf-8") as f:
                        f.write(json.dumps({"ts": now, "position": addr, "reason": "rpc_unknown_api_absent",
                                            "first_unknown": rec["first"], "checks": rec["checks"]}) + "\n")
                except OSError as e:
                    print(f"[reconcile] Warning: prune not journaled: {e}")
            else:
                unknown.pop(addr, None)
                print(f"[reconcile] Removing RPC-confirmed absent position: {addr[:20]}...")
            run_command(f"redis-cli srem sol:dlmm:active_positions \"{addr}\"")
            for suffix in ("", ":oor_since", ":indicator_blocked_since", ":ai_hold_until"):
                run_command(f"redis-cli del \"sol:dlmm:position:{addr}{suffix}\"")

        # Clean orphan base/meta keys not in active set and not on-chain
        meta_suffixes = (":oor_since", ":indicator_blocked_since", ":ai_hold_until")
        keys_out, _, _ = run_command("redis-cli keys \"sol:dlmm:position:*\"")
        if keys_out and keys_out.strip() and keys_out.strip() != "(empty array)":
            for key in keys_out.strip().split('\n'):
                key = key.strip()
                if not key:
                    continue
                # Hold counters are audit history, not position metadata. Their
                # own seven-day TTL also keeps them alive through close logging.
                if key.endswith(":ai_hold_count"):
                    continue
                addr = key.replace("sol:dlmm:position:", "")
                if any(addr.endswith(s) for s in meta_suffixes):
                    base_addr = addr.rsplit(":", 1)[0]
                    if base_addr not in on_chain and base_addr not in active_set and confirmed_absent(base_addr):
                        run_command(f"redis-cli del \"{key}\"")
                else:
                    if addr not in on_chain and addr not in active_set:
                        deployed_at = 0
                        meta_raw, _, _ = run_command(f"redis-cli get \"{key}\"")
                        if meta_raw and meta_raw != "(nil)":
                            try:
                                deployed_at = json.loads(meta_raw).get("deployed_at", 0)
                            except Exception:
                                pass
                        if now - deployed_at >= 7200 and confirmed_absent(addr):
                            run_command(f"redis-cli del \"{key}\"")
        if json.dumps(unknown, sort_keys=True) != before_unknown:
            _write_unknown_state(unknown_path, unknown)
        return on_chain
    except Exception as e:
        print(f"[reconcile] Warning: {e}")
        return None


def record_deploy_verification(profile, position, mode, verified):
    """Append the on-chain existence verdict for one submitted deploy to
    memories/dlmm_deploy_verifications.jsonl, so the dashboard can split deploys
    into verified / unverified on both entry routes (the report guard only sees
    the AI route). Best effort: telemetry must never change a deploy."""
    try:
        if not isinstance(position, str) or not position:
            return False
        row = dict(ts=time.time(), position=position, mode=mode, verified=bool(verified))
        with open(os.path.join(profile, "memories", "dlmm_deploy_verifications.jsonl"), "a") as f:
            f.write(json.dumps(row) + "\n")
        return True
    except Exception:
        return False


MAX_TICKET_SOL_DEFAULT = 5.0


def _ticket_cap_value(value):
    """A usable ticket ceiling (finite, > 0) as a float, else None."""
    if isinstance(value, str):
        try:
            value = float(value) if value.strip() else None
        except ValueError:
            return None
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def candidate_max_ticket_sol(records):
    """The daemon's ticket ceiling shipped on candidates (`max_ticket_sol`), else None.

    `records` is one candidate dict (--from-signal / --from-pool) or a list of them
    (--from-batch). The daemon puts the same value on every candidate; the lowest
    valid one wins anyway, so a mixed payload can only tighten the cap.
    """
    rows = [records] if isinstance(records, dict) else records if isinstance(records, list) else []
    values = [_ticket_cap_value(r.get("max_ticket_sol")) for r in rows
              if isinstance(r, dict) and type(r.get("max_ticket_sol")) in (int, float)]
    values = [v for v in values if v is not None]
    return min(values) if values else None


def resolve_ticket_cap(records=None, env=None):
    """Per-entry ticket ceiling (SOL) and where it came from: candidate | env | default.

    The lowest of the known values: the daemon's `max_ticket_sol` on the candidate
    and this process's PULSE_MAX_TICKET_SOL. The AI route runs the pipeline under
    the Hermes profile's environment, which need not carry the daemon's cap, so the
    candidate field is what keeps the operator's cap on that route; it can only
    lower the ceiling, never raise it. Neither known (unset, malformed, non-finite
    or <= 0) keeps the historical 5.0. Never below the cash-policy minimum, so the
    cap cannot turn an entry into a skip. It caps every Solana entry ticket,
    whatever the mode: a ceiling that let another mode size past it would defeat it.
    """
    env = os.environ if env is None else env
    known = [(v, src) for v, src in ((candidate_max_ticket_sol(records), "candidate"),
                                     (_ticket_cap_value(env.get("PULSE_MAX_TICKET_SOL")), "env"))
             if v is not None]
    value, source = min(known, key=lambda k: k[0]) if known else (MAX_TICKET_SOL_DEFAULT, "default")
    return max(value, CASH_POLICY['minimum_entry_lamports'] / 1e9), source


def max_ticket_sol():
    """The ticket ceiling from PULSE_MAX_TICKET_SOL alone (no candidate)."""
    return resolve_ticket_cap()[0]


def record_signalled_reject(profile_dir, cli, mode, gate, candidate=None, extra=None):
    """record_pipeline_reject for a drop outside the per-candidate loop: the picked winner, or
    (with no candidate given) the one signalled record of a --from-pool / --from-signal run. A
    --from-batch run without a winner is skipped: its candidates are recorded where each is
    dropped. Logging only: it never changes the decision that follows."""
    if candidate is None:
        records = cli_signal_records(cli) if cli is not None else None
        candidate = records if isinstance(records, dict) else None
    if not isinstance(candidate, dict):
        return False
    return record_pipeline_reject(profile_dir, mode, gate, candidate.get("pool"), candidate.get("base_mint"),
                                  candidate.get("sol_is_x"), candidate.get("name"), extra=extra)


def cli_signal_records(cli):
    """The candidate record(s) an entry run was handed: --from-signal (also what
    --from-pool resolves to) or --from-batch. None when absent or unparseable."""
    raw = cli.from_signal or cli.from_batch
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def compute_deploy_amount(wallet_sol, ceil=None):
    reserve = CASH_POLICY['native_reserve_lamports']/1e9
    minimum = CASH_POLICY['minimum_entry_lamports']/1e9
    # Configured transaction allowance covers typical position/ATA rent.
    # The executor verifies the exact post-transaction reserve before signing.
    if wallet_sol < sum(CASH_POLICY[key] for key in ('native_reserve_lamports',
                           'entry_rent_allowance_lamports', 'minimum_entry_lamports'))/1e9:
        return 0.0
    pct = 0.45
    floor = 0.3
    # The ceiling is applied here, on the base ticket, so the cash check and the
    # price-impact gate already see the capped size; later steps only shrink it.
    ceil = max_ticket_sol() if ceil is None else ceil
    deployable = max(0.0, wallet_sol - reserve)
    dynamic = deployable * pct
    if dynamic < floor:
        return minimum  # Small wallets keep a minimum-sized ticket, preserving room for other positions.
    result = min(ceil, dynamic)
    return round(result, 2)


def _prune_one_blocklist(pattern, cap, label):
    """Evict the oldest entries of one blocklist until at most `cap` remain.

    Age is read off the remaining TTL — lowest remaining = written longest ago —
    because Redis stores no write time and adding one would not survive the
    keys already in flight. Best-effort throughout: an unreadable TTL sorts as
    "youngest" so a transient redis-cli failure can never evict a fresh ban,
    and any exception leaves the blocklist exactly as it was. Over-blocking
    costs throughput; under-blocking costs one ticket. Neither is worth
    breaking a deploy cycle over."""
    try:
        out, _, code = run_command(f"redis-cli --scan --pattern \"{pattern}\"")
        if code != 0:
            return
        keys = [k.strip() for k in out.splitlines() if k.strip()]
        if len(keys) <= cap:
            return
        aged = []
        for k in keys:
            ttl_raw, _, _ = run_command(f"redis-cli ttl \"{k}\"")
            try:
                ttl = int((ttl_raw or "").strip())
            except ValueError:
                ttl = 1 << 30  # unreadable = treat as freshest, never evict
            # A persistent key (ttl -1) predates the TTL migration entirely and
            # is the stalest thing in the set — evict it first, not last.
            aged.append((ttl if ttl >= 0 else -1, k))
        aged.sort()
        for _, k in aged[:len(aged) - cap]:
            run_command(f"redis-cli del \"{k}\"")
        print(f"🧹 {label} blocklist over cap ({len(keys)} > {cap}) — evicted "
              f"{len(keys) - cap} oldest entries")
    except Exception as exc:
        print(f"[prune] Warning: {label} blocklist not pruned ({exc})")


def prune_blocklists():
    """Keep the rug blocklists inside their cardinality caps.

    The TTLs added 2026-08-07/08-12 bound each entry's AGE. They do not bound
    the SET SIZE, and size is what decides how much of the venue we can still
    trade: at the observed write rate the dev set converges on ~30 wallets, and
    a launchpad-scale deployer signs a large slice of the book. Run once per
    deploy cycle, before any candidate is screened against these keys."""
    _prune_one_blocklist("sol:dlmm:blocklist:dev:*", DEV_BLOCKLIST_MAX, "dev")
    _prune_one_blocklist("sol:dlmm:blocklist:mint:*", MINT_BLACKLIST_MAX, "mint")


def check_bin_coverage(pool, bins_below, bins_above):
    """Read-only: would deploying [active-bins_below, active+bins_above] need NEW
    Meteora bin-array init (~0.071 SOL each, non-refundable)? Returns the executor
    check-bins dict, or None if the check can't run. Callers FAIL OPEN on None — a
    transient RPC error must never drop a good pool; the executor's deploy-time guard
    is the final backstop. Spends nothing."""
    try:
        data, _ = run_command_json(f"node {EXECUTOR_PATH} check-bins {pool} {bins_below} {bins_above}")
        if data and data.get("success"):
            return data
        return None
    except Exception:
        return None


def search_assets_by_symbol(symbol):
    if not symbol:
        return []
    url = f"https://datapi.jup.ag/v1/assets/search?query={urllib.parse.quote(symbol)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            return data if isinstance(data, list) else [data]
    except Exception as e:
        print(f"Error searching Jupiter assets for symbol {symbol}: {e}")
        return []

def find_rival_pool(mint):
    if not mint:
        return None
    url = f"https://dlmm.datapi.meteora.ag/pools?query={urllib.parse.quote(mint)}&sort_by=tvl:desc&filter_by=tvl%3E5000"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
            pools = data.get("data", [])
            for p in pools:
                if p.get("token_x", {}).get("address") == mint or p.get("token_y", {}).get("address") == mint:
                    return p
    except Exception as e:
        print(f"Error finding rival pool for mint {mint}: {e}")
    return None

def check_pvp_conflict(base_symbol, base_mint):
    if not base_symbol or not base_mint:
        return False
    assets = search_assets_by_symbol(base_symbol)
    norm_symbol = base_symbol.strip().upper()
    
    # Filter for assets with same symbol but different mint
    rivals = []
    for asset in assets:
        asset_symbol = asset.get("symbol", "").strip().upper()
        if asset_symbol.startswith("$"):
            asset_symbol = asset_symbol[1:]
        clean_base = norm_symbol
        if clean_base.startswith("$"):
            clean_base = clean_base[1:]
            
        if asset_symbol == clean_base and asset.get("id") != base_mint:
            rivals.append(asset)
            
    # Check each rival
    for rival in rivals[:2]:
        holders = int(rival.get("holderCount", 0) or 0)
        if holders < 500:
            continue
        rival_mint = rival.get("id")
        rival_pool = find_rival_pool(rival_mint)
        if rival_pool:
            print(f"⚠️ PvP conflict detected: symbol {base_symbol} has active rival token {rival_mint} with {holders} holders and active DLMM pool")
            return True
            
    return False

def get_price_impact_sol_to_token(base_mint, sol_amount):
    """Jupiter quote SOL->base for sol_amount SOL; returns price impact percent, or None.
    Proxy for pool depth at our position size: high impact => thin pool => costly/stranded exit.
    Same Jupiter host the executor uses (api.jup.ag/swap/v1/quote)."""
    if not base_mint or os.environ.get("DRY_RUN") == "true":
        return None
    try:
        amount_raw = int(sol_amount * 1e9)  # SOL = 9 decimals
        url = (f"https://api.jup.ag/swap/v1/quote?inputMint={SOL_MINT}"
               f"&outputMint={urllib.parse.quote(base_mint)}&amount={amount_raw}&slippageBps=1000")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        pi = data.get("priceImpactPct")
        if pi is None or not data.get("outAmount"):
            return None
        return float(pi) * 100
    except Exception as e:
        print(f"Warning: price impact fetch failed for {base_mint[:8]}: {e}")
        return None

def fetch_live_fee_tvl(pool_address, timeframe="24h"):
    """Re-read the scanner's pool and timeframe; incomparable data is unavailable."""
    if not pool_address:
        return None
    query = urllib.parse.urlencode({"page_size": 1, "timeframe": timeframe,
                                    "filter_by": "pool_address=" + pool_address})
    url = "https://pool-discovery-api.datapi.meteora.ag/pools?" + query
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        pool = next((p for p in data.get("data", []) if p.get("pool_address") == pool_address), None)
        if pool is None:
            return None
        ratio = pool.get("fee_tvl_ratio")
        if isinstance(ratio, dict):
            ratio = ratio.get(timeframe)
        if ratio is None or isinstance(ratio, bool):
            return None
        value = float(ratio)
        return value if math.isfinite(value) and value >= 0 else None
    except Exception as e:
        print(f"Warning: live fee/TVL fetch failed for {pool_address[:8]}: {e}")
        return None

def _positive_usd(value):
    """A measured USD amount, or None. A missing or zero TVL is unmeasured, not 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def exit_liquidity_reject_evidence(candidate):
    """Evidence for an `exit_liquidity_floor` reject row, or None; journaling only.

    Non-None only when predeploy_live_gate_reject's own evidence shows the floor
    fired. The row keeps the DexScreener depth the gate used next to the Meteora
    TVL from the signal, because the two sources can disagree. Every other
    live-gate reason keeps the generic `live_gate` id.
    """
    gates = candidate.get("entry_live_gates")
    if not isinstance(gates, dict):
        return None
    liquidity = gates.get("pool_liquidity_usd")
    floor = gates.get("exit_liquidity_floor_usd")
    numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                  for v in (liquidity, floor))
    if not numbers or not liquidity < floor:
        return None
    tvl = _positive_usd(candidate.get("tvl"))
    return {
        "dexscreener_liquidity_usd": liquidity,
        "meteora_tvl_usd": tvl,
        "meteora_active_tvl_usd": _positive_usd(candidate.get("active_tvl")),
        "floor_usd": floor,
        "liq_ratio": liquidity / tvl if tvl is not None else None,
    }


def predeploy_live_gate_reject(candidate, deploy_sol, timeframe):
    """Return a live-gate rejection so batch selection can try the next pool."""
    candidate.pop("entry_live_gates", None)
    if os.environ.get("DRY_RUN") == "true":
        return None
    base_mint = candidate.get("base_mint", "")
    if not base_mint:
        return "base mint unavailable"
    pool_evidence = {"pool_liquidity_usd": None, "pool_volume_5m_usd": None, "pool_volume_1h_usd": None}
    m5, h1, h6, h24 = get_momentum(base_mint, pool=candidate["pool"], evidence=pool_evidence)
    exit_floor = load_exit_params()["MIN_EXIT_LIQUIDITY_USD"]
    checks = candidate["entry_live_gates"] = {
        "observed_at": int(time.time()), "checked_deploy_sol": deploy_sol, "fee_timeframe": timeframe,
        "m5_pct": m5, "h1_pct": h1, "h6_pct": h6, "h24_pct": h24,
        "screened_fee_tvl_ratio": None, "live_fee_tvl_ratio": None, "price_impact_pct": None,
        "pool_liquidity_usd": pool_evidence["pool_liquidity_usd"],
        "pool_volume_5m_usd": pool_evidence["pool_volume_5m_usd"],
        "pool_volume_1h_usd": pool_evidence["pool_volume_1h_usd"],
        "exit_liquidity_floor_usd": exit_floor,
    }
    liquidity = pool_evidence["pool_liquidity_usd"]
    if liquidity is not None and liquidity < exit_floor:
        return f"pool liquidity ${liquidity:,.0f} below exit floor ${exit_floor:,.0f}"
    if m5 is not None:
        print(f"Pre-deploy momentum check {candidate['name']}: 5m price change = {m5:+.2f}%")
        if m5 < -5.0:
            return f"dumping {m5:.2f}% in last 5m"
    screened = float(candidate.get("fee_tvl_ratio") or 0)
    live = fetch_live_fee_tvl(candidate["pool"], timeframe)
    checks.update(screened_fee_tvl_ratio=screened if math.isfinite(screened) else None,
                  live_fee_tvl_ratio=live)
    if live is not None and screened > 0:
        drop_pct = (screened - live) / screened * 100
        print(f"Fee/TVL freshness {candidate['name']}: screened={screened:.2f}% live={live:.2f}% (drop={drop_pct:.1f}%)")
        if drop_pct > 50:
            return f"fee/TVL dropped {drop_pct:.1f}% since screening"
    impact = get_price_impact_sol_to_token(base_mint, deploy_sol)
    checks["price_impact_pct"] = impact if impact is not None and math.isfinite(impact) else None
    if impact is not None:
        print(f"Pre-deploy depth check {candidate['name']}: price impact = {impact:.2f}% at {deploy_sol} SOL")
        if impact > MAX_PRICE_IMPACT_PCT:
            return f"price impact {impact:.2f}% > {MAX_PRICE_IMPACT_PCT}%"
    return None

# Entry trend gates (multi-timeframe). A token can show positive h1 (dead-cat bounce)
# while bleeding on the higher timeframes — LPing into that = a falling knife.
# These reject sustained downtrends before ranking. Hardcoded like the m5/h1 screen below.
MAX_ENTRY_H6_DROP = -12.0    # reject if 6h price change below this (pulse: dlmm_downtrend_gate, default off)
MAX_ENTRY_H24_DROP = -25.0   # reject if 24h price change below this (pulse: dlmm_downtrend_gate, default -50)

# Pool-memory floor: summed PnL across a pool's last 10 closes at or below this
# blocks re-entry. The gate fired on ANY negative sum until 2026-08-07, which
# made it a coin flip dressed as a memory — a pool that churns to a fraction of
# a percent below break-even reads identically to one that actually bled, and
# since most closes land near flat the fractional case is the common one. A
# pool we neither learned from nor lost on is not evidence; only a real
# cumulative loss is. Sum, not mean, on purpose: ten small losses are a
# bleeding pool even though each one is forgettable.
POOL_MEMORY_NET_FLOOR_PCT = float(os.environ.get("POOL_MEMORY_NET_FLOOR_PCT", "-10.0"))

# Twin of dlmm_monitor.IMPLAUSIBLE_CHANGE_PCT / momentum.go implausibleChangePct.
IMPLAUSIBLE_CHANGE_PCT = -95.0

# Blocklist cardinality caps. TTLs bound how OLD an entry gets; nothing bounded
# how MANY there are, and that second number is what decides throughput. The
# arithmetic, measured 2026-08-16: rug bans were written at ~1 dev/day against a
# 30d TTL and ~2 mints/day against a 7d TTL, so the set converges on ~30 wallets
# and ~14 mints — and we found exactly 31 dev keys. The 2026-08-07 fix turned
# "grows forever" into "converges large", which starves the same way on a
# delay, because discovery recycles a small ticker set every cycle.
#
# A cap makes that equilibrium a decision instead of a side effect. Eviction
# takes the LOWEST remaining TTL first: that is the oldest entry, i.e. the
# stalest evidence, and under a 30d window it may still have weeks left to run,
# so this is not a no-op that only drops what was about to expire anyway.
DEV_BLOCKLIST_MAX = int(os.environ.get("DEV_BLOCKLIST_MAX", "12"))
MINT_BLACKLIST_MAX = int(os.environ.get("MINT_BLACKLIST_MAX", "20"))


def get_momentum(mint, *, pool=None, evidence=None):
    """Returns (m5_pct, h1_pct, h6_pct, h24_pct) price change from DexScreener, or
    (None, None, None, None) on failure. Screens ALL candidates, not just the winner.

    Reads the DEEPEST pair, not pairs[0]. The token endpoint lists every venue
    the mint trades on and the order is not a contract, so pairs[0] can be a
    husk — Plumber on 2026-08-15 carried 17 pairs, its live $46k pool quoting
    m5 -1.17% next to a $177 corpse quoting h1 -99.96%. Deepest = where price
    is actually discovered, and it is the pool a batch is most likely screening.
    The same defect on the exit side is what wrote the false rug blacklists;
    see dlmm_monitor.implausible_change for the evidence."""
    if not mint or os.environ.get("DRY_RUN") == "true":
        return None, None, None, None
    try:
        url = f"https://api.dexscreener.com/latest/dex/tokens/{mint}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read())
        pairs = data.get("pairs") or []
        # Reuse this response for entry/exit consistency. Momentum still uses
        # the deepest venue, but only the exact Solana pool can prove depth.
        if pool is not None and evidence is not None:
            evidence["pool_liquidity_usd"] = None
            evidence["pool_volume_5m_usd"] = evidence["pool_volume_1h_usd"] = None
            for pair in pairs:
                if pair.get("chainId") != "solana" or pair.get("pairAddress") != pool:
                    continue
                # Measurement only (dlmm_entry_fields): this pool's own window
                # volumes from the same response. No gate reads them.
                evidence["pool_volume_5m_usd"], evidence["pool_volume_1h_usd"] = pair_volumes(pair)
                value = (pair.get("liquidity") or {}).get("usd")
                try:
                    if value is not None and not isinstance(value, bool):
                        value = float(value)
                        if math.isfinite(value) and value >= 0:
                            evidence["pool_liquidity_usd"] = value
                except (TypeError, ValueError):
                    pass
                break
        if not pairs:
            return None, None, None, None
        deepest = max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0.0))
        pc = deepest.get("priceChange") or {}
        values = [None if pc.get(k) is None or isinstance(pc[k], bool) else float(pc[k])
                  for k in ("m5", "h1", "h6", "h24")]
        m5, h1, h6, h24 = (v if v is not None and math.isfinite(v) else None for v in values)
        # A short-window reading this deep is a bad pair, not a dump: no pool
        # sheds 95% inside 5 minutes and still quotes. Unknown, so the gate
        # fails open exactly as it does for a missing field. h6/h24 are left
        # alone — a token really can be down 99% over a day, and nulling that
        # would walk a corpse straight past the downtrend gate below.
        if ((m5 is not None and m5 <= IMPLAUSIBLE_CHANGE_PCT)
                or (h1 is not None and h1 <= IMPLAUSIBLE_CHANGE_PCT)):
            print(f"Warning: implausible momentum for {mint[:8]} "
                  f"(m5 {m5!r}, h1 {h1!r}) — treating short windows as unknown")
            m5 = None if m5 is not None and m5 <= IMPLAUSIBLE_CHANGE_PCT else m5
            h1 = None if h1 is not None and h1 <= IMPLAUSIBLE_CHANGE_PCT else h1
        return m5, h1, h6, h24
    except Exception as e:
        print(f"Warning: momentum fetch failed for {mint[:8]}: {e}")
        return None, None, None, None

TIMEFRAME_SCREENING_SCALES = {
    # The 5m floor sits below any pulse bar worth configuring (PULSE_MIN_FEE_ACTIVE_TVL, default
    # 0.025), so max(bar, floor) is the bar itself and the header agrees with the daemon's screen.
    "5m":   { "minFeeActiveTvlRatio": 0.01, "minVolume": 500 },
    "30m":  { "minFeeActiveTvlRatio": 0.15, "minVolume": 2000 },
    "1h":   { "minFeeActiveTvlRatio": 0.2,  "minVolume": 10000 },
    "2h":   { "minFeeActiveTvlRatio": 0.4,  "minVolume": 20000 },
    "4h":   { "minFeeActiveTvlRatio": 0.8,  "minVolume": 40000 },
    "12h":  { "minFeeActiveTvlRatio": 1.0,  "minVolume": 80000 },
    "24h":  { "minFeeActiveTvlRatio": 1.0,  "minVolume": 500000 }
}

def get_scaled_thresholds(timeframe, min_fee_tvl):
    scale = TIMEFRAME_SCREENING_SCALES.get(timeframe)
    if scale:
        scaled_fee = max(min_fee_tvl, scale["minFeeActiveTvlRatio"])
        scaled_vol = scale["minVolume"]
        return scaled_fee, scaled_vol
    return min_fee_tvl, 10000

# Capital-stage strategy framework: strategy + bin width scale with position size.
# Stage 1 (<1 SOL): tight single-side SOL spot, 15-30 bins — capture chop, fast gains.
# Stage 2 (1-10 SOL): volatility-physics symmetric spot — balanced in-range time (legacy default).
# Stage 3 (10+ SOL): wide single-side SOL spot — deep downside catch.
STAGE1_MAX_SOL = 1.0
STAGE2_MAX_SOL = 10.0

def select_stage_strategy(deploy_sol, volatility, bin_step, mode=None):
    """Return (stage_label, bins_below, bins_above, strategy_type) for the capital stage.
    SOL-only deploy (no pre-swap). Maps deploy size -> the strategy that fits it.

    Bin shape: spot spreads liquidity evenly; bid_ask weights it toward the
    range edges. For a SOL-only deploy every strategy fills bid-side bins
    below the active price, so bid_ask concentrates size deeper into the dip
    — bigger fills and more fees on the wicks we are positioned to catch."""
    bin_step_pct = max(bin_step, 1) / 100.0
    if mode == "turnover":
        # Fee-capture pools oscillate hard around the active bin; edge-weighted
        # liquidity (bid_ask) earns more per swing than flat spot at equal width.
        phys = int((volatility * 1.2) / bin_step_pct) if bin_step_pct > 0 else 20
        bins = max(15, min(30, phys or 20))
        return ("turnover_tight_bidask", bins, bins, "bid_ask")
    if deploy_sol < STAGE1_MAX_SOL:
        phys = int((volatility * 1.2) / bin_step_pct) if bin_step_pct > 0 else 20
        bins = max(15, min(30, phys or 20))
        return ("stage1_tight_spot", bins, bins, "spot")
    elif deploy_sol < STAGE2_MAX_SOL:
        phys = int((volatility * 2.5) / bin_step_pct)
        lin = int(MIN_BINS_BELOW + (volatility / 5.0) * (MAX_BINS_BELOW - MIN_BINS_BELOW))
        bins = max(MIN_BINS_BELOW, min(MAX_BINS_BELOW, max(phys, lin // 2)))
        return ("stage2_medium_spot", bins, bins, "spot")
    else:
        # Wide single-side dip catch: bid_ask stacks the deep bins, so a hard
        # flush fills into size instead of the thin tail spot would leave there.
        return ("stage3_wide_bidask", MAX_BINS_BELOW, 0, "bid_ask")

def run_swap_with_retry(cmd, attempts=3):
    """Run a swap command, retrying only transient failures (Jupiter 429 rate
    limit, timeouts). Deterministic errors abort immediately, and the on-chain
    DEPLOY is never retried — only the pre-LP swap, where a reported failure
    means no swap landed. Lost 3-4 valid deploys to unretried 429/timeouts on
    2026-07-10/11 alone.
    """
    last_res, last_err = None, None
    for i in range(1, attempts + 1):
        last_res, last_err = run_command_json(cmd)
        if last_res and last_res.get("success"):
            return last_res, None
        if last_res and last_res.get("pending"):
            return last_res, last_err
        msg = str(last_err or (last_res.get("error") if last_res else "")).lower()
        if not any(t in msg for t in ("429", "rate limit", "timeout", "timed out")):
            return last_res, last_err
        if i < attempts:
            wait = 3 * i
            print(f"Swap attempt {i}/{attempts} hit transient error ({msg[:80]}) — retrying in {wait}s")
            time.sleep(wait)
    return last_res, last_err


def load_signal_weights(mode=None):
    """Darwinian signal weights learned from the close journal by dlmm_weights.py.

    Returns {signal_name: weight} (weights in [0.3, 2.5], 1.0 = neutral) or {}
    when the Redis key is unset/unparseable. Fail-open: ranking works without it.
    """
    out, _, code = run_command("redis-cli get sol:dlmm:signal_weights")
    if code != 0 or not out or out == "(nil)":
        return {}
    try:
        stored = json.loads(out)
        context = ranking_weight_context(stored, mode)
        return context["weights"] if context else {}
    except (ValueError, json.JSONDecodeError):
        return {}


# Signals where a higher value should score higher (mirrors dlmm_weights.py).
# Non-directional signals (volatility, mcap, ...) are skipped here: without a
# learned direction, rewarding either extreme deterministically would be noise.
WEIGHTED_SIGNALS_HIGHER_IS_BETTER = (
    "score", "organic_score", "fee_tvl_ratio", "fee_active_tvl_ratio",
    "holders", "volume_tvl_ratio", "unique_traders", "global_fees_sol",
)


# Post-adjustment conviction floor per mode. Multiday batch scores naturally
# run in the 20s (24h-window ratios), casual/turnover in the 60-90s — a single
# absolute floor would either strangle multiday or wave everything through.
# Pulse's floor is 0 since 2026-12-04 (gate relax step 1): PULSE_CONVICTION_FLOOR,
# shipped by the daemon as pulse_conviction_floor, overrides it per candidate
# (dlmm_relaxed_gates.py); dlmm_stats.py --relaxed conviction holds the kill rule.
BATCH_CONVICTION_FLOOR = {"casual": 30.0, "multiday": 12.0, "turnover": 30.0, "pulse": 0.0}
# The risk-scaled ticket keeps its old anchor: relaxing the pulse floor admits more
# candidates but must not raise any ticket, so a score below 30 still sizes at 0.5x.
CONVICTION_SIZING_FLOOR = {**BATCH_CONVICTION_FLOOR, "pulse": relaxed_gates.OLD_CONVICTION_FLOOR}


def conviction_floor(mode, candidate=None):
    """The floor a candidate's adjusted score must clear: pulse's relaxed one, else the mode's."""
    if mode == "pulse":
        return relaxed_gates.conviction_floor(candidate)
    return BATCH_CONVICTION_FLOOR.get(mode, 12.0)



def entry_route_label(cli, batch_mode):
    """Who chose this entry: the daemon's --from-batch run is its deterministic
    route, --from-pool is the Hermes agent's pick of a delivered record, and a
    hand-passed --from-signal record (manual, or the agent's fallback) stays
    from_signal."""
    if batch_mode:
        return "deterministic_fallback"
    if getattr(cli, "from_pool", None):
        return "hermes_ai"
    return "from_signal"


def risk_scaled_ticket(deploy_sol, score, mode):
    """Keep the existing risk multiplier without raising a subminimum ticket."""
    if score is None:
        return deploy_sol, 1.0
    if type(score) not in (int, float) or not math.isfinite(score):
        return 0.0, 0.0
    floor = CONVICTION_SIZING_FLOOR.get(mode, 12.0)
    margin = max(0.0, min(1.0, (float(score) - floor) / 40.0))
    multiplier = 0.5 + 0.5 * margin
    amount = round(deploy_sol * multiplier, 2) if multiplier < 1.0 else deploy_sol
    minimum = CASH_POLICY['minimum_entry_lamports'] / 1e9
    return (amount if amount >= minimum else 0.0), multiplier


# Pulse tail cut: half ticket when the entry pool is thin. The pulse losses that
# decide its net (dump / fast-out-underwater exits) concentrate in thin pools,
# and a smaller ticket shrinks them without skipping the entry. Unknown depth is
# the risk case, so it is halved too. 0 disables the rule.
PULSE_LIQ_HALF_USD_DEFAULT = 15000.0


def pulse_liq_half_usd():
    """The threshold from PULSE_LIQ_HALF_USD; malformed or negative uses the default."""
    raw = os.environ.get("PULSE_LIQ_HALF_USD")
    if raw is None or raw.strip() == "":
        return PULSE_LIQ_HALF_USD_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        return PULSE_LIQ_HALF_USD_DEFAULT
    return value if math.isfinite(value) and value >= 0 else PULSE_LIQ_HALF_USD_DEFAULT


# Pulse thin-liquidity refusal (2026-12-02): a pulse candidate whose KNOWN live
# liquidity is below PULSE_LIQ_MIN_USD is refused instead of halved. Since
# 2026-11-01 the sub-$15k band was 17% of pulse closes but 60% of the swap gap
# and both -12% cash closes: a dump exit sells the token side far below the
# datapi price, and R1's half ticket shrinks that loss without removing it.
# Unknown depth keeps the halving (fail-open). 0 disables, restoring the halving.
# Every refusal journals a candidate-watch row (source thin_liquidity_shadow) so
# the price-path sampler follows the refused pool; dlmm_stats.py --thin-liq holds
# the kill rule. The daemon ships its bar as pulse_liq_min_usd, which wins over
# this process's env (an agent-run pipeline reads the Hermes profile env).
PULSE_LIQ_MIN_USD_DEFAULT = 15000.0


def _liq_bar(value):
    """A usable USD bar (finite, >= 0; 0 disables) as a float, else None."""
    if isinstance(value, str):
        try:
            value = float(value) if value.strip() else None
        except ValueError:
            return None
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def pulse_liq_min_usd(candidate=None, env=None):
    """The thin-liquidity bar: the daemon's pulse_liq_min_usd on the candidate, else
    PULSE_LIQ_MIN_USD from this process's env, else the default. Malformed or
    negative values are ignored."""
    env = os.environ if env is None else env
    shipped = candidate.get("pulse_liq_min_usd") if isinstance(candidate, dict) else None
    if type(shipped) in (int, float):
        bar = _liq_bar(shipped)
        if bar is not None:
            return bar
    bar = _liq_bar(env.get("PULSE_LIQ_MIN_USD"))
    return PULSE_LIQ_MIN_USD_DEFAULT if bar is None else bar


def thin_liquidity_evidence(candidate, mode):
    """Reject evidence when a pulse candidate's KNOWN live liquidity is under the
    bar, else None. Reads the depth predeploy_live_gate_reject recorded, so it runs
    after that gate; unknown depth and a 0 bar return None (the halving applies)."""
    if mode != "pulse" or not isinstance(candidate, dict):
        return None
    bar = pulse_liq_min_usd(candidate)
    gates = candidate.get("entry_live_gates")
    liquidity = gates.get("pool_liquidity_usd") if isinstance(gates, dict) else None
    if (bar == 0 or type(liquidity) not in (int, float) or not math.isfinite(liquidity)
            or liquidity < 0 or liquidity >= bar):
        return None
    return {"liquidity_usd": float(liquidity), "liq_min_usd": bar}


# Pulse deep-pool upsize (2026-11-30): x PULSE_LIQ_UP_MULT when the live pool
# liquidity is at least PULSE_LIQ_UP_USD. Deep pools were the only depth band
# with a positive pool-clustered CI and the thinnest loss tail, while most of
# the wallet sat idle. Still capped by the cash reserve here and by
# PULSE_MAX_TICKET_SOL after; it only ever raises a ticket on KNOWN depth.
# 0 disables. Kill rule: dlmm_stats.py --liq-up.
PULSE_LIQ_UP_USD_DEFAULT = 30000.0
PULSE_LIQ_UP_MULT = 1.4


def pulse_liq_up_usd():
    """The threshold from PULSE_LIQ_UP_USD; malformed or negative uses the default."""
    raw = os.environ.get("PULSE_LIQ_UP_USD")
    if raw is None or raw.strip() == "":
        return PULSE_LIQ_UP_USD_DEFAULT
    try:
        value = float(raw)
    except ValueError:
        return PULSE_LIQ_UP_USD_DEFAULT
    return value if math.isfinite(value) and value >= 0 else PULSE_LIQ_UP_USD_DEFAULT


def liquidity_scaled_ticket(deploy_sol, candidate, mode, cash_cap_sol=None):
    """Scale a pulse ticket by the entry pool's live liquidity.

    Down (R1): halve on thin or unknown liquidity, never below the minimum.
    Up: x PULSE_LIQ_UP_MULT at or above PULSE_LIQ_UP_USD, never above
    `cash_cap_sol` (what the wallet can fund over its reserve and rent) and never
    below the unscaled ticket. PULSE_MAX_TICKET_SOL is applied by the caller.

    Returns (ticket, evidence). evidence is None when no rule applies (other
    modes, or both rules disabled); otherwise it is the journal fields for
    risk_sizing. Liquidity is the live DexScreener depth of our exact pool that
    predeploy_live_gate_reject recorded, the same value the exit floor reads.
    """
    if mode != "pulse":
        return deploy_sol, None
    threshold = pulse_liq_half_usd()
    up_threshold = pulse_liq_up_usd()
    if threshold == 0 and up_threshold == 0:
        return deploy_sol, None
    gates = candidate.get("entry_live_gates")
    liquidity = gates.get("pool_liquidity_usd") if isinstance(gates, dict) else None
    if not (isinstance(liquidity, (int, float)) and not isinstance(liquidity, bool)
            and math.isfinite(liquidity) and liquidity >= 0):
        liquidity = None
    scaled = threshold > 0 and (liquidity is None or liquidity < threshold)
    up = (not scaled and up_threshold > 0 and liquidity is not None and liquidity >= up_threshold)
    # The live gate measured price impact at the BASE ticket. Upsize only when
    # that impact, scaled linearly to the larger ticket, still clears the gate's
    # bar; an unmeasured impact never authorizes a larger ticket.
    impact = gates.get("price_impact_pct") if isinstance(gates, dict) else None
    impact_ok = (isinstance(impact, (int, float)) and not isinstance(impact, bool) and math.isfinite(impact)
                 and impact >= 0 and impact * PULSE_LIQ_UP_MULT <= MAX_PRICE_IMPACT_PCT)
    up_blocked = "price_impact_unmeasured_or_high" if up and not impact_ok else None
    up = up and impact_ok
    ticket = deploy_sol
    clamped = False
    multiplier = 1.0
    if scaled:
        multiplier = 0.5
        minimum = CASH_POLICY['minimum_entry_lamports'] / 1e9
        ticket = round(deploy_sol * 0.5, 2)
        if ticket < minimum:
            # The cut must never turn an entry into a skip.
            ticket = min(deploy_sol, minimum)
            clamped = True
    elif up:
        ticket = round(deploy_sol * PULSE_LIQ_UP_MULT, 2)
        if cash_cap_sol is not None and ticket > cash_cap_sol:
            # The wallet funds the upsize or nothing: never below the base ticket.
            ticket = max(deploy_sol, math.floor(cash_cap_sol * 100) / 100)  # floor: never over the cash
            clamped = True
        multiplier = round(ticket / deploy_sol, 4) if deploy_sol > 0 else 1.0
        up = ticket > deploy_sol
    return ticket, {
        "liquidity_scaled": scaled,
        "liquidity_usd": float(liquidity) if liquidity is not None else None,
        "liq_half_usd": threshold,
        "liq_up": up,
        "liq_up_usd": up_threshold,
        "liq_up_blocked": up_blocked,
        "liquidity_multiplier": multiplier,
        "liquidity_clamped": clamped,
        "pre_liquidity_ticket_sol": deploy_sol,
    }


def apply_batch_conviction(candidates, mode="multiday"):
    """Deterministic port of the deploy agent's STEP 3 pick heuristics.

    Hard-rejects only the unambiguous scam tail (near-zero global fees,
    contested ticker without dominant conviction). Softer risk signals the
    agent used to weigh qualitatively — dev exited, low-but-nonzero global
    fees — are score penalties, so a strong candidate can absorb one bad
    signal instead of the whole batch dying (2026-07-12: 10/12 batches in a
    row were zeroed by the old dev-exit/fees-30 hard gates while pump.fun dev
    exits are near-universal on trending pools). A per-mode floor after all
    adjustments keeps the weak ones out. Mutates candidate["score"] and
    returns the surviving list; every drop and adjustment is printed so the
    pick narrative stays auditable.
    """
    survivors = []
    for c in candidates:
        score = c.get("score")
        if type(score) not in (int, float) or not math.isfinite(score):
            print(f"Batch reject {c.get('name', '?')} - invalid conviction score")
            continue
        # Token has produced almost no swap fees globally = bundled/inorganic.
        # Only the truly-dead tail hard-rejects; the 30-SOL line is a penalty
        # below. Absent field = unknown (fail-open), never zero.
        gf = c.get("global_fees_sol")
        if gf is not None and float(gf) < 5:
            print(f"Batch reject {c['name']} - global fees {float(gf):.1f} SOL < 5 (bundled/scam pattern)")
            continue
        # Ticker war: the copycat side usually loses. Only a high-conviction
        # candidate may fight an established rival for its symbol.
        if c.get("is_pvp") and float(c.get("score", 0)) < 60:
            print(f"Batch reject {c['name']} - PVP contested ticker with score {float(c.get('score', 0)):.1f} < 60")
            continue
        survivors.append(c)

    if not survivors:
        return survivors

    weights = load_signal_weights(mode)
    for c in survivors:
        c["_conviction_input_score"] = c.get("score")
        adj = 0.0
        notes = []

        # GMGN smart-money boosts: proven wallets holding is the strongest
        # tie-breaker between otherwise similar candidates.
        if float(c.get("gmgn_smart_wallets") or 0) >= 3:
            adj += 10; notes.append("smart+10")
        if float(c.get("gmgn_kol_wallets") or 0) >= 2:
            adj += 5; notes.append("kol+5")

        # Manufactured-demand penalties.
        if float(c.get("gmgn_rat_volume_pct") or 0) > 10:
            adj -= 15; notes.append("rat-15")
        if float(c.get("gmgn_bundler_volume_pct") or 0) > 30:
            adj -= 15; notes.append("bundler-15")
        if float(c.get("gmgn_dev_tokens_created") or 0) > 20:
            adj -= 10; notes.append("serial_dev-10")

        # Dev wallet exited — strong rug precursor, but near-universal on
        # pump.fun trending pools, so it discounts rather than disqualifies.
        # creator_close (account closed, fully out) weighs more than a sell.
        dev_status = c.get("gmgn_dev_status")
        if dev_status == "creator_close":
            adj -= 25; notes.append("dev_close-25")
        elif dev_status == "creator_sell":
            adj -= 15; notes.append("dev_sell-15")

        # Low-but-nonzero global fees: a 30-SOL bundled/scam line, demoted from hard reject (Jupiter's figure runs off GMGN's).
        gf = c.get("global_fees_sol")
        if gf is not None and float(gf) < 30:
            adj -= 15; notes.append("low_fees-15")

        # Quality penalties from the agent prompt.
        if float(c.get("mcap") or 0) > 5_000_000:
            adj -= 15; notes.append("mcap>5M-15")
        # Above 20% bots for every mode but pulse; pulse penalizes only above its
        # audit bar (PULSE_MAX_BOT_HOLDERS_PCT, carried on the candidate as
        # pulse_bot_bar_pct). See dlmm_bot_band.py.
        if bots_penalty(c, mode):
            adj -= 15; notes.append("bots-15")
        # New signals distinguish proved cash from marks. Legacy signals carried
        # marks under prior_net_pnl_sol; retain their conservative loss penalty.
        cash_history = c.get("prior_pnl_basis") == "matched_refund_cash"
        prior_pnl = c.get("prior_net_pnl_sol") if cash_history else c.get("prior_mark_pnl_sol", c.get("prior_net_pnl_sol"))
        bounded_cash = False
        if c.get("prior_pnl_basis") == "matched_refund_cash_bounds":
            lo, hi = c.get("prior_cash_lower_sol"), c.get("prior_cash_upper_sol")
            if (all(type(v) in (int, float) and math.isfinite(v) for v in (lo, hi))
                    and lo <= hi and (hi < 0 or lo >= 0)):
                prior_pnl, bounded_cash = hi, True
        if c.get("prior_pnl_basis") == "nonpositive_cash_upper_bound":
            hi = c.get("prior_cash_upper_sol")
            if (c.get("prior_cash_lower_sol") is None and c.get("prior_net_pnl_sol") is None
                    and type(hi) in (int, float) and math.isfinite(hi) and hi <= 0):
                prior_pnl, bounded_cash = hi, True
        if prior_pnl is not None and float(prior_pnl) < 0:
            adj -= 20; notes.append("prior_bounded_cash_loss-20" if bounded_cash else "prior_cash_loss-20" if cash_history else "prior_mark_loss-20")
        # Surviving PVP candidates (score >= 60) still yield to a clean pick.
        if c.get("is_pvp"):
            adj -= 10; notes.append("pvp-10")

        c["_conviction_adj"] = adj
        c["_conviction_notes"] = notes

    # Darwinian weights: reward candidates that lead the batch on signals the
    # close journal says predict winners. Rank-normalized within the batch so
    # a weight tunes ordering without dwarfing the base score; total influence
    # clamped to +/-15 like the largest single heuristic above.
    if weights and len(survivors) > 1:
        weight_adj = {id(c): 0.0 for c in survivors}
        for sig in WEIGHTED_SIGNALS_HIGHER_IS_BETTER:
            w = float(weights.get(sig, 1.0))
            if abs(w - 1.0) < 0.05:
                continue
            present = [c for c in survivors if type(c.get(sig)) in (int, float)
                       and math.isfinite(c[sig])]
            if len(present) < 2:
                continue
            ranked = sorted(present, key=lambda c: float(c[sig]))
            if ranked[0][sig] == ranked[-1][sig]:
                continue  # A constant signal provides no ordering evidence.
            denom = len(ranked) - 1
            i = 0
            while i < len(ranked):
                end = i + 1
                while end < len(ranked) and ranked[end][sig] == ranked[i][sig]:
                    end += 1
                # Equal observations share their mean rank, independent of
                # discovery order. Unique observations keep the prior score.
                rank = (i + end - 1) / 2 / denom
                for c in ranked[i:end]:
                    weight_adj[id(c)] += (w - 1.0) * rank * 10
                i = end
        for c in survivors:
            wa = max(-15.0, min(15.0, weight_adj[id(c)]))
            if wa:
                c["_conviction_adj"] += wa
                c["_conviction_notes"].append(f"weights{wa:+.1f}")

    kept = []
    for c in survivors:
        floor = conviction_floor(mode, c)
        adj = c.get("_conviction_adj", 0.0)
        if adj:
            c["score"] = float(c.get("score", 0)) + adj
            print(f"Batch conviction {c['name']}: {adj:+.1f} ({', '.join(c.get('_conviction_notes', [])) or 'weights'}) -> score {c['score']:.1f}")
        if float(c.get("score", 0)) < floor:
            record_pipeline_reject(PROFILE_DIR, mode, "conviction_floor", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Batch reject {c['name']} - conviction score {float(c.get('score', 0)):.1f} < {floor:.0f} {mode} floor")
            continue
        # Kill-rule cohort (dlmm_stats.py --relaxed conviction): admitted below the old 30.
        tag = relaxed_gates.conviction_tag(c.get("score")) if mode == "pulse" else None
        if tag:
            relaxed_gates.add_tag(c, "conviction", tag)
            print(f"Conviction floor: {c['name']} score {tag['score']:.1f} admitted below the old pulse floor "
                  f"{relaxed_gates.OLD_CONVICTION_FLOOR:.0f} (relaxed)")
        kept.append(c)
    return kept


def rank_cross_pool_candidates(candidates):
    """Prefer the best live pool for each mint, keeping siblings as fallback."""
    groups = {}
    for c in candidates:
        groups.setdefault(c.get("base_mint") or c.get("pool"), []).append(c)
    for pools in groups.values():
        pools.sort(key=lambda c: (
            float(c.get("fee_active_tvl_ratio") or 0),
            float(c.get("active_tvl") or 0),
            float(c.get("fee_tvl_ratio") or 0),
            float(c.get("tvl") or 0),
        ), reverse=True)
        for rank, c in enumerate(pools, 1):
            c["_cross_pool_rank"] = rank
        if len(pools) > 1:
            print(f"Cross-pool pick {pools[0]['name']} for {pools[0].get('base_symbol', '?')} "
                  f"({float(pools[0].get('fee_active_tvl_ratio') or 0):.3f}% fee/active-TVL, "
                  f"${float(pools[0].get('active_tvl') or 0):,.0f} active TVL) over {len(pools)-1} sibling(s)")
    return candidates


def candidate_pick_key(candidate):
    """Sort all best-per-mint pools first, then their live-gate fallbacks."""
    return (-int(candidate.get("_cross_pool_rank", 1)), float(candidate.get("score", 0)))


# sol_bidask price coverage below the active bin. Was 0.70, chosen from the
# community-converged -65..-75% band (linclonlogging's "bread'n'butter"/sawtooth:
# 69-bin ladders to -74%). That band describes a ladder held for DAYS, which is a
# different trade: depth is the inventory such a position expects to accumulate
# and later sell into a recovery. This book turns over in minutes, so the same
# depth is capital parked where the market never comes — see MIN_BINS_BELOW for
# the measurement. 0.35 puts the far edge at roughly the drop a memecoin actually
# prints in an hour, which is where a re-entered position wants its bid.
#
# Cheap to reverse and worth watching: if closes start arriving as downside OOR
# with a full token bag instead of the intended fast re-centers, the range is too
# tight and this is the number to raise first.
SOL_BIDASK_COVERAGE = 0.35

# Hard floor on downside coverage, and the technical ceiling on bin count that
# floor is allowed to reach. The MIN/MAX band above is expressed in BINS, but the
# thesis is expressed in PRICE: at a small bin step the same bin count buys a far
# smaller range, so the band clamps in the dangerous direction — 53 bins is 34.4%
# of downside at step 80 but only 10.0% at step 20, which a memecoin clears in
# minutes and which would leave the position holding a full token bag instead of
# re-centering. A minBinStep-80 gate would refuse these pools outright; this
# book has no bin-step gate and should not grow one just to
# make a geometry constant safe, so the guard lives here instead. 100 is the old
# MAX_BINS_BELOW, kept as the rent/technical bound the floor may not exceed.
SOL_BIDASK_MIN_COVERAGE = 0.20
BINS_BELOW_HARD_MAX = 100

def sol_bidask_bins(bin_step, coverage=None):
    """Bins below the active bin so the ladder covers SOL_BIDASK_COVERAGE of
    downside. Bins compound: price after n down-bins = (1+step)^-n, so
    n = ln(1-coverage) / -ln(1+step). Clamped to the deployable band, then
    re-widened if that clamp left the range under SOL_BIDASK_MIN_COVERAGE.
    ``coverage`` overrides the target for the shadow geometry study only
    (dlmm_geometry_shadow); every live call leaves it unset."""
    if coverage is None:
        coverage = SOL_BIDASK_COVERAGE
    if type(bin_step) not in (int, float) or not math.isfinite(bin_step) or bin_step <= 0:
        raise ValueError("SOL BidAsk requires a finite positive bin step")
    step = bin_step / 10000.0
    def bins_for(coverage):
        return int(math.ceil(math.log(1.0 - coverage) / -math.log1p(step)))
    bins = max(MIN_BINS_BELOW, min(MAX_BINS_BELOW, bins_for(coverage)))
    floor_bins = bins_for(SOL_BIDASK_MIN_COVERAGE)
    if floor_bins > BINS_BELOW_HARD_MAX:
        raise ValueError(f"SOL BidAsk minimum {SOL_BIDASK_MIN_COVERAGE:.0%} coverage requires "
                         f"{floor_bins} bins, above the {BINS_BELOW_HARD_MAX}-bin limit")
    if bins < floor_bins:
        bins = floor_bins
    return bins

def select_batch_strategy(c, mode):
    """Deterministic port of the deploy agent's strategy table (STEP 3).

    2026-07-19 rewrite: sol_bidask (single-sided SOL bid-ask ladder below
    price) replaces the old table for every thesis mode. Ground truth from the
    Meteora portfolio API (30d, 119 closes): 47.9% winrate, PF 0.84, with 5.4
    SOL of fees fully eaten by IL — the textbook two-sided symptom. The old
    branches all deployed token exposure at entry (balanced_tight pre-swapped
    half, single_sided_reseed swapped ALL of it); community consensus
    (SOL Decoder "safest", Goose DAO ~90% green days) is
    SOL-only bid-ask below price: entry holds zero token, dumps fill bins
    at discounts while printing fees, pumps leave 100% SOL frozen.

    EVERY mode returns sol_bidask, turnover included — see the 2026-07-25 note
    below, which is why. (This paragraph used to end "turnover keeps its tight
    two-sided range"; that line outlived the change directly beneath it and on
    2026-08-07 it misled a port of this function to the Robinhood venue into
    shipping a two-sided entry. Read the return statement, not the prose.)
    """
    # 2026-07-25: turnover now uses sol_bidask too. Its old balanced_tight
    # entry pre-swapped HALF the deploy into base token, so a dumping fee-capture
    # pool (WORLDCUP/febu) booked a realized token loss the fee flow couldn't
    # outrun (net negative over 14d, why ENABLE_TURNOVER was killed). The re-center path
    # in dlmm_monitor.py already redeploys SOL-only below price (armor); the
    # initial entry was the one place still carrying token exposure. SOL-only
    # bid-ask below = zero token at entry, dumps fill bins at discounts while
    # printing fees, pumps leave 100% SOL. Turnover's edge is now screen (small
    # high-fee pools) + churn cadence (reseed on profitable close), not a
    # two-sided range.
    return "sol_bidask"


def _audit_script():
    here = Path(__file__)
    for candidate in (here.parent.parent.parent / "solana-web3" / "scripts" / "audit_token.py",
                      here.resolve().parent.parent / "solana-web3-scripts" / "audit_token.py"):
        if candidate.is_file():
            return candidate
    return None


def run_entry_audit(base_mint, runner=subprocess.run, script=None):
    """Run audit_token.py for an AI entry and return (verdict, reason).

    Same rule the webhook prompt applied by hand: FAIL rejects the candidate,
    PASS continues, anything else is UNKNOWN — unavailable evidence that never
    counts as a pass and never blocks the live gates that follow.
    """
    script = script or _audit_script()
    if script is None:
        return "UNKNOWN", "audit_token.py not found"
    try:
        proc = runner([sys.executable, str(script), str(base_mint or "")],
                      capture_output=True, text=True, timeout=45)
        out = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        return "UNKNOWN", "audit timed out"
    except (OSError, ValueError, IndexError) as e:
        return "UNKNOWN", f"audit output unreadable: {e}"
    if not isinstance(out, dict):
        return "UNKNOWN", "audit output unreadable"
    verdict = out.get("verdict")
    if verdict == "FAIL":
        return "FAIL", str(out.get("reason") or "audit FAIL")
    if verdict == "PASS":
        return "PASS", f"risk_level={out.get('risk_level')} dev_pct={out.get('dev_pct')} top10_pct={out.get('top10_pct')}"
    return "UNKNOWN", str(out.get("reason") or "no verdict")


CAPACITY_SKIPS_FILE = "dlmm_capacity_skips.jsonl"


def journal_wallet_skip(mode, reason, balance_sol, floor_sol, path=None):
    """One row per wallet-level entry refusal (native SOL below the entry floor).

    These skips also re-arm sol:dlmm:capacity:wallet, which makes the daemon stop
    scanning, so without this journal the starvation is silent: the dashboard alert
    entries_blocked_by_wallet_floor reads it. Best-effort; never blocks the exit."""
    path = path or os.path.join(PROFILE_DIR, "memories", CAPACITY_SKIPS_FILE)
    row = {"ts": int(time.time()), "mode": mode, "source": "pipeline", "reason": reason,
           "balance_sol": round(float(balance_sol), 9) if balance_sol is not None else None,
           "floor_sol": round(float(floor_sol), 9) if floor_sol is not None else None}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")
    except (OSError, TypeError, ValueError) as e:
        print(f"Warning: capacity skip not journaled: {e}")


def journal_slots_full(mode, redis_count, cap, api_count, path=None):
    """One row per slot-cap refusal: Redis says the mode is full. api_count is how many of those
    positions the portfolio API lists (None when it could not be read). redis_count > api_count
    for long is a phantom holding a slot (dashboard alert slots_full_phantom). Best-effort."""
    path = path or os.path.join(PROFILE_DIR, "memories", CAPACITY_SKIPS_FILE)
    row = {"ts": int(time.time()), "mode": mode, "source": "pipeline", "reason": "slots_full",
           "redis_count": int(redis_count), "cap": int(cap),
           "api_count": int(api_count) if api_count is not None else None}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as out:
            out.write(json.dumps(row) + "\n")
    except (OSError, TypeError, ValueError) as e:
        print(f"Warning: slot skip not journaled: {e}")


def defer_capacity_signals(cli, wallet=True):
    """Let Redis-backed signals retry within five minutes after a wallet-only skip."""
    if cli.mode not in ("casual", "multiday", "turnover", "pulse"):
        return
    try:
        records = json.loads(cli.from_batch) if cli.from_batch else [parse_signal_record(cli.from_signal)]
    except (TypeError, ValueError):
        return
    if not isinstance(records, list):
        return
    prefix = os.environ.get("REDIS_SEEN_KEY", "dlmm:signal:seen_pools")
    keys = sorted({f"{prefix}:{cli.mode}:{r['pool']}" for r in records
                   if isinstance(r, dict) and isinstance(r.get("pool"), str)
                   and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", r["pool"])})
    if not keys:
        return
    # Shorten only existing dedup markers, never cooldowns or a shorter retry.
    keys.append("sol:dlmm:capacity:" + ("wallet" if wallet else cli.mode))
    script = ("for i=1,#KEYS-1 do local k=KEYS[i]; if redis.call('TTL',k)>300 then "
              "redis.call('EXPIRE',k,300) end end; "
              "redis.call('SET',KEYS[#KEYS],1,'EX',300); return 1")
    _, err, code = run_command("redis-cli -e EVAL " + shlex.quote(script) + " "
                               + str(len(keys)) + " " + " ".join(map(shlex.quote, keys)))
    if code:
        print(f"Warning: capacity retry scheduling failed: {err}")


def risk_pause_refusal(path=None):
    """The executor's risk-pause rule, read early. Missing file = not paused;
    unreadable or corrupt = refuse (fail closed), same as the executor."""
    path = path or os.environ.get("AZIMUTH_RISK_PAUSE_FILE") or os.path.join(
        os.path.expanduser("~"), ".local", "state", "azimuth", "risk_pause.json")
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"ENTRY REFUSED: risk pause file unreadable ({e.__class__.__name__})"
    except ValueError:
        return "ENTRY REFUSED: risk pause file corrupt"
    if not isinstance(state, dict) or not isinstance(state.get("paused"), bool):
        return "ENTRY REFUSED: risk pause file corrupt"
    if not state["paused"]:
        return None
    dd = state.get("dd")
    dd_txt = f"{dd * 100:.1f}%" if type(dd) in (int, float) and math.isfinite(dd) else "n/a"
    return f"ENTRY REFUSED: risk pause (dd={dd_txt}; {state.get('reason') or 'no reason recorded'})"


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick-context", action="store_true", help="Read local time, Redis positions and signal weights for the AI pick; no network APIs or deploy")
    parser.add_argument("--analyze-only", action="store_true", help="Screen pools, print all candidates JSON, exit without deploying")
    parser.add_argument("--strategy", type=str, default=None, help="Override SOUL.md strategy (sol_bidask, spot, custom_ratio_spot, balanced_tight, single_sided_reseed, fee_compounding, partial_harvest)")
    parser.add_argument("--pool", type=str, default=None, help="Deploy a specific pool address instead of auto-selecting winner")
    parser.add_argument("--from-signal", dest="from_signal", type=str, default=None, help="JSON of a pre-screened candidate record from the azimuth signal daemon. Skips discovery+screen and deploys this exact pool; live gates (holding/cooldown/momentum/rent) still run.")
    parser.add_argument("--from-pool", dest="from_pool", type=str, default=None, help="Pool address of ONE record in a delivered webhook signal. The record is read verbatim from the scanner's delivery journal (newest prepared row, same --mode, <=30 min old) and then handled exactly like --from-signal. Copy-safe replacement for hand-copied JSON.")
    parser.add_argument("--audit", action="store_true", help="With --from-pool/--from-signal: run audit_token.py on the record's base mint first. FAIL rejects this candidate; UNKNOWN is unavailable evidence and continues to the live gates.")
    parser.add_argument("--from-batch", dest="from_batch", type=str, default=None, help="JSON ARRAY of pre-screened candidate records (the full azimuth signal payload). Deterministically re-ranks the batch (GMGN/PVP/prior-PnL heuristics + darwinian signal weights), then deploys the strongest candidate that clears every live gate — falling back to the runner-up when a gate rejects the pick. Replaces the LLM agent's pick step.")
    parser.add_argument("--mode", type=str, default="multiday", choices=["casual", "multiday", "turnover", "pulse"], help="Pipeline mode: casual (30m, 2-6h plays), multiday (24h, 24h+ holds), turnover (30m, high-fee fee-capture plays) or pulse (5m trending)")
    cli = parser.parse_args()

    mode = cli.mode
    if cli.pick_context:
        try:
            print(json.dumps(ai_pick_context(mode), allow_nan=False))
        except (ValueError, TypeError):
            print("AI pick context unavailable", file=sys.stderr)
            sys.exit(1)
        return
    print(f"🔍 Starting DLMM Ingestion Pipeline [{mode.upper()} mode]")
    if getattr(cli, "from_pool", None):
        if cli.from_signal or cli.from_batch:
            print("Aborting: --from-pool cannot be combined with --from-signal or --from-batch")
            sys.exit(1)
        try:
            delivered = load_delivered_record(cli.from_pool, mode)
        except SignalRecordError as e:
            print(f"Aborting: {e}")
            sys.exit(1)
        # From here on the record takes the --from-signal path unchanged.
        cli.from_signal = json.dumps(delivered)
        print(f"Resolved --from-pool {cli.from_pool} from the delivered {mode} signal")

    # Include live batch identities in the existing background bin watch even
    # when capacity or ranking later skips them. This performs no market read.
    record_pipeline_candidates(PROFILE_DIR, cli)

    params = load_soul_dlmm_params(mode=mode)
    # Both automated entry paths share the SOL-only policy. A stale LLM prompt
    # must not restore the two-sided exposure the deterministic picker removed.
    if cli.from_batch or cli.from_signal:
        automatic_strategy = select_batch_strategy(None, mode)
        if cli.strategy and cli.strategy != automatic_strategy:
            print(f"Signal strategy: {cli.strategy} overridden by {automatic_strategy} policy")
        cli.strategy = automatic_strategy
    min_tvl = params["MIN_TVL_USD"]
    if mode == "pulse" and cli.from_batch:
        try:
            daemon_bar = batch_fee_bar(json.loads(cli.from_batch))
        except (TypeError, ValueError):
            daemon_bar = None
        if daemon_bar is not None:
            params["MIN_FEE_TVL_24H"] = daemon_bar
    min_fee_tvl = params["MIN_FEE_TVL_24H"]
    min_organic = params["MIN_ORGANIC_SCORE"]
    min_mcap = params["MIN_MCAP_USD"]
    min_holders = params["MIN_HOLDERS"]
    timeframe = params.get("TIMEFRAME", "24h")
    max_positions = params.get("MAX_POSITIONS", 4)

    scaled_min_fee, scaled_min_vol = get_scaled_thresholds(timeframe, min_fee_tvl)
    print(f"Mode={mode} Timeframe={timeframe} | TVL>=${min_tvl:,.0f} Fee/TVL>={scaled_min_fee:.2f}% Organic>={min_organic:.0f} Mcap>=${min_mcap:,.0f} Holders>={min_holders} MaxPos={max_positions}")

    # 1. Hard checks — reconcile Redis vs Meteora API before slot count
    api_positions = reconcile_redis_vs_meteora()

    # Mode-isolated slot count (casual and multiday each have their own budget)
    # Skip slot check on --analyze-only so screening works even when slots are full
    if not cli.analyze_only:
        active_count = get_active_positions_count_for_mode(mode)
        if active_count >= max_positions:
            record_signalled_reject(PROFILE_DIR, cli, mode, "slots_full")
            print(f"Aborting: Max {mode} positions reached ({active_count}/{max_positions})")
            api_count = None
            if isinstance(api_positions, set):
                api_count = sum(1 for a in active_positions_for_mode(mode) if a in api_positions)
            journal_slots_full(mode, active_count, max_positions, api_count)
            defer_capacity_signals(cli, wallet=False)
            sys.exit(0)
        # Early copy of the executor's deploy check (assertNotRiskPaused): skip the
        # quotes, swaps and gates of an entry the executor would refuse anyway.
        # balanced_tight's pre-entry swap runs before the deploy, so this one also
        # keeps a pause from stranding a token bag.
        refusal = risk_pause_refusal()
        if refusal:
            print(refusal)
            sys.exit(0)
    else:
        active_count = get_active_positions_count_for_mode(mode)
        print(f"Slots: {active_count}/{max_positions} {mode} positions active (analyze-only, not blocking)")

    sol_balance = get_wallet_sol_balance()
    # Hard gate: abort entire pipeline (including analyze-only) if wallet too thin to deploy anything useful
    entry_floor = sum(CASH_POLICY[key] for key in ("native_reserve_lamports", "entry_rent_allowance_lamports", "minimum_entry_lamports")) / 1e9
    if sol_balance < entry_floor and os.environ.get("DRY_RUN") != "true":
        print(f"[SKIP] Wallet {sol_balance:.3f} SOL < {entry_floor:.3f} SOL entry minimum including reserve and rent")
        journal_wallet_skip(mode, "wallet_floor", sol_balance, entry_floor)
        defer_capacity_signals(cli)
        sys.exit(0)
    ticket_cap, ticket_cap_source = resolve_ticket_cap(cli_signal_records(cli))
    if ticket_cap_source == "candidate":
        print(f"Ticket cap: {ticket_cap:.2f} SOL from the daemon (max_ticket_sol)")
    deploy_sol = compute_deploy_amount(sol_balance, ceil=ticket_cap)
    # The turnover half-size cap (2026-07-15) was removed 2026-07-28. It was sized
    # against the net-negative 14d journal produced by the OLD balanced_tight entry,
    # which pre-swapped half the deploy into the base token — the losses it capped
    # were realized token dumps, not the fee thesis. The sol_bidask entry removed
    # that exposure, and on a thin wallet the halving is actively harmful: it drives
    # the third turnover ticket under the 0.10 SOL floor and starves the mode out.
    if (deploy_sol <= 0 or deploy_sol < 0.10) and not cli.analyze_only:
        print(f"Aborting: deploy amount {deploy_sol:.3f} SOL below 0.10 SOL minimum (wallet {sol_balance:.3f} SOL)")
        journal_wallet_skip(mode, "ticket_below_minimum", sol_balance, None)
        defer_capacity_signals(cli)
        sys.exit(0)
    min_required = deploy_sol + (CASH_POLICY['native_reserve_lamports']
                                 + CASH_POLICY['entry_rent_allowance_lamports']) / 1e9
    if sol_balance < min_required and not cli.analyze_only:
        print(f"Aborting: Insufficient SOL balance ({sol_balance:.3f} SOL < {min_required:.3f} SOL required)")
        journal_wallet_skip(mode, "insufficient_balance", sol_balance, min_required)
        defer_capacity_signals(cli)
        sys.exit(0)

    # 2. Fetch candidates
    batch_mode = bool(cli.from_batch)
    if cli.from_batch:
        # Deterministic picker: the daemon hands over its ENTIRE poll-cycle
        # batch and this pipeline replaces the LLM agent's compare-and-pick
        # step. Records were already screened + enriched daemon-side; here they
        # are conviction-ranked, then run through the same live gates as any
        # other candidate, with runner-up fallback when a gate kills the pick.
        try:
            batch_records = json.loads(cli.from_batch)
        except Exception as e:
            print(f"Aborting: --from-batch is not valid JSON: {e}")
            sys.exit(1)
        if not isinstance(batch_records, list) or not batch_records:
            print("Aborting: --from-batch expects a non-empty JSON array (the signal payload)")
            sys.exit(1)
        required = ("pool", "name", "base_mint", "base_symbol", "tvl", "volatility", "score")
        candidates = []
        for rec in batch_records:
            missing = [k for k in required if not isinstance(rec, dict) or k not in rec]
            if missing:
                print(f"Skipping malformed batch record ({rec.get('name', '?') if isinstance(rec, dict) else '?'}): missing {', '.join(missing)}")
                continue
            candidates.append(rec)
        if not candidates:
            print("Aborting: no valid records in --from-batch payload (see docs/SIGNAL_SCHEMA.md)")
            sys.exit(1)
        print(f"Batch mode: {len(candidates)} signalled candidate(s) — discovery/screen skipped")
        candidates = apply_batch_conviction(candidates, mode)
        if not candidates:
            print("No candidates survived batch conviction gates.")
            sys.exit(0)
        candidates = rank_cross_pool_candidates(candidates)
        pools = []
    elif cli.from_signal:
        # azimuth signal daemon already discovered + screened this pool; deploy the
        # forwarded record directly. Skipping our own discovery/screen removes the
        # divergence between two independent trending snapshots that used to cause
        # "--pool ... not found in valid candidates. Aborting." The live gates below
        # (open positions, cooldown, momentum, bin-array rent) still run.
        # The record must be one payload element (docs/SIGNAL_SCHEMA.md), not the
        # whole signal or a multi-record array. A lone element still wrapped in
        # its array, or followed by the array's closing bracket, is unambiguous
        # and accepted (dlmm_signal_record.py). Validate the keys the pipeline
        # accesses unconditionally so a malformed record aborts here with a clear
        # message instead of a KeyError deep in ranking/deploy.
        try:
            signal_record = parse_signal_record(cli.from_signal)
        except SignalRecordError as e:
            print(f"Aborting: {e}")
            sys.exit(1)
        # The record must be one the daemon actually delivered: a model that retypes the JSON
        # drops keys, mangles the pool address and shifts numbers, and gates must never run
        # on those values. Resolve it to the delivery journal's exact record; a pool that was
        # not delivered aborts. DLMM_FROM_SIGNAL_UNVERIFIED=1 is the manual/operator escape.
        try:
            delivered = load_delivered_record(signal_record.get("pool", ""), mode)
        except SignalRecordError as e:
            if os.environ.get("DLMM_FROM_SIGNAL_UNVERIFIED") != "1":
                print(f"Aborting: --from-signal pool not in a delivered {mode} signal ({e}); use --from-pool")
                sys.exit(1)
            print(f"⚠️ DLMM_FROM_SIGNAL_UNVERIFIED=1: using an undelivered --from-signal record ({e})")
        else:
            drift = sorted(k for k in set(delivered) | set(signal_record) if signal_record.get(k) != delivered.get(k))
            if drift:
                print(f"Signal record drift from delivery journal ignored: {', '.join(drift[:8])}")
            signal_record = delivered  # gates always see the daemon's exact record
        required = ("pool", "name", "base_mint", "base_symbol", "tvl", "volatility", "score")
        missing = [k for k in required if k not in signal_record]
        if missing:
            print(f"Aborting: --from-signal record missing required fields: {', '.join(missing)} (see docs/SIGNAL_SCHEMA.md)")
            sys.exit(1)
        print(f"Using signalled candidate {signal_record.get('name')} ({signal_record.get('pool')}) — discovery/screen skipped")
        # The AI forwards an original signal record, not a conviction-adjusted
        # score. Apply the same per-candidate policy once before risk sizing.
        # A singleton has no cross-candidate rank adjustment.
        candidates = apply_batch_conviction([signal_record], mode)
        if not candidates:
            print("Signalled candidate failed conviction gates.")
            sys.exit(0)
        if getattr(cli, "audit", False):
            verdict, reason = run_entry_audit(signal_record.get("base_mint"))
            if verdict == "FAIL":
                record_signalled_reject(PROFILE_DIR, cli, mode, "audit_token", signal_record)
                print(f"❌ REJECT audit_token: {reason}")
                sys.exit(0)
            if verdict == "PASS":
                print(f"Audit PASS: {reason}")
            else:
                print(f"Audit UNKNOWN (unavailable evidence, not a pass): {reason}")
        pools = []
    else:
        pools = fetch_top_pools(timeframe)
        if not pools:
            print("No candidates fetched from Meteora Pool Discovery API")
            sys.exit(0)
        candidates = []

    # 3. Filter candidates (loop no-ops for --from-signal since pools == [])
    for p in pools:
        token_x = p.get("token_x", {})
        token_y = p.get("token_y", {})
        
        # Verify which token is SOL and track orientation.
        # sol_is_x drives which amount slot SOL occupies at deploy (executor: amountX->tokenX).
        if token_y.get("address") == SOL_MINT:
            base_token = token_x
            quote_token = token_y
            sol_is_x = False
        elif token_x.get("address") == SOL_MINT:
            base_token = token_y
            quote_token = token_x
            sol_is_x = True
        else:
            continue  # non-SOL pool
            
        pool_address = p.get("pool_address")
        pool_name = p.get("name", "Unknown")
        
        tvl = float(p.get("tvl", 0))
        fee_tvl_ratio = float(p.get("fee_tvl_ratio", 0))
        fee_active_tvl_ratio = float(p.get("fee_active_tvl_ratio", 0))
        fee_tvl_ratio_change_pct = float(p.get("fee_tvl_ratio_change_pct", 0))
        volatility = float(p.get("volatility", 0))
        bin_step = int((p.get("dlmm_params") or {}).get("bin_step", 0))
        
        base_organic = float(base_token.get("organic_score", 0))
        base_mcap = float(base_token.get("market_cap", 0))
        base_holders = int(base_token.get("holders", 0))
        
        if tvl < min_tvl:
            continue
        if fee_tvl_ratio < scaled_min_fee:
            continue
        daily_fee_usd = tvl * fee_tvl_ratio / 100.0
        # Absolute fee floor scales with timeframe: 30m pools are naturally small-TVL
        min_daily_fee = 20.0 if timeframe in ("5m", "30m", "1h") else 150.0
        if daily_fee_usd < min_daily_fee:
            record_pipeline_reject(PROFILE_DIR, mode, "min_daily_fee", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - absolute daily fees ${daily_fee_usd:.0f} too low (<${min_daily_fee:.0f}/day)")
            continue
        if volatility <= 0:
            continue
        if volatility > 15:
            record_pipeline_reject(PROFILE_DIR, mode, "volatility", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - volatility {volatility:.2f} too high (>15), IL risk exceeds fee capture")
            continue
        if base_organic < min_organic:
            continue
        if base_mcap < min_mcap:
            continue
        if base_holders < min_holders:
            continue
        if fee_tvl_ratio_change_pct < -40.0:
            record_pipeline_reject(PROFILE_DIR, mode, "yield_decline", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - yield declining {fee_tvl_ratio_change_pct:.0f}% (fee/TVL falling fast)")
            continue

        # Supply concentration safety gates
        top_holders_pct = float(base_token.get("top_holders_pct", 0) or 0)
        dev_balance_pct = float(base_token.get("dev_balance_pct", 0) or 0)
        if top_holders_pct > 60.0:
            record_pipeline_reject(PROFILE_DIR, mode, "top10_holders", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token top 10 holders own {top_holders_pct:.1f}% (>60%)")
            continue
        if dev_balance_pct > 20.0:
            record_pipeline_reject(PROFILE_DIR, mode, "dev_owns", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token dev owns {dev_balance_pct:.1f}% (>20%)")
            continue

        # Critical warnings and authority gates
        has_freeze = base_token.get("has_freeze_authority", False)
        has_mint = base_token.get("has_mint_authority", False)
        if has_freeze:
            record_pipeline_reject(PROFILE_DIR, mode, "freeze_authority", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token has freeze authority enabled")
            continue
        if has_mint:
            record_pipeline_reject(PROFILE_DIR, mode, "mint_authority", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token has mint authority enabled")
            continue

        # verified + jupshield gates (fail open if field absent — API may not always return them)
        is_verified = base_token.get("verified", True)
        if is_verified is False:
            record_pipeline_reject(PROFILE_DIR, mode, "unverified", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token not verified")
            continue
        jup_shield = base_token.get("jupshield_verified", base_token.get("jup_shield", True))
        if jup_shield is False:
            record_pipeline_reject(PROFILE_DIR, mode, "jupiter_shield", pool_address, base_token.get("address"), sol_is_x, pool_name)
            print(f"Skipping {pool_name} - Base token failed Jupiter shield")
            continue

        warnings = base_token.get("warnings", [])
        has_crit = False
        for w in warnings:
            if w.get("severity") in ["critical", "warning"]:
                has_crit = True
                record_pipeline_reject(PROFILE_DIR, mode, "critical_warning", pool_address, base_token.get("address"), sol_is_x, pool_name)
                print(f"Skipping {pool_name} - Base token has critical warning: {w.get('message')}")
                break
        if has_crit:
            continue
            
        # Check smart wallets on this pool to boost score
        smart_wallets_count = check_smart_wallets_on_pool(pool_address)
        # Base score: organic + active-TVL yield + smart-wallet presence, minus volatility (IL risk).
        # fee_active_tvl_ratio used over fee_tvl_ratio: measures fees vs only active liquidity near
        # current bin — more accurate signal of real yield per capital at risk.
        # Momentum term added later in the valid_candidates loop once m5/h1 are fetched.
        score = base_organic + (fee_active_tvl_ratio * 10) + (smart_wallets_count * 15) - (volatility * 1.5)
        if fee_tvl_ratio_change_pct > 30:
            score += 10  # yield accelerating — pool gaining traction

        candidates.append({
            "pool": pool_address,
            "name": pool_name,
            "base_symbol": base_token.get("symbol"),
            "base_mint": base_token.get("address"),
            "tvl": tvl,
            "fee_tvl_ratio": fee_tvl_ratio,
            "fee_active_tvl_ratio": fee_active_tvl_ratio,
            "fee_tvl_ratio_change_pct": fee_tvl_ratio_change_pct,
            "volatility": volatility,
            "bin_step": bin_step,
            "organic_score": base_organic,
            "mcap": base_mcap,
            "holders": base_holders,
            "sol_is_x": sol_is_x,
            "score": score
        })

    candidates.sort(key=candidate_pick_key, reverse=True)
    print(f"Surviving candidates: {len(candidates)}")
    for c in candidates[:5]:
        print(f"- {c['name']} (Score: {c['score']:.1f}, TVL: ${c['tvl']:,.0f}, Vol: {c['volatility']:.2f})")

    if not candidates:
        print("No pools survived safety filters.")
        sys.exit(0)

    # 3z. Bound the blocklists before reading them. See DEV_BLOCKLIST_MAX.
    prune_blocklists()

    # 4. Check already open positions — filter valid candidates
    open_pos = get_open_positions()
    open_pools = {op["pool"] for op in open_pos}
    open_base_mints = {op.get("base_mint") for op in open_pos if op.get("base_mint")}
    open_base_symbols = {op.get("base_symbol", "").upper() for op in open_pos if op.get("base_symbol")}

    # One local cache read per batch; the per-pool gate binds it to the live
    # close journal below. Missing/stale cash leaves existing checks intact.
    cash_raw, _, cash_code = run_command('redis-cli get "sol:dlmm:cash_history"', timeout=2)
    try:
        cash_history_cache = json.loads(cash_raw) if cash_code == 0 else {}
    except (ValueError, TypeError):
        cash_history_cache = {}
    valid_candidates = []
    for c in candidates:
        if c["pool"] in open_pools:
            record_pipeline_reject(PROFILE_DIR, mode, "active_pool_position", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - already have an active position in this pool")
            continue
        if c["base_mint"] and c["base_mint"] in open_base_mints:
            record_pipeline_reject(PROFILE_DIR, mode, "token_exposure_mint", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - already exposed to token {c['base_symbol']} (mint match)")
            continue
        if c["base_symbol"].upper() in open_base_symbols:
            record_pipeline_reject(PROFILE_DIR, mode, "token_exposure_symbol", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - already exposed to token {c['base_symbol']} (symbol match)")
            continue
        # Pulse journals a conflict instead of refusing it unless PULSE_PVP_REJECT
        # (shipped as pulse_pvp_reject) is true; dlmm_stats.py --relaxed pvp.
        if check_pvp_conflict(c["base_symbol"], c["base_mint"]):
            if mode == "pulse" and not relaxed_gates.pvp_reject(c):
                relaxed_gates.add_tag(c, "pvp", {"conflict": True})
                print(f"PvP symbol conflict: {c['name']} admitted, pulse journals it only (relaxed)")
            else:
                record_pipeline_reject(PROFILE_DIR, mode, "pvp", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - PvP symbol conflict detected")
                continue
        cooldown_val, _, _ = run_command(f"redis-cli get \"sol:dlmm:cooldown:{c['base_symbol'].upper()}\"")
        if cooldown_val and cooldown_val != "(nil)":
            ttl_out, _, _ = run_command(f"redis-cli ttl \"sol:dlmm:cooldown:{c['base_symbol'].upper()}\"")
            ttl_mins = int(ttl_out) // 60 if ttl_out and ttl_out.lstrip("-").isdigit() else "?"
            record_pipeline_reject(PROFILE_DIR, mode, "reentry_cooldown", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - re-entry cooldown active ({ttl_mins}m remaining, reason: {cooldown_val[:60]})")
            continue
        # Mint-keyed cooldown: the symbol key above is evadable (a rug that
        # relaunches under a new ticker keeps its mint history; an unrelated
        # token sharing the ticker inherits a cooldown it never earned). The
        # monitor sets both keys on close; check both here.
        if c.get("base_mint"):
            mint_cd, _, _ = run_command(f"redis-cli get \"sol:dlmm:cooldown:mint:{c['base_mint']}\"")
            if mint_cd and mint_cd != "(nil)":
                record_pipeline_reject(PROFILE_DIR, mode, "mint_cooldown", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - mint cooldown active (reason: {mint_cd[:60]})")
                continue
            # Rug blacklist (mint) — set by the monitor on catastrophic closes
            # as one TTL'd key per mint (RUG_BLACKLIST_TTL_DAYS, default 7d).
            # It was a permanent SADD until 2026-08-07; see the monitor's
            # RUG_BLACKLIST_TTL_SEC comment for why it had to start expiring.
            bl_mint, _, _ = run_command(f"redis-cli get \"sol:dlmm:blocklist:mint:{c['base_mint']}\"")
            if bl_mint and bl_mint != "(nil)":
                bl_ttl, _, _ = run_command(f"redis-cli ttl \"sol:dlmm:blocklist:mint:{c['base_mint']}\"")
                ttl_h = int(bl_ttl) // 3600 if bl_ttl and bl_ttl.lstrip("-").isdigit() else "?"
                record_pipeline_reject(PROFILE_DIR, mode, "rug_blacklist", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - mint is rug-blacklisted ({ttl_h}h remaining, reason: {bl_mint[:60]})")
                continue
        # Dev blocklist: the daemon ships the Jupiter deployer wallet as `dev`; a deployer that
        # already rugged us does not get another deploy for the window the
        # monitor set. Missing dev = unknown, passes (fail-open).
        # One TTL'd key per wallet, not a SADD set — it was the latter until
        # 2026-08-12, which meant every wallet it ever held was banned forever;
        # see DEV_BLOCKLIST_TTL_SEC in the monitor for what that cost.
        if c.get("dev"):
            bl_dev, _, _ = run_command(f"redis-cli get \"sol:dlmm:blocklist:dev:{c['dev']}\"")
            if bl_dev and bl_dev != "(nil)":
                dev_ttl, _, _ = run_command(f"redis-cli ttl \"sol:dlmm:blocklist:dev:{c['dev']}\"")
                dev_ttl_h = int(dev_ttl) // 3600 if dev_ttl and dev_ttl.lstrip("-").isdigit() else "?"
                record_pipeline_reject(PROFILE_DIR, mode, "dev_blocklist", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - deployer {c['dev'][:8]}… is dev-blocklisted "
                      f"({dev_ttl_h}h remaining, reason: {bl_dev[:60]})")
                continue
        # Pool-level cooldown (repeat-deploy churn guard, set post-deploy below).
        pool_cd, _, _ = run_command(f"redis-cli get \"sol:dlmm:cooldown:pool:{c['pool']}\"")
        if pool_cd and pool_cd != "(nil)":
            record_pipeline_reject(PROFILE_DIR, mode, "pool_cooldown", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - pool cooldown active (reason: {pool_cd[:60]})")
            continue
        # Pool memory: closes on this exact pool are journaled to
        # sol:dlmm:history:pool:<pool> by the monitor. Two or more past closes
        # netting at or below POOL_MEMORY_NET_FLOOR_PCT = this pool has really
        # cost us — hard skip. No history (fresh pool) passes untouched.
        hist_raw, _, hist_code = run_command(f"redis-cli lrange \"sol:dlmm:history:pool:{c['pool']}\" 0 9")
        cash_loss = negative_pool_cash(cash_history_cache, c['pool'], hist_raw, time.time()) if hist_code == 0 else None
        if cash_loss is not None:
            if cash_loss.get("scope") == "each_of_latest_two":
                ban_h = max(0.0, (cash_loss["ban_until"] - time.time()) / 3600)
                record_pipeline_reject(PROFILE_DIR, mode, "pool_cash_two_negative", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - pool cash memory: latest two positions each lost at least "
                      f"{cash_loss['floor_sol']:.4f} SOL after costs (materiality floor: 0.002 SOL or 0.5% of "
                      f"deposit); block lifts 7d after the newer loss ({ban_h:.0f}h left)")
            else:
                record_pipeline_reject(PROFILE_DIR, mode, "pool_cash_upper_bound", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - pool cash memory: {cash_loss['closes']} closes, net cash upper bound {cash_loss['cash_upper_sol']:+.9f} SOL")
            continue
        # Kill-rule cohort for the V5 floor/decay (dlmm_stats.py --two-neg): an
        # entry the pre-V5 sign-only streak rule would have refused.
        if hist_code == 0 and negative_pool_cash(cash_history_cache, c['pool'], hist_raw, time.time(),
                                                 materiality=False) is not None:
            c["pool_cash_gate"] = {"v0_would_block": True}
            print(f"Pool cash memory: {c['name']} latest two losses are below the materiality floor "
                  "or older than 7d; not blocked (v0_would_block)")
        if hist_raw and hist_raw != "(nil)":
            past_pnls = []
            for line in hist_raw.splitlines():
                try:
                    past_pnls.append(float(json.loads(line).get("pnl_pct", 0)))
                except (ValueError, json.JSONDecodeError):
                    continue
            if len(past_pnls) >= 2 and sum(past_pnls) <= POOL_MEMORY_NET_FLOOR_PCT:
                record_pipeline_reject(PROFILE_DIR, mode, "pool_memory", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - pool memory: {len(past_pnls)} past closes marked {sum(past_pnls):+.1f}% PnL")
                continue
        # Momentum screen across ALL candidates (not just deploy winner).
        # Filters dumping tokens before ranking so the winner isn't a falling knife.
        m5, h1, h6, h24 = get_momentum(c["base_mint"])
        c["m5"] = m5
        c["h1"] = h1
        c["h6"] = h6
        c["h24"] = h24
        if m5 is not None and m5 < -5.0:
            record_reentry_blocked(PROFILE_DIR, mode, c, h1=h1)  # logging only
            record_pipeline_reject(PROFILE_DIR, mode, "momentum_m5_dump", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - dumping {m5:.1f}% in 5m (momentum screen)")
            continue
        # Pulse's h1 bar is off by default (PULSE_MAX_ENTRY_H1_DROP, shipped as
        # pulse_h1_bar_pct, 0 = off); other modes keep -15. dlmm_stats.py --relaxed h1.
        h1_bar = relaxed_gates.h1_bar(c) if mode == "pulse" else relaxed_gates.OLD_H1_BAR
        if h1 is not None and h1_bar is not None and h1 < h1_bar:
            record_pipeline_reject(PROFILE_DIR, mode, "momentum_h1", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
            print(f"Skipping {c['name']} - 1h trend {h1:.1f}% < {h1_bar:g}% (momentum screen)")
            continue
        h1_waiver = relaxed_gates.h1_tag(h1, h1_bar) if mode == "pulse" else None
        if h1_waiver:
            relaxed_gates.add_tag(c, "h1", h1_waiver)
            print(f"Momentum screen: {c['name']} 1h trend {h1:.1f}% admitted below the old -15% bar (relaxed)")
        # Multi-timeframe trend gate: reject sustained downtrends even when h1 looks positive
        # (dead-cat bounce). This is the gate that would have rejected the Joby -30% h24 entry.
        #
        # Turnover opts out of BOTH long horizons (mirrors
        # ModeParams.SkipLongHorizonMomentum in internal/meteora/screen.go — the
        # daemon's gate is the stricter of the two and rejects first, so opting
        # out there alone would change nothing). Its positions live 4-10 minutes,
        # which no 6h or 24h trend can reach; the m5/h1 legs above are the ones
        # that catch a token dying inside the hold, and they still apply. Live
        # 2026-08-13: 63 consecutive empty turnover batches, emptied by exactly
        # these two legs (BOIÚNA 6h -24.6%, MARIO64 24h -72.9%, CHAM 6h -79.7%),
        # while BOIÚNA itself offered three positive 5-6 minute closes inside
        # 26 minutes.
        skip_long_momentum = mode == "turnover"
        # Pulse has its own h6 bar (PULSE_MAX_ENTRY_H6_DROP_PCT, default off, shipped
        # on the candidate as pulse_h6_bar_pct with 0 = off); other modes keep -12.
        h6_bar = downtrend_h6_bar(mode, c, MAX_ENTRY_H6_DROP)
        if h6 is not None and h6_bar is not None and h6 < h6_bar and not skip_long_momentum:
            record_pipeline_reject(PROFILE_DIR, mode, "downtrend_h6", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"),
                                   extra={"h6_pct": h6, "h6_bar_pct": h6_bar})
            print(f"Skipping {c['name']} - 6h trend {h6:.1f}% < {h6_bar}% (downtrend gate)")
            continue
        # Pulse has its own h24 bar (PULSE_MAX_ENTRY_H24_DROP_PCT, default -50,
        # shipped on the candidate as pulse_h24_bar_pct); other modes keep -25.
        h24_bar = downtrend_h24_bar(mode, c, MAX_ENTRY_H24_DROP)
        if h24 is not None and h24 < h24_bar and not skip_long_momentum:
            record_pipeline_reject(PROFILE_DIR, mode, "downtrend_h24", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"),
                                   extra={"h24_pct": h24, "h24_bar_pct": h24_bar})
            print(f"Skipping {c['name']} - 24h trend {h24:.1f}% < {h24_bar}% (downtrend gate)")
            continue
        # Kill-rule cohort (dlmm_stats.py --h24): admitted only by pulse's relaxed bar.
        waiver = None if skip_long_momentum else downtrend_waiver_tag(mode, h24, MAX_ENTRY_H24_DROP)
        if waiver:
            c["downtrend_gate"] = waiver
            print(f"Downtrend gate: {c['name']} 24h trend {h24:.1f}% admitted by the pulse bar {h24_bar}% (h24_waived)")
        # Kill-rule cohort (dlmm_stats.py --h6): admitted only by pulse's relaxed h6 bar.
        h6_waiver = None if skip_long_momentum else downtrend_h6_waiver_tag(mode, h6, MAX_ENTRY_H6_DROP)
        if h6_waiver:
            c["downtrend_gate"] = {**(c.get("downtrend_gate") or {}), **h6_waiver}
            print(f"Downtrend gate: {c['name']} 6h trend {h6:.1f}% admitted by the pulse bar "
                  f"{'off' if h6_bar is None else str(h6_bar) + '%'} (h6_waived)")
        # Momentum term: reward up-trend, penalize weak. Clamped so it tunes ranking,
        # never dominates organic/yield. h1 weighted heavier than noisy m5.
        mom_adj = 0.0
        if h1 is not None:
            mom_adj += max(-10.0, min(10.0, h1))
        if m5 is not None:
            mom_adj += max(-5.0, min(5.0, m5)) * 0.5
        c["score"] += mom_adj
        c["momentum_adj"] = round(mom_adj, 1)
        intended_strategy = cli.strategy or (select_batch_strategy(c, mode) if batch_mode
                                             else params.get("STRATEGY", "spot"))
        if intended_strategy == "sol_bidask":
            try:
                sol_bidask_bins(c.get("bin_step", 100))
            except ValueError as error:
                record_pipeline_reject(PROFILE_DIR, mode, "strategy_geometry", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - {error}")
                continue
        valid_candidates.append(c)

    if not valid_candidates:
        print("No candidates available for deployment (already exposed to all winners).")
        sys.exit(0)

    # Re-rank after momentum adjustment so winner / analyze-only reflect final score.
    valid_candidates.sort(key=candidate_pick_key, reverse=True)
    print("Re-ranked valid candidates (post-momentum):")
    for c in valid_candidates[:5]:
        print(f"- {c['name']} (Score: {c['score']:.1f}, Vol: {c['volatility']:.2f}, "
              f"m5: {c.get('m5')}, h1: {c.get('h1')}, mom_adj: {c.get('momentum_adj', 0)})")

    # --analyze-only: output valid candidates for AI review, then exit.
    # Candidates whose deploy range would require NEW bin-array init (non-refundable
    # rent) are excluded here so the AI only ever picks deployable, rent-free pools.
    # Ranking/scoring is untouched — this is a pure deployability filter on top of it,
    # so the best *deployable* candidate still wins. Fails OPEN: a pool is dropped only
    # when the read-only check positively confirms it needs init.
    if cli.analyze_only:
        soul_strat = cli.strategy or params.get("STRATEGY", "spot")
        bins_by_candidate = {}
        deployable_candidates = []
        for c in valid_candidates:
            if soul_strat == "stage_aware":
                _, bb, _, _ = select_stage_strategy(deploy_sol, c["volatility"], c.get("bin_step", 100), mode=mode)
            elif soul_strat == "sol_bidask":
                bb = sol_bidask_bins(c.get("bin_step", 100))
            else:
                c_bin_step_pct = max(c.get("bin_step", 100), 1) / 100.0
                c_phys = int((c["volatility"] * 2.5) / c_bin_step_pct)
                c_lin = int(MIN_BINS_BELOW + (c["volatility"] / 5.0) * (MAX_BINS_BELOW - MIN_BINS_BELOW))
                bb = max(MIN_BINS_BELOW, min(MAX_BINS_BELOW, max(c_phys, c_lin // 2)))
            bins_by_candidate[c["pool"]] = bb
            # Probe the deploy shape: one-sided on SOL's side for sol_bidask
            # (below when SOL=Y, above when SOL=X), else the symmetric superset.
            if soul_strat == "sol_bidask":
                if c.get("sol_is_x", False):
                    cov = check_bin_coverage(c["pool"], 0, bb)
                else:
                    cov = check_bin_coverage(c["pool"], bb, 0)
            else:
                cov = check_bin_coverage(c["pool"], bb, bb)
            if cov is not None and not cov.get("deployable", True):
                record_pipeline_reject(PROFILE_DIR, mode, "bin_array_rent", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - deploy range needs {cov.get('missing', 0)} new bin-array init "
                      f"(~{cov.get('totalFee', 0):.4f} SOL non-refundable rent) — excluded from AI pick")
                continue
            if cov is not None:
                c["bin_coverage_ok"] = True
            deployable_candidates.append(c)

        if not deployable_candidates:
            print("No candidates deployable without new bin-array init (all ranges would incur non-refundable rent).")
            sys.exit(0)

        # Build bins_rationale so AI understands what drove each bin count
        bins_rationale = {}
        for c in deployable_candidates:
            bb = bins_by_candidate[c["pool"]]
            bsp = max(c.get("bin_step", 100), 1) / 100.0
            phys = int((c["volatility"] * 2.5) / bsp)
            lin = int(MIN_BINS_BELOW + (c["volatility"] / 5.0) * (MAX_BINS_BELOW - MIN_BINS_BELOW))
            method = "floor" if bb == MIN_BINS_BELOW else ("physics" if phys >= lin // 2 else "linear")
            bins_rationale[c["pool"]] = {
                "bins": bb,
                "coverage_pct": round(bb * bsp, 1),
                "method": method,
                "bin_step": c.get("bin_step", 100),
            }

        print("ANALYZE_ONLY_OUTPUT:" + json.dumps({
            "candidates": deployable_candidates,
            "deploy_sol": deploy_sol,
            "soul_strategy": params.get("STRATEGY", "spot"),
            "bins_by_pool": {c["pool"]: bins_by_candidate[c["pool"]] for c in deployable_candidates},
            "bins_rationale": bins_rationale,
        }))
        sys.exit(0)

    # --pool override: AI specified which pool to deploy
    risk_sizing = None
    winner = None
    if cli.pool:
        for c in valid_candidates:
            if c["pool"] == cli.pool:
                winner = c
                break
        if not winner:
            print(f"Error: --pool {cli.pool} not found in valid candidates. Aborting.")
            sys.exit(1)
    else:
        # Auto-pick: take the highest-scored candidate that is deployable rent-free.
        # Skip any whose range needs new bin-array init (non-refundable). Fail OPEN.
        # In batch mode the entry-timing indicator runs INSIDE this loop so a
        # timing-rejected pick falls back to the runner-up instead of wasting
        # the whole batch (the agent flow only ever checked its single pick).
        winner = None
        for c in valid_candidates:
            if batch_mode or getattr(cli, "from_signal", None):
                candidate_ticket, _ = risk_scaled_ticket(deploy_sol, c.get("score"), mode)
                if candidate_ticket == 0:
                    record_pipeline_reject(PROFILE_DIR, mode, "risk_ticket_min", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                    print(f"Skipping {c['name']} - risk-scaled ticket below minimum; no size increase")
                    continue
            v = c["volatility"]
            bsp = max(c.get("bin_step", 100), 1) / 100.0
            # Probe the range the RESOLVED strategy will actually deploy —
            # sol_bidask ladders are wider/one-sided vs the symmetric spot
            # superset, and probing the wrong shape lets a deploy hit
            # unprobed bin-array init rent.
            prospective = cli.strategy or (select_batch_strategy(c, mode) if batch_mode else params.get("STRATEGY", "spot"))
            if prospective == "sol_bidask":
                bb = sol_bidask_bins(c.get("bin_step", 100))
                # Ladder sits on SOL's side: below when SOL=Y, above when SOL=X.
                if c.get("sol_is_x", False):
                    cov = check_bin_coverage(c["pool"], 0, bb)
                else:
                    cov = check_bin_coverage(c["pool"], bb, 0)
            else:
                bp = int((v * 2.5) / bsp)
                bl = int(MIN_BINS_BELOW + (v / 5.0) * (MAX_BINS_BELOW - MIN_BINS_BELOW))
                bb = max(MIN_BINS_BELOW, min(MAX_BINS_BELOW, max(bp, bl // 2)))
                cov = check_bin_coverage(c["pool"], bb, bb)
            if cov is not None and not cov.get("deployable", True):
                record_pipeline_reject(PROFILE_DIR, mode, "bin_array_rent", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                print(f"Skipping {c['name']} - deploy range needs {cov.get('missing', 0)} new bin-array init "
                      f"(~{cov.get('totalFee', 0):.4f} SOL non-refundable rent)")
                continue
            if batch_mode and params.get("INDICATORS_ENABLED"):
                preset = params.get("INDICATORS_PRESET", "supertrend_or_rsi")
                confirmed = check_local_indicators(c["pool"], c["base_mint"], "entry", preset, timeframe)
                if confirmed is False:
                    record_pipeline_reject(PROFILE_DIR, mode, "entry_timing", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                    print(f"Skipping {c['name']} - entry timing check ({preset}) rejected for base token {c['base_symbol']}")
                    continue
                elif confirmed is None:
                    print(f"Entry timing: indicator data unavailable for {c['base_symbol']} — proceeding on other gates (fail-open).")
            if batch_mode:
                rejection = predeploy_live_gate_reject(c, deploy_sol, timeframe)
                if rejection:
                    evidence = exit_liquidity_reject_evidence(c)
                    if evidence is not None:
                        record_pipeline_reject(PROFILE_DIR, mode, "exit_liquidity_floor", c.get("pool"), c.get("base_mint"),
                                               c.get("sol_is_x"), c.get("name"), extra=evidence)
                        print(f"Skipping {c['name']} - live gate rejected: {rejection}")
                        continue
                    record_pipeline_reject(PROFILE_DIR, mode, "live_gate", c.get("pool"), c.get("base_mint"), c.get("sol_is_x"), c.get("name"))
                    print(f"Skipping {c['name']} - live gate rejected: {rejection}")
                    continue
                thin = thin_liquidity_evidence(c, mode)
                if thin is not None:
                    record_thin_liquidity_shadow(PROFILE_DIR, mode, c, thin)
                    record_pipeline_reject(PROFILE_DIR, mode, "thin_liquidity", c.get("pool"), c.get("base_mint"),
                                           c.get("sol_is_x"), c.get("name"), extra=thin)
                    print(f"Skipping {c['name']} - thin liquidity: ${thin['liquidity_usd']:,.0f} "
                          f"below PULSE_LIQ_MIN_USD ${thin['liq_min_usd']:,.0f}")
                    continue
            winner = c
            break
        if not winner:
            print("No candidates deployable (risk sizing / bin-array rent / entry timing rejected every candidate).")
            sys.exit(0)

    if batch_mode:
        others = ", ".join(c["base_symbol"] for c in valid_candidates if c is not winner) or "none"
        print(f"BATCH_PICK: {winner['base_symbol']} (score {winner['score']:.1f}) over [{others}]")

    # Apply the same risk budget to both signal paths. A pool override
    # must not bypass it, and the minimum ticket must not undo the reduction.
    if batch_mode or getattr(cli, "from_signal", None):
        original_deploy = deploy_sol
        deploy_sol, risk_multiplier = risk_scaled_ticket(deploy_sol, winner.get("score"), mode)
        if deploy_sol == 0:
            record_signalled_reject(PROFILE_DIR, cli, mode, "risk_ticket_min", winner)
            print("Aborting: risk-scaled ticket below minimum; no size increase")
            sys.exit(0)
        if risk_multiplier < 1.0:
            print(f"Risk-scaled ticket: {winner['base_symbol']} score {winner['score']:.1f} "
                  f"-> {risk_multiplier:.2f}x ({original_deploy:.2f} -> {deploy_sol:.2f} SOL)")
        risk_sizing = {
            "version": 1, "source": "from_batch" if batch_mode else "from_signal",
            "mode": mode, "input_score": winner.get("_conviction_input_score"),
            "adjusted_score": winner.get("score"),
            "score_adjustment": winner.get("_conviction_adj"),
            "adjustment_notes": list(winner.get("_conviction_notes", [])),
            "requested_ticket_sol": original_deploy, "multiplier": risk_multiplier,
            "accepted_ticket_sol": deploy_sol,
            "minimum_entry_lamports": CASH_POLICY["minimum_entry_lamports"],
            # Score-band experiment: the rest of what decided this size.
            # requested_ticket_sol is compute_deploy_amount(wallet_native_sol).
            "conviction_floor": conviction_floor(mode, winner),
            "conviction_sizing_floor": CONVICTION_SIZING_FLOOR.get(mode, 12.0),
            "wallet_native_sol": sol_balance,
            "entry_route": entry_route_label(cli, batch_mode),
        }
        # Ticket ceiling (resolve_ticket_cap). requested_ticket_sol is already
        # capped; this records whether the cap was what bound it.
        uncapped_base = compute_deploy_amount(sol_balance, ceil=MAX_TICKET_SOL_DEFAULT)
        risk_sizing.update(ticket_cap_sol=ticket_cap, ticket_cap_source=ticket_cap_source,
                           uncapped_base_ticket_sol=uncapped_base,
                           ticket_capped=uncapped_base > ticket_cap)

    # 5. Indicators Check (batch mode already ran this inside the pick loop)
    if params.get("INDICATORS_ENABLED") and not batch_mode:
        preset = params.get("INDICATORS_PRESET", "supertrend_or_rsi")
        confirmed = check_local_indicators(winner["pool"], winner["base_mint"], "entry", preset, timeframe)
        if confirmed is False:
            record_signalled_reject(PROFILE_DIR, cli, mode, "entry_timing", winner)
            print(f"Aborting deploy: entry timing check ({preset}) rejected for base token {winner['base_symbol']}.")
            sys.exit(0)
        elif confirmed is None:
            print(f"Entry timing: indicator data unavailable for {winner['base_symbol']} — proceeding on other gates (fail-open).")

    # 6. Deploy Position
    # Batch auto-picks already passed this gate inside the runner-up loop.
    # All other picks use the same source/thresholds before any entry swap.
    if not winner.get("base_mint"):
        record_signalled_reject(PROFILE_DIR, cli, mode, "no_base_mint", winner)
        print(f"Aborting deploy: {winner['name']} has no base_mint resolved — cannot guarantee auto-swap on exit.")
        sys.exit(1)
    if not batch_mode or cli.pool:
        rejection = predeploy_live_gate_reject(winner, deploy_sol, timeframe)
        if rejection:
            evidence = exit_liquidity_reject_evidence(winner)
            # Same labels as the batch pick loop: the exit floor when that is what fired,
            # else the generic live gate (momentum, fee/TVL freshness, impact...).
            record_signalled_reject(PROFILE_DIR, cli, mode, "exit_liquidity_floor" if evidence is not None else "live_gate",
                                    winner, extra=evidence)
            print(f"Aborting deploy: live gate rejected: {rejection}")
            sys.exit(0)
        thin = thin_liquidity_evidence(winner, mode)
        if thin is not None:
            record_thin_liquidity_shadow(PROFILE_DIR, mode, winner, thin)
            record_pipeline_reject(PROFILE_DIR, mode, "thin_liquidity", winner.get("pool"), winner.get("base_mint"),
                                   winner.get("sol_is_x"), winner.get("name"), extra=thin)
            print(f"Aborting deploy: thin liquidity: ${thin['liquidity_usd']:,.0f} "
                  f"below PULSE_LIQ_MIN_USD ${thin['liq_min_usd']:,.0f}")
            sys.exit(0)

    # Pulse liquidity-scaled ticket, on the risk-sized paths only. It runs after
    # the live gate on purpose: the signal paths only learn the pool's live depth
    # there. Halving lowers the price impact the gate already accepted. With the
    # thin-liquidity refusal on, known depth under its bar never reaches here, so
    # the halving covers unknown depth (and known depth when PULSE_LIQ_MIN_USD=0).
    if risk_sizing is not None:
        # The upsize may spend only what the wallet holds over the reserve and
        # the rent allowance, the same cash rule as the base ticket's check.
        cash_cap = sol_balance - (CASH_POLICY['native_reserve_lamports']
                                  + CASH_POLICY['entry_rent_allowance_lamports']) / 1e9
        liq_ticket, liq_sizing = liquidity_scaled_ticket(deploy_sol, winner, mode, cash_cap_sol=cash_cap)
        if liq_sizing is not None:
            if liq_sizing["liq_up"]:
                print(f"Liquidity-scaled ticket: {winner['base_symbol']} pool liquidity "
                      f"${liq_sizing['liquidity_usd']:,.0f} (x{PULSE_LIQ_UP_MULT} at or above "
                      f"${liq_sizing['liq_up_usd']:,.0f}) -> {deploy_sol:.2f} -> {liq_ticket:.2f} SOL"
                      + (" (cash-capped)" if liq_sizing["liquidity_clamped"] else ""))
            if liq_sizing["liquidity_scaled"]:
                depth = liq_sizing["liquidity_usd"]
                depth = "unknown" if depth is None else f"${depth:,.0f}"
                print(f"Liquidity-scaled ticket: {winner['base_symbol']} pool liquidity {depth} "
                      f"(half below ${liq_sizing['liq_half_usd']:,.0f}) -> {deploy_sol:.2f} -> {liq_ticket:.2f} SOL"
                      + (" (clamped to minimum)" if liq_sizing["liquidity_clamped"] else ""))
            deploy_sol = liq_ticket
            risk_sizing.update(liq_sizing)
            risk_sizing["accepted_ticket_sol"] = deploy_sol

    # Final ticket ceiling on every path. The base ticket is already capped, so
    # this only lowers, never raises: a guard against any later step growing it.
    if deploy_sol > ticket_cap:
        print(f"Ticket cap: {deploy_sol:.2f} -> {ticket_cap:.2f} SOL ({ticket_cap_source})")
        deploy_sol = ticket_cap
        if risk_sizing is not None:
            risk_sizing["ticket_capped"] = True
            risk_sizing["accepted_ticket_sol"] = deploy_sol

    print(f"\n🚀 WINNING CANDIDATE: {winner['name']} ({winner['pool']})")

    vol = winner["volatility"]
    bin_step = winner.get("bin_step", 100)
    # Physics-based: cover 2.5x daily volatility in price range
    # bin_step is in bps (e.g. 100 = 1% per bin); higher bin_step = fewer bins for same coverage
    bin_step_pct = max(bin_step, 1) / 100.0
    bins_physics = int((vol * 2.5) / bin_step_pct)
    bins_linear = int(MIN_BINS_BELOW + (vol / 5.0) * (MAX_BINS_BELOW - MIN_BINS_BELOW))
    bins_below = max(MIN_BINS_BELOW, min(MAX_BINS_BELOW, max(bins_physics, bins_linear // 2)))

    entry_id = uuid.uuid4().hex
    strategy = cli.strategy
    if not strategy and batch_mode:
        # The agent used to choose the strategy per pick; in batch mode the
        # deterministic table takes that role, with SOUL.md as the fallback.
        strategy = select_batch_strategy(winner, mode)
        if strategy:
            print(f"Batch strategy: {strategy} (deterministic pick table)")
    if not strategy:
        strategy = params.get("STRATEGY", "spot")
    slippage_bps = params.get("SLIPPAGE_BPS", 1000)
    
    # SOL goes in the slot matching pool orientation (executor: amountX->tokenX).
    sol_is_x = winner.get("sol_is_x", False)
    if sol_is_x:
        amount_x = deploy_sol
        amount_y = 0
    else:
        amount_x = 0
        amount_y = deploy_sol
    bins_above = 0
    strategy_type = "spot"

    if strategy == "single_sided_reseed":
        # Swaps SOL for base token first to deploy token-only Bid-Ask
        print(f"Strategy: single_sided_reseed (token-only Bid-Ask). Swapping {deploy_sol} SOL to base token {winner['base_symbol']} first...")
        swap_cmd = f"DLMM_ENTRY_ID={entry_id} node {EXECUTOR_PATH} swap SOL {winner['base_mint']} {deploy_sol}"
        swap_res, swap_err = run_swap_with_retry(swap_cmd)
        if not swap_res or not swap_res.get("success"):
            print(f"Pre-LP Swap failed: {swap_err or swap_res.get('error') if swap_res else 'No response'}. Aborting deploy.")
            sys.exit(1)
        
        # Wait for confirmation and verify balance
        time.sleep(5)
        bal_data, bal_err = run_command_json(f"node {EXECUTOR_PATH} spl-balance {winner['base_mint']}")
        if not bal_data or bal_data.get("balance", 0) <= 0:
            print("Failed to acquire base token balance for Bid-Ask LP deployment. Aborting.")
            sys.exit(1)
            
        base_bal = float(bal_data.get("balance", 0))
        # Base token occupies the slot opposite SOL (base is tokenY when sol_is_x).
        # The range must sit on the base-token side of the price: DLMM bins
        # above the active bin hold tokenX, bins below hold tokenY. A
        # token-only deposit into the wrong side lands ZERO liquidity — the
        # tx succeeds, rent is paid, and the swapped bag strands in the
        # wallet (2026-07-12 SCAM deploy: bins_below=57/above=0 with X-only
        # amounts produced an empty position while 27k SCAM sat unhedged).
        if sol_is_x:
            # Base is tokenY: sell ladder sits BELOW the active bin.
            amount_x = 0
            amount_y = base_bal
            bins_above = 0
        else:
            # Base is tokenX: sell ladder sits ABOVE the active bin.
            amount_x = base_bal
            amount_y = 0
            bins_above = bins_below
            bins_below = 0
        strategy_type = "bid_ask"
        print(f"Acquired {base_bal} {winner['base_symbol']}. Ready to deploy token-only Bid-Ask "
              f"(bins_below: {bins_below}, bins_above: {bins_above}).")
        
    elif strategy == "custom_ratio_spot":
        # Symmetric range: equal bins above and below for balanced in-range time
        # bins_below already set by volatility; bins_above mirrors it for symmetric coverage
        # NOTE: SOL-only deposit means the SDK fills bins <= active only — the
        # upper half of this range holds NO liquidity, so pumps earn no fees.
        # balanced_tight is the two-sided fix; keep this for A/B comparison.
        bins_above = bins_below
        strategy_type = "spot"
        print(f"Strategy: custom_ratio_spot (symmetric Spot). bins_below: {bins_below}, bins_above: {bins_above}.")

    elif strategy == "balanced_tight":
        # Two-sided tight range. custom_ratio_spot deposits SOL only and the
        # SDK cannot seed bins above the active price without base token, so
        # its "symmetric" range is really a one-sided bid ladder: pumps earn
        # nothing while dumps fill every SOL bin. Here half the deploy is
        # pre-swapped to base token so BOTH sides hold liquidity — a rising
        # price sells the token side bin-by-bin into SOL (realized profit on
        # the way up) and both directions pay fees. Tight width because fee
        # share scales inversely with bin count (40-bin spreads earned little per bin);
        # the monitor's OOR re-center handles range breaks better than
        # wide-range insurance. The swap itself runs AFTER the pre-deploy
        # gates below so an aborted deploy never strands a fresh token bag.
        bins_below = max(10, min(15, int((vol * 1.2) / bin_step_pct) or 12))
        bins_above = bins_below
        strategy_type = "spot"
        print(f"Strategy: balanced_tight (two-sided tight Spot). bins_below: {bins_below}, bins_above: {bins_above}.")

    elif strategy == "stage_aware":
        # Capital-stage selection: strategy + bin width scale with deploy size (SOL-only).
        stage_label, bins_below, bins_above, strategy_type = select_stage_strategy(deploy_sol, vol, bin_step, mode=mode)
        print(f"Strategy: stage_aware -> {stage_label} ({deploy_sol} SOL). "
              f"bins_below: {bins_below}, bins_above: {bins_above}, type: {strategy_type}.")

    elif strategy == "sol_bidask":
        # Single-sided SOL bid-ask ladder on the token's DOWNSIDE (no pre-swap,
        # zero token exposure at entry). bid_ask weights liquidity toward the
        # deep bins, so a flush fills into size at real discounts; a pump
        # leaves the position 100% SOL with nothing at risk. Wide coverage
        # (~-70%) trades per-bin fee share for surviving the moves that
        # bankrupted the tight two-sided book — the monitor's asymmetric OOR
        # rules (token-side fast fuse / SOL-side profit lock) do the exiting.
        #
        # Orientation matters (same trap as the 2026-07-12 SCAM deploy above):
        # bins below the active bin hold tokenY, bins above hold tokenX. The
        # SOL amount is already in the SOL slot from the default init; the
        # ladder must sit on SOL's side of the price. SOL=Y (usual): SOL
        # fills bins BELOW, and the token dumping walks the price DOWN into
        # them. SOL=X: SOL fills bins ABOVE, and the token dumping walks the
        # price (tokenY per SOL) UP into them. Putting the range on the wrong
        # side lands ZERO liquidity — tx succeeds, rent paid, empty position.
        bins_ladder = sol_bidask_bins(bin_step)
        if sol_is_x:
            bins_below = 0
            bins_above = bins_ladder
        else:
            bins_below = bins_ladder
            bins_above = 0
        strategy_type = "bid_ask"
        print(f"Strategy: sol_bidask (SOL-only Bid-Ask ladder, SOL is token{'X' if sol_is_x else 'Y'}). "
              f"bins_below: {bins_below}, bins_above: {bins_above} "
              f"(~{(1 - (1 + max(bin_step,1)/10000.0) ** -bins_ladder) * 100:.0f}% downside coverage).")

    # balanced_tight acquires its token side only now — after every abort-able
    # gate has passed — so a gate abort never leaves a swapped token stranded.
    if strategy == "balanced_tight":
        half_sol = deploy_sol / 2.0
        print(f"balanced_tight: swapping {half_sol} SOL to {winner['base_symbol']} for the ask side...")
        swap_res, swap_err = run_swap_with_retry(f"DLMM_ENTRY_ID={entry_id} node {EXECUTOR_PATH} swap SOL {winner['base_mint']} {half_sol}")
        if not swap_res or not swap_res.get("success"):
            print(f"Pre-LP swap failed: {swap_err or (swap_res.get('error') if swap_res else 'No response')}. Aborting deploy.")
            sys.exit(1)
        time.sleep(5)
        bal_data, bal_err = run_command_json(f"node {EXECUTOR_PATH} spl-balance {winner['base_mint']}")
        base_bal = float(bal_data.get("balance", 0) or 0) if bal_data else 0.0
        if base_bal <= 0:
            print("balanced_tight: no base token balance after swap — aborting deploy (monitor token sweep reclaims any partial fill).")
            sys.exit(1)
        # Base token occupies the slot opposite SOL (executor: amountX -> tokenX).
        if sol_is_x:
            amount_x, amount_y = half_sol, base_bal
        else:
            amount_x, amount_y = base_bal, half_sol
        print(f"balanced_tight: deploying {half_sol} SOL + {base_bal} {winner['base_symbol']} two-sided.")

    # A timed-out sender can still land. Adoption must retain the same risk
    # identity and learner inputs as normal registration after confirmation.
    # Measurement only (dlmm_stats.py --reentry): what preceded this entry on the
    # same mint. Never a gate; no prior close in 24h means no tag.
    try:
        reentry = reentry_tag(os.path.join(PROFILE_DIR, "memories", "dlmm_closes.jsonl"),
                              winner.get("base_mint"), time.time())
    except Exception:
        reentry = None
    if reentry:
        winner["reentry"] = reentry
    entry_context = {key: winner.get(key) for key in ("pair", "base_mint", "base_symbol", "sol_is_x", "dev")}
    if risk_sizing is not None:
        entry_context["risk_sizing"] = risk_sizing
    entry_context.update(entry_id=entry_id, pair=winner["name"], mode=mode, strategy=strategy, size_sol=deploy_sol,
                         signal={key: winner.get(key) for key in (
                             "score", "organic_score", "fee_tvl_ratio", "fee_active_tvl_ratio",
                             "volatility", "mcap", "holders", "tvl", "fee_pct",
                             "volume_tvl_ratio", "swap_count", "unique_traders",
                             "bot_holders_pct", "global_fees_sol", "bin_step",
                             "is_pvp", "h1", "relaxed",
                             "entry_live_gates", "pool_cash_gate", "downtrend_gate", "reentry", "fee_gate")
                             if winner.get(key) is not None})
    # Measurement only (dlmm_entry_fields): pool age, top-10 share, window volumes,
    # GMGN smart/KOL counts and the PvP flag, null when unknown. No gate reads them.
    entry_context["signal"].update(entry_fields(winner, time.time()))
    if mode == "pulse":
        # Below the old 0.05 fee bar: the PULSE_MIN_FEE_ACTIVE_TVL kill-rule cohort
        # (dlmm_stats.py --fee-gate). The daemon tags the candidate; fill it in if it did not.
        if "fee_gate" not in entry_context["signal"] and fee_gate_tag(winner):
            entry_context["signal"]["fee_gate"] = fee_gate_tag(winner)
        # Bot-holder band of this entry, for the PULSE_MAX_BOT_HOLDERS_PCT kill
        # rule (dlmm_stats.py --bot-band). The monitor copies `signal` onto the close.
        entry_context["signal"]["audit"] = bot_audit_tag(winner)
        # Exit profile this position will keep for life (PULSE_EXIT_PROFILE, the daemon's
        # pulse_exit_profile wins). The monitor reads it from the position, never the env,
        # so flipping the switch only changes NEW entries. dlmm_exit_profile.py.
        entry_context["exit_profile"] = entry_context["signal"]["exit_profile"] = \
            exit_profile.entry_profile(winner)
        print(f"Exit profile: {entry_context['exit_profile']}")
    context_env = "DLMM_ENTRY_CONTEXT=" + shlex.quote(json.dumps(entry_context))
    deploy_cmd = f"{context_env} node {EXECUTOR_PATH} deploy {winner['pool']} {amount_x} {amount_y} {bins_below} {bins_above} {strategy_type} {slippage_bps}"
    print(f"Running deploy: {deploy_cmd}")
    res, err = run_command_json(deploy_cmd)
    
    if not res:
        print(f"Deployment failed: {err}")
        sys.exit(1)

    if not res.get("success"):
        print(f"Deployment failed: {res.get('error')}")
        # Wide-range deploy can mint a position NFT before add-liquidity fails. If the
        # executor could not clean it up (orphan=true), it returns the stranded position
        # address. Register it in Redis so the monitor reconciliation loop reclaims (closes)
        # it next cycle instead of leaving an untracked 0-deposit zombie on-chain.
        orphan_pos = res.get("position") if res.get("orphan") else None
        if orphan_pos:
            run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{orphan_pos}\"")
            run_command(
                "redis-cli set \"sol:dlmm:position:%s\" '%s'" % (
                    orphan_pos,
                    json.dumps({
                        "pool": winner["pool"],
                        "pair": winner["name"],
                        "base_mint": winner["base_mint"],
                        "base_symbol": winner["base_symbol"],
                        "orphan": True,
                        "size_sol": 0.0,
                        "deployed_at": int(time.time()),
                        "note": "add-liquidity failed; empty NFT stranded — monitor must reclaim"
                    })
                )
            )
            print(f"⚠️ Orphan empty position {orphan_pos} registered in Redis for monitor reclaim.")
        sys.exit(1)

    position_address = res.get("position", "DRY_RUN_POSITION")
    tx_hash = res.get("txHash", "DRY_RUN_TX_HASH")

    # On-chain existence check before any DEPLOYED claim is trusted (2026-08-28,
    # the precondition project-restore-ai-role-2026-08-12 named before entry-side
    # LLM involvement: the executor's own "success" JSON was previously trusted
    # unconditionally, which is exactly the gap the 2026-07-06 fabricated-deploy
    # incident exploited). Bounded retry, not a hard gate — a real deploy can lag
    # the datapi index by a few seconds, and aborting here risks a duplicate
    # deploy against a position that may already be funded.
    is_dry_run = res.get("dryRun") or (res.get("dry_run") == True)
    verified = is_dry_run
    if not is_dry_run:
        for _ in range(3):
            v_data, _ = run_command_json(f"node {EXECUTOR_PATH} pnl {winner['pool']} {position_address}")
            if v_data and v_data.get("success"):
                verified = True
                break
            time.sleep(4)

    if not is_dry_run:
        record_deploy_verification(PROFILE_DIR, position_address, mode, verified)

    active_bin = bins_below
    active_price = 0.0
    ab_data, ab_err = run_command_json(f"node {EXECUTOR_PATH} active-bin {winner['pool']}")
    if ab_data:
        active_bin = ab_data.get("binId")
        active_price = float(ab_data.get("price", 0.0))

    ts = int(time.time())
    tracking_data = {
        "pool": winner["pool"],
        "pair": winner["name"],
        "base_mint": winner["base_mint"],
        "base_symbol": winner["base_symbol"],
        "entry_price": active_price,
        "entry_bin": active_bin,
        "bins_below": bins_below,
        "bins_above": bins_above,
        "bin_step": bin_step,
        "size_sol": deploy_sol,
        "deployed_at": ts,
        "tx_hash": tx_hash,
        "strategy": strategy,
        # Pool orientation — the monitor needs it to tell which OOR direction
        # is the token bag (SOL=Y: below range; SOL=X: above range).
        "sol_is_x": sol_is_x,
        "amount_x": amount_x,
        "amount_y": amount_y,
        "mode": mode,
        # Deployer wallet (daemon-enriched, may be absent) — a rug close adds
        # it to sol:dlmm:blocklist:dev:<wallet> so this deployer gets no further
        # deploy for DEV_BLOCKLIST_TTL_DAYS.
        "dev": winner.get("dev", ""),
        # Entry-time signal snapshot — the monitor copies this into the close
        # journal so dlmm_weights.py can learn which signals predict winners.
        "signal": entry_context["signal"],
        # What decided the size (score, floor, multiplier, tickets, wallet,
        # route) — the monitor copies it onto the close record.
        "risk_sizing": risk_sizing,
    }

    if not is_dry_run:
        run_command(f"redis-cli set \"sol:dlmm:position:{position_address}\" '{json.dumps(tracking_data)}'")
        run_command(f"redis-cli sadd \"sol:dlmm:active_positions\" \"{position_address}\"")
        print(f"Position saved to Redis: sol:dlmm:position:{position_address}")
        # Repeat-deploy churn guard: 3+ deploys into the same pool inside 24h
        # means we keep round-tripping it (deploy -> close -> re-signal) — put
        # the POOL on a 12h cooldown, independent of the symbol cooldown.
        deploys_key = f"sol:dlmm:deploys:{winner['pool']}"
        count_out, _, _ = run_command(f"redis-cli incr \"{deploys_key}\"")
        run_command(f"redis-cli expire \"{deploys_key}\" 86400")
        try:
            if int(count_out) >= 3:
                run_command(f"redis-cli set \"sol:dlmm:cooldown:pool:{winner['pool']}\" \"repeat-deploy churn ({count_out} deploys in 24h)\" ex 43200")
                print(f"🚫 Pool cooldown set: {count_out} deploys into {winner['name']} within 24h")
        except (ValueError, TypeError):
            pass

    # Shadow geometry study (coverage 0.35 live vs 0.40 candidate): both arms
    # from the anchor the executor built the live range on. Research output
    # only, after registration; it never changes this deploy.
    if strategy == "sol_bidask":
        shadow_anchor = res.get("entry_bin")
        anchor_kind = "executor_entry_bin"
        if type(shadow_anchor) is not int:
            shadow_anchor, anchor_kind = ab_data.get("binId") if ab_data else None, "post_deploy_active_bin"
        record_geometry_shadow(PROFILE_DIR, position=position_address, pool=winner["pool"], mode=mode,
                               strategy=strategy, bin_step=bin_step, active_bin=shadow_anchor,
                               anchor=anchor_kind, sol_is_x=sol_is_x, size_sol=deploy_sol,
                               live_bins_below=bins_below, live_bins_above=bins_above,
                               dry_run=bool(is_dry_run), bins_fn=sol_bidask_bins)

    ts_str = local_time_str()
    status_label = "🧪 DRY RUN DEPLOY" if is_dry_run else "🚀 DEPLOYED"
    report = render_deploy_card(status_label, ts_str, verified, winner, position_address, strategy,
                                deploy_sol, active_bin, bins_below, bins_above, active_price, timeframe,
                                tx_hash)
    print(report)
    # Guard renders its own status, then copies these exact pipeline values.
    emit_execution_receipt("\n".join(report.splitlines()[1:]), position_address, tx_hash, is_dry_run, verified)

if __name__ == "__main__":
    # Agent pipeline calls (--from-pool / --from-signal with DLMM_REPORT_SESSION) journal their
    # outcome for the AI route health probe (dlmm_ai_turns.py); every other run is unchanged.
    from dlmm_ai_turns import run_recorded
    run_recorded(main, sys.argv, PROFILE_DIR)
