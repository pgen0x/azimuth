package scanner

import (
	"bytes"
	"context"
	"log"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/pgen0x/azimuth/internal/config"
)

// Probe exit 17 (ai_route_faulty): the batch goes deterministic and no webhook is sent.
func TestAIRouteFaultyRoutesDeterministicWithoutWebhook(t *testing.T) {
	script := filepath.Join(t.TempDir(), "probe.sh")
	if err := os.WriteFile(script, []byte("#!/bin/sh\necho 'AI probe route faulty: 3/10 agent turns faulted in 6h'\nexit 17\n"), 0o700); err != nil {
		t.Fatal(err)
	}
	var logs bytes.Buffer
	prev := log.Writer()
	log.SetOutput(&logs)
	t.Cleanup(func() { log.SetOutput(prev) })
	testEntryRouting(t, script, 200, false, true)
	if !strings.Contains(logs.String(), "entry_route=deterministic_fallback reason=ai_route_faulty") {
		t.Fatalf("route reason missing: %s", logs.String())
	}
}

// The faulty verdict is held for 2h past the poll-interval cache, then the probe is asked again
// (and a healthy answer lets the next AI batch through).
func TestAIRouteFaultyHeldForTwoHours(t *testing.T) {
	dir := t.TempDir()
	count := filepath.Join(dir, "runs")
	code := filepath.Join(dir, "code")
	script := filepath.Join(dir, "probe.sh")
	os.WriteFile(code, []byte("17"), 0o600)
	os.WriteFile(script, []byte("#!/bin/sh\necho run >> \""+count+"\"\nexit $(cat \""+code+"\")\n"), 0o700)
	now := time.Unix(2_000_000_000, 0)
	s := &Scanner{cfg: config.Config{AIHealthCmd: script, PollInterval: time.Minute}, now: func() time.Time { return now }}
	runs := func() int { b, _ := os.ReadFile(count); return strings.Count(string(b), "run") }

	if _, err, _, cached := s.probeAI(context.Background()); err == nil || cached || runs() != 1 {
		t.Fatalf("first probe: err=%v cached=%v runs=%d", err, cached, runs())
	}
	now = now.Add(time.Hour)
	s.aiProbeCheckedAt = time.Time{} // past the poll-interval cache
	if _, err, _, cached := s.probeAI(context.Background()); err == nil || !cached || runs() != 1 {
		t.Fatalf("inside the 2h hold: err=%v cached=%v runs=%d", err, cached, runs())
	}
	os.WriteFile(code, []byte("0"), 0o600)
	now = now.Add(time.Hour + time.Second)
	s.aiProbeCheckedAt = time.Time{}
	if _, err, _, cached := s.probeAI(context.Background()); err != nil || cached || runs() != 2 {
		t.Fatalf("after the hold: err=%v cached=%v runs=%d", err, cached, runs())
	}
}
