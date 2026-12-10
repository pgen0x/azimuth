#!/usr/bin/env bash
# Installs the DLMM signal system into a Hermes profile:
#   1. copies the solana-dlmm skill + safety scripts, rewriting absolute paths
#   2. installs the dlmm-signal webhook subscription (agent decision logic)
#   3. builds the Go discovery daemon
# It never touches your wallet keys — those live in the profile .env you create.
#
# Default (no flags) installs and enables the core units only. Operator tooling and
# research timers are opt-in through the flags below; see ./install.sh --help.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: ./install.sh [PROFILE_DIR] [flags]

PROFILE_DIR defaults to ~/.hermes/profiles/dlmm.

Without flags: core units only (azimuth, azimuth-sol-monitor enabled;
azimuth-rh-monitor installed, not enabled). No other unit is enabled.

Opt-in flags (each installs and enables only what it names; re-runs are safe):
  --with-dashboard   build ~/.local/bin/azimuth-dashboard, install + enable
                     azimuth-dashboard.service (read-only, 127.0.0.1:8787)
  --with-alerts      build the same binary, install + enable azimuth-alerts.timer
                     (read-only; prints to its journal until you add -send-cmd)
  --with-ops         install + enable azimuth-sol-markers.timer and
                     azimuth-sol-retention.timer (retention dry run shown first).
                     Copies azimuth-sol-rent.* too, but does NOT enable it.
  --with-rent-reclaim-signs-tx
                     install + enable azimuth-sol-rent.timer. It SIGNS AND SENDS
                     Solana transactions (closes empty token accounts) every 30m.
  --with-research    install + enable the research timers: accounting, shadow,
                     candidate-paper, net-experiment, price-path (no trading).
                     azimuth-sol-net-research@ is copied, never enabled.
  --with-risk-guard  install + enable azimuth-risk-guard.timer: the 10-min wallet
                     drawdown guard. It pauses NEW Solana entries (never exits) at a
                     RISK_MAX_DRAWDOWN (default 30%) drawdown from the flow-adjusted
                     high-water mark. Set the mark first:
                       dlmm_risk_guard.py --profile <profile> --init-hwm current
  --with-rh-nav      install + enable azimuth-rh-nav.timer: a read-only Robinhood
                     wallet snapshot every 10 min (public RPC balance reads of the
                     PUBLIC address in KRYSTAL_WALLET / UNI_NAV_WALLET; no key, no tx)
                     into memories/uni_nav.jsonl, for the dashboard's Robinhood NAV.
  --with-paper       install + enable azimuth-grad-paper.service: the graduation
                     paper-trader (experiment S1). Long-running, read-only: public
                     GeckoTerminal/Jupiter reads, journals under memories/grad_paper/.
  --with-lp-paper    install + enable azimuth-lp-paper.service: the LP majors
                     paper-trader (modelled two-sided DLMM positions in fixed deep
                     pools). Long-running, read-only: public Meteora datapi reads,
                     journals under memories/lp_majors_paper/.
  --no-build         skip npm install and both Go builds (re-runs, tests)
  -h, --help         show this help

Environment:
  SYSTEMCTL          systemctl command to use (default systemctl; SYSTEMCTL=echo
                     prints the calls instead, for a dry run against a temp HOME)
USAGE
}

PROFILE=""
WITH_DASHBOARD=0 WITH_ALERTS=0 WITH_OPS=0 WITH_RENT_TX=0 WITH_RESEARCH=0 WITH_PAPER=0 WITH_LP_PAPER=0 WITH_RH_NAV=0 WITH_RISK_GUARD=0 NO_BUILD=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --with-dashboard) WITH_DASHBOARD=1 ;;
    --with-alerts) WITH_ALERTS=1 ;;
    --with-ops) WITH_OPS=1 ;;
    --with-rent-reclaim-signs-tx) WITH_RENT_TX=1 ;;
    --with-research) WITH_RESEARCH=1 ;;
    --with-paper) WITH_PAPER=1 ;;
    --with-lp-paper) WITH_LP_PAPER=1 ;;
    --with-rh-nav) WITH_RH_NAV=1 ;;
    --with-risk-guard) WITH_RISK_GUARD=1 ;;
    --no-build) NO_BUILD=1 ;;
    -*) echo "unknown flag: $1" >&2; usage >&2; exit 2 ;;
    *)
      if [ -n "$PROFILE" ]; then echo "only one profile path, got: $PROFILE and $1" >&2; exit 2; fi
      PROFILE="$1" ;;
  esac
  shift
