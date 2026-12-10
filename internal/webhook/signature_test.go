package webhook

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strconv"
	"testing"
)

// Vector computed independently with Python, mirroring Hermes v1.0.0's check:
// hmac.new(b"secret", b"1700000000." + b'{"a":1}', hashlib.sha256).hexdigest()
func TestSignV2Vector(t *testing.T) {
	const want = "49f24e537407743fa4a0242bb63b94b9a47ee99cbbe071ccd8a22550ae411686"
	if got := signV2("secret", "1700000000", []byte(`{"a":1}`)); got != want {
		t.Fatalf("signV2 = %s, want %s", got, want)
	}
}

// Both header families are sent, V2's timestamp is the caller's nowUnix, and each
// signature verifies the exact bytes received.
func TestSendSignsV1AndV2WithCallerTimestamp(t *testing.T) {
	t.Setenv("SOLANA_DELIVERY_PATH", filepath.Join(t.TempDir(), "delivery.jsonl"))
	const now = int64(1765000000)
	for _, source := range []string{"meteora_pool_discovery", "robinhood_pool_discovery"} {
		t.Run(source, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				body, _ := io.ReadAll(r.Body)
				ts := r.Header.Get("X-Webhook-Timestamp")
				if ts != strconv.FormatInt(now, 10) {
					t.Errorf("timestamp %q, want caller's %d", ts, now)
				}
				mac := hmac.New(sha256.New, []byte("secret"))
				mac.Write([]byte(ts + "."))
				mac.Write(body)
				if r.Header.Get("X-Webhook-Signature-V2") != hex.EncodeToString(mac.Sum(nil)) {
					t.Error("V2 signature does not verify")
				}
				mac = hmac.New(sha256.New, []byte("secret"))
				mac.Write(body)
				if r.Header.Get("X-Webhook-Signature") != hex.EncodeToString(mac.Sum(nil)) {
					t.Error("V1 signature does not verify")
				}
				w.WriteHeader(202)
				io.WriteString(w, `{"status":"accepted","delivery_id":"`+r.Header.Get("X-Request-ID")+`"}`)
			}))
			defer server.Close()
			if err := New(server.URL, "secret").Send(source, []map[string]string{{"pool": "P"}}, now); err != nil {
				t.Fatal(err)
			}
		})
	}
}
