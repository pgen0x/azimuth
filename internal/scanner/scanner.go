package scanner

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net"
	"net/url"
	"os/exec"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/pgen0x/azimuth/internal/config"
	"github.com/pgen0x/azimuth/internal/deploy"
	"github.com/pgen0x/azimuth/internal/meteora"
	"github.com/pgen0x/azimuth/internal/robinhood"
	"github.com/pgen0x/azimuth/internal/store"
	"github.com/pgen0x/azimuth/internal/webhook"
)

// batchSummary renders a compact "SYM(score)" list for one log line.
func batchSummary(batch []*meteora.Candidate) string {
	parts := make([]string, 0, len(batch))
	for _, c := range batch {
		parts = append(parts, fmt.Sprintf("%s(%.0f)", c.BaseSymbol, c.Score))
	}
	return strings.Join(parts, ", ")
}

// webhookListenerReady avoids selecting AI when the local Hermes gateway is
// still restarting. Remote webhook URLs are left to the HTTP client so this
// preflight never adds a second network request in production deployments.
func webhookListenerReady(rawURL string) bool {
	u, err := url.Parse(rawURL)
	if err != nil || u.Hostname() == "" {
		return true
	}
	if u.Hostname() != "127.0.0.1" && u.Hostname() != "localhost" && u.Hostname() != "::1" {
		return true
	}
	port := u.Port()
	if port == "" {
		if u.Scheme == "https" {
			port = "443"
		} else {
			port = "80"
		}
	}
	conn, err := net.DialTimeout("tcp", net.JoinHostPort(u.Hostname(), port), 750*time.Millisecond)
	if err != nil {
		return false
	}
	_ = conn.Close()
	return true
}

// reasonKey collapses a Screen reject reason to its stable prefix (the words
// before the first measured value) so per-pool reasons group into a tally.
// "fee/TVL 0.02% < 0.10%" -> "fee/TVL", "non-SOL pool" -> "non-SOL_pool".
//
// Cutting at the first DIGIT was wrong twice over, and both ways cost a
// diagnosis. Several gates lead with a window label — "m15 txns 4 < 8",
// "m15 volume $12 < $500", "m15 fee/TVL 0.001% < 0.02%" all collapsed to a
// bare "m", so a cycle reporting "m=3" named no gate at all. And every
// floor/cap pair shares its prefix ("reserve $8k < $10k" vs
// "reserve $2.1M > $500k cap"), so "reserve=18" could mean the mode is
// starved of depth or drowning in it — opposite fixes. The first field is
// therefore always kept, later fields are cut once one reads as a value, and
// an over-the-ceiling reject is tagged "_over" so it tallies apart from its
// floor.
func reasonKey(reason string) string {
	if i := strings.Index(reason, ":"); i >= 0 {
		reason = reason[:i]
	}
	over := strings.Contains(reason, " > ")
	fields := strings.Fields(reason)
	kept := make([]string, 0, len(fields))
	for i, f := range fields {
		if i > 0 && isValueField(f) {
			break
		}
		kept = append(kept, f)
	}
	key := strings.Join(kept, "_")
	key = strings.TrimRight(key, "_$<>=(%-")
	if key == "" {
		return "other"
	}
	if over {
		key += "_over"
	}
	return key
}

// isValueField reports whether a field is a measured quantity rather than part
// of the gate's name — a number, a "$1234"/"-6.1%" amount, a comparison
// operator, or the start of a parenthesised aside.
func isValueField(f string) bool {
	if f == "" {
		return false
	}
	switch f[0] {
	case '$', '(', '<', '>', '=':
		return true
	}
	if f[0] >= '0' && f[0] <= '9' {
		return true
	}
	// "-6.1%" is a value; "-" alone or a hyphenated word ("non-SOL") is not.
	if f[0] == '-' && len(f) > 1 && f[1] >= '0' && f[1] <= '9' {
		return true
	}
	return false
}

// rejectSummary renders a reject tally as "k=v k=v", highest count first.
func rejectSummary(rejects map[string]int) string {
	keys := make([]string, 0, len(rejects))
	for k := range rejects {
		keys = append(keys, k)
	}
	sort.Slice(keys, func(i, j int) bool {
		if rejects[keys[i]] != rejects[keys[j]] {
			return rejects[keys[i]] > rejects[keys[j]]
		}
		return keys[i] < keys[j]
	})
	parts := make([]string, 0, len(keys))
	for _, k := range keys {
		parts = append(parts, fmt.Sprintf("%s=%d", k, rejects[k]))
	}
	return strings.Join(parts, " ")
}

func aiProbeHTTPStatus(output []byte) (int, bool) {
	const prefix = "AI probe HTTP status: "
	for _, line := range strings.Split(string(output), "\n") {
		line = strings.TrimSpace(line)
		if !strings.HasPrefix(line, prefix) {
			continue
		}
		status, err := strconv.Atoi(strings.TrimSpace(strings.TrimPrefix(line, prefix)))
		if err == nil && status >= 100 && status <= 599 {
			return status, true
		}
	}
	return 0, false
}

// Scanner polls the Meteora discovery API for each enabled mode, screens pools,
// dedups, and forwards newly-qualifying pools to the Hermes webhook.
type Scanner struct {
	cfg     config.Config
	seen    *store.Seen
	fwd     *webhook.Forwarder
	dep     *deploy.Runner
	rhDep   rhRunner // uni_executor.js (v3)
	rhDepV4 rhRunner // uni_v4_executor.js; disabled when unset
	// pollAll runs modes sequentially, so one health probe can serve every mode
	// within the configured poll interval without a lock.
	aiProbeCheckedAt time.Time
	aiProbeOutput    []byte
	aiProbeErr       error
	aiProbeTimedOut  bool
	// aiFaultyUntil holds an ai_route_faulty verdict (probe exit 17: the agent route's recent
	// turns faulted, dlmm_ai_turns.py) for aiFaultyHold, far past the poll-interval cache: the
	// route is not re-asked until then, so every batch in the hold goes deterministic.
	aiFaultyUntil time.Time
	// nearMissSeen dedups the pulse supply-shadow journal in memory: pool ->
	// time of its last row. now is the injected clock (nil = time.Now).
	nearMissSeen map[string]time.Time
	now          func() time.Time
	// reentrySeen dedups the re-entry shadow's "blocked" rows in memory: pool
	// -> time of its last row (see reentry_shadow.go).
	reentrySeen map[string]time.Time
	// smartLast / smartRowAt back the smart-money inflow shadow (see
	// smart_inflow_shadow.go): last GMGN reading per pool, and the time of each
	// pool's last journal row for the 30m dedup.
	smartLast  map[string]smartReading
	smartRowAt map[string]time.Time
	// cooldownLookup is a test seam; nil means s.seen.CooldownRemaining.
	cooldownLookup func(ctx context.Context, symbol, mint, pool string) time.Duration
}

// aiProbeFaultyExit is dlmm_ai_health.py's ai_route_faulty exit code; aiFaultyHold is how long
// that verdict routes batches deterministically before the probe is asked again.
const (
	aiProbeFaultyExit = 17
	aiFaultyHold      = 2 * time.Hour
)

func (s *Scanner) probeAI(ctx context.Context) ([]byte, error, bool, bool) {
	ttl := s.cfg.PollInterval
	if ttl <= 0 {
		ttl = time.Minute
	}
	if s.clock().Before(s.aiFaultyUntil) {
		return s.aiProbeOutput, s.aiProbeErr, s.aiProbeTimedOut, true
	}
	if !s.aiProbeCheckedAt.IsZero() && time.Since(s.aiProbeCheckedAt) < ttl {
		return s.aiProbeOutput, s.aiProbeErr, s.aiProbeTimedOut, true
	}
	args := strings.Fields(s.cfg.AIHealthCmd)
	var output []byte
	var err error
	s.aiProbeTimedOut = false
	if len(args) == 0 {
		err = fmt.Errorf("empty AI health command")
	} else {
		// Include Python/config startup above the probe's 60s HTTP deadline.
		probeCtx, cancel := context.WithTimeout(ctx, 65*time.Second)
		output, err = exec.CommandContext(probeCtx, args[0], args[1:]...).CombinedOutput()
		probeTimedOut := probeCtx.Err() == context.DeadlineExceeded
		cancel()
		if ctx.Err() != nil {
			return output, err, probeTimedOut, false
		}
		s.aiProbeTimedOut = probeTimedOut
	}
	if ctx.Err() != nil {
		return output, err, false, false
	}
	s.aiProbeCheckedAt = time.Now()
	s.aiProbeOutput = append(s.aiProbeOutput[:0], output...)
	s.aiProbeErr = err
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) && exitErr.ExitCode() == aiProbeFaultyExit {
		s.aiFaultyUntil = s.clock().Add(aiFaultyHold)
	}
	return s.aiProbeOutput, s.aiProbeErr, s.aiProbeTimedOut, false
}

