package meteora

import (
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"strings"
	"time"
)

var momentumClient = &http.Client{Timeout: 10 * time.Second}

// DefaultPulseMaxH24DropPct is pulse's 24h downtrend bar (percent change) when
// PULSE_MAX_ENTRY_H24_DROP_PCT is unset or invalid. It is applied by the
// pipeline, not here: pulse sets SkipMomentumGate, so MomentumReject never runs
// for it. The daemon only ships the bar on each pulse candidate
// (pulse_h24_bar_pct) so the pipeline uses this process's setting even when the
// agent runs it under another environment. Other modes keep -25 in the
// pipeline. A relaxed bar has a kill rule: dlmm_stats.py --h24.
const DefaultPulseMaxH24DropPct = -50.0

// OldPulseMaxH6DropPct is the 6h downtrend bar PULSE_MAX_ENTRY_H6_DROP_PCT falls back to
// when it is malformed or outside (-100, 0); every other mode keeps it in the pipeline.
// Unset, empty, "off" or 0 turns the pulse h6 gate off (the default since 2026-12-05),
// shipped on each pulse candidate as pulse_h6_bar_pct = 0. The pipeline applies it.
const OldPulseMaxH6DropPct = -12.0

// ValidH24DropBar reports whether pct is a usable h24 bar: finite, in (-100, 0).
func ValidH24DropBar(pct float64) bool {
	return pct > -100 && pct < 0 // NaN fails both comparisons
}

// DefaultPulseLiqMinUSD is the pulse thin-liquidity bar (USD): the pipeline refuses a pulse
// candidate whose KNOWN live liquidity is below it (PULSE_LIQ_MIN_USD; 0 disables, which restores
// the half ticket). The daemon only ships it, as pulse_liq_min_usd.
const DefaultPulseLiqMinUSD = 15000.0

// ValidLiqMinUSD reports whether v is a usable thin-liquidity bar: finite and >= 0.
func ValidLiqMinUSD(v float64) bool {
	return v >= 0 && !math.IsInf(v, 1) // NaN fails the comparison
}

// Pulse gate relaxation, step 1 (2026-12-04). The pipeline applies all three; the daemon
// only ships them on each pulse candidate so an agent-run pipeline uses this process's
// values. Each relaxed cohort has a kill rule: dlmm_stats.py --relaxed <gate>.
const (
	// DefaultPulseConvictionFloor is the pulse conviction floor (PULSE_CONVICTION_FLOOR,
	// was 30). A malformed value or one outside [0, 100] keeps OldPulseConvictionFloor.
	DefaultPulseConvictionFloor = 0.0
	OldPulseConvictionFloor     = 30.0
	// OldPulseMaxH1DropPct is the h1 bar PULSE_MAX_ENTRY_H1_DROP falls back to when it is
	// malformed. Unset, empty, "off" or 0 turns the gate off (the default), shipped as 0.
	OldPulseMaxH1DropPct = -15.0
)

// ValidConvictionFloor reports whether v is a usable conviction floor: in [0, 100].
// Pulse exit profile (PULSE_EXIT_PROFILE), applied by the monitor to the positions it
// opens: "p1" (the default since 2026-12-04: TP +5%, trailing 1.2/0.6, OOR 5m, +-10 bins,
// price-leg SL -4%) or "legacy" (the pre-P1 pulse exits). The daemon only ships it, as
// pulse_exit_profile; dlmm_exit_profile.py holds the rules.
const (
	PulseExitProfileP1     = "p1"
	PulseExitProfileLegacy = "legacy"
)

// ParsePulseExitProfile maps PULSE_EXIT_PROFILE text to a profile: trimmed and
// lower-cased, unset or empty is p1, p1/legacy are themselves, anything else is legacy
// (a typo restores the old exits rather than the new ones).
func ParsePulseExitProfile(raw string) string {
	switch v := strings.ToLower(strings.TrimSpace(raw)); v {
	case "", PulseExitProfileP1:
		return PulseExitProfileP1
	default:
		return PulseExitProfileLegacy
	}
}

func ValidConvictionFloor(v float64) bool {
	return v >= 0 && v <= 100 // NaN fails both comparisons
}

// dexPair is one venue the token trades on. The token endpoint returns every
// one of them, which is why picking the right entry matters — see momentumFrom.
type dexPair struct {
	Liquidity struct {
		USD float64 `json:"usd"`
	} `json:"liquidity"`
	PriceChange struct {
		M5  float64 `json:"m5"`
		H1  float64 `json:"h1"`
		H6  float64 `json:"h6"`
		H24 float64 `json:"h24"`
	} `json:"priceChange"`
}