done
PROFILE="${PROFILE:-$HOME/.hermes/profiles/dlmm}"
# `hermes send` must name the profile: bare `hermes send` reads the DEFAULT Hermes home, which on
# a profile-based install has no messaging target, so every alert failed silently. The name is
# HERMES_PROFILE when set, else the profile dir's basename when it sits in a profiles/ directory
# (same rule as dlmm_alerts.hermes_profile and setup's ReportCommandFor).
HERMES_PROFILE_NAME="${HERMES_PROFILE:-}"
if [ -z "$HERMES_PROFILE_NAME" ] && [ "$(basename "$(dirname "$PROFILE")")" = profiles ]; then
  HERMES_PROFILE_NAME="$(basename "$PROFILE")"
fi
case "$HERMES_PROFILE_NAME" in
  "") HERMES_SEND="hermes send" ;;
  [A-Za-z0-9]*) case "$HERMES_PROFILE_NAME" in *[!A-Za-z0-9._-]*) echo "invalid Hermes profile name: $HERMES_PROFILE_NAME" >&2; exit 2 ;; esac
     HERMES_SEND="hermes -p $HERMES_PROFILE_NAME send" ;;
  *) echo "invalid Hermes profile name: $HERMES_PROFILE_NAME" >&2; exit 2 ;;
esac
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"

echo "→ Target Hermes profile: $PROFILE"
mkdir -p "$PROFILE/skills/solana-dlmm" "$PROFILE/skills/solana-web3/scripts"

echo "→ Symlinking solana-dlmm scripts"
# scripts/ is symlinked (not copied) so edits in the repo take effect immediately in
# every installed profile without re-running install.sh. The scripts resolve their own
# profile dir at runtime (3 levels up from their own file location), so no path rewrite
# is needed here.
if [ -e "$PROFILE/skills/solana-dlmm/scripts" ] && [ ! -L "$PROFILE/skills/solana-dlmm/scripts" ]; then
  echo "   ⚠ $PROFILE/skills/solana-dlmm/scripts exists as a real directory (pre-symlink install)."
  echo "     Back it up / diff it against $REPO/assets/skill/scripts, then remove it before re-running."
  exit 1
fi
ln -sfn "$REPO/assets/skill/scripts" "$PROFILE/skills/solana-dlmm/scripts"
# SKILL.md is symlinked too — it documents the monitor's exit rules, and a stale copy
# in the profile means the agent reasons from outdated policy. package.json stays a
# copy (informational only; node resolves modules against the scripts' real path).
ln -sfn "$REPO/assets/skill/SKILL.md" "$PROFILE/skills/solana-dlmm/SKILL.md"
cp "$REPO/assets/skill/package.json" "$PROFILE/skills/solana-dlmm/"

echo "→ Symlinking DLMM-relevant solana-web3 scripts"
# Individual file symlinks (not a whole-dir symlink): $PROFILE/skills/solana-web3/scripts
# also holds other, non-DLMM scripts that live only in the profile.
for f in "$REPO/assets/skill/solana-web3-scripts/"*.py; do
  ln -sfn "$f" "$PROFILE/skills/solana-web3/scripts/$(basename "$f")"
done

echo "→ Merging DLMM section into SOUL.md"
# Section 9 only — SOUL.md is a large per-profile personality/config document with
# sections unrelated to DLMM; this replaces/inserts just the "## 9. Meteora DLMM ..."
# block instead of touching (or symlinking) the whole file, which self_improvement.py's
# update_soul_section.py also tunes live based on trading performance.
SOUL_DST="$PROFILE/SOUL.md"
touch "$SOUL_DST"
python3 - "$SOUL_DST" "$REPO/assets/hermes/SOUL_dlmm_section.md" <<'PY'
import re, sys
dst_path, section_path = sys.argv[1], sys.argv[2]
section = open(section_path).read().rstrip() + "\n"
content = open(dst_path).read()
pattern = re.compile(r"^## 9\..*?(?=^## \d|\Z)", re.DOTALL | re.MULTILINE)
if pattern.search(content):
    content = pattern.sub(section, content)
    print("   replaced existing ## 9. section in SOUL.md")
