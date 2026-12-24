package meteora

// SolMint is the wrapped-SOL mint. Pools are only considered if one side is SOL.
const SolMint = "So11111111111111111111111111111111111111112"

// Warning is one base-token risk warning from the discovery API.
type Warning struct {
	Severity string `json:"severity"`
	Message  string `json:"message"`
}

// Token is one side of a pool (token_x or token_y) as returned by the
// Meteora pool-discovery API. Field names mirror the JSON exactly.
type Token struct {
	Price         float64   `json:"price"`
	Address       string    `json:"address"`
	Symbol        string    `json:"symbol"`
	OrganicScore  float64   `json:"organic_score"`
	MarketCap     float64   `json:"market_cap"`
	Holders       int       `json:"holders"`
	TopHoldersPct float64   `json:"top_holders_pct"`
	DevBalancePct float64   `json:"dev_balance_pct"`
	HasFreezeAuth bool      `json:"has_freeze_authority"`
	HasMintAuth   bool      `json:"has_mint_authority"`
	Warnings      []Warning `json:"warnings"`

	// Verified / JupShield fail OPEN: the API omits them for some tokens, so a
	// nil pointer means "not provided" -> treated as passing (fail-open). The
	// discovery API's field is `is_verified`; the Python pipeline mapped a
	// non-existent `verified` key so its verified-gate never actually fired.
	// Mapping the real field here tightens token selection.
	Verified *bool `json:"is_verified"`

	// JupShield fields are not returned by the current discovery API, so these
	// stay nil and fail open. Kept for forward-compat if the API adds them.
	JupShieldVerified *bool `json:"jupshield_verified"`
	JupShield         *bool `json:"jup_shield"`
}

// DlmmParams carries the bin step for a pool.
type DlmmParams struct {
	BinStep int `json:"bin_step"`
}

// Pool is one entry from the discovery API data array.
type Pool struct {
	PoolPrice            float64    `json:"pool_price"`
	PoolAddress          string     `json:"pool_address"`
	Name                 string     `json:"name"`
	TVL                  float64    `json:"tvl"`
	ActiveTVL            float64    `json:"active_tvl"`
	FeeTVLRatio          float64    `json:"fee_tvl_ratio"`
	FeeActiveTVLRatio    float64    `json:"fee_active_tvl_ratio"`
	FeeTVLRatioChangePct float64    `json:"fee_tvl_ratio_change_pct"`
	VolumeActiveTVLRatio float64    `json:"volume_active_tvl_ratio"`
	VolumeTVLRatio       float64    `json:"volume_tvl_ratio"`
	VolumeWindow         float64    `json:"volume"`
	FeeWindow            float64    `json:"fee"`
	FeePct               float64    `json:"fee_pct"`
	SwapCount            float64    `json:"swap_count"`
	UniqueTraders        float64    `json:"unique_traders"`
	UniqueLPs            float64    `json:"unique_lps"`
	PositionsCreated     float64    `json:"positions_created"`
	Volatility           float64    `json:"volatility"`
	TokenX               Token      `json:"token_x"`
	TokenY               Token      `json:"token_y"`
	DlmmParams           DlmmParams `json:"dlmm_params"`

	// PoolCreatedAtMs is the pool's creation time (unix milliseconds) as the
	// discovery API reports it. Nil when the field is absent or not positive.
	PoolCreatedAtMs *float64 `json:"pool_created_at"`

	// WindowVolumeUSD keeps every window volume this poll already read, keyed by
	// timeframe ("5m" from the pulse page, "30m" from the volatility re-read).
	// VolumeWindow is overwritten by the re-read, so this is the only copy of the
	// page's own figure. Measurement only: no gate reads it.
	WindowVolumeUSD map[string]float64 `json:"-"`

	// Authoritative risk flags from the discovery API (cheaper + more reliable
	// than parsing the warnings array).
	HasCriticalWarnings        bool `json:"base_token_has_critical_warnings"`
	QuoteHasCriticalWarnings   bool `json:"quote_token_has_critical_warnings"`
	HasHighSingleOwnership     bool `json:"base_token_has_high_single_ownership"`
	HasHighSupplyConcentration bool `json:"base_token_has_high_supply_concentration"`
}

// discoverResponse is the top-level discovery API envelope.
type discoverResponse struct {
	Data []Pool `json:"data"`
}

