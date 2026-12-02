#!/usr/bin/env python3
"""Read-only pre-dispatch inference probe. Run with Hermes' Python environment.

Exit 0 allows Hermes to own the batch; any failure selects the deterministic
pipeline before sending a webhook. This is not an acknowledgement of a pick.

Before the inference checks it reads the route's recent OUTCOMES (dlmm_ai_turns.py): when at
least 30% of >= 10 agent turns in 6h faulted (parse/missing-field/not-delivered aborts, runs
over 300s, turns with no pipeline call) it exits 17 (ai_route_faulty) and the daemon routes
deterministically for 2h. Wallet-level refusals are not AI faults. An unreadable outcome
journal never fails the probe; the inference checks below then decide as before.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import time
import urllib.request
import urllib.error


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Never forward provider credentials to a redirect target.


def probe(runtime, model, opener=None, timeout=60):
    if runtime.get("api_mode") != "chat_completions":
        raise ValueError("probe requires chat_completions")
    request = urllib.request.Request(
        runtime["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps({
            "model": model,
            # This gate measures inference availability. A forced tool response
            # can be truncated or rejected by a provider even when inference works.
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 64, "stream": False,
        }).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + runtime["api_key"]},
    )
    opener = opener or urllib.request.build_opener(NoRedirect)
    # The configured router chain can take tens of seconds to answer. Allow it
    # to finish before declaring the route down.
    with opener.open(request, timeout=timeout) as response:
        data = json.loads(response.read(1_000_000))
    if data.get("error"):
        return False
    choices = data.get("choices") or []
    if not choices:
        return False
    message = choices[0].get("message", {})
    calls = message.get("tool_calls") or []
    for call in calls:
        function = call.get("function", {})
        if function.get("name") != "health_check":
            continue
        try:
            arguments = json.loads(function.get("arguments", "null"))
        except (TypeError, ValueError):
            continue
        # This tool is never executed. Extra arguments such as {"reason": ...}
        # still prove inference is available; exact schema conformance is not
        # a provider availability check.
        if isinstance(arguments, dict):
            return True
    # A small output budget can be exhausted by reasoning before final content.
    # Both fields prove generated inference; neither proves a completed AI pick.
    return any(isinstance(message.get(key), str) and message[key].strip()
               for key in ("content", "reasoning_content"))


def configured_probe_models(config, runtime, primary):
    """Reuse credentials only for configured custom fallbacks on this endpoint."""
    models = [primary]
    if config.get("model", {}).get("provider") != "custom":
        return models
    for fallback in config.get("fallback_providers", []):
        if not isinstance(fallback, dict):
            continue
        model = fallback.get("model")
        if (fallback.get("provider") == "custom"
                and isinstance(fallback.get("base_url"), str)
                and fallback["base_url"].rstrip("/") == runtime["base_url"].rstrip("/")
                and not fallback.get("api_key")
                and isinstance(model, str) and model.strip() and model not in models):
            models.append(model)
    return models


def probe_configured_route(runtime, models, opener=None, clock=time.monotonic):
    """Share the existing deadline across primary and already configured fallbacks."""
    deadline = clock() + 60
    last_error = None
    for model in models:
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError("AI probe deadline exhausted")
        try:
            if probe(runtime, model, opener, timeout=remaining):
                return True
            last_error = None
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--hermes-root", required=True)
    parser.add_argument("--route", default="dlmm-signal")
    args = parser.parse_args()
    profile = Path(args.profile).resolve()
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from dlmm_ai_turns import EXIT_FAULTY, judge
        route_state = judge(str(profile))
        if route_state.get("state") == "faulty":
            print(f"AI probe route faulty: {route_state['ai_faults']}/{route_state['turns']} agent turns "
                  "faulted in 6h")
            return EXIT_FAULTY
    except Exception as exc:  # outcome evidence must never break the inference probe
        print("AI route outcome check unavailable: " + type(exc).__name__)
    os.environ["HERMES_HOME"] = str(profile)
    sys.path.insert(0, str(Path(args.hermes_root).resolve()))
    stage = "config"
    try:
        from dotenv import load_dotenv
        load_dotenv(profile / ".env", override=True)
        from hermes_cli.config import load_config
        from hermes_cli.runtime_provider import resolve_runtime_provider
        config = load_config()
        route = json.loads((profile / "webhook_subscriptions.json").read_text())[args.route]
        if not route.get("enabled", True) or route.get("deliver_only"):
            raise ValueError("AI route disabled")
        model_cfg = config["model"]
        model = route.get("model") or model_cfg["default"]
        # Current Hermes webhook adapter uses the profile default. A mismatch
        # must not claim that a different model's availability proves health.
        if model != model_cfg["default"]:
            raise ValueError("route/profile model mismatch")
        runtime = resolve_runtime_provider(requested=model_cfg.get("provider"), target_model=model)
        stage = "inference"
        healthy = probe_configured_route(runtime, configured_probe_models(config, runtime, model))
        print("AI probe healthy" if healthy else "AI probe unavailable")
        return 0 if healthy else 13
    except urllib.error.HTTPError as exc:
        print("AI probe HTTP status: " + str(exc.code))
        return 10 if exc.code == 429 else 15 if exc.code in (401, 403) else 11
    except TimeoutError:
        print("AI probe timeout")
        return 12
    except urllib.error.URLError as exc:
        print("AI probe connection failed")
        return 12 if isinstance(exc.reason, TimeoutError) else 16
    except Exception as exc:
        # HTTP bodies, URLs and resolver errors can contain credentials.
        print("AI probe unavailable: " + type(exc).__name__)
        return 14 if stage == "config" else 13


if __name__ == "__main__":
    sys.exit(main())
