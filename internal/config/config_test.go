package config

import "testing"

func TestPulseMaxBotHoldersPct(t *testing.T) {
	for _, tc := range []struct {
		value string
		set   bool
		want  float64
	}{
		{"", false, 25},
		{"30", true, 30},
		{"27.5", true, 27.5},
		{"100", true, 100},
		{"", true, 25},
		{"thirty", true, 25},
		{"0", true, 25},
		{"-5", true, 25},
		{"100.1", true, 25},
		{"NaN", true, 25},
		{"Inf", true, 25},
	} {
		if tc.set {
			t.Setenv("PULSE_MAX_BOT_HOLDERS_PCT", tc.value)
		} else {
			t.Setenv("PULSE_MAX_BOT_HOLDERS_PCT", "")
		}
		if got := Load().PulseMaxBotHoldersPct; got != tc.want {
			t.Errorf("PULSE_MAX_BOT_HOLDERS_PCT=%q: got %v, want %v", tc.value, got, tc.want)
		}
	}
}

func TestPulseMaxH24DropPct(t *testing.T) {
	for _, tc := range []struct {
		value string
		want  float64
	}{
		{"", -50},
		{"-40", -40},
		{"-25", -25},
		{"-99.9", -99.9},
		{"0", -50},
		{"25", -50},
		{"-100", -50},
		{"-150", -50},
		{"fifty", -50},
		{"NaN", -50},
		{"-Inf", -50},
	} {
		t.Setenv("PULSE_MAX_ENTRY_H24_DROP_PCT", tc.value)
		if got := Load().PulseMaxH24DropPct; got != tc.want {
			t.Errorf("PULSE_MAX_ENTRY_H24_DROP_PCT=%q: got %v, want %v", tc.value, got, tc.want)
		}
	}
}

func TestPulseMinFeeActiveTVL(t *testing.T) {
	for _, tc := range []struct {
		value string
		want  float64
	}{
		{"", 0.025},      // unset: the new default
		{"0.025", 0.025}, //
		{"0.04", 0.04},
		{"1", 1},
		{"0.05", 0.05},
		{"oops", 0.05}, // malformed: the old, stricter bar, never looser
		{"0", 0.05},
		{"-0.01", 0.05},
		{"1.5", 0.05},
		{"NaN", 0.05},
	} {
		t.Setenv("PULSE_MIN_FEE_ACTIVE_TVL", tc.value)
		if got := Load().PulseMinFeeActiveTVL; got != tc.want {
			t.Errorf("PULSE_MIN_FEE_ACTIVE_TVL=%q: got %v, want %v", tc.value, got, tc.want)
		}
	}
	t.Setenv("PULSE_NEARMISS_FEE_FLOOR", "")
	if got := Load().PulseNearMissFeeFloor; got != 0.0125 {
		t.Errorf("near-miss floor default = %v, want 0.0125 (half the new bar)", got)
	}
}

func TestPulseMaxTicketSOL(t *testing.T) {
	for _, tc := range []struct {
		value string
		want  float64
	}{
		{"", 0}, {"1.0", 1}, {" 2.5 ", 2.5}, {"0.3", 0.3},
		{"abc", 0}, {"0", 0}, {"-1", 0}, {"nan", 0}, {"inf", 0}, {"-inf", 0},
	} {
		t.Setenv("PULSE_MAX_TICKET_SOL", tc.value)
		if got := Load().PulseMaxTicketSOL; got != tc.want {
			t.Errorf("PULSE_MAX_TICKET_SOL=%q: got %v, want %v", tc.value, got, tc.want)
		}
	}
}

func TestPulseLiqMinUSD(t *testing.T) {
	for _, tc := range []struct {
		value string
		want  float64
	}{
		{"", 15000}, {"15000", 15000}, {"20000", 20000}, {"0", 0}, // 0 disables (the half ticket returns)
		{"abc", 15000}, {"-1", 15000}, {"NaN", 15000}, {"inf", 15000},
	} {
		t.Setenv("PULSE_LIQ_MIN_USD", tc.value)
		if got := Load().PulseLiqMinUSD; got != tc.want {
			t.Errorf("PULSE_LIQ_MIN_USD=%q: got %v, want %v", tc.value, got, tc.want)
		}
	}
}