else:
    sep = "\n\n" if content.strip() else ""
    content = content.rstrip() + sep + "\n" + section
    print("   appended ## 9. section to SOUL.md")
open(dst_path, "w").write(content)
PY

echo "→ Installing cron pre-run scripts"
# Copied with the __PROFILE__ token rewritten, not symlinked: Hermes validates a
# cron job's script path against HERMES_HOME/scripts/ and rejects anything that
# resolves outside it, so these cannot live in the repo the way skills/scripts do.
mkdir -p "$PROFILE/scripts"
for f in "$REPO/assets/hermes/scripts/"*; do
  # Skip anything that is not a regular file. This glob is deliberately
  # unfiltered (these are .py and .sh alike), so it also picks up whatever else
  # the directory is carrying — a __pycache__ left behind by any python run in
  # the tree is the common one, and it aborted the install right here, because
  # the destination path already existed as a directory.
  [ -f "$f" ] || continue
  sed "s#__PROFILE__#$PROFILE#g" "$f" > "$PROFILE/scripts/$(basename "$f")"
  chmod +x "$PROFILE/scripts/$(basename "$f")"
  echo "   $(basename "$f")"
done

echo "→ Merging DLMM cron jobs (skips any job id or name that already exists)"
JOBS_DST="$PROFILE/cron/jobs.json"
mkdir -p "$(dirname "$JOBS_DST")"
[ -f "$JOBS_DST" ] || echo "[]" > "$JOBS_DST"
python3 - "$JOBS_DST" "$REPO/assets/hermes/cron_jobs_template.json" "$PROFILE" <<'PY'
import json, sys
dst, src, profile = sys.argv[1], sys.argv[2], sys.argv[3]
raw = json.load(open(dst))
# Hermes stores {"jobs": [...], "updated_at": ...}; older files were a bare
# list. Remember which shape we read and write the same one back — dumping a
# bare list over a wrapped file made Hermes log "Auto-repaired jobs.json (bare
# list wrapped as dict)" on its next tick.
wrapped = isinstance(raw, dict)
existing = raw.get("jobs", []) if wrapped else raw
# Match on id AND name. Name alone is not an identity: the operator renames
# jobs per profile ("DLMM ..." -> "<Profile> ..."), and a name-only check then
# re-appended the template under an id that was already live — two entries
# sharing one id, one still carrying the REPLACE_ME deliver placeholder, both
# claiming the same schedule.
existing_ids = {j.get("id") for j in existing if j.get("id")}
existing_names = {j.get("name") for j in existing}
template = json.loads(open(src).read().replace("__PROFILE__", profile))
added = 0
for job in template:
    if job.get("id") in existing_ids:
        print(f"   skipped (id already present): {job['id']}")
        continue
    if job["name"] in existing_names:
        print(f"   skipped (already present): {job['name']}")
        continue
    existing.append(job)
    existing_ids.add(job.get("id"))
    existing_names.add(job["name"])
    added += 1
    print(f"   added: {job['name']} (edit \"deliver\" — it's a placeholder)")
if wrapped:
    raw["jobs"] = existing
    json.dump(raw, open(dst, "w"), indent=2)
else:
    json.dump(existing, open(dst, "w"), indent=2)
if added == 0:
    print("   no new jobs added")
PY

