package scanner

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/pgen0x/azimuth/internal/config"
	"github.com/pgen0x/azimuth/internal/deploy"
	"github.com/pgen0x/azimuth/internal/meteora"
	"github.com/pgen0x/azimuth/internal/store"
	"github.com/pgen0x/azimuth/internal/webhook"
)

// forwardedRelaxed runs one pulse poll with cfg's relaxed-gate fields (and, optionally, its
// exit profile) and returns the forwarded candidate.
func forwardedRelaxed(t *testing.T, floor float64, pvp bool, h1 float64, exitProfile ...string) map[string]any {
	t.Helper()
	return forwardedRelaxedWith(t, func(c *config.Config) {
		c.PulseConvictionFloor, c.PulsePVPReject, c.PulseMaxH1DropPct = floor, pvp, h1
		c.PulseExitProfile = strings.Join(exitProfile, "")
	})
}

// forwardedRelaxedWith runs one pulse poll with a config edited by set and returns the
// forwarded candidate.
func forwardedRelaxedWith(t *testing.T, set func(*config.Config)) map[string]any {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("SOLANA_DELIVERY_PATH", filepath.Join(dir, "deliveries.jsonl"))
	t.Setenv("SOLANA_CANDIDATE_WATCH_PATH", filepath.Join(dir, "watch.jsonl"))
	page, err := json.Marshal(map[string]any{"data": []meteora.Pool{pulseFixture("RELAX", 0.06)}})
	if err != nil {
		t.Fatal(err)
	}
	var got []map[string]any
	old := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = old })
	http.DefaultTransport = solanaTransport(func(r *http.Request) (*http.Response, error) {
		body := string(page)
		if r.URL.Host == "webhook.test" {
			var signal struct{ Payload []map[string]any }
			if err := json.NewDecoder(r.Body).Decode(&signal); err != nil {
				return nil, err
			}
			got, body = signal.Payload, "{}"
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	cfg := config.Config{DiscoverURL: "https://discovery.test", WebhookURL: "https://webhook.test",
		SeenTTL: time.Hour, PulseSeenTTL: 2 * time.Hour}
	set(&cfg)
	s := &Scanner{cfg: cfg,
		seen: store.New("", "test", time.Hour), dep: deploy.New("", "", time.Minute),
		fwd: webhook.New("https://webhook.test", "test"),
		now: func() time.Time { return time.Unix(1_800_000_000, 0) }}
	s.pollMode(context.Background(), oldPulse)
	if len(got) != 1 {
		t.Fatalf("forwarded %d candidates, want 1", len(got))
	}
	return got[0]
}

// The pipeline applies the relaxed gates, so the daemon ships its own values,
// including the defaults (floor 0, pvp false, h1 0 = off) that a zero value would hide.
func TestPulseCandidateCarriesTheRelaxedGates(t *testing.T) {
	for _, tc := range []struct {
		floor, h1 float64
		pvp       bool
	}{{0, 0, false}, {30, -15, true}, {12.5, -40, false}} {
		c := forwardedRelaxed(t, tc.floor, tc.pvp, tc.h1)
		if c["pulse_conviction_floor"] != tc.floor || c["pulse_pvp_reject"] != tc.pvp || c["pulse_h1_bar_pct"] != tc.h1 {
			t.Fatalf("%+v: got floor=%v pvp=%v h1=%v", tc, c["pulse_conviction_floor"], c["pulse_pvp_reject"], c["pulse_h1_bar_pct"])
		}
	}
	// An out-of-range config value ships the old, stricter bar, never a looser one.
	c := forwardedRelaxed(t, 150, false, 7)
	if c["pulse_conviction_floor"] != meteora.OldPulseConvictionFloor || c["pulse_h1_bar_pct"] != meteora.OldPulseMaxH1DropPct {
		t.Fatalf("invalid config shipped floor=%v h1=%v", c["pulse_conviction_floor"], c["pulse_h1_bar_pct"])
	}
	plain, _ := json.Marshal(meteora.Candidate{})
	for _, key := range []string{"pulse_conviction_floor", "pulse_pvp_reject", "pulse_h1_bar_pct"} {
		if strings.Contains(string(plain), key) {
			t.Fatalf("other modes must omit %s: %s", key, plain)
		}
	}
}

// The monitor applies the exit profile to the positions it opens, so every pulse candidate
// carries one: the zero value ships the p1 default, and a typo ships legacy.
func TestPulseCandidateCarriesTheExitProfile(t *testing.T) {
	for _, tc := range []struct{ cfg, want string }{
		{"", "p1"}, {"p1", "p1"}, {"legacy", "legacy"}, {" P1 ", "p1"}, {"p2", "legacy"},
	} {
		if got := forwardedRelaxed(t, 0, false, 0, tc.cfg)["pulse_exit_profile"]; got != tc.want {
			t.Fatalf("PulseExitProfile=%q shipped %v, want %s", tc.cfg, got, tc.want)
		}
	}
	plain, _ := json.Marshal(meteora.Candidate{})
	if strings.Contains(string(plain), "pulse_exit_profile") {
		t.Fatalf("other modes must omit pulse_exit_profile: %s", plain)
	}
}

// The pipeline applies the pulse h6 bar, so every pulse candidate carries one: the
// default 0 (off), a valid bar, or the old -12 for a value set outside config.Load.
func TestPulseCandidateCarriesTheH6Bar(t *testing.T) {
	for _, tc := range []struct{ cfg, want float64 }{{0, 0}, {-12, -12}, {-20, -20}, {5, -12}, {-150, -12}} {
		got := forwardedRelaxedWith(t, func(c *config.Config) { c.PulseMaxH6DropPct = tc.cfg })["pulse_h6_bar_pct"]
		if got != tc.want {
			t.Fatalf("PulseMaxH6DropPct=%v shipped %v, want %v", tc.cfg, got, tc.want)
		}
	}
	plain, _ := json.Marshal(meteora.Candidate{})
	if strings.Contains(string(plain), "pulse_h6_bar_pct") {
		t.Fatalf("other modes must omit pulse_h6_bar_pct: %s", plain)
	}
}

func TestH1BarLabel(t *testing.T) {
	if h1BarLabel(0) != "off" || h1BarLabel(-15) != "-15%" {
		t.Fatalf("labels: %q %q", h1BarLabel(0), h1BarLabel(-15))
	}
}