// rhRunner is the slice of *robinhood.Runner the deploy path uses, narrowed to an
// interface so a test can drive the ordering below with a fake instead of
// spawning the node executor and hitting a live wallet.
type rhRunner interface {
	Enabled() bool
	Inventory(ctx context.Context) (robinhood.Inventory, error)
	Balance(ctx context.Context) (robinhood.Balances, error)
	Deploy(ctx context.Context, pool string, amount, rangePct, slippagePct float64, strategy, quote string) (string, error)
}

// entryTiming is robinhood.EntryTimingConfirm behind a var: it is the one call in
// the deploy path that spends a GeckoTerminal request per candidate, so a test
// has to be able to COUNT it — how many of these a cycle makes is the whole
// point of the ordering in robinhoodDeploy.
var entryTiming = robinhood.EntryTimingConfirm

// New wires a Scanner from config.
func New(cfg config.Config) *Scanner {
	seen := store.New(cfg.RedisAddr, cfg.RedisSeenKey, cfg.SeenTTL)
	// Give the robinhood package's OHLCV cache a persistent half, so candles
	// survive a restart: the daemon restarted twice on 2026-08-05 and each restart
	// re-fetched every walked pool's candles from GeckoTerminal at once. With no
	// REDIS_ADDR configured, *store.Seen answers "not cached" to every read and
	// this is a no-op — no branch needed here.
	robinhood.SetCandleStore(seen)
	robinhood.SetWatchStore(seen)
	return &Scanner{
		cfg:     cfg,
		seen:    seen,
		fwd:     webhook.New(cfg.WebhookURL, cfg.WebhookSecret),
		dep:     deploy.New(cfg.DeployCmd, cfg.ReportCmd, cfg.DeployTimeout),
		rhDep:   robinhood.New(cfg.RobinhoodExecutorCmd, cfg.RobinhoodDeployTimeout),
		rhDepV4: robinhood.New(cfg.RobinhoodV4ExecutorCmd, cfg.RobinhoodDeployTimeout),
	}
}

// modes returns the enabled screening modes.
func (s *Scanner) modes() []meteora.ModeParams {
	var out []meteora.ModeParams
	if s.cfg.EnableCasual {
		out = append(out, meteora.Casual)
	}
	if s.cfg.EnableMultiday {
		out = append(out, meteora.Multiday)
	}
	if s.cfg.EnableTurnover {
		out = append(out, meteora.Turnover)
	}
	// Pulse samples the same universe through a different window (5m
	// trending vs turnover's 30m fee-sorted full universe), so the two modes
	// surface largely disjoint pools — running both is the point.
	if s.cfg.EnablePulse {
		pulse := meteora.Pulse
		if meteora.ValidFeeActiveTVLBar(s.cfg.PulseMinFeeActiveTVL) {
			// The bar drives both Screen and the discovery filter_by (buildFilters), so the API
			// prefilter follows it; the supply shadow widens only below it (PULSE_NEARMISS_FEE_FLOOR).
			pulse.MinFeeActiveTVL = s.cfg.PulseMinFeeActiveTVL
		}
		out = append(out, pulse)
	}
	return out
}

// Run blocks, polling on PollInterval until ctx is cancelled.
func (s *Scanner) Run(ctx context.Context) {
	// The robinhood deploy fields are logged too, not just the mode toggles:
	// .env is the only place they can be set and it is unreadable by design
	// (guard-secrets.sh), so this line is the operator's ONLY way to confirm a
	// config edit actually took effect. A silently-wrong strategy here spends
	// real money on the wrong shape.
	log.Printf("scanner: started (interval=%v, casual=%v, multiday=%v, turnover=%v, pulse=%v, momentum=%v, robinhood=%v, rh-mature=%v, rh-ladder=%v, rh-usdg-ladder=%v, rh-pulse-ladder=%v, rh-turnover=%v)",
		s.cfg.PollInterval, s.cfg.EnableCasual, s.cfg.EnableMultiday, s.cfg.EnableTurnover, s.cfg.EnablePulse,
		s.cfg.EnableMomentumGate, s.cfg.EnableRobinhood, s.cfg.EnableRobinhoodMature, s.cfg.EnableRobinhoodLadder,
		s.cfg.EnableRobinhoodStockLadder, s.cfg.EnableRobinhoodPulseLadder, s.cfg.EnableRobinhoodTurnover)
	if s.cfg.PulseMaxTicketSOL > 0 {
		log.Printf("scanner: ticket cap (max_ticket_sol=%g, shipped on every Solana candidate)", s.cfg.PulseMaxTicketSOL)
	} else {
		log.Printf("scanner: ticket cap (max_ticket_sol=unset, the pipeline keeps its own env cap)")
	}
	if s.cfg.EnablePulse {
		// Separate line on purpose: the dashboard parses `scanner: started` as
		// name=bool pairs. This is the operator's only confirmation of the env.
		log.Printf("scanner: pulse audit bar (bot_holders_max=%g%%, audit_gate=%v)",
			s.cfg.PulseMaxBotHoldersPct, s.cfg.EnableAuditGate)
		log.Printf("scanner: pulse fee bar (fee_active_tvl_min=%g%%, nearmiss_floor=%g%%)",
			s.cfg.PulseMinFeeActiveTVL, s.cfg.PulseNearMissFeeFloor)
		log.Printf("scanner: pulse h24 downtrend bar (h24_drop_max=%g%%, applied by the pipeline)",
			s.cfg.PulseMaxH24DropPct)
		log.Printf("scanner: pulse h6 bar (h6_drop_max=%s, applied by the pipeline; old bar %g%%)",
			h1BarLabel(pulseH6Bar(s.cfg.PulseMaxH6DropPct)), meteora.OldPulseMaxH6DropPct)
		log.Printf("scanner: pulse thin-liquidity bar (liq_min_usd=%g, applied by the pipeline; 0 disables)",
			s.cfg.PulseLiqMinUSD)
		log.Printf("scanner: pulse relaxed gates (conviction_floor=%g, pvp_reject=%v, h1_drop_max=%s, applied by the pipeline)",
			s.cfg.PulseConvictionFloor, s.cfg.PulsePVPReject, h1BarLabel(s.cfg.PulseMaxH1DropPct))
		log.Printf("scanner: pulse exit profile (exit_profile=%s, applied by the monitor to new positions)",
			meteora.ParsePulseExitProfile(s.cfg.PulseExitProfile))
	}
	if s.cfg.EnableRobinhood || s.cfg.EnableRobinhoodMature || s.cfg.EnableRobinhoodLadder ||
		s.cfg.EnableRobinhoodStockLadder || s.cfg.EnableRobinhoodPulseLadder ||
		s.cfg.EnableRobinhoodTurnover {
		modes := make([]string, 0, len(s.cfg.RobinhoodDeployModes))
		for m := range s.cfg.RobinhoodDeployModes {
			modes = append(modes, m)
		}
		sort.Strings(modes) // map order is random; a config line must be stable
		log.Printf("scanner: robinhood deploy (enabled=%v, executor=%v, v4executor=%v, strategy=%s, modes=%s, max_open=%d, indicator_gate=%v)",
			s.cfg.RobinhoodDeployEnabled, s.rhDep.Enabled(), s.rhDepV4.Enabled(),
			s.cfg.RobinhoodDeployStrategy, strings.Join(modes, ","),
			s.cfg.RobinhoodMaxOpenPositions, s.cfg.RobinhoodIndicatorGate)
	}

	ticker := time.NewTicker(s.cfg.PollInterval)
	defer ticker.Stop()

	s.pollAll(ctx)
	for {
		select {
		case <-ticker.C:
			s.pollAll(ctx)
		case <-ctx.Done():
			log.Println("scanner: stopped")
			return
		}
	}
}