echo "→ Installing webhook subscription (merges into existing file if present)"
SUB_SRC="$REPO/assets/hermes/webhook_subscriptions.json"
SUB_DST="$PROFILE/webhook_subscriptions.json"
# The Hermes gateway serves $HERMES_HOME/webhook_subscriptions.json (the ROOT file), not the
# profile copy, so the prompt is merged into both. An existing entry keeps its operator-set
# fields (PRESERVE); an entry with no `signature` pin gets the repo's "generic" (Hermes >= 1.0:
# V2 only, closes relabelled-V1 replay; older Hermes ignores the key); a root file or entry that does not exist yet is never created here,
# because a fresh entry would carry the repo's placeholder secret. Both writes are atomic.
ROOT_SUB="${HERMES_HOME:-$HOME/.hermes}/webhook_subscriptions.json"
merge_subscription() {  # merge_subscription <dst> <create-if-missing:0|1>
  python3 - "$1" "$SUB_SRC" "$PROFILE" "$2" <<'PY'
import json, os, sys, tempfile
dst, src, profile, create = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
s = json.loads(open(src).read().replace("__PROFILE__", profile))
PRESERVE = ("secret", "signature", "deliver", "deliver_extra", "model", "enabled", "toolsets", "profile")
if os.path.exists(dst):
    d = json.load(open(dst))
elif create:
    d = {}
else:
    print(f"   {dst} absent; not created (the gateway reads it; set it up in Hermes first)")
    sys.exit(0)
changed = []
for name, entry in s.items():
    old = d.get(name)
    if not isinstance(old, dict) and not create:
        print(f"   {dst}: no {name} entry; not created")
        continue
    if isinstance(old, dict):
        for k in PRESERVE:
            if k in old:
                entry[k] = old[k]
    d[name] = entry
    changed.append(name)
if not changed:
    sys.exit(0)
mode = os.stat(dst).st_mode & 0o777 if os.path.exists(dst) else 0o600
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dst) or ".", prefix=".webhook_subscriptions.")
with os.fdopen(fd, "w") as out:
    json.dump(d, out, indent=2)
    out.flush()
    os.fsync(out.fileno())
os.chmod(tmp, mode)
os.replace(tmp, dst)
print(f"   merged {', '.join(changed)} into {dst} (kept existing secret/signature/delivery/model/toolsets/profile)")
PY
}
if [ -f "$SUB_DST" ]; then
  merge_subscription "$SUB_DST" 0
else
  sed "s#__PROFILE__#$PROFILE#g" "$SUB_SRC" > "$SUB_DST"
  echo "   created $SUB_DST"
fi
if [ "$ROOT_SUB" != "$SUB_DST" ]; then
  merge_subscription "$ROOT_SUB" 0
fi

if [ "$NO_BUILD" = 1 ]; then
  echo "→ --no-build: skipping npm install and Go builds"
else
echo "→ npm install (Meteora SDK) in repo"
# Installed in the repo, not the profile: dlmm_executor.js is reached through the
# scripts/ symlink, and Node resolves require() against the script's *real* path
# (it always realpaths symlinks for module resolution) — so node_modules has to live
# next to the real file, in $REPO/assets/skill, not under the profile.
( cd "$REPO/assets/skill" && npm install --no-audit --no-fund >/dev/null 2>&1 ) && echo "   ok" || echo "   ⚠ npm install failed — run manually in $REPO/assets/skill"

echo "→ Building Go daemon"
( cd "$REPO" && go build -o azimuth . ) && echo "   built $REPO/azimuth"

if [ "$WITH_DASHBOARD" = 1 ] || [ "$WITH_ALERTS" = 1 ]; then
  echo "→ Building azimuth-dashboard into $HOME/.local/bin"
  # Build to a temp name, then rename: replacing a running binary in place is unsafe,
  # a rename is not. Updates of a live dashboard belong to docs/DASHBOARD_DEPLOY.md.
  mkdir -p "$HOME/.local/bin"
  dash_tmp="$(mktemp "$HOME/.local/bin/azimuth-dashboard.build.XXXXXXXX")"
  if ( cd "$REPO" && go build -o "$dash_tmp" ./cmd/dashboard ); then
    chmod 755 "$dash_tmp"
    mv -f "$dash_tmp" "$HOME/.local/bin/azimuth-dashboard"
    echo "   built $HOME/.local/bin/azimuth-dashboard"
  else
    rm -f "$dash_tmp"
    echo "   ⚠ dashboard build failed — fix it, then re-run with the same flags"
    exit 1
  fi
fi
fi

echo "→ Rendering optional Solana units into $PROFILE/systemd"
# Accounting, shadow, rent, marker, research and alert timers are opt-in, so they are only
# rendered for this profile, never written into the live unit directory.
mkdir -p "$PROFILE/systemd"
for u in azimuth-sol-accounting azimuth-sol-shadow azimuth-sol-rent azimuth-sol-markers \
  azimuth-sol-net-experiment azimuth-sol-net-research@ azimuth-sol-price-path azimuth-sol-candidate-paper \
  azimuth-sol-retention azimuth-alerts azimuth-rh-nav azimuth-risk-guard; do
  sed -e "s#__PROFILE__#$PROFILE#g" -e "s#__HERMES_SEND__#$HERMES_SEND#g" "$REPO/assets/systemd/$u.service" > "$PROFILE/systemd/$u.service"
  cp "$REPO/assets/systemd/$u.timer" "$PROFILE/systemd/$u.timer"
