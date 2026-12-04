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

// forwardedPulse runs one pulse poll and returns the candidates the webhook received.
func forwardedPulse(t *testing.T, liqMin float64) []map[string]any {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("SOLANA_DELIVERY_PATH", filepath.Join(dir, "deliveries.jsonl"))
	t.Setenv("SOLANA_CANDIDATE_WATCH_PATH", filepath.Join(dir, "watch.jsonl"))
	page, err := json.Marshal(map[string]any{"data": []meteora.Pool{pulseFixture("THIN", 0.06)}})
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
	s := &Scanner{cfg: config.Config{DiscoverURL: "https://discovery.test", WebhookURL: "https://webhook.test",
		SeenTTL: time.Hour, PulseSeenTTL: 2 * time.Hour, PulseLiqMinUSD: liqMin},
		seen: store.New("", "test", time.Hour), dep: deploy.New("", "", time.Minute),
		fwd: webhook.New("https://webhook.test", "test"),
		now: func() time.Time { return time.Unix(1_800_000_000, 0) }}
	s.pollMode(context.Background(), oldPulse)
	if len(got) != 1 {
		t.Fatalf("forwarded %d candidates, want 1", len(got))
	}
	return got
}

// The pipeline applies the bar, so the daemon ships its own value (0 included: it disables).
func TestPulseCandidateCarriesTheThinLiquidityBar(t *testing.T) {
	for _, bar := range []float64{15000, 20000, 0} {
		if v, ok := forwardedPulse(t, bar)[0]["pulse_liq_min_usd"]; !ok || v != bar {
			t.Fatalf("bar %v: pulse_liq_min_usd = %v (present %v)", bar, v, ok)
		}
	}
	plain, _ := json.Marshal(meteora.Candidate{})
	if strings.Contains(string(plain), "pulse_liq_min_usd") {
		t.Fatalf("other modes must omit the bar: %s", plain)
	}
}
