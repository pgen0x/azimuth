package scanner

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/pgen0x/azimuth/internal/config"
	"github.com/pgen0x/azimuth/internal/meteora"
)

func TestPulseModeUsesTheConfiguredFeeBar(t *testing.T) {
	for cfgBar, want := range map[float64]float64{0.025: 0.025, 0.04: 0.04, 0: 0.025, 2: 0.025} {
		s := &Scanner{cfg: config.Config{EnablePulse: true, PulseMinFeeActiveTVL: cfgBar}}
		modes := s.modes()
		if len(modes) != 1 || modes[0].Mode != "pulse" || modes[0].MinFeeActiveTVL != want {
			t.Fatalf("cfg %v: modes %+v", cfgBar, modes)
		}
	}
	if meteora.Pulse.MinFeeActiveTVL != meteora.DefaultPulseMinFeeActiveTVL {
		t.Fatal("modes() must not mutate the shared Pulse params")
	}
}

func TestFeeBarAndTagRideOnThePayload(t *testing.T) {
	bar := 0.025
	tagged, _ := json.Marshal(meteora.Candidate{PulseFeeBarPct: &bar, FeeGate: &meteora.FeeGate{BelowOldBar: true, Ratio: 0.031}})
	if !strings.Contains(string(tagged), `"pulse_fee_bar_pct":0.025`) ||
		!strings.Contains(string(tagged), `"fee_gate":{"below_old_bar":true,"ratio":0.031}`) {
		t.Fatalf("payload: %s", tagged)
	}
	plain, _ := json.Marshal(meteora.Candidate{})
	if strings.Contains(string(plain), "fee_gate") || strings.Contains(string(plain), "pulse_fee_bar_pct") {
		t.Fatalf("absent fields must be omitted: %s", plain)
	}
}