func (s *Scanner) pollAll(ctx context.Context) {
	for _, mp := range s.modes() {
		s.pollMode(ctx, mp)
	}
	if s.cfg.EnableRobinhood {
		// Each mode brings its own discovery source: the two theses sit on
		// opposite sides of a 24h age line and NO single feed spans both.
		// GeckoTerminal's new_pools is a launch feed (a pool scrolls off it in
		// minutes); Uniswap's gateway is a TVL leaderboard that indexes nothing
		// younger than a day. See mature.go.
		s.pollRobinhood(ctx, robinhood.Fresh, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchNewPools(s.cfg.RobinhoodDiscoverURL, now)
		})
	}
	if s.cfg.EnableRobinhoodMature {
		s.pollRobinhood(ctx, robinhood.Mature, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchMaturePools(robinhood.Mature, now)
		})
	}
	if s.cfg.EnableRobinhoodLadder {
		// TWO sources unioned (FetchLadderPools): the same gateway feed as
		// rh-mature — prefiltered with the LADDER params, since FetchMaturePools
		// takes the mode so its local prefilter matches the gates that will
		// actually run, which is what keeps the GeckoTerminal enrich to one
		// request — plus the CACHED GeckoTerminal trending page, which carries
		// v3 pools the gateway does not index at all (LEMON.FUN/WETH, measured
		// 2026-08-05). The trending page costs no extra request while rh-fresh
		// is enabled; see trending.go.
		//
		// Running rh-ladder alongside rh-mature makes entries the union of a
		// yield screen and a churn screen; the dedup store keys per pool per
		// mode, so a pool both modes like signals once each and then goes quiet
		// for its SEEN_TTL.
		s.pollRobinhood(ctx, robinhood.Ladder, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchLadderPools(robinhood.Ladder, now)
		})
	}
	if s.cfg.EnableRobinhoodStockLadder {
		// The same gateway feed a third time, prefiltered with the USDG-pinned
		// params. It costs an extra pair of gateway calls per cycle and cannot
		// share rh-ladder's: the prefilter is what keeps the GeckoTerminal
		// enrich to ONE request, and it can only be tuned to one mode's gates.
		// The two ladders never contest a pool — one takes WETH-quoted pools,
		// the other USDG-quoted, and the quote pin is checked in both the
		// prefilter and Screen.
		s.pollRobinhood(ctx, robinhood.StockLadder, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchMaturePools(robinhood.StockLadder, now)
		})
	}
	if s.cfg.EnableRobinhoodTurnover {
		// TWO sources unioned (FetchTurnoverPools): the gateway feed a fourth
		// time, prefiltered with the turnover band, PLUS GeckoTerminal's pool
		// list ranked by 24h volume. Same cost argument as rh-usdg-ladder for
		// the gateway half — the prefilter is what holds that enrich to ONE
		// request, and it can only be tuned to one mode's gates, so the modes
		// cannot share a fetch.
		//
		// The ranked half is THIS mode's, not the ladders'. A churn thesis is
		// paid in fee_tier x volume, while the gateway ranks by TVL, which sorts
		// hardest for the deep books where a small position earns least. The
		// measurement that forced it: of the 19 pools this mode minted into over
		// 2026-08-07..08, only 2 appear anywhere in the venue's top 60 by volume
		// (ranked.go).
		//
		// Ordered BEFORE the pulse ladder deliberately. rh-turnover is the
		// venue's earning thesis as of 2026-08-07 and the ladders are the
		// comparison arm, so when the GeckoTerminal budget runs short it must be
		// a ladder that starves, not this (see the rate-limit note in gtlimit.go
		// — the mode that runs last is the one a spent budget starves first).
		s.pollRobinhood(ctx, robinhood.Turnover, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchTurnoverPools(robinhood.Turnover, now)
		})
	}
	if s.cfg.EnableRobinhoodPulseLadder {
		// The only mode whose feed this venue cannot serve on demand. Its band
		// (1h-24h) sits between new_pools, which scrolls a pool off in minutes,
		// and the gateway, which starts at 24h — so FetchPulsePools reads a
		// registry the launch sweeps have been filling all along (pulse.go).
		// Ordered LAST for the reason rh-usdg-ladder trails rh-ladder: its enrich
		// is one more GeckoTerminal request, and the mode that runs last is the
		// one a spent budget starves first.
		s.pollRobinhood(ctx, robinhood.PulseLadder, func(now time.Time) ([]robinhood.Pool, error) {
			return robinhood.FetchPulsePools(robinhood.PulseLadder, now)
		})
	}
}

// rhBatchSummary renders a compact "SYM(score)" list for one log line.
func rhBatchSummary(batch []*robinhood.Candidate) string {
	parts := make([]string, 0, len(batch))
	for _, c := range batch {
		parts = append(parts, fmt.Sprintf("%s(%.0f)", c.BaseSymbol, c.Score))
	}
	return strings.Join(parts, ", ")
}

// pollRobinhood runs one discovery cycle for the Robinhood Chain venue
// (Phase 1, signal-only — see docs/ROBINHOOD_CHAIN_PLAN.md). Batches go to
// the webhook sink ONLY: the direct-deploy pipeline speaks Solana and must
// never receive an EVM candidate until the Phase 2 executor lands.
// robinhoodDeploy picks the batch's single highest-scoring candidate and
// mints it via uni_executor.js. There is no re-ranking pipeline like
// dlmm_pipeline.py here — screen.go already scores every candidate, so the
// pick is a plain argmax. Fails closed on any OpenPositions read error: with
// no monitor yet to close stale positions, an unknown count must never be
// treated as "room to deploy".
// pickOrder returns candidates in pick preference: clean candidates by score
// descending, then copycats by score descending — the ranking pickBest used
// to argmax over, kept as a full order so the entry-timing gate can fall
// through to the next-best candidate instead of forfeiting the cycle
// (mirroring dlmm_pipeline.py's batch pick loop).
func pickOrder(batch []*robinhood.Candidate) []*robinhood.Candidate {
	out := append([]*robinhood.Candidate(nil), batch...)
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].IsCopycat != out[j].IsCopycat {
			return !out[i].IsCopycat
		}
		return out[i].Score > out[j].Score
	})
	return out
}

// protoKey is the cache key for anything read once per EXECUTOR rather than once
// per candidate — the wallet balance, today. v4 poolIds mint through
// uni_v4_executor.js and everything else through uni_executor.js, and the two
// executors can hold different wallets, so a v3 and a v4 candidate in one batch
// must not share a balance.
func protoKey(c *robinhood.Candidate) string {
	if c.Protocol == "v4" {
		return "v4"
	}
	return "v3"
}

// runnerFor picks the executor that can mint this candidate. Same rule as
// protoKey, and it must stay that way: a balance cached under one key has to have
// come from the runner that later spends it.
func (s *Scanner) runnerFor(c *robinhood.Candidate) rhRunner {
	if c.Protocol == "v4" {
		return s.rhDepV4
	}
	return s.rhDep
}

// deploySize is one candidate's sizing answer, computed before the entry-timing
// walk so an unfundable batch costs zero GeckoTerminal requests. A non-empty skip
// means "do not deploy this one" and carries the operator-facing reason; the
// remaining fields are only meaningful when skip is empty, except that the log
// line for the winning pick reads them all.
type deploySize struct {
	skip     string // non-empty: reason this candidate cannot be funded
	amount   float64
	unit     string // "WETH" or "USDG" — the quote asset amount is denominated in
	quote    string // quote token address handed to the executor
	strategy string
	sizeCfg  robinhood.SizeParams
	sizeBal  float64
	// tenure is the pool's graded close history and tenureNote the ramp's
	// operator-facing label ("" when there is no tenure backend). Carried on the
	// sizing answer because the fill-rate veto in the pick walk needs the same
	// read the ramp already paid for.
	tenure     robinhood.Tenure
	tenureNote string
}