// Candidate is a screened, qualifying pool ready to emit as a signal.
// It flattens the base-token view the agent needs for its review.
type Candidate struct {
	Mode                 string  `json:"mode"`
	Timeframe            string  `json:"timeframe"`
	Pool                 string  `json:"pool"`
	Name                 string  `json:"name"`
	BaseMint             string  `json:"base_mint"`
	BaseSymbol           string  `json:"base_symbol"`
	SolIsX               bool    `json:"sol_is_x"`
	TVL                  float64 `json:"tvl"`
	FeeTVLRatio          float64 `json:"fee_tvl_ratio"`
	FeeActiveTVLRatio    float64 `json:"fee_active_tvl_ratio"`
	FeeTVLRatioChangePct float64 `json:"fee_tvl_ratio_change_pct"`
	DailyFeeUSD          float64 `json:"daily_fee_usd"`
	Volatility           float64 `json:"volatility"`
	BinStep              int     `json:"bin_step"`
	FeePct               float64 `json:"fee_pct"`
	VolumeTVLRatio       float64 `json:"volume_tvl_ratio"`
	SwapCount            float64 `json:"swap_count"`
	UniqueTraders        float64 `json:"unique_traders"`
	OrganicScore         float64 `json:"organic_score"`
	Mcap                 float64 `json:"mcap"`
	Holders              int     `json:"holders"`
	TopHoldersPct        float64 `json:"top_holders_pct"`
	DevBalancePct        float64 `json:"dev_balance_pct"`
	Score                float64 `json:"score"`

	// Unverified is true when the API reported is_verified=false and the mode
	// allowed it through anyway (ModeParams.AllowUnverified) — Score already
	// carries the unverifiedScorePenalty haircut. Omitted when the token is
	// verified, so absent means "verified or unknown", never "unverified".
	Unverified bool `json:"unverified,omitempty"`

	// Degen Score inputs, exposed so the agent sees WHY a score is high/low
	// instead of trusting an opaque number.
	ActiveTVL            float64 `json:"active_tvl"`
	VolumeActiveTVLRatio float64 `json:"volume_active_tvl_ratio"`
	UniqueLPs            float64 `json:"unique_lps"`
	PositionsCreated     float64 `json:"positions_created"`

	// Jupiter audit enrichment (audit gate). Pointers + omitempty: absent
	// means the audit fetch failed or omitted the field (fail-open) — the
	// agent must treat missing as unknown, not zero.
	BotHoldersPct *float64 `json:"bot_holders_pct,omitempty"`
	GlobalFeesSOL *float64 `json:"global_fees_sol,omitempty"`
	// PulseBotBarPct is the bot-holder bar the audit gate applied (pulse only),
	// so the pipeline's bots penalty uses the daemon's number. Absent on
	// other modes.
	PulseBotBarPct *float64 `json:"pulse_bot_bar_pct,omitempty"`
	// PulseFeeBarPct is the fee/active-TVL bar the pulse screen applied (PULSE_MIN_FEE_ACTIVE_TVL),
	// and FeeGate tags a candidate below the old 0.05 bar (kill-rule cohort). Pulse only.
	PulseFeeBarPct *float64 `json:"pulse_fee_bar_pct,omitempty"`
	FeeGate        *FeeGate `json:"fee_gate,omitempty"`
	// PulseH24BarPct is the 24h downtrend bar the pipeline must apply to this
	// pulse candidate (PULSE_MAX_ENTRY_H24_DROP_PCT). Absent on other modes.
	PulseH24BarPct *float64 `json:"pulse_h24_bar_pct,omitempty"`
	// PulseH6BarPct is the 6h downtrend bar the pipeline applies to this pulse candidate
	// (PULSE_MAX_ENTRY_H6_DROP_PCT; 0 = off, the default). Absent on other modes.
	PulseH6BarPct *float64 `json:"pulse_h6_bar_pct,omitempty"`
	// PulseLiqMinUSD is the thin-liquidity bar the pipeline applies to this pulse candidate
	// (PULSE_LIQ_MIN_USD, default 15000; 0 disables). Absent on other modes.
	PulseLiqMinUSD *float64 `json:"pulse_liq_min_usd,omitempty"`
	// Gate relax step 1 (pulse only, applied by the pipeline): the conviction floor
	// (PULSE_CONVICTION_FLOOR), whether a PvP symbol conflict still rejects
	// (PULSE_PVP_REJECT), and the h1 momentum bar (PULSE_MAX_ENTRY_H1_DROP, 0 = off).
	// Each wins over the pipeline's own env. Absent on other modes.
	PulseConvictionFloor *float64 `json:"pulse_conviction_floor,omitempty"`
	PulsePVPReject       *bool    `json:"pulse_pvp_reject,omitempty"`
	PulseH1BarPct        *float64 `json:"pulse_h1_bar_pct,omitempty"`
	// PulseExitProfile is the exit profile the monitor gives a position opened from this
	// pulse candidate (PULSE_EXIT_PROFILE: "p1" default, or "legacy"). It wins over the
	// pipeline's own env, and the position keeps it for life. Absent on other modes.
	PulseExitProfile string `json:"pulse_exit_profile,omitempty"`
	// MaxTicketSOL is the daemon's per-entry ticket ceiling (PULSE_MAX_TICKET_SOL, SOL), on every
	// Solana candidate when set. The pipeline takes the lowest of this and its own env, so it can
	// only lower a ticket. Absent when the daemon has no cap.
	MaxTicketSOL *float64 `json:"max_ticket_sol,omitempty"`

	// Deployer wallet from the Jupiter asset record. The pipeline checks it
	// against the TTL'd sol:dlmm:blocklist:dev:<wallet> Redis key before any
	// deploy and stores it in position metadata so a rug close can blocklist
	// the dev. Empty = unknown (fail-open).
	Dev string `json:"dev,omitempty"`

	// Pool memory summary from the monitor's close journal
	// (sol:dlmm:history:pool:<pool>). The pipeline still hard-skips pools
	// whose history nets negative; these fields let the agent ALSO weigh a
	// mixed record when picking between candidates. Absent = no history
	// (or in-memory dedup backend without Redis).
	PriorCloses       *int     `json:"prior_closes,omitempty"`
	PriorNetPnlSOL    *float64 `json:"prior_net_pnl_sol,omitempty"`
	PriorMarkPnlSOL   *float64 `json:"prior_mark_pnl_sol,omitempty"`
	PriorPnlBasis     string   `json:"prior_pnl_basis,omitempty"`
	PriorCashLowerSOL *float64 `json:"prior_cash_lower_sol,omitempty"`
	PriorCashUpperSOL *float64 `json:"prior_cash_upper_sol,omitempty"`

	// GMGN holder-quality enrichment (gmgn.go). Advisory only — absent means
	// the fetch failed, the gate is disabled, or the field was omitted
	// (fail-open); the agent must treat missing as unknown, not zero.
	// Smart/KOL counts are bullish conviction; sniper/bundler counts, insider
	// volume share and a serial-deployer dev are bearish quality flags.
	GmgnSmartWallets     *int     `json:"gmgn_smart_wallets,omitempty"`
	GmgnKolWallets       *int     `json:"gmgn_kol_wallets,omitempty"`
	GmgnSniperWallets    *int     `json:"gmgn_sniper_wallets,omitempty"`
	GmgnBundlerWallets   *int     `json:"gmgn_bundler_wallets,omitempty"`
	GmgnRatVolumePct     *float64 `json:"gmgn_rat_volume_pct,omitempty"`
	GmgnBundlerVolumePct *float64 `json:"gmgn_bundler_volume_pct,omitempty"`
	GmgnTop10Pct         *float64 `json:"gmgn_top10_pct,omitempty"`
	GmgnDevStatus        string   `json:"gmgn_dev_status,omitempty"`
	GmgnDevTokensCreated *int     `json:"gmgn_dev_tokens_created,omitempty"`

	// PVP (same-symbol rival) flag + rival stats (pvp.go). Absent/false means
	// no established rival found OR the check failed (fail-open) — the flag is
	// advisory for the agent's pick, never a daemon-side reject.
	IsPVP           bool    `json:"is_pvp,omitempty"`
	PVPRivalName    string  `json:"pvp_rival_name,omitempty"`
	PVPRivalMint    string  `json:"pvp_rival_mint,omitempty"`
	PVPRivalPool    string  `json:"pvp_rival_pool,omitempty"`
	PVPRivalTVL     float64 `json:"pvp_rival_tvl,omitempty"`
	PVPRivalHolders float64 `json:"pvp_rival_holders,omitempty"`
	PVPRivalFeesSOL float64 `json:"pvp_rival_fees_sol,omitempty"`
	// PVPChecked is true when the rival search for this symbol returned an answer,
	// so is_pvp absent means "no rival" rather than "unknown". Absent = the search
	// failed or never ran. A failed rival-pool lookup still reads as no rival.
	PVPChecked bool `json:"pvp_checked,omitempty"`

	// Entry-time measurement fields (journaled on the entry, read by no gate).
	// PoolCreatedAtMs is the discovery API's pool creation time in unix ms; the
	// pipeline turns it into pool_age_min with its own clock. Volume5mUSD /
	// Volume30mUSD / Volume1hUSD are absolute window volumes this poll already
	// read; absent = that window was not read, never zero.
	PoolCreatedAtMs *int64   `json:"pool_created_at_ms,omitempty"`
	Volume5mUSD     *float64 `json:"volume_5m_usd,omitempty"`
	Volume30mUSD    *float64 `json:"volume_30m_usd,omitempty"`
	Volume1hUSD     *float64 `json:"volume_1h_usd,omitempty"`
}

// boolOr dereferences an optional bool, returning def when the pointer is nil
// (field absent from the API payload -> fail-open).
func boolOr(p *bool, def bool) bool {
	if p == nil {
		return def
	}
	return *p
}