done
for u in azimuth-grad-paper azimuth-lp-paper; do
  sed "s#__PROFILE__#$PROFILE#g" "$REPO/assets/systemd/$u.service" > "$PROFILE/systemd/$u.service"
done
echo "   to enable one: cp $PROFILE/systemd/<unit>.{service,timer} ~/.config/systemd/user/"

echo "→ Installing user systemd services"
# Three user units, all WantedBy=default.target (so `loginctl enable-linger` is
# what actually keeps them alive across logout/reboot):
#   azimuth-sol-monitor         — 20s exit loop, the trader-side safety net:
#                              auto-close, auto-swap-to-SOL, OOR re-centering and
#                              cooldowns fire from here; the Hermes cron is only
#                              the reporting layer. Enabled + started.
#   azimuth — the Go discovery daemon (this repo). Enabled +
#                              started only if $REPO/.env exists; it is the unit's
#                              EnvironmentFile, so starting without it just fails.
#   azimuth-rh-monitor          — Robinhood Chain exit loop. Installed, NOT enabled:
#                              that venue is observe-only until you deploy there.
# Idempotent: re-running rewrites the units and restarts what is enabled.
if command -v "$SYSTEMCTL" >/dev/null 2>&1 && "$SYSTEMCTL" --user show-environment >/dev/null 2>&1; then
  UNIT_DIR="$HOME/.config/systemd/user"
  mkdir -p "$UNIT_DIR"
  sed "s#__PROFILE__#$PROFILE#g" "$REPO/assets/systemd/azimuth-sol-monitor.service" > "$UNIT_DIR/azimuth-sol-monitor.service"
  sed "s#__PROFILE__#$PROFILE#g" "$REPO/assets/systemd/azimuth-rh-monitor.service"  > "$UNIT_DIR/azimuth-rh-monitor.service"
  # The daemon posts to this profile's Hermes gateway, so order after it. Weak
  # Wants= — if that unit doesn't exist (direct-deploy-only hosts) systemd just
  # logs a warning instead of refusing to start the daemon.
  GATEWAY_UNIT="hermes-gateway-$(basename "$PROFILE").service"
  sed -e "s#__REPO__#$REPO#g" -e "s#__GATEWAY__#$GATEWAY_UNIT#g" \
    "$REPO/assets/systemd/azimuth.service" > "$UNIT_DIR/azimuth.service"
  "$SYSTEMCTL" --user daemon-reload
  "$SYSTEMCTL" --user enable --now azimuth-sol-monitor.service
  echo "   installed + started azimuth-sol-monitor.service"
  if [ -f "$REPO/.env" ]; then
    "$SYSTEMCTL" --user enable --now azimuth.service
    "$SYSTEMCTL" --user restart azimuth.service
    echo "   installed + started azimuth.service"
  else
    echo "   installed azimuth.service (not started — create $REPO/.env first,"
    echo "     then: systemctl --user enable --now azimuth.service)"
  fi
  echo "   installed azimuth-rh-monitor.service (not enabled — Robinhood venue is observe-only)"
  echo "   ⚠ run 'loginctl enable-linger $USER' once so the loops survive logout/reboot"
  echo "   logs: journalctl --user -u azimuth -f"

  # Opt-in units. Only files from assets/systemd are written, with the same
  # __PROFILE__ / __REPO__ rewrite as above; %h is left for systemd.
  render_unit() {
    sed -e "s#__PROFILE__#$PROFILE#g" -e "s#__REPO__#$REPO#g" -e "s#__HERMES_SEND__#$HERMES_SEND#g" \
      "$REPO/assets/systemd/$1" > "$UNIT_DIR/$1"
  }
  OPT_ENABLE=()
  if [ "$WITH_DASHBOARD" = 1 ]; then
    render_unit azimuth-dashboard.service
    # The stock unit passes no -profile and so reads ~/.hermes/profiles/dlmm. For another
    # profile, write the drop-in docs/DASHBOARD.md describes, unless one of yours exists.
    if [ "$PROFILE" != "$HOME/.hermes/profiles/dlmm" ]; then
      dropin="$UNIT_DIR/azimuth-dashboard.service.d/profile.conf"
      want="$(printf '[Service]\nExecStart=\nExecStart=%%h/.local/bin/azimuth-dashboard -env-file %s/.env -profile %s\n' "$REPO" "$PROFILE")"
      if [ -f "$dropin" ] && [ "$(cat "$dropin")" != "$want" ]; then
        echo "   ⚠ kept existing $dropin (differs from the generated one; check its -profile)"
      else
        mkdir -p "$(dirname "$dropin")"
        printf '%s\n' "$want" > "$dropin"
        echo "   wrote $dropin (-profile $PROFILE)"
      fi
    fi
    OPT_ENABLE+=(azimuth-dashboard.service)
  fi
  if [ "$WITH_ALERTS" = 1 ]; then
    render_unit azimuth-alerts.service; render_unit azimuth-alerts.timer
    OPT_ENABLE+=(azimuth-alerts.timer)
  fi
  if [ "$WITH_OPS" = 1 ]; then
    for u in azimuth-sol-markers azimuth-sol-retention azimuth-sol-rent; do
      render_unit "$u.service"; render_unit "$u.timer"
    done
    # The retention timer runs with --apply (archives rows older than 14 days into
    # memories/archive/). Show what the first run would move before enabling it.
    echo "   retention dry run (nothing written):"
    python3 "$PROFILE/skills/solana-dlmm/scripts/dlmm_retention.py" --profile "$PROFILE" --keep-days 14 \
      | python3 -c '