// sizeFor sizes one candidate from the LIVE wallet, not a fixed constant — same
// rationale as the Solana pipeline's compute_deploy_amount. The caller has
// already failed closed on an unreadable balance: guessing a size is how you
// overspend or mint dust.
func (s *Scanner) sizeFor(ctx context.Context, c *robinhood.Candidate, bal robinhood.Balances) deploySize {
	// Gas is native ETH here, not the assets we LP with — a WETH/USDG-rich
	// wallet can still be too broke to pay for the mint.
	if bal.ETH < s.cfg.RobinhoodMinGasEth {
		return deploySize{skip: fmt.Sprintf("gas %.6f ETH < %.6f floor — fund the wallet",
			bal.ETH, s.cfg.RobinhoodMinGasEth)}
	}
	// Size in the candidate's quote asset. USDG pools size off the USDG
	// balance with the dollar-unit params; WETH and native-ETH pools size off
	// WETH (the executor unwraps on demand for native settles). The quote
	// address goes to BOTH executors now — v4 needs it to know which side of
	// the PoolKey to settle in, and v3 needs it since the usdg_ladder landed
	// (uni_executor.js resolves the pool's quote side from it, defaulting to
	// WETH when the flag is absent).
	sz := deploySize{
		sizeCfg: s.cfg.RobinhoodSize,
		sizeBal: bal.WETH,
		unit:    "WETH",
		quote:   c.QuoteAddress,
	}
	if strings.EqualFold(sz.quote, robinhood.USDG) {
		sz.sizeCfg, sz.sizeBal, sz.unit = s.cfg.RobinhoodSizeUSDG, bal.USDG, "USDG"
	}
	// The ladder shape is quote-agnostic but its NAME is not: the journal, the
	// close report and uni_monitor.py's re-pin rulebook all read the strategy
	// string, and a USDG ladder logged as "weth_ladder" would be unreadable in
	// a close journal that mixes both. Same executor path either way.
	sz.strategy = s.cfg.RobinhoodDeployStrategy
	if sz.strategy == "weth_ladder" && sz.unit == "USDG" {
		sz.strategy = "usdg_ladder"
	}
	// rh-turnover's shape is intrinsic to its thesis, not an operator choice, so
	// the mode pins it rather than inheriting ROBINHOOD_DEPLOY_STRATEGY — the
	// same way the quote asset pins it above. `weth_below` is ONE one-sided
	// quote rung resting adjacent to spot, re-pinned by uni_monitor.py whenever
	// price drifts off it or it stops earning.
	//
	// Not a ladder, and not two-sided, and both halves of that are evidence:
	// 104 live ladder closes earned zero because two thirds of the capital sat
	// in rungs the market never traded into, while `balanced_tight` pre-swaps
	// half the commit into the memecoin and lost 15.04%/trade holding it. Solana
	// settled the same question in select_batch_strategy(), which ends in an
	// unconditional `return "sol_bidask"` — every mode there, turnover included,
	// enters holding zero token. What turnover adds over the ladder is not the
	// shape but the re-center loop, which is what the churn screen was always
	// paying for.
	if c.Mode == robinhood.Turnover.Mode {
		sz.strategy = "weth_below"
	}
	sz.amount = robinhood.ComputeDeployAmount(sz.sizeBal, sz.sizeCfg)
	// Pool tenure ramp. The wallet says how much we CAN spend; this says how much
	// this particular pool has earned the right to. Applied after the balance
	// sizing and before the floor check, so a probe that lands under the floor is
	// reported as unfundable by the same line as any other sub-floor position.
	//
	// Measured 2026-08-13 over the venue's own 24 WETH pools: the 18 that had
	// survived fewer than 8 cycles absorbed 54% of the spend and lost 5-22% of
	// it, while the 2 that had survived 20+ returned +6.5%. Nothing about the
	// SELECTION was wrong there — those pools passed the same screen — the
	// allocation was, because an untested pool and a pool with 23 clean
	// re-centers were sized identically.
	cyc, fills, known := s.seen.RobinhoodTenure(ctx, c.Pool)
	sz.tenure = robinhood.Tenure{Cycles: cyc, Fills: fills, Known: known}
	sz.amount, sz.tenureNote = robinhood.TenureSize(sz.amount, sz.sizeCfg, sz.tenure, s.cfg.RobinhoodTenure)
	if sz.amount <= 0 {
		sz.skip = fmt.Sprintf("%.5f %s balance cannot fund a %.5f floor position (reserve %.5f)",
			sz.sizeBal, sz.unit, sz.sizeCfg.Floor, sz.sizeCfg.Reserve)
	}
	return sz
}

