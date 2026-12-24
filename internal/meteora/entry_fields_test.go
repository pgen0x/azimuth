package meteora

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

// The discovery API reports pool_created_at in unix ms; the candidate carries it
// unchanged and the pipeline computes the age with its own clock.
func TestScreenShipsPoolCreatedAt(t *testing.T) {
	var p Pool
	if err := json.Unmarshal([]byte(`{"pool_created_at": 1797563078000}`), &p); err != nil {
		t.Fatal(err)
	}
	pool := turnoverPool(nil)
	pool.PoolCreatedAtMs = p.PoolCreatedAtMs
	c, reason := Screen(pool, Turnover)
	if c == nil {
		t.Fatalf("screen rejected: %s", reason)
	}
	if c.PoolCreatedAtMs == nil || *c.PoolCreatedAtMs != 1797563078000 {
		t.Fatalf("pool_created_at_ms = %v, want 1797563078000", c.PoolCreatedAtMs)
	}

	for _, raw := range []string{`{}`, `{"pool_created_at": 0}`, `{"pool_created_at": -5}`, `{"pool_created_at": null}`} {
		var q Pool
		if err := json.Unmarshal([]byte(raw), &q); err != nil {
			t.Fatal(err)
		}
		pool := turnoverPool(nil)
		pool.PoolCreatedAtMs = q.PoolCreatedAtMs
		c, _ := Screen(pool, Turnover)
		if c == nil || c.PoolCreatedAtMs != nil {
			t.Fatalf("%s: want unknown creation time, got %v", raw, c.PoolCreatedAtMs)
		}
	}
}

// Window volumes are absent unless that window was read; absent keys stay out
// of the payload so the pipeline journals them as null, never zero.
func TestScreenShipsWindowVolumes(t *testing.T) {
	pool := turnoverPool(nil)
	c, _ := Screen(pool, Turnover)
	if c.Volume5mUSD != nil || c.Volume30mUSD != nil || c.Volume1hUSD != nil {
		t.Fatalf("unread windows must be nil: %v %v %v", c.Volume5mUSD, c.Volume30mUSD, c.Volume1hUSD)
	}
	b, _ := json.Marshal(c)
	for _, key := range []string{"volume_5m_usd", "volume_30m_usd", "volume_1h_usd", "pool_created_at_ms", "pvp_checked"} {
		if strings.Contains(string(b), key) {
			t.Fatalf("%s must be omitted when unknown: %s", key, b)
		}
	}

	pool.recordWindowVolume("5m", 400.5)
	pool.recordWindowVolume("30m", 2500)
	pool.recordWindowVolume("1h", -1) // not a reading
	c, _ = Screen(pool, Turnover)
	if c.Volume5mUSD == nil || *c.Volume5mUSD != 400.5 {
		t.Fatalf("volume_5m_usd = %v", c.Volume5mUSD)
	}
	if c.Volume30mUSD == nil || *c.Volume30mUSD != 2500 {
		t.Fatalf("volume_30m_usd = %v", c.Volume30mUSD)
	}
	if c.Volume1hUSD != nil {
		t.Fatalf("negative volume must stay unknown, got %v", *c.Volume1hUSD)
	}
}

// The pulse page's 5m volume survives the 30m re-read that overwrites
// VolumeWindow; a zero re-read is not recorded, matching the overwrite rule.
func TestVolatilityRereadKeepsPageVolume(t *testing.T) {
	detail := map[string]float64{"PoolA": 3000, "PoolB": 0}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if got := r.URL.Query().Get("timeframe"); got != "30m" {
			t.Errorf("detail timeframe = %q", got)
		}
		addr := strings.TrimPrefix(r.URL.Query().Get("filter_by"), "pool_address=")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"data": []map[string]any{{"pool_address": addr, "volatility": 2.0, "volume": detail[addr]}},
		})
	}))
	defer srv.Close()

	pools := []Pool{{PoolAddress: "PoolA", VolumeWindow: 120}, {PoolAddress: "PoolB", VolumeWindow: 80}}
	for i := range pools {
		pools[i].recordWindowVolume(Pulse.Timeframe, pools[i].VolumeWindow)
	}
	applyVolatilityTimeframe(srv.URL, pools, Pulse)

	if got := pools[0].WindowVolumeUSD; got["5m"] != 120 || got["30m"] != 3000 {
		t.Fatalf("PoolA windows = %v", got)
	}
	if pools[0].VolumeWindow != 3000 {
		t.Fatalf("PoolA VolumeWindow = %v, want the 30m re-read", pools[0].VolumeWindow)
	}
	if got := pools[1].WindowVolumeUSD; got["5m"] != 80 {
		t.Fatalf("PoolB windows = %v", got)
	} else if _, ok := got["30m"]; ok {
		t.Fatalf("zero 30m re-read must not be recorded: %v", got)
	}
}