import json, sys
rows = [r for r in json.load(sys.stdin) if r.get("archived_rows")]
for r in rows:
    print("     would archive %s rows (%s bytes) of %s" % (r["archived_rows"], r["archived_bytes"], r["file"]))
print("     the timer applies this daily" if rows else "     nothing older than 14 days to archive")
' || echo "     ⚠ retention dry run failed; check it before relying on the timer"
    OPT_ENABLE+=(azimuth-sol-markers.timer azimuth-sol-retention.timer)
  fi
  if [ "$WITH_RENT_TX" = 1 ]; then
    render_unit azimuth-sol-rent.service; render_unit azimuth-sol-rent.timer
    echo "   ⚠ azimuth-sol-rent.timer SIGNS AND SENDS transactions from the profile wallet"
    echo "     every 30 min (closes empty token accounts, reclaims their rent)."
    OPT_ENABLE+=(azimuth-sol-rent.timer)
  fi
  if [ "$WITH_RESEARCH" = 1 ]; then
    for u in azimuth-sol-accounting azimuth-sol-shadow azimuth-sol-candidate-paper \
      azimuth-sol-net-experiment azimuth-sol-price-path azimuth-sol-net-research@; do
      render_unit "$u.service"; render_unit "$u.timer"
    done
    OPT_ENABLE+=(azimuth-sol-accounting.timer azimuth-sol-shadow.timer azimuth-sol-candidate-paper.timer
      azimuth-sol-net-experiment.timer azimuth-sol-price-path.timer)
    echo "   azimuth-sol-net-research@ copied, not enabled (needs an instance name:"
    echo "     systemctl --user enable --now azimuth-sol-net-research@<name>.timer)"
  fi
  if [ "$WITH_PAPER" = 1 ]; then
    render_unit azimuth-grad-paper.service
    OPT_ENABLE+=(azimuth-grad-paper.service)
    echo "   azimuth-grad-paper: paper trades only; evaluate with"
    echo "     python3 $PROFILE/skills/solana-dlmm/scripts/grad_paper.py --profile $PROFILE --report"
  fi
  if [ "$WITH_LP_PAPER" = 1 ]; then
    render_unit azimuth-lp-paper.service
    OPT_ENABLE+=(azimuth-lp-paper.service)
    echo "   azimuth-lp-paper: modelled LP positions only; evaluate with"
    echo "     python3 $PROFILE/skills/solana-dlmm/scripts/lp_majors_paper.py --profile $PROFILE --report"
  fi
  if [ "$WITH_RH_NAV" = 1 ]; then
    render_unit azimuth-rh-nav.service; render_unit azimuth-rh-nav.timer
    OPT_ENABLE+=(azimuth-rh-nav.timer)
    echo "   azimuth-rh-nav: read-only balance reads; needs KRYSTAL_WALLET (the public address) in the profile env file"
  fi
  if [ "$WITH_RISK_GUARD" = 1 ]; then
    render_unit azimuth-risk-guard.service; render_unit azimuth-risk-guard.timer
    OPT_ENABLE+=(azimuth-risk-guard.timer)
    echo "   azimuth-risk-guard: without a high-water mark it pauses new entries. Set it once:"
    echo "     python3 $PROFILE/skills/solana-dlmm/scripts/dlmm_risk_guard.py --profile $PROFILE --init-hwm current"
  fi
  if [ "${#OPT_ENABLE[@]}" -gt 0 ]; then
    "$SYSTEMCTL" --user daemon-reload
    "$SYSTEMCTL" --user enable --now "${OPT_ENABLE[@]}"
    echo "   enabled: ${OPT_ENABLE[*]}"
  fi
  if [ "$WITH_DASHBOARD" = 1 ]; then
    echo "   dashboard: http://127.0.0.1:8787 — serves no data until DASHBOARD_PASSWORD_HASH is set"
    echo "     (docs/DASHBOARD_DEPLOY.md#password-hash). Status text: azimuth-dashboard brief"
  fi
  if [ "$WITH_ALERTS" = 1 ]; then
    echo "   alerts print to their journal only. To deliver them, add a drop-in with"
    echo "     -send-cmd \"%h/.local/bin/$HERMES_SEND -t telegram\" (see the unit's header)."
  fi
