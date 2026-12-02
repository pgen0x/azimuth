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

// dispatchedBody runs one turnover poll in webhook mode and returns the signal the webhook got.
func dispatchedBody(t *testing.T, ticketCap float64) string {
	t.Helper()
	t.Setenv("SOLANA_DELIVERY_PATH", filepath.Join(t.TempDir(), "deliveries.jsonl"))
	t.Setenv("SOLANA_CANDIDATE_WATCH_PATH", filepath.Join(t.TempDir(), "watch.jsonl"))
	pool := meteora.Pool{PoolAddress: "CqJVXBTY644ZBtPCkbaqV7Nu8Qzau2A4sChtpkvQQLLi", Name: "CAP-SOL", TVL: 20_000, ActiveTVL: 20_000,
		Volatility: 2, TokenX: meteora.Token{Address: "EkFRff9a2jKztJHML1LG9FRmEkPJDR6XAYp3uCPdpump", Symbol: "CAP"},
		TokenY: meteora.Token{Address: meteora.SolMint, Symbol: "SOL"}}
	discovery, err := json.Marshal(map[string]any{"data": []meteora.Pool{pool}})
	if err != nil {
		t.Fatal(err)
	}
	old := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = old })
	var body string
	http.DefaultTransport = solanaTransport(func(r *http.Request) (*http.Response, error) {
		if r.URL.Host == "webhook.test" {
			b, _ := io.ReadAll(r.Body)
			body = string(b)
		}
		return &http.Response{StatusCode: 200, Header: make(http.Header),
			Body: io.NopCloser(strings.NewReader(string(discovery)))}, nil
	})
	s := &Scanner{
		cfg: config.Config{DiscoverURL: "https://discovery.test", WebhookURL: "https://webhook.test",
			SeenTTL: time.Hour, TurnoverSeenTTL: time.Hour, PulseMaxTicketSOL: ticketCap},
		seen: store.New("", "test", time.Hour), dep: deploy.New("", "", time.Minute),
		fwd: webhook.New("https://webhook.test", "test"),
	}
	s.pollMode(context.Background(), meteora.ModeParams{Mode: "turnover", Timeframe: "30m", TfMinutes: 30})
	if body == "" {
		t.Fatal("no signal reached the webhook")
	}
	return body
}

func TestTicketCapRidesOnEverySolanaCandidate(t *testing.T) {
	if body := dispatchedBody(t, 1.0); !strings.Contains(body, `"max_ticket_sol":1`) {
		t.Fatalf("cap missing from a non-pulse candidate: %s", body)
	}
	if body := dispatchedBody(t, 0); strings.Contains(body, "max_ticket_sol") {
		t.Fatalf("unset cap must be omitted: %s", body)
	}
}
