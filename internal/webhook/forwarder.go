package webhook

import (
	"bytes"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"time"
)

// Forwarder POSTs HMAC-signed signals to the Hermes webhook endpoint.
//
// Every request carries two signatures under the same shared secret:
//
//   - V2: X-Webhook-Timestamp: <unix seconds> and
//     X-Webhook-Signature-V2: hex(HMAC-SHA256(secret, "<timestamp>.<body>")).
//     Hermes v1.0.0 accepts only this one (V1 is rejected) and refuses a
//     timestamp more than 300s from its own clock.
//   - V1 (legacy): X-Webhook-Signature: hex(HMAC-SHA256(secret, body)).
//
// Both Hermes generations check V2 first and, when it is present, decide on it
// alone, so the extra V1 header is ignored there; it stays only for receivers
// that predate V2.
type Forwarder struct {
	url    string
	secret string
	client *http.Client
}

// New builds a Forwarder for the given Hermes webhook URL + shared secret.
func New(url, secret string) *Forwarder {
	return &Forwarder{url: url, secret: secret, client: &http.Client{Timeout: 10 * time.Second}}
}

// Signal is the webhook envelope Hermes receives. `source` lets the agent's
// subscription prompt distinguish this feed from other webhooks.
type Signal struct {
	Type        string      `json:"type"`
	Timestamp   int64       `json:"timestamp"`
	Source      string      `json:"source"`
	Payload     interface{} `json:"payload"`
	PayloadJSON string      `json:"payload_json,omitempty"`
}

// Send delivers one signal envelope. `nowUnix` is passed in so the caller
// controls the timestamp (keeps this package free of hidden clock reads).
func (f *Forwarder) Send(source string, payload interface{}, nowUnix int64) error {
	sig := Signal{Type: "alert", Timestamp: nowUnix, Source: source, Payload: payload}
	// Hermes truncates object/raw placeholders, but preserves string fields.
	if source == "meteora_pool_discovery" {
		complete, err := json.Marshal(payload)
		if err != nil {
			return err
		}
		sig.PayloadJSON = string(complete)
	}
	body, err := json.Marshal(sig)
	if err != nil {
		return err
	}

	ts := strconv.FormatInt(nowUnix, 10)

	req, err := http.NewRequest(http.MethodPost, f.url, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Webhook-Timestamp", ts)
	req.Header.Set("X-Webhook-Signature-V2", signV2(f.secret, ts, body))
	req.Header.Set("X-Webhook-Signature", signV1(f.secret, body))

	deliveryID := ""
	if source == "meteora_pool_discovery" {
		id := make([]byte, 16)
		if _, err := rand.Read(id); err != nil {
			return err
		}
		deliveryID = hex.EncodeToString(id)
		// Hermes accepts this ID and uses it in the persisted session chat_id.
		req.Header.Set("X-Request-ID", deliveryID)
		if err := recordDelivery(map[string]any{"delivery_id": deliveryID, "stage": "prepared", "signal": sig}); err != nil {
			return fmt.Errorf("persist webhook delivery before send: %w", err)
		}
	}
	resp, err := f.client.Do(req)
	if err != nil {
		if deliveryID != "" {
			logDeliveryResult(deliveryID, "transport_unconfirmed", 0)
		}
		return err
	}
	defer resp.Body.Close()
	if deliveryID != "" {
		stage := "http_unconfirmed"
		if resp.StatusCode >= 400 {
			stage = "http_rejected"
		} else {
			var receipt struct {
				Status     string `json:"status"`
				DeliveryID string `json:"delivery_id"`
			}
			if json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&receipt) == nil && receipt.DeliveryID == deliveryID &&
				(receipt.Status == "accepted" || receipt.Status == "duplicate") {
				stage = "accepted" // Acceptance only, never agent/deployment completion.
			}
		}
		logDeliveryResult(deliveryID, stage, resp.StatusCode)
	}
	if resp.StatusCode >= 400 {
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 300))
		return fmt.Errorf("webhook %d: %s", resp.StatusCode, string(b))
	}
	return nil
}

// signV1 is the legacy body-only signature: hex(HMAC-SHA256(secret, body)).
func signV1(secret string, body []byte) string {
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write(body)
	return hex.EncodeToString(mac.Sum(nil))
}

// signV2 is hex(HMAC-SHA256(secret, "<timestamp>.<body>")), no "sha256=" prefix.
func signV2(secret, timestamp string, body []byte) string {
	mac := hmac.New(sha256.New, []byte(secret))
	mac.Write([]byte(timestamp))
	mac.Write([]byte{'.'})
	mac.Write(body)
	return hex.EncodeToString(mac.Sum(nil))
}