else
  if [ $((WITH_DASHBOARD + WITH_ALERTS + WITH_OPS + WITH_RENT_TX + WITH_RESEARCH + WITH_PAPER + WITH_LP_PAPER + WITH_RH_NAV + WITH_RISK_GUARD)) -gt 0 ]; then
    echo "   ⚠ no user systemd: the --with-* flags installed nothing. Unit files are in $PROFILE/systemd."
  fi
  echo "   ⚠ no user systemd available — run the loop + daemon yourself:"
  echo "     nohup bash $PROFILE/skills/solana-dlmm/scripts/dlmm_monitor_loop.sh &"
  echo "     ( cd $REPO && set -a && . ./.env && set +a && nohup ./azimuth & )"
fi

cat <<DONE

✅ Install complete.

Next steps (./azimuth setup --profile $PROFILE automates the wallet, RPC and
alert lines of 1, the webhook secret of 2, and 5):
  1. Create $PROFILE/.env with:
       SOLANA_PUBLIC_KEY=...
       SOLANA_PRIVATE_KEY=...          # base58, used by dlmm_executor.js
       SOLANA_RPC_URLS=...             # comma-separated, tried in order with failover
                                        # (defaults to public mainnet-beta RPC if unset)
       DLMM_ALERT_TARGET=telegram      # instant trade alerts via \`$HERMES_SEND\`
                                        # ("platform" or "platform:chat_id"; empty disables)
       DLMM_TZ=UTC                     # report times + daily buckets (any IANA name, e.g. Europe/Berlin; empty = UTC)
       DLMM_STATS_HOUR=09              # daily scoreboard send hour in DLMM_TZ (00-23)
  2. Edit $SUB_DST:
       - set "secret" (match HERMES_WEBHOOK_SECRET below)
       - set deliver_extra.chat_id to your channel
  3. Enable the webhook platform in $PROFILE/config.yaml (port 8646).
  4. Edit $JOBS_DST — replace the "deliver" placeholder on the three DLMM cron jobs
     (Position Monitor, Self-Improvement Review, Journal Reconciliation) with your channel.
  5. Configure + run the daemon:
       cp $REPO/.env.example $REPO/.env   # edit secret to match step 2
       systemctl --user enable --now azimuth.service
       # or, foreground:  cd $REPO && set -a && . ./.env && set +a && ./azimuth

Services + logs:
  systemctl --user status azimuth azimuth-sol-monitor
  journalctl --user -u azimuth -u azimuth-sol-monitor -f
DONE