// dexResponse partially models the DexScreener token endpoint.
type dexResponse struct {
	Pairs []dexPair `json:"pairs"`
}

// implausibleChangePct is the floor below which a short-window price change is
// a bad read rather than a move — the Go twin of IMPLAUSIBLE_CHANGE_PCT in
// dlmm_monitor.py and dlmm_pipeline.py; keep the three in sync.
//
// No pool sheds 95% inside a 5-minute candle and still quotes: the liquidity
// is gone well before the last percent, which is why every real rug this bot
// has closed printed -20% to -35%. A -99.9% therefore means we read the wrong
// pair, and the token endpoint makes that easy — it lists every venue the mint
// trades on, husks included. Measured on Plumber 2026-08-15: 17 pairs, the
// live $46k pool quoting m5 -1.17% next to a $177 corpse quoting h1 -99.96%.
const implausibleChangePct = -95.0

// Momentum holds recent price-change percentages for a base mint.
type Momentum struct {
	M5, H1, H6, H24 float64
}

// GetMomentum fetches DexScreener price momentum for a base mint, reading the
// DEEPEST pair rather than pairs[0] — the endpoint's order is not a contract,
// and the deepest pool is where the token's price is actually discovered.
// Best-effort: on any error it returns ok=false and the caller fails open.
func GetMomentum(baseMint string) (Momentum, bool) {
	url := fmt.Sprintf("https://api.dexscreener.com/latest/dex/tokens/%s", baseMint)
	req, err := http.NewRequest(http.MethodGet, url, nil)
	if err != nil {
		return Momentum{}, false
	}
	req.Header.Set("User-Agent", "Mozilla/5.0")
	resp, err := momentumClient.Do(req)
	if err != nil {
		return Momentum{}, false
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		io.Copy(io.Discard, io.LimitReader(resp.Body, 512))
		return Momentum{}, false
	}
	var dr dexResponse
	if err := json.NewDecoder(resp.Body).Decode(&dr); err != nil || len(dr.Pairs) == 0 {
		return Momentum{}, false
	}
	return momentumFrom(dr), true
}

// momentumFrom picks the pair to believe out of a token's venues and sanitizes
// it. Split out of GetMomentum so the choice is testable without the network —
// it is the half that had the bug.
func momentumFrom(dr dexResponse) Momentum {
	deepest := 0
	for i := range dr.Pairs {
		if dr.Pairs[i].Liquidity.USD > dr.Pairs[deepest].Liquidity.USD {
			deepest = i
		}
	}
	pc := dr.Pairs[deepest].PriceChange
	m := Momentum{M5: pc.M5, H1: pc.H1, H6: pc.H6, H24: pc.H24}
	// Neutralize an impossible short-window reading instead of rejecting on it.
	// 0 is this struct's "no move" — the gates are all `<= -N`, so a zeroed leg
	// passes, which is the same fail-open the caller applies when the whole
	// fetch fails. H6/H24 are left alone: a token really can be down 99% over a
	// day, and zeroing that would walk a corpse past the downtrend gate.
	if m.M5 <= implausibleChangePct {
		m.M5 = 0
	}
	if m.H1 <= implausibleChangePct {
		m.H1 = 0
	}
	return m
}

// MomentumReject applies the pipeline's momentum + downtrend gates for one
// mode. Returns a non-empty reason when the pool should be rejected.
//
// The mode decides the HORIZON, not the thresholds: a mode whose positions live
// minutes is not exposed to a six-hour trend, so it takes the short legs only
// (mp.SkipLongHorizonMomentum). Whether the gate runs at all is the caller's
// call — see ModeParams.SkipMomentumGate and ENABLE_MOMENTUM_GATE.
func MomentumReject(m Momentum, mp ModeParams) string {
	// Strategy overhaul 2026-07-20: entry failures were mostly downtrend catches.
	// Tighten short-horizon gates so we stop entering tokens already bleeding.
	if m.M5 <= -3 {
		return fmt.Sprintf("5m %.1f%% <= -3%% (dumping)", m.M5)
	}
	if m.H1 <= -7 {
		return fmt.Sprintf("1h %.1f%% <= -7%% (dumping)", m.H1)
	}
	if mp.SkipLongHorizonMomentum {
		return ""
	}
	// Sustained downtrend gate.
	if m.H6 <= -10 {
		return fmt.Sprintf("6h %.1f%% <= -10%% (downtrend)", m.H6)
	}
	if m.H24 <= -20 {
		return fmt.Sprintf("24h %.1f%% <= -20%% (downtrend)", m.H24)
	}
	return ""
}