// robinhoodDeploy returns whether the batch was CONSUMED — i.e. reached a
// decision that depended on the candidates themselves (deployed, or rejected by
// the picker / entry timing). It returns false when the blocker was wallet
// state rather than the pools: at the position cap, an uncountable inventory,
// an unreadable balance, a quote asset too thin to fund the floor, or an
// executor that failed to mint. Those resolve on their own — a position
// closes, a transfer lands, the next mint sticks — and the caller
// unmarks the batch so the pools come back next cycle instead of serving their
// full ROBINHOOD_SEEN_TTL in silence. Measured 2026-08-06: a 0-WETH wallet
// silenced its only pulse-ladder candidate for six hours on a skip that cost
// the pool nothing.
func (s *Scanner) robinhoodDeploy(ctx context.Context, mode string, batch []*robinhood.Candidate) bool {
	// Keep only candidates an enabled executor can actually mint: v3 pools
	// need uni_executor.js, v4 poolIds need uni_v4_executor.js (Phase 7).
	// With no v4 executor configured, v4 candidates stay observe-only —
	// exactly the pre-Phase-7 behavior.
	eligible := batch[:0:0]
	for _, c := range batch {
		if c.Protocol == "v4" && s.rhDepV4.Enabled() || c.Protocol != "v4" && s.rhDep.Enabled() {
			eligible = append(eligible, c)
		}
	}
	if len(eligible) < len(batch) {
		log.Printf("scanner[%s]: %d candidate(s) excluded from deploy (no executor for their protocol)", mode, len(batch)-len(eligible))
	}
	if len(eligible) == 0 {
		// Consumed: no enabled executor can ever mint these pools, so retrying
		// them next cycle would only re-walk the same protocol mismatch.
		return true
	}

	// Walk candidates in score order (copycats demoted: a same-symbol collision
	// means we can't tell the real token from the imposter, so LPing one is a
	// coin flip on holding the loser). The supertrend_or_rsi entry-timing gate
	// vetoes candidates whose token is in a confirmed downtrend — the FOX
	// lesson: rh-mature's fee/TVL selection loves pools whose yield is paid by
	// a collapsing price, and the raw h1 screen gate (-15%) sits looser than
	// the monitor's downtrend exit (-5%), so an unchecked pick can be one tick
	// from its own close. Data-unavailable fails open, per the gate convention.
	// The position census comes BEFORE the pick, not after it, because the
	// per-token cap must be able to skip a blocked candidate and fall through to
	// the next-best one. Both caps read this one census. It spans BOTH executors
	// — v3 NPM positions and v4 posm positions draw on the same wallet, so the
	// brake is per-wallet, not per-protocol — and fails closed if any enabled
	// executor cannot be counted.
	open := 0
	held := map[string]int{}
	for _, r := range []rhRunner{s.rhDep, s.rhDepV4} {
		if !r.Enabled() {
			continue
		}
		inv, err := r.Inventory(ctx)
		if err != nil {
			log.Printf("scanner[%s]: DEPLOY SKIPPED (position count unknown, failing closed): %v", mode, err)
			return false
		}
		open += inv.Ladders
		for t, n := range inv.ByToken {
			held[t] += n
		}
	}
	if open >= s.cfg.RobinhoodMaxOpenPositions {
		log.Printf("scanner[%s]: DEPLOY SKIPPED %s (%s): at position cap %d/%d",
			mode, eligible[0].BaseSymbol, eligible[0].Pool[:10], open, s.cfg.RobinhoodMaxOpenPositions)
		return false
	}

	order := pickOrder(eligible)

	// Sizing comes BEFORE the candidate walk, and the reason is GeckoTerminal
	// budget rather than tidiness. Every walked candidate can cost one OHLCV
	// request (the entry-timing gate below), and GT's public tier is ~10
	// requests/minute for the whole box — measured 2026-08-05, when rh-usdg-ladder
	// logged 82 `status 429` in six hours and ~23% of its cycles discovered nothing
	// because the mature enrich call fails closed without a slot. What the wallet
	// holds never depended on which candidate won, so a mode whose quote asset is
	// unfunded used to spend a request per candidate to reach a skip that was
	// already certain — every cycle, forever, since nothing about an empty wallet
	// changes on its own. Reading it first makes that cycle cost zero requests.
	//
	// Balance is per EXECUTOR while the executor is per candidate (v3 pools mint
	// through uni_executor.js, v4 poolIds through uni_v4_executor.js), so balances
	// are read once per protocol present in the batch and cached; the pick still
	// deploys through its own runner further down. This moves WHEN the wallet is
	// read, never which executor mints.
	bals := map[string]robinhood.Balances{}
	for _, c := range order {
		key := protoKey(c)
		if _, ok := bals[key]; ok {
			continue
		}
		bal, err := s.runnerFor(c).Balance(ctx)
		if err != nil {
			log.Printf("scanner[%s]: DEPLOY SKIPPED (balance unknown, failing closed): %v", mode, err)
			return false
		}
		bals[key] = bal
	}
	sizes := make(map[string]deploySize, len(order))
	fundable := 0
	for _, c := range order {
		sz := s.sizeFor(ctx, c, bals[protoKey(c)])
		sizes[c.Pool] = sz
		if sz.skip == "" {
			fundable++
		}
	}
	if fundable == 0 {
		// Nothing here is affordable, and no entry-timing request was spent to learn
		// it. The line names the top-ranked candidate because a mode pins ONE quote
		// asset (ModeParams.QuoteAsset), so the reason is identical for every
		// candidate in the batch and this is the one the old post-pick check would
		// have reported.
		c := order[0]
		log.Printf("scanner[%s]: DEPLOY SKIPPED %s (%s): %s", mode, c.BaseSymbol, c.Pool[:10], sizes[c.Pool].skip)
		return false
	}

	var best *robinhood.Candidate
	for _, c := range order {
		// Per-token cap. The same underlying lists in several pools here — three
		// fee tiers is normal for an equity, and v4 multiplies that by tick
		// spacing — so without this one token can hold every slot: three walls
		// under one price, filling together, which is the concentration the slot
		// budget exists to prevent.
		if n := s.cfg.RobinhoodMaxPerToken; n > 0 {
			if h := held[strings.ToLower(c.BaseAddress)]; h >= n {
				log.Printf("scanner[%s]: %s (%s) skipped: wallet already holds %d/%d wall(s) of this token",
					mode, c.BaseSymbol, c.Pool[:10], h, n)
				continue
			}
		}
		// Re-entry cooldown, the Solana port. A pool that already ran one of our
		// walls over is the single best predictor this venue offers of running
		// over the next one: of 11 rung fills to 2026-08-07, six were a repeat
		// in a pool that had filled before, and the repeats averaged -11.8%
		// against -6.7% for the first. Checked BEFORE the entry-timing gate
		// because that gate costs a GeckoTerminal request and this costs a local
		// Redis read. Only fill-class closes write the key — see
		// store.RobinhoodCooldown.
		if cd, why := s.seen.RobinhoodCooldown(ctx, c.Pool, c.BaseAddress); cd > 0 {
			log.Printf("scanner[%s]: %s (%s) skipped: re-entry cooldown %s left (%s)",
				mode, c.BaseSymbol, c.Pool[:10], cd.Round(time.Minute), why)
			continue
		}
		// Fill-rate veto — the long horizon the 4h cooldown above cannot see. That
		// one brakes the pool that JUST filled; this one convicts the pool that
		// keeps doing it, and would otherwise clear its cooldown and come back
		// every four hours. Checked here, before the entry-timing gate, for the
		// same reason the cooldown is: the read is local and that gate costs a
		// GeckoTerminal request.
		if why := robinhood.TenureReject(sizes[c.Pool].tenure, s.cfg.RobinhoodTenure); why != "" {
			log.Printf("scanner[%s]: %s (%s) skipped: %s",
				mode, c.BaseSymbol, c.Pool[:10], why)
			continue
		}
		if sz := sizes[c.Pool]; sz.skip != "" {
			// Only reachable when one batch mixes protocols whose executors report
			// different assets (the v4 build reports USDG; an older v3 build may
			// not) — with one fundability answer for the batch the pre-walk check
			// above has already returned. Skipping the candidate rather than the
			// cycle keeps an affordable sibling deployable, and costs no request.
			log.Printf("scanner[%s]: %s (%s) skipped: %s", mode, c.BaseSymbol, c.Pool[:10], sz.skip)
			continue
		}
		if s.cfg.RobinhoodIndicatorGate {
			if confirmed, detail, ok := entryTiming(c.Pool); ok && !confirmed {
				log.Printf("scanner[%s]: %s (%s) rejected on entry timing: %s",
					mode, c.BaseSymbol, c.Pool[:10], detail)
				continue
			} else if !ok {
				log.Printf("scanner[%s]: %s (%s) entry timing unavailable (%s) — proceeding on other gates (fail-open)",
					mode, c.BaseSymbol, c.Pool[:10], detail)
			}
		}
		best = c
		break
	}
	if best == nil {
		// Consumed on purpose, even though the per-token cap is wallet state: the
		// entry-timing gate costs one OHLCV request per candidate, and unmarking
		// here would re-spend that on the same pools every cycle — the GT budget
		// this function's sizing order exists to protect.
		log.Printf("scanner[%s]: DEPLOY SKIPPED — per-token cap and entry timing rejected all %d candidate(s)", mode, len(eligible))
		return true
	}
	if best.IsCopycat {
		log.Printf("scanner[%s]: DEPLOY PICK is a copycat (%s, %d share ticker %q) — no clean candidate this batch",
			mode, best.Pool[:10], best.CopycatCount, best.BaseSymbol)
	}
	runner := s.rhDep
	if best.Protocol == "v4" {
		runner = s.rhDepV4
	}

	sz := sizes[best.Pool]
	// The tenure clause is appended rather than folded into the percentage
	// clause: the percentage is what the WALLET allowed, the tenure note is what
	// the POOL earned, and a size that reads as 45%-of-balance when the ramp
	// actually cut it to a floor probe is the kind of log line that costs an
	// afternoon to reconcile against the journal.
	tenure := ""
	if sz.tenureNote != "" {
		tenure = fmt.Sprintf(" [%s, %d/%d fills]", sz.tenureNote, sz.tenure.Fills, sz.tenure.Cycles)
	}
	log.Printf("scanner[%s]: DEPLOY PICK %s (%s, %s) score=%.0f amount=%.5f %s (%.0f%% of %.5f bal, reserve %.5f) strategy=%s%s",
		mode, best.BaseSymbol, best.Pool[:10], best.Protocol, best.Score, sz.amount, sz.unit,
		sz.sizeCfg.Pct*100, sz.sizeBal, sz.sizeCfg.Reserve, sz.strategy, tenure)

	out, err := runner.Deploy(ctx, best.Pool, sz.amount, s.cfg.RobinhoodRangePct, s.cfg.RobinhoodSlippagePct, sz.strategy, sz.quote)
	if err != nil {
		log.Printf("scanner[%s]: DEPLOY FAILED %s (%s): %v\n%s", mode, best.BaseSymbol, best.Pool[:10], err, out)
		return false
	}
	deployed := robinhood.Deployed(out)
	summary := robinhood.Summarize(out)
	log.Printf("scanner[%s]: DEPLOY done (deployed=%v) %s\n%s", mode, deployed, best.BaseSymbol, summary)
	if deployed {
		if rerr := s.dep.Report(ctx, summary); rerr != nil {
			log.Printf("scanner[%s]: report delivery failed: %v", mode, rerr)
		}
	}
	return true
}

// rhFetcher is a mode's discovery source. It takes the cycle's clock so the
// mature source can age-filter before spending its enrichment budget, keeping
// the single clock read at this edge (see the no-hidden-clock-reads rule).
type rhFetcher func(now time.Time) ([]robinhood.Pool, error)

