package scanner

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log"
	"net/http"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/pgen0x/azimuth/internal/config"
	"github.com/pgen0x/azimuth/internal/deploy"
	"github.com/pgen0x/azimuth/internal/meteora"
	"github.com/pgen0x/azimuth/internal/store"
	"github.com/pgen0x/azimuth/internal/webhook"
)

// With the seen store down every screened pool fails MarkIfNewTTL; the cycle line must say so
// (store_errors=N) instead of reading only passed_screen>0 sent=0.
func TestCycleLineCountsSeenStoreErrors(t *testing.T) {
	t.Setenv("SOLANA_DELIVERY_PATH", filepath.Join(t.TempDir(), "deliveries.jsonl"))
	pools := []meteora.Pool{}
	for _, name := range []string{"one", "two"} {
		pools = append(pools, meteora.Pool{
			PoolAddress: name + "PoolAddress", Name: name + "-SOL", TVL: 20_000, ActiveTVL: 20_000,
			Volatility: 2, TokenX: meteora.Token{Address: name, Symbol: name},
			TokenY: meteora.Token{Address: meteora.SolMint, Symbol: "SOL"},
		})
	}
	discovery, _ := json.Marshal(map[string]any{"data": pools})
	old := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = old })
	http.DefaultTransport = solanaTransport(func(r *http.Request) (*http.Response, error) {
		body := "{}"
		if r.URL.Host == "discovery.test" {
			body = string(discovery)
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(body))}, nil
	})
	var logs bytes.Buffer
	prev := log.Writer()
	log.SetOutput(&logs)
	t.Cleanup(func() { log.SetOutput(prev) })
	run := func(seen *store.Seen) string {
		logs.Reset()
		s := &Scanner{
			cfg:  config.Config{DiscoverURL: "https://discovery.test", WebhookURL: "https://webhook.test", TurnoverSeenTTL: 30 * time.Minute},
			seen: seen, dep: deploy.New("", "", time.Minute), fwd: webhook.New("https://webhook.test", "test"),
		}
		s.pollMode(context.Background(), meteora.ModeParams{Mode: "turnover", Timeframe: "30m", TfMinutes: 30})
		m := regexp.MustCompile(`cycle done — .*`).FindString(logs.String())
		if m == "" {
			t.Fatalf("no cycle line in %q", logs.String())
		}
		return m
	}
	// A Redis address nothing listens on: every MarkIfNewTTL fails.
	if line := run(store.New("127.0.0.1:1", "test", time.Hour)); !strings.Contains(line, "passed_screen=2") ||
		!strings.Contains(line, "sent=0 store_errors=2") {
		t.Fatalf("store down: %s", line)
	}
	if line := run(store.New("", "test", time.Hour)); !strings.Contains(line, "store_errors=0") {
		t.Fatalf("in-memory store: %s", line)
	}
}
