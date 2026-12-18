"""Offline replay: python3 assets/skill/scripts/test_dlmm_guards.py."""
import ast
import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import textwrap
from types import SimpleNamespace
from unittest.mock import patch
import dlmm_monitor as monitor
import dlmm_pipeline as pipeline


def main():
    # API zero must not authorize withdrawal; funded refusals stay managed without
    # creating a false exit settlement. An atomic no-op is not a verified close.
    for result, live in [({"success":False,"funded":True}, True), ({"success":True,"txHashes":["sig"]}, True)]:
        with patch.object(monitor, "run_command_json", return_value=(result,None)) as cmd, \
             patch.object(monitor, "queue_settlement") as queue, \
             patch.object(monitor, "position_live_onchain", return_value=live), \
             patch.object(monitor, "position_residual_sol", return_value=0.12):
            res, err = monitor.close_position("position", empty_only=True, emergency_exit=True)
            assert not res["success"]
            assert "--empty-only" in cmd.call_args.args[0]
            queue.assert_not_called()

    # Replay production eligibility and cooldown handling before cash settlement.
    tree = ast.parse(Path(monitor.__file__).read_text())
    # Exercise the real risk classifiers and the normal close call: an ordinary
    # close must not acquire an emergency fill allowance just because it loses.
    risk_checks = [next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                        and ast.unparse(n.test) == predicate) for predicate in (
        "pnl_pct <= emergency_floor_pct",
        "price_change_m5 is not None and price_change_m5 <= RUG_M5_PCT",
        "pool_liquidity_usd is not None")]
    close_call = next(stmt for n in ast.walk(tree) if isinstance(n, ast.If)
                      and ast.unparse(n.test) == "close_reason" for stmt in n.body
                      if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call)
                      and isinstance(stmt.value.func, ast.Name)
                      and stmt.value.func.id == "close_position")
    for pnl, m5, liquidity, expected in [(-1.19, -24.3, 13979, True),
                                         (-16, None, 10000, True),
                                         (0, None, 6985, True),
                                         (-9, None, 10000, False),
                                         (0, None, None, False)]:
        with patch.object(monitor, "close_position", return_value=({"success": False}, None)) as close:
            scope = dict(vars(monitor), pnl_pct=pnl, price_change_m5=m5,
                         pool_liquidity_usd=liquidity, min_exit_liquidity_usd=7000,
                         stop_loss_pct=-8, emergency_floor_pct=-15, age_minutes_sl=30,
                         close_reason=None, emergency_close=False, emergency_reason=None,
                         pair="STRKT-SOL", pos_addr="position", env_prefix="",
                         wallet_address="wallet", is_dry_run_stored=False)
            with contextlib.redirect_stdout(io.StringIO()):
                exec(compile(ast.Module(body=[*risk_checks, close_call], type_ignores=[]),
                             "emergency-settlement-replay", "exec"), scope)
            assert close.call_args.kwargs["emergency_exit"] is expected
    reconciliation = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
                          and ast.unparse(n.test) == "api_available and blockchain_positions")
    # (reclaim verdict, API balance, targeted account read, adopted)
    for verdict, api_sol, live, adopted in [({"success":False,"funded":True}, 0, True, True),
                                            ({"success":False,"funded":False}, 0, True, False),
                                            ({"success":True}, 0, True, False),
                                            (None, 0.5, True, True),
                                            # stale API row for a settled close: never re-adopt
                                            (None, 0.5, False, False),
                                            # RPC unknown: still adopt, never strand an orphan
                                            (None, 0.5, None, True)]:
        writes = []
        def reclaim(*args, **kwargs):
            assert kwargs.get("empty_only") is True
            return verdict, None
        scope = dict(api_available=True, blockchain_positions={"pos":{"balances_sol":api_sol,"pool":"pool"}},
                     position_live_onchain=lambda _addr, _live=live: _live,
                     active_positions=[], get_position_metadata=lambda _:None,
                     cli=SimpleNamespace(report_only=False), wallet_address="wallet", now=100,
                     close_position=reclaim, recover_position_metadata=lambda *a:{"mode":"turnover","size_sol":0.12,"deployed_at":90},
                     run_command=lambda cmd:writes.append(cmd), get_active_positions=lambda:[], json=json)
        exec(compile(ast.Module(body=[reconciliation], type_ignores=[]), "orphan-replay", "exec"),scope)
        assert bool(writes) is adopted
        if adopted:
            assert scope["adopt_meta"]["size_sol"] == 0.12
            assert scope["adopt_meta"]["mode"] == "turnover"
            assert "dev" not in scope["adopt_meta"]

    churn = next(n.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == "is_turnover_churn" for t in n.targets))
    shortcuts = [n.test for n in ast.walk(tree) if isinstance(n, ast.If)
                 and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                         and c.func.id == "adverse_exit" for c in ast.walk(n.test))]
    assert len(shortcuts) == 0  # LP marks cannot authorize profit cooldowns
    ns = dict(mode_cd="turnover", strategy="sol_bidask", emergency_close=False,
              realized_sol=0.0015, rebalance_budget_ok=True, adverse_exit=monitor.adverse_exit)
    for reason, allowed in [("Fast-out dump exit (5m -8.6%, PnL +1.29%)", False),
                            ("Fast-out dump exit (5m -4.2%, PnL +16.50%)", False),
                            ("RUG velocity dump", False), ("Peak-giveback stop", False),
                            ("Sell pressure exit", False), ("Momentum exit", False),
                            ("Downtrend exit", False), ("Stop-loss", False),
                            ("Trailing take-profit", True), ("Take-profit", True),
                            ("Out of Range (above)", True)]:
        ns["reason_lower"] = reason.lower()
        for expression in [churn, *shortcuts]:
            assert eval(compile(ast.Expression(expression), "exit-policy", "eval"), ns) is allowed, reason
    for reason in ("Low yield", "Fee pace death"):
        ns["reason_lower"] = reason.lower()
        assert not eval(compile(ast.Expression(churn), "exit-policy", "eval"), ns)

    # Execute both real loss-streak branches with marked wins that later lost
    # cash (Normie +0.000218 mark / -0.001209247 cash), zero, and repeat losses.
    loss_branches = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                     and ast.unparse(n.test) == "realized_sol < 0"
                     and "loss_streak" in ast.unparse(n)]
    assert len(loss_branches) == 2
    for branch in loss_branches:
        for mark in (0.000218, 0.0, -0.001):
            writes = []
            def command(cmd):
                writes.append(cmd)
                return ("2" if "redis-cli get " in cmd else "", "", 0)
            scope = dict(realized_sol=mark, run_command=command,
                         loss_streak_key="sol:dlmm:loss_streak:TOKEN",
                         base_symbol_cd="TOKEN", cooldown_key="cooldown",
                         mint_cd_key="mint-cooldown", cooldown_secs=3600,
                         pnl_key="pnl", reason_lower="take-profit")
            with contextlib.redirect_stdout(io.StringIO()):
                exec(compile(ast.Module(body=[branch], type_ignores=[]),
                             "marked-profit-cooldown-replay", "exec"), scope)
            assert not any("redis-cli del " in cmd for cmd in writes), writes
            assert not any(cmd.endswith(" 900") for cmd in writes), writes
            if mark >= 0:
                assert not writes, writes
            else:
                assert any("redis-cli incr " in cmd for cmd in writes)
                assert (scope["cooldown_secs"] == 86400
                        or any(cmd.endswith(" 86400") for cmd in writes))
    assert not any(isinstance(n, ast.Assign) and ast.unparse(n) == "cooldown_secs = 900"
                   for n in ast.walk(tree))

    cli = SimpleNamespace(mode="turnover", from_batch=json.dumps([{"pool": "A"*32}]), from_signal=None)
    with patch.object(pipeline, "run_command", return_value=("1", "", 0)) as command:
        pipeline.defer_capacity_signals(cli)
        assert "turnover:" + "A"*32 in command.call_args.args[0]
        assert "sol:dlmm:capacity:wallet" in command.call_args.args[0]
        pipeline.defer_capacity_signals(cli, wallet=False)
        assert "sol:dlmm:capacity:turnover" in command.call_args.args[0]
        assert "sol:dlmm:capacity:wallet" not in command.call_args.args[0]
        assert "EXPIRE" in command.call_args.args[0] and "300" in command.call_args.args[0]
    cli.from_batch = None
    cli.from_signal = json.dumps({"pool": "B"*32})
    with patch.object(pipeline, "run_command", return_value=("1", "", 0)) as command:
        pipeline.defer_capacity_signals(cli)
        assert "turnover:" + "B"*32 in command.call_args.args[0]
    for payload in (None, "bad-json", "[]", '{"pool":"bad"}', '{"pool":"$(id)"}'):
        cli.from_signal = payload
        with patch.object(pipeline, "run_command") as command:
            pipeline.defer_capacity_signals(cli)
            command.assert_not_called()
    tree_pipeline = ast.parse(Path(pipeline.__file__).read_text())
    assert sum(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "defer_capacity_signals" for n in ast.walk(tree_pipeline)) == 4

    stale = "Stale ticket re-pin (60m in range, peak +0.63% never armed)"
    assert monitor.protect_tight_exit(stale, "turnover", -0.03, None) == (stale, True)
    assert monitor.protect_tight_exit(stale, "turnover", 0.5, None) == (stale, True)
    assert monitor.protect_tight_exit(stale, "multiday", 0.5, None) == (stale, False)
    # A stronger drawdown rule still takes precedence over the age reason.
    reason, protected = monitor.protect_tight_exit(stale, "turnover", -3, None)
    assert protected and "downtrend dump" in reason.lower()

    meta={}
    state=dict(updated_at=1000,unclaimed_fees_sol=0.001,balances_sol=0.1)
    assert monitor.observe_root_fee_pace(meta,state,1000)
    assert 'fee_pace_pct_30m' not in meta
    assert not monitor.observe_root_fee_pace(meta,dict(state,updated_at=1100),1100)
    assert monitor.observe_root_fee_pace(meta,dict(state,updated_at=2800,unclaimed_fees_sol=0.002),2800)
    assert abs(meta['fee_pace_pct_30m']-1)<1e-10
    assert not monitor.observe_root_fee_pace(meta,dict(state,updated_at=2800),3100)  # stale API sample
    assert monitor.observe_root_fee_pace(meta,dict(state,updated_at=2900,unclaimed_fees_sol=0),2900)
    assert 'fee_pace_pct_30m' not in meta  # claimed fees reset observation

    assert monitor.downside_floor_bins(100) == 23
    assert monitor.hold_block_reason({}, {"in_range": True, "unclaimed_fees_sol": 1})
    assert "out of range" in monitor.hold_block_reason(
        {"pool": "pool"}, {"in_range": False, "unclaimed_fees_sol": 1})
    assert monitor.hold_block_reason(
        {"pool": "pool"}, {"in_range": True, "unclaimed_fees_sol": 0})
    assert monitor.hold_block_reason(
        {"pool": "pool"}, {"in_range": True, "unclaimed_fees_sol": 0.001}) is None

    payload = {"solPrice": 150, "pools": [{"poolAddress": "pool", "binStep": 80, "listPositions": ["position"],
        "pnlPctChange": -30, "pnlSolPctChange": 2, "pnlSol": 0.02,
        "totalDepositSol": 1, "unclaimedFeesSol": 0.001}]}
    class Response:
        def read(self): return json.dumps(payload).encode()
        def __enter__(self): return self
        def __exit__(self, *args): return False
    response = Response()
    with patch.object(monitor.urllib.request, "urlopen", return_value=response):
        portfolio, error = monitor.get_meteora_portfolio_positions("wallet")
    assert error is None and portfolio["position"]["pnl_pct"] == 2
    assert portfolio["position"]["pnl_currency"] == "SOL"
    assert portfolio["position"]["bin_step"] == 80

    with patch.object(monitor, "run_command_json", return_value=({"success": True}, None)), \
         patch.object(monitor, "position_live_onchain", return_value=True), \
         patch.object(monitor, "position_residual_sol", return_value=0.1):
        close_result, _ = monitor.close_position("position", wallet_address="wallet")
    assert close_result["success"] is False and close_result["unsettled"] is True
    with patch.object(monitor, "run_command_json", return_value=({"success": True}, None)), \
         patch.object(monitor, "position_live_onchain", return_value=False):
        close_result, _ = monitor.close_position("position", wallet_address="wallet")
    assert close_result["success"] is True

    # A stale/empty portfolio response must never turn a failed close into success.
    for live in (True, None, False):
        with patch.object(monitor, "queue_settlement"), \
             patch.object(monitor, "run_command_json", return_value=({"success": False}, "timeout")), \
             patch.object(monitor, "position_live_onchain", return_value=live), \
             patch.object(monitor, "position_gone_onchain", return_value=True) as indexer:
            closed, _ = monitor.close_position("position", wallet_address="wallet")
        assert closed["success"] is (live is False)
        indexer.assert_not_called()

    # A failed swap remains queued across worker runs and clears only after a zero owned-inventory proof.
    with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "SETTLEMENT_DIR", tmp), \
         patch.object(monitor, "get_position_metadata", return_value={"base_mint": "TOKEN"}), \
         patch.object(monitor, "get_wallet_address", return_value="wallet"), \
         patch.object(monitor, "position_live_onchain", return_value=False), \
         patch.object(monitor, "get_meteora_portfolio_positions", return_value=({}, None)), \
         patch.object(monitor, "run_command", return_value=("1", "", 0)) as capacity:
        monitor.queue_settlement("position")
        path = Path(tmp) / "position.json"
        # Age survives retries: the file is rewritten every attempt, queued_at is not.
        queued_at = json.loads(path.read_text())["queued_at"]
        assert isinstance(queued_at, float) and queued_at > 0
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "10"}, None), ({"success": False}, "slippage")]) as first:
            monitor.settle_pending()
        assert first.call_args_list[1].args[0].endswith(" 15 100 1 --small-settlement")
        assert path.exists()
        capacity.assert_not_called()
        # Even a successful swap cannot resume scanning while balance is unknown.
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "10"}, None), ({"success": True}, None), (None, "RPC unavailable")]) as retry:
            monitor.settle_pending()
        assert retry.call_args_list[1].args[0].endswith(" 15 300 1")
        assert path.exists()
        capacity.assert_not_called()
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "10"}, None), ({"success": True}, None), ({"success": True, "amount_raw": "0"}, None)]):
            monitor.settle_pending()
        assert not path.exists()
        capacity.assert_called_once_with("redis-cli DEL sol:dlmm:capacity:wallet", timeout=2)
        capacity.reset_mock()

        # Emergency classification survives close/subprocess boundaries and
        # starts at the existing 300 bps ceiling, including after a restart.
        with patch.object(monitor, "run_command_json", return_value=({"success": True}, None)):
            monitor.close_position("position", emergency_exit=True)
        assert json.loads(path.read_text())["emergency_exit"] is True
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "10"}, None), ({"success": False, "pending": True}, "timeout")]) as emergency:
            monitor.settle_pending()
        assert emergency.call_args_list[1].args[0].endswith(" 15 300 1")
        assert path.exists()
        capacity.assert_not_called()
        marker = json.loads(path.read_text())
        monitor.queue_settlement("position")  # ordinary retry cannot demote it
        assert json.loads(path.read_text()) == marker
        path.unlink()

        # Escalation preserves retry state; corrupt/mismatched markers are never
        # replaced. Legacy markers without a flag still begin at 100 bps.
        marker = dict(position="position", mint="TOKEN", last_attempt=0, provenance="kept")
        for queued in (marker, dict(marker, last_attempt=123, state="pending")):
            path.write_text(json.dumps(queued))
            monitor.queue_settlement("position", emergency_exit=True)
            assert json.loads(path.read_text()) == dict(queued, emergency_exit=True)
        for contents in ('{broken', '[]', json.dumps(dict(marker, mint="OTHER"))):
            path.write_text(contents)
            monitor.queue_settlement("position", emergency_exit=True)
            assert path.read_text() == contents
        path.write_text(json.dumps(marker))
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "10"}, None), ({"success": False}, "slippage")]) as legacy:
            monitor.settle_pending()
        assert legacy.call_args_list[1].args[0].endswith(" 15 100 1 --small-settlement")
        path.unlink()

        # Dry runs cannot create or promote settlement state.
        with patch.object(monitor, "run_command_json", return_value=({"success": True}, None)):
            monitor.close_position("position", is_dry_run=True, emergency_exit=True)
        assert not path.exists()
        # Wallet-zero or unknown provenance never completes a settlement.
        monitor.queue_settlement("position")
        with patch.object(monitor, "run_command_json", return_value=({"success": False, "reason": "settlement_inventory_unproven", "amount_raw": "0"}, None)) as unknown:
            monitor.settle_pending()
        assert path.exists()
        assert unknown.call_count == 1
        capacity.assert_not_called()
        path.unlink()
        # Route/fee failures remain inventory, with backoff and no global entry
        # block. Unknown RPC failures must remain pending instead.
        for reason in ("swap_no_route", "net_recovery_below_floor", "swap_quote_threshold_unavailable", "net_recovery_unmeasured"):
            monitor.queue_settlement("position")
            with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "1"}, None), ({"success": False, "reason": reason}, None)]) as run:
                monitor.settle_pending()
            assert run.call_args_list[1].args[0].endswith(" 15 100 1 --small-settlement")
            capacity.assert_not_called()
            item = json.loads(path.read_text())
            assert item["state"] == ("pending" if reason == "net_recovery_unmeasured" else "deferred")
            if item["state"] == "deferred":
                with patch.object(monitor, "run_command_json") as run:
                    monitor.settle_pending()
                    run.assert_not_called()
                item["last_attempt"] = 0
                path.write_text(json.dumps(item))
                # Redis failure leaves the existing bounded TTL as fallback;
                # it does not recreate an already settled marker.
                with patch.object(monitor, "run_command_json", return_value=({"success": True, "amount_raw": "0"}, None)), \
                     patch.object(monitor, "run_command", return_value=("", "Redis unavailable", 1)) as failed_resume:
                    monitor.settle_pending()
                assert not path.exists()
                failed_resume.assert_called_once_with("redis-cli DEL sol:dlmm:capacity:wallet", timeout=2)
            else:
                path.unlink()
        # A pending signature outranks any route reason: never defer it, so the
        # next tick reconciles the signed swap instead of backing off from it.
        monitor.queue_settlement("position")
        pending_result = {"success": False, "pending": True, "reason": "swap_quote_threshold_unavailable"}
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "1"}, None), (pending_result, None)]):
            monitor.settle_pending()
        item = json.loads(path.read_text())
        assert item["state"] == "pending" and "reason" not in item and "remaining_raw" not in item
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "1"}, None), (pending_result, None)]) as again:
            monitor.settle_pending()
        assert again.call_count == 2
        path.unlink()

    # 2026-11-07: an unprovable dust proof rewrote its marker to pending on every
    # retry and held all entries for over a day. A refusal is now loud, defers after
    # SETTLEMENT_UNPROVEN_DEFER_S with a priced remainder, and a deferred retry
    # never re-blocks entries unless a swap is actually about to be sent.
    with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "SETTLEMENT_DIR", tmp), \
         patch.object(monitor, "get_wallet_address", return_value="wallet"), \
         patch.object(monitor, "position_live_onchain", return_value=False), \
         patch.object(monitor, "get_meteora_portfolio_positions", return_value=({}, None)), \
         patch.object(monitor, "run_command", return_value=("1", "", 0)):
        path = Path(tmp) / "stuck.json"
        unproven = ({"success": False, "reason": "settlement_inventory_unproven"}, None)
        priced = ({"success": True, "raw": "900000", "value_lamports": "66000", "valued_at": 123.0}, None)
        path.write_text(json.dumps(dict(position="stuck", mint="DUST", last_attempt=0, queued_at=time.time() - 600)))
        out = io.StringIO()
        with patch.object(monitor, "run_command_json", side_effect=[unproven]) as run, contextlib.redirect_stdout(out):
            monitor.settle_pending()
        assert run.call_count == 1 and "settlement_inventory_unproven" in out.getvalue()
        item = json.loads(path.read_text())
        assert "state" not in item  # young: never deferred, never flipped to pending
        # A swap signature still in flight is never deferred, however old.
        path.write_text(json.dumps(dict(item, queued_at=time.time() - 3 * 3600)))
        with patch.object(monitor, "run_command_json", side_effect=[({"success": False, "reason": "settlement_inventory_unproven", "pending_signatures": ["s"]}, None)]):
            monitor.settle_pending()
        assert "state" not in json.loads(path.read_text())
        with patch.object(monitor, "run_command_json", side_effect=[unproven, priced]) as run:
            monitor.settle_pending()
        assert "settlement-dust-value stuck DUST" in run.call_args_list[1].args[0]
        item = json.loads(path.read_text())
        assert (item["state"], item["reason"], item["remaining_raw"], item["remaining_value_lamports"], item["valued_at"]) == \
            ("deferred", "settlement_inventory_unproven", "900000", "66000", 123.0)
        with patch.object(monitor, "run_command_json") as run:  # inside the 15m backoff
            monitor.settle_pending()
            run.assert_not_called()
        # Backoff elapsed, still unproven: re-priced, still deferred, never pending.
        path.write_text(json.dumps(dict(item, last_attempt=0)))
        seen = []
        def balance(cmd, **kw):
            seen.append(json.loads(path.read_text()).get("state"))
            return unproven if "settlement-balance" in cmd else (None, "quote unavailable")
        with patch.object(monitor, "run_command_json", side_effect=balance):
            monitor.settle_pending()
        item = json.loads(path.read_text())
        assert seen == ["deferred", "deferred"] and item["state"] == "deferred"
        assert item["remaining_value_lamports"] is None  # an unpriced remainder keeps the gate closed
        assert item["value_verdict"] is None and item["valued_at"] is None
        # A definite "no route" quote is recorded as a verdict with its time, never as a value of 0.
        path.write_text(json.dumps(dict(item, last_attempt=0)))
        no_route = ({"success": True, "raw": "141", "value_verdict": "no_route", "valued_at": 456.0}, None)
        with patch.object(monitor, "run_command_json", side_effect=[unproven, no_route]):
            monitor.settle_pending()
        item = json.loads(path.read_text())
        assert (item["state"], item["remaining_raw"], item["remaining_value_lamports"], item["value_verdict"], item["valued_at"]) == \
            ("deferred", "141", None, "no_route", 456.0)
        # The next unknown answer clears the verdict again (the gate closes).
        path.write_text(json.dumps(dict(item, last_attempt=0)))
        with patch.object(monitor, "run_command_json", side_effect=[unproven, ({"success": False, "verdict": "rate_limited"}, None)]):
            monitor.settle_pending()
        item = json.loads(path.read_text())
        assert (item["value_verdict"], item["valued_at"], item["remaining_value_lamports"]) == (None, None, None)
        # A deferred retry that reaches a swap is pending only while the swap runs;
        # an executor refusal before signing restores the earlier deferral.
        path.write_text(json.dumps(dict(item, last_attempt=0)))
        def swap(cmd, **kw):
            if "settlement-balance" in cmd:
                return ({"success": True, "amount_raw": "900000"}, None)
            assert json.loads(path.read_text())["state"] == "pending"
            return ({"success": False, "aborted": True, "reason": "swap_route_cooldown_no_route"}, None)
        with patch.object(monitor, "run_command_json", side_effect=swap):
            monitor.settle_pending()
        item = json.loads(path.read_text())
        assert (item["state"], item["reason"]) == ("deferred", "settlement_inventory_unproven")
        # An unknown send outcome stays pending: the executor must reconcile it first.
        path.write_text(json.dumps(dict(item, last_attempt=0)))
        with patch.object(monitor, "run_command_json", side_effect=[({"success": True, "amount_raw": "900000"}, None), (None, "timeout")]):
            monitor.settle_pending()
        assert json.loads(path.read_text())["state"] == "pending"

    # Previously deferred dust must not consume the only settlement slot while
    # an executable exit is pending. Keep retry fairness within pending exits,
    # then retry deferred inventory once those exits have cleared.
    with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "SETTLEMENT_DIR", tmp), \
         patch.object(monitor, "get_wallet_address", return_value="wallet"), \
         patch.object(monitor, "position_live_onchain", return_value=False), \
         patch.object(monitor, "get_meteora_portfolio_positions", return_value=({}, None)), \
         patch.object(monitor, "run_command", return_value=("1", "", 0)):
        markers = [dict(position="dust", mint="DUST", state="deferred", last_attempt=0),
                   dict(position="exitB", mint="B", state="pending", last_attempt=20),
                   dict(position="exitA", mint="A", state="pending", last_attempt=10)]
        for marker in markers:
            Path(tmp, marker["position"] + ".json").write_text(json.dumps(marker))
        for expected in ("exitA", "exitB", "dust"):
            with patch.object(monitor, "run_command_json", return_value=({"success": True, "amount_raw": "0"}, None)) as run:
                monitor.settle_pending()
            assert run.call_count == 1
            assert f"settlement-balance {expected} " in run.call_args.args[0]
            assert not Path(tmp, expected + ".json").exists()

    # Empty indexer results never authorize deletion of a live/unknown position,
    # including orphan metadata and its risk-state keys.
    class EmptyPortfolio:
        def read(self): return b'{"pools": []}'
        def __enter__(self): return self
        def __exit__(self, *args): return False
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, ".env").write_text("SOLANA_PUBLIC_KEY=wallet\n")
        for live in (True, None, False):
            commands = []
            def redis(cmd):
                commands.append(cmd)
                if "smembers" in cmd: return "active", "", 0
                if " keys " in cmd: return "sol:dlmm:position:orphan\nsol:dlmm:position:orphan:oor_since\nsol:dlmm:position:orphan:ai_hold_until", "", 0
                if " get " in cmd: return '{"deployed_at": 1}', "", 0
                return "", "", 0
            with patch.object(pipeline, "PROFILE_DIR", tmp), patch.object(pipeline, "run_command", side_effect=redis), \
                 patch.object(pipeline.urllib.request, "urlopen", return_value=EmptyPortfolio()), \
                 patch.object(pipeline, "position_live_onchain", return_value=live) as chain:
                pipeline.reconcile_redis_vs_meteora()
            writes = [c for c in commands if " srem " in c or " del " in c]
            assert bool(writes) is (live is False)
            assert chain.call_count == 2  # one read per position, shared with risk keys

    # Run the actual monitor missing-position branch with the same three RPC verdicts.
    tree = ast.parse(Path(monitor.__file__).read_text())
    branches = [n for n in ast.walk(tree) if isinstance(n, ast.If)
                and ast.unparse(n.test) == "not bp and (not is_dry_run_stored)"]
    assert len(branches) == 2  # native recovery, then conservative cleanup
    wrapper = ast.Module(body=[ast.For(target=ast.Name(id="tick",ctx=ast.Store()),
        iter=ast.List(elts=[ast.Constant(1)],ctx=ast.Load()),body=branches,orelse=[])],type_ignores=[])
    for live in (True, None, False):
        commands=[]
        ns=dict(vars(monitor), bp=None,is_dry_run_stored=False,api_available=True,meta={"deployed_at":1},
                pool="pool",run_command_json=lambda *a, **kw: (None, "unavailable"),
                now=10000,pos_addr="position",pair="TOKEN-SOL",position_live_onchain=lambda _:live,
                run_command=commands.append,print=lambda *args:None)
        exec(compile(ast.fix_missing_locations(wrapper),"monitor-prune","exec"),ns)
        assert bool(commands) is (live is False)

    # Execute startup through reconciliation: an empty active set must still discover
    # funded positions, and a lost set member must not reset existing trailing state.
    main_node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    start = next(i for i,n in enumerate(main_node.body) if isinstance(n, ast.Assign)
                 and ast.unparse(n) == "active_positions = get_active_positions()")
    end = next(i for i,n in enumerate(main_node.body[start:], start) if isinstance(n, ast.For)
               and ast.unparse(n.target) == "pos_addr")
    recovery = ast.Module(body=main_node.body[start:end], type_ignores=[])
    for initial in ([], ["position"]):
        for existing in (None, {"peak_pnl": 20, "deployed_at": 1}):
            for report_only in (False, True):
                commands=[]
                ns=dict(get_active_positions=lambda:initial,
                    get_position_metadata=lambda _:existing,
                    get_wallet_address=lambda:"wallet",
                    get_meteora_portfolio_positions=lambda _, timeout=None:({"position": {
                        "pool":"pool", "balances_sol":0.11}}, None),
                    recover_position_metadata=lambda *_:{"pair":"TOKEN-SOL", "mode":"turnover",
                        "base_mint":"TOKEN", "dev":"developer", "signal":{"holders":0},
                        "deployed_at":1,"size_sol":0.1,"entry_price":2},
                    run_command=commands.append, cli=SimpleNamespace(report_only=report_only),
                    position_live_onchain=lambda _:True,
                    print=lambda *a:None, time=SimpleNamespace(time=lambda:10000), json=json)
                exec(compile(recovery,"monitor-recovery","exec"),ns)
                sets=[c for c in commands if " set " in c]
                adds=[c for c in commands if " sadd " in c]
                assert bool(sets) is (not report_only and existing is None)
                assert bool(adds) is (not report_only and (not initial or existing is None))
                if sets:
                    assert '"deployed_at": 1' in sets[0] and '"size_sol": 0.1' in sets[0]
                    assert ns["adopt_meta"]["dev"]=="developer"
                    assert ns["adopt_meta"]["signal"]=={"holders":0}
                    # An adopted repeat offender must reach the existing dev
                    # ban; missing provenance used to bypass that guard.
                    with patch.object(monitor,"run_command",return_value=(str(monitor.RUG_DEV_MIN_OFFENSES),"",0)) as redis, \
                         contextlib.redirect_stdout(io.StringIO()):
                        monitor.maybe_blacklist_rug(ns["adopt_meta"],monitor.RUG_BLACKLIST_PNL_PCT)
                    assert any('setex "sol:dlmm:blocklist:dev:developer"' in c.args[0]
                               for c in redis.call_args_list)

    # Every monitor redeploy retains known token identity in its pre-broadcast
    # context. The re-center signal itself is still measured separately now.
    contexts=[n for n in ast.walk(tree) if isinstance(n,ast.Assign)
              and any(isinstance(t,ast.Name) and t.id in ("context","entry_context") for t in n.targets)]
    assert len(contexts)==3
    scope=dict(meta={"dev":"developer","base_symbol":"TOKEN","sol_is_x":False},
               pair="TOKEN-SOL",base_mint="TOKEN",strategy="sol_bidask",pos_addr="parent",
               new_deploy_sol=.1,size_sol=.1)
    for statement in contexts:
        exec(compile(ast.Module(body=[statement],type_ignores=[]),"redeploy-provenance","exec"),scope)
        context=scope[statement.targets[0].id]
        assert context["dev"]=="developer" and context["base_symbol"]=="TOKEN"
        assert context["sol_is_x"] is False

    out, error, code = monitor.run_command("sleep 5", timeout=0.02)
    assert code == -1 and "process group terminated" in error

    pos = "7cQiBuoQXmc4zhH9uJXc4uurjCtHu7r6ZAZYzBb2gshy"
    commands = []
    with patch.object(monitor, "get_position_metadata", return_value={"pool": "pool"}), \
         patch.object(monitor, "run_command_json", return_value=({"success": True, "in_range": True, "unclaimed_fees_sol": 0.001}, None)), \
         patch.object(monitor, "run_command", side_effect=lambda cmd: (commands.append(cmd) or ("1", "", 0))), \
         patch.object(monitor, "log_hold") as journal:
        monitor.set_ai_hold(pos, 30, "productive LP")
    assert "EVAL" in commands[0]
    journal.assert_called_once()

    # Execute the production hold/indicator section, not a mirrored decision.
    source = Path(monitor.__file__).read_text()
    start = source.index("        close_reason, protected_risk_exit =")
    stop = source.index("        # Execute close if triggered", start)
    section = "for _ in [0]:\n" + textwrap.indent(textwrap.dedent(source[start:stop]), "    ")
    trailing = "Trailing Take-Profit hit (Peak: 2.79%, Current: 1.84%)"
    for mode in ("turnover", "pulse"):
        for pnl, h1, expected in [(1.84, 0, "Trailing"), (-3.38, None, "Downtrend"),
                                   (-3.38, -10, "Sustained"), (-9.23, -10, "Hard Stop-Loss")]:
            reason = "Hard Stop-Loss hit (-9.23%)" if pnl == -9.23 else trailing
            def forbidden(*args, **kwargs):
                raise AssertionError("Risk exit reached a discretionary veto")
            ns = dict(vars(monitor), close_reason=reason, meta={"mode": mode}, pnl_pct=pnl,
                      price_change_h1=h1, emergency_close=False, params={"INDICATORS_ENABLED": True},
                      cli=SimpleNamespace(report_only=False, no_enforce=True),
                      run_command=forbidden, check_local_indicators=forbidden)
            exec(compile(section, monitor.__file__, "exec"), ns)
            assert ns["protected_risk_exit"] and ns["close_reason"].startswith(expected)
    # Discretionary thesis-mode trailing still honors a rejecting indicator.
    ns.update(meta={"mode": "multiday"}, pnl_pct=1.84, close_reason=trailing,
              is_tight_tp_pos=False, pair="TEST", pool="pool", pos_addr="position", now=100,
              run_command=lambda *args, **kwargs: ("", "", 0),
              check_local_indicators=lambda *args: False)
    with contextlib.redirect_stdout(io.StringIO()):
        exec(compile(section, monitor.__file__, "exec"), ns)
    assert ns["close_reason"] is None
    assert monitor.protect_tight_exit("RUG velocity dump", "pulse", -20, -30, True) == ("RUG velocity dump", True)
    # Missing profit signal above the risk floor must not invent an exit.
    assert monitor.protect_tight_exit(None, "pulse", 0.2, None) == (None, False)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "memories/dlmm_entries"
        folder.mkdir(parents=True)
        context = dict(position=pos, pool="pool", mode="turnover", strategy="turnover_rebalance",
                       recenter_of="root", deployed_at=100, size_sol=0.1,
                       dev="developer", signal={"holders":0,"unique_traders":100})
        (folder / (pos + ".json")).write_text(json.dumps(context))
        with patch.object(monitor, "PROFILE_DIR", tmp):
            assert monitor.recover_position_metadata(pos, "pool") == context
    print("PERPSPAD exit precedence, discretionary holds and timeout provenance passed")


if __name__ == "__main__":
    main()