func (s *Scanner) pollRobinhood(ctx context.Context, mp robinhood.ModeParams, fetch rhFetcher) {
	now := time.Now()
	pools, err := fetch(now)
	if err != nil {
		log.Printf("scanner[%s]: fetch error: %v", mp.Mode, err)
		return
	}

	var screened, deduped, holderRejected, secRejected, hqRejected, gmgnEnriched, storeErrors int
	rejects := map[string]int{}

	var batch []*robinhood.Candidate
	var batchKeys []string
	for _, p := range pools {
		cand, reason := robinhood.Screen(p, mp, now)
		if reason != "" {
			rejects[reasonKey(reason)]++
			continue
		}
		screened++

		// Dedup BEFORE the safety fetches — same budget discipline as the
		// Solana venue's momentum/audit ordering. The rh: prefix keeps venue
		// keys disjoint from Solana pool keys in the shared store.
		poolKey := "rh:" + mp.Mode + ":" + cand.Pool
		seenTTL := s.cfg.RobinhoodSeenTTL
		if mp.Mode == robinhood.Turnover.Mode {
			// A re-pinning mode must be able to re-signal the pool it just left
			// — see TurnoverSeenTTL. Fill-class closes are held off by the
			// deploy-time cooldown, not by this window.
			seenTTL = robinhood.TurnoverSeenTTL
		}
		if mp.Mode == robinhood.StockLadder.Mode {
			// A re-pin exit wants its own pool back, not a different one — see
			// RobinhoodStockSeenTTL. The stock universe is small enough that
			// the venue default silences every candidate simultaneously.
			seenTTL = s.cfg.RobinhoodStockSeenTTL
		}
		fresh, err := s.seen.MarkIfNewTTL(ctx, poolKey, seenTTL)
		if err != nil {
			// Counted into the cycle line: with Redis down every candidate lands here and the
			// cycle reads passed_screen>0 sent=0 with no other trace (dashboard: seen_store_errors).
			storeErrors++
			log.Printf("scanner[%s]: seen store error: %v", mp.Mode, err)
			continue
		}
		if !fresh {
			deduped++
			continue
		}

		// Sticky contract-security verdict, checked BEFORE any enrichment call:
		// a token this gate has already convicted must not be re-screened at all,
		// and skipping it here also saves the two GMGN requests and the Blockscout
		// one. GMGN's answer flaps — BLINK read honeypot on ten cycles and unknown
		// on two, and the fail-open arm minted into it on both of those.
		if r := s.seen.SecurityBlacklisted(ctx, cand.BaseAddress); r != "" {
			secRejected++
			log.Printf("scanner[%s]: %s (%s) rejected on security (recorded): %s",
				mp.Mode, cand.BaseSymbol, cand.Pool[:10], r)
			continue
		}

		// Blockscout holder floor (fail-open on fetch failure).
		if n, ok := robinhood.FetchHolders(cand.BaseAddress); ok {
			if s.cfg.RobinhoodMinHolders > 0 && n < s.cfg.RobinhoodMinHolders {
				holderRejected++
				log.Printf("scanner[%s]: %s (%s) rejected: holders %d < %d",
					mp.Mode, cand.BaseSymbol, cand.Pool[:10], n, s.cfg.RobinhoodMinHolders)
				continue
			}
			cand.Holders = &n
		}

		// GMGN contract-security gate. DIVERGENCE from the fail-open rule,
		// on purpose: a POSITIVE honeypot/blacklist/sell-tax detection hard
		// rejects (EVM's #1 rug vector); unknown (-1/null) still passes.
		if s.cfg.GmgnAPIKey != "" {
			if sec, ok := robinhood.FetchSecurity(s.cfg.GmgnAPIKey, cand.BaseAddress, now.Unix()); ok {
				if r := robinhood.SecurityReject(sec); r != "" {
					secRejected++
					// Record the conviction so the next cycle's "unknown" cannot
					// undo it — see Seen.SecurityBlacklisted.
					s.seen.BlacklistSecurity(ctx, cand.BaseAddress, r)
					log.Printf("scanner[%s]: %s (%s) rejected on security: %s",
						mp.Mode, cand.BaseSymbol, cand.Pool[:10], r)
					continue
				}
				cand.ApplySecurity(sec)
			}

			// GMGN holder-quality gate — same rat/bundler caps as Solana.
			if ti, ok := robinhood.FetchTokenInfo(s.cfg.GmgnAPIKey, cand.BaseAddress, now.Unix()); ok {
				if r := robinhood.HolderQualityReject(ti, s.cfg.GmgnMaxRatPct, s.cfg.GmgnMaxBundlerPct); r != "" {
					hqRejected++
					log.Printf("scanner[%s]: %s (%s) rejected on gmgn: %s",
						mp.Mode, cand.BaseSymbol, cand.Pool[:10], r)
					continue
				}
				cand.ApplyTokenInfo(ti)
				gmgnEnriched++
			}
		}

		batch = append(batch, cand)
		batchKeys = append(batchKeys, poolKey)
	}

	// Copycat guard: flag same-symbol collisions within this batch (advisory —
	// never rejects; the picker demotes flagged candidates). Cheap, no I/O.
	if flagged := robinhood.EnrichCopycat(batch); flagged > 0 {
		log.Printf("scanner[%s]: copycat guard flagged %d candidate(s)", mp.Mode, flagged)
	}

	sent := 0
	if len(batch) > 0 {
		if s.cfg.RobinhoodDeployEnabled && (s.rhDep.Enabled() || s.rhDepV4.Enabled()) &&
			s.cfg.RobinhoodDeployModes[strings.TrimPrefix(mp.Mode, "rh-")] {
			// Direct deploy (Phase 2): bypasses OBSERVE/webhook entirely,
			// mirroring how Solana's DEPLOY_CMD bypasses its webhook. Gated
			// per-mode by ROBINHOOD_DEPLOY_MODES — a mode outside the set
			// (e.g. fresh while only mature trades) still journals below.
			if s.robinhoodDeploy(ctx, mp.Mode, batch) {
				sent = len(batch)
			} else {
				// Wallet state blocked the batch, not the pools — put them back so
				// the next cycle re-offers them once a slot or the funding lands.
				for _, k := range batchKeys {
					s.seen.Unmark(ctx, k)
				}
			}
		} else if !s.cfg.RobinhoodWebhook {
			// Observe-only (Phase 1 default): journal the full payload so the
			// gate thresholds can be calibrated from logs, without exposing the
			// Solana-only Hermes subscription / deploy pipeline to EVM batches.
			sent = len(batch)
			if body, err := json.Marshal(batch); err == nil {
				log.Printf("scanner[%s]: OBSERVE batch of %d pools: %s\n%s", mp.Mode, sent, rhBatchSummary(batch), body)
			}
		} else if err := s.fwd.Send("robinhood_pool_discovery", batch, time.Now().Unix()); err != nil { // send-time clock: V2 signature must land inside Hermes' 300s window
			for _, k := range batchKeys {
				s.seen.Unmark(ctx, k)
			}
			log.Printf("scanner[%s]: webhook error for batch of %d (will retry): %v", mp.Mode, len(batch), err)
		} else {
			sent = len(batch)
			log.Printf("scanner[%s]: SIGNAL batch sent %d pools: %s", mp.Mode, sent, rhBatchSummary(batch))
		}
	}

	line := fmt.Sprintf("scanner[%s]: cycle done — fetched=%d passed_screen=%d deduped=%d holder_rejected=%d sec_rejected=%d gmgn_rejected=%d gmgn_enriched=%d sent=%d store_errors=%d",
		mp.Mode, len(pools), screened, deduped, holderRejected, secRejected, hqRejected, gmgnEnriched, sent, storeErrors)
	if len(rejects) > 0 {
		line += " rejects[" + rejectSummary(rejects) + "]"
	}
	log.Print(line)
}

// directDeploy hands the batch straight to the deterministic picker pipeline
// (DEPLOY_CMD) instead of the agent webhook, then delivers a short outcome
// report via REPORT_CMD. Runs synchronously inside the poll loop: deploys are
// rare relative to poll cycles and serializing them prevents two modes from
// racing the same wallet balance. Returns the number of candidates handed
// over (0 on execution failure, which unmarks the batch for retry).
func (s *Scanner) directDeploy(ctx context.Context, mode string, batch []*meteora.Candidate, batchKeys []string) int {
	body, err := json.Marshal(batch)
	if err != nil {
		log.Printf("scanner[%s]: batch marshal error: %v", mode, err)
		return 0
	}
	out, err := s.dep.Deploy(ctx, body, mode)
	if err != nil {
		// Execution failure (timeout, non-zero exit — e.g. failed on-chain
		// deploy), not a deterministic reject: unmark so the batch retries
		// next cycle, mirroring the webhook-failure path.
		for _, k := range batchKeys {
			s.seen.Unmark(ctx, k)
		}
		log.Printf("scanner[%s]: direct deploy failed for batch of %d (will retry): %v\n%s", mode, len(batch), err, out)
		return 0
	}
	deployed := deploy.Deployed(out)
	summary := deploy.Summarize(out, mode)
	log.Printf("scanner[%s]: direct deploy done (deployed=%v) for %s\n%s", mode, deployed, batchSummary(batch), summary)
	// Journal the per-candidate gate decisions — without these, a run of
	// deterministic rejects is undiagnosable from the logs alone.
	if narrative := deploy.GateNarrative(out); narrative != "" {
		log.Printf("scanner[%s]: conviction narrative:\n%s", mode, narrative)
	}
	if deployed || s.cfg.ReportRejects {
		if rerr := s.dep.Report(ctx, summary); rerr != nil {
			log.Printf("scanner[%s]: report delivery failed: %v", mode, rerr)
		}
	}
	return len(batch)
}

func (s *Scanner) pollMode(ctx context.Context, mp meteora.ModeParams) {
	if wait := s.seen.CapacityRemaining(ctx, mp.Mode); wait > 0 {
		log.Printf("scanner[%s]: recent capacity refusal; defer entry scan/AI for %s", mp.Mode, wait.Round(time.Second))
		return
	}
	pools, shadowPools, err := s.fetchPools(mp)
	if err != nil {
		log.Printf("scanner[%s]: fetch error: %v", mp.Mode, err)
		return
	}
	// Logging only: journals near misses from the widened page before the
	// screen below decides anything. Passers are not near misses, so this
	// never overlaps with what gets forwarded.
	for _, p := range shadowPools {
		s.recordSupplyShadow(p, mp)
	}

	// Per-poll tally so a quiet cycle logs "scanned N, 0 passed" instead of
	// nothing — distinguishes "working, nothing qualified" from "API empty".
	var screened, cooldownBlocked, deduped, storeErrors, momRejected, auditRejected, gmgnRejected, gmgnEnriched, loneHeld, pvpFlagged int
	rejects := map[string]int{}

	// Batch mode: collect every fresh, momentum-passing candidate this cycle and
	// emit ONE signal carrying the whole array. The agent then compares the set,
	// picks the strongest pool + strategy, and deploys — instead of first-come
	// per-pool sends where a mediocre early pool grabs a slot the best pool wanted.
	var batch []*meteora.Candidate
	var batchKeys []string
	var momRejectedKeys []string
	for _, p := range pools {
		cand, reason := meteora.Screen(p, mp)
		if reason != "" {
			rejects[reasonKey(reason)]++ // per-pool detail too noisy; tallied per gate
			continue
		}
		screened++

		// Check symbol, mint and pool cooldowns before AI dispatch and dedup.
		// Rejected pools can return as soon as their existing cooldown expires.
		if cd := s.cooldownRemaining(ctx, cand.BaseSymbol, cand.BaseMint, cand.Pool); cd > 0 {
			cooldownBlocked++
			recordSolanaReject(mp.Mode, p, cand, "cooldown", cd.String(), nil)
			if mp.Mode == "pulse" {
				s.recordReentryBlocked(p, cand, cd) // logging only
			}
			log.Printf("scanner[%s]: %s (%s) in re-entry cooldown (%s left)",
				mp.Mode, cand.BaseSymbol, cand.Pool[:8], cd.Round(time.Minute))
			continue
		}

		// Dedup BEFORE the momentum fetch so we don't hit DexScreener for
		// pools we've already emitted this window. Turnover uses its own
		// shorter window: fast-cycle positions live minutes, and the default
		// TTL silenced still-qualifying pools long after their cycle ended.
		poolKey := mp.Mode + ":" + cand.Pool
		seenTTL := s.cfg.SeenTTL
		switch mp.Mode {
		case "turnover":
			seenTTL = s.cfg.TurnoverSeenTTL
		case "pulse":
			// 5m discovery window — the pools churn faster than turnover's, so
			// re-signalling must not be silenced for the default TTL either.
			seenTTL = s.cfg.PulseSeenTTL
		case "casual":
			// Casual positions + their close cooldown resolve within hours;
			// see CasualSeenTTL in config for why 24h over-silenced.
			seenTTL = s.cfg.CasualSeenTTL
		}
		fresh, err := s.seen.MarkIfNewTTL(ctx, poolKey, seenTTL)
		if err != nil {
			// Counted into the cycle line: with Redis down every candidate lands here and the
			// cycle reads passed_screen>0 sent=0 with no other trace (dashboard: seen_store_errors).
			storeErrors++
			log.Printf("scanner[%s]: seen store error: %v", mp.Mode, err)
			continue
		}
		if !fresh {
			deduped++
			continue
		}

		// Momentum / downtrend gate (best-effort, fail-open). Rejected pools
		// retry next cycle: a transient dump is not a delivered signal. Opt-out via
		// ModeParams.SkipMomentumGate — a directional gate does not fit every
		// screen; see the Pulse comment in meteora/screen.go.
		if s.cfg.EnableMomentumGate && !mp.SkipMomentumGate {
			if m, ok := meteora.GetMomentum(cand.BaseMint); ok {
				if r := meteora.MomentumReject(m, mp); r != "" {
					momRejected++
					recordSolanaReject(mp.Mode, p, cand, "momentum", r, m)
					momRejectedKeys = append(momRejectedKeys, poolKey)
					log.Printf("scanner[%s]: %s (%s) rejected on momentum: %s", mp.Mode, cand.BaseSymbol, cand.Pool[:8], r)
					continue
				}
			}
		}

		// Jupiter audit gate (best-effort, fail-open, same seen semantics as
		// momentum). Hard-rejects bot-farmed tokens; otherwise enriches the
		// candidate with bot % / global fees so the agent judges with the
		// audit on-screen instead of re-fetching it. A pulse candidate also
		// carries the bar itself, so the pipeline's bots penalty
		// (dlmm_bot_band.py) uses this process's PULSE_MAX_BOT_HOLDERS_PCT
		// even when the agent runs the pipeline under another environment.
		if mp.Mode == "pulse" && meteora.ValidBotHoldersBar(s.cfg.PulseMaxBotHoldersPct) {
			bar := s.cfg.PulseMaxBotHoldersPct
			cand.PulseBotBarPct = &bar
		}
		if mp.Mode == "pulse" {
			feeBar := mp.MinFeeActiveTVL
			cand.PulseFeeBarPct = &feeBar
			if p.FeeActiveTVLRatio < meteora.PulseOldMinFeeActiveTVL {
				cand.FeeGate = &meteora.FeeGate{BelowOldBar: true, Ratio: p.FeeActiveTVLRatio}
			}
		}
		// The ticket ceiling rides on every Solana candidate (all modes): an agent-run
		// pipeline reads the Hermes profile's env, which may not carry the daemon's cap.
		if s.cfg.PulseMaxTicketSOL > 0 {
			ticketCap := s.cfg.PulseMaxTicketSOL
			cand.MaxTicketSOL = &ticketCap
		}
		if mp.Mode == "pulse" && meteora.ValidLiqMinUSD(s.cfg.PulseLiqMinUSD) {
			liqMin := s.cfg.PulseLiqMinUSD
			cand.PulseLiqMinUSD = &liqMin
		}
		if mp.Mode == "pulse" {
			floor, pvpReject, h1 := s.cfg.PulseConvictionFloor, s.cfg.PulsePVPReject, s.cfg.PulseMaxH1DropPct
			if !meteora.ValidConvictionFloor(floor) {
				floor = meteora.OldPulseConvictionFloor
			}
			if h1 != 0 && !meteora.ValidH24DropBar(h1) {
				h1 = meteora.OldPulseMaxH1DropPct
			}
			cand.PulseConvictionFloor, cand.PulsePVPReject, cand.PulseH1BarPct = &floor, &pvpReject, &h1
			// A zero-value Config (tests, embedders) still ships a valid profile.
			cand.PulseExitProfile = meteora.ParsePulseExitProfile(s.cfg.PulseExitProfile)
		}
		if mp.Mode == "pulse" {
			h6 := pulseH6Bar(s.cfg.PulseMaxH6DropPct)
			cand.PulseH6BarPct = &h6
		}
		if mp.Mode == "pulse" && meteora.ValidH24DropBar(s.cfg.PulseMaxH24DropPct) {
			h24 := s.cfg.PulseMaxH24DropPct
			cand.PulseH24BarPct = &h24
		}
		if s.cfg.EnableAuditGate {
			if a, ok := meteora.FetchAudit(cand.BaseMint); ok {
				if r := meteora.AuditReject(a, mp.Mode, s.cfg.PulseMaxBotHoldersPct); r != "" {
					auditRejected++
					recordSolanaReject(mp.Mode, p, cand, "audit", r, a)
					log.Printf("scanner[%s]: %s (%s) rejected on audit: %s", mp.Mode, cand.BaseSymbol, cand.Pool[:8], r)
					continue
				}
				cand.ApplyAudit(a)
			}
		}

		// GMGN holder-quality gate (fail-open, same seen semantics as
		// momentum/audit). Hard-rejects tokens whose insider ("rat") or
		// bundler volume share exceeds the configured caps — the pre-rug
		// signals none of the other gates can see. Otherwise attaches
		// smart-money/KOL holder counts, insider + bundler volume share and
		// the dev's track record so the agent ranks smart-money-backed pools
		// above bot-farmed ones. A failed fetch just ships the candidate bare.
		if s.cfg.EnableGmgnGate && s.cfg.GmgnAPIKey != "" {
			if g, ok := meteora.FetchGmgn(s.cfg.GmgnAPIKey, cand.BaseMint, time.Now().Unix()); ok {
				if r := meteora.GmgnReject(g, s.cfg.GmgnMaxRatPct, s.cfg.GmgnMaxBundlerPct); r != "" {
					gmgnRejected++
					recordSolanaReject(mp.Mode, p, cand, "bundler_or_insider", r, g)
					log.Printf("scanner[%s]: %s (%s) rejected on gmgn: %s", mp.Mode, cand.BaseSymbol, cand.Pool[:8], r)
					continue
				}
				cand.ApplyGmgn(g)
				gmgnEnriched++
				s.recordSmartInflow(mp, p, cand) // logging only
			}
		}

		// Pool memory summary: surface this pool's journaled close record so
		// the agent weighs a mixed history when picking (the pipeline's
		// deterministic ">=2 closes net negative" skip still applies at
		// deploy time — this is the advisory layer on top).
		if history := s.seen.PoolCloseHistory(ctx, cand.Pool); history != nil {
			cand.PriorCloses = &history.Closes
			cand.PriorMarkPnlSOL = history.Mark
			cand.PriorNetPnlSOL = history.Net
			cand.PriorPnlBasis = history.Basis
			cand.PriorCashLowerSOL = history.Lower
			cand.PriorCashUpperSOL = history.Upper
		}

		batch = append(batch, cand)
		batchKeys = append(batchKeys, poolKey)
	}

	// Recovery must not depend on another pool passing in the same batch.
	// Audit/GMGN rejects and delivered candidates retain their existing TTL.
	// One retry per screened pool per poll; all momentum thresholds still apply.
	if len(momRejectedKeys) > 0 {
		for _, k := range momRejectedKeys {
			s.seen.Unmark(ctx, k)
		}
		log.Printf("scanner[%s]: unmarked %d momentum-rejected pool(s) to retry next cycle",
			mp.Mode, len(momRejectedKeys))
	}

	// PVP rival check (advisory, fail-open): flag candidates whose symbol is
	// contested by an established rival token with its own live DLMM pool, so
	// the agent weighs the war before entering the weaker side. Runs on the
	// final batch only — post-gate, post-dedup — to keep the request budget
	// bounded (one symbol search per unique symbol per cycle).
	if s.cfg.EnablePVPCheck && len(batch) > 0 {
		pvpFlagged = meteora.EnrichPVP(batch)
	}

	// Lone-candidate conviction gate: a single-pool batch removes the agent's
	// ability to compare, and "only option" must not read as "good option".
	// A solo candidate ships only when its score clears the conviction floor.
	// The pool is unmarked so it can ride a future, richer batch (or re-pass
	// alone once its score improves) instead of being silenced for SEEN_TTL.
	if len(batch) == 1 && s.cfg.LoneMinScore > 0 && batch[0].Score < s.cfg.LoneMinScore {
		log.Printf("scanner[%s]: lone candidate %s (%s) score %.1f < %.1f — held back",
			mp.Mode, batch[0].BaseSymbol, batch[0].Pool[:8], batch[0].Score, s.cfg.LoneMinScore)
		s.seen.Unmark(ctx, batchKeys[0])
		loneHeld++
		batch, batchKeys = nil, nil
	}

	sent := 0
	if len(batch) > 0 {
		recordSolanaWatch(mp.Mode, batch)
		// Choose one owner BEFORE dispatch. Never retry an accepted or ambiguous
		// webhook through direct deploy: a late Hermes turn could still execute.
		useDirect := s.dep.Enabled()
		if useDirect && s.cfg.WebhookURL != "" && s.cfg.AIHealthCmd != "" {
			if !webhookListenerReady(s.cfg.WebhookURL) {
				log.Printf("scanner[%s]: entry_route=deterministic_fallback reason=webhook_unavailable; Hermes listener is not ready", mp.Mode)
				useDirect = true
			} else {
				output, err, probeTimedOut, probeCached := s.probeAI(ctx)
				if ctx.Err() != nil {
					return
				}
				useDirect = err != nil
				if useDirect {
					reason := "command_failure"
					var exitErr *exec.ExitError
					if errors.As(err, &exitErr) {
						if label, ok := map[int]string{10: "rate_limit", 11: "http_error", 12: "timeout", 13: "invalid_response", 14: "config_error", 15: "auth_error", 16: "connection_error", aiProbeFaultyExit: "ai_route_faulty"}[exitErr.ExitCode()]; ok {
							reason = label
						}
					}
					if probeTimedOut {
						reason = "command_timeout"
					}
					if status, ok := aiProbeHTTPStatus(output); ok {
						log.Printf("scanner[%s]: entry_route=deterministic_fallback reason=%s http_status=%d probe_cached=%t; batch not sent to Hermes", mp.Mode, reason, status, probeCached)
					} else {
						log.Printf("scanner[%s]: entry_route=deterministic_fallback reason=%s probe_cached=%t; batch not sent to Hermes", mp.Mode, reason, probeCached)
					}
				} else {
					log.Printf("scanner[%s]: entry_route=hermes_ai probe_cached=%t; AI probe passed", mp.Mode, probeCached)
				}
			}
		}
		if useDirect {
			sent = s.directDeploy(ctx, mp.Mode, batch, batchKeys)
		} else if s.cfg.WebhookURL != "" {
			if err := s.fwd.Send("meteora_pool_discovery", batch, time.Now().Unix()); err != nil {
				if s.dep.Enabled() && s.cfg.AIHealthCmd != "" {
					// A transport timeout can happen AFTER Hermes accepted the turn.
					// Retain dedup so the next poll cannot turn this into fallback.
					log.Printf("scanner[%s]: AI webhook delivery unconfirmed; retaining dedup, no deterministic fallback: %v", mp.Mode, err)
					return
				}
				// Delivery failed — unmark the whole batch so these pools retry on the
				// next poll instead of being silently dropped for the SEEN_TTL window.
				for _, k := range batchKeys {
					s.seen.Unmark(ctx, k)
				}
				log.Printf("scanner[%s]: webhook error for batch of %d (will retry): %v", mp.Mode, len(batch), err)
			} else {
				sent = len(batch)
				log.Printf("scanner[%s]: SIGNAL batch sent %d pools: %s", mp.Mode, sent, batchSummary(batch))
			}
		}
	}

	line := fmt.Sprintf("scanner[%s]: cycle done — fetched=%d passed_screen=%d cooldown_blocked=%d deduped=%d mom_rejected=%d audit_rejected=%d gmgn_rejected=%d gmgn_enriched=%d pvp_flagged=%d lone_held=%d sent=%d store_errors=%d",
		mp.Mode, len(pools), screened, cooldownBlocked, deduped, momRejected, auditRejected, gmgnRejected, gmgnEnriched, pvpFlagged, loneHeld, sent, storeErrors)
	if len(rejects) > 0 {
		line += " rejects[" + rejectSummary(rejects) + "]"
	}
	log.Print(line)
}

// pulseH6Bar is the h6 bar to ship: 0 (off) or a valid bar; anything else the old -12, so a
// config set outside Load (tests, embedders) never ships a looser bar.
func pulseH6Bar(bar float64) float64 {
	if bar == 0 || meteora.ValidH24DropBar(bar) {
		return bar
	}
	return meteora.OldPulseMaxH6DropPct
}

// h1BarLabel renders a pulse h1 or h6 bar for the startup line: 0 is off.
func h1BarLabel(bar float64) string {
	if bar == 0 {
		return "off"
	}
	return fmt.Sprintf("%g%%", bar)
}
