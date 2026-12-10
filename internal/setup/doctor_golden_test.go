package setup

import (
	"bytes"
	"context"
	"flag"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

var updateGolden = flag.Bool("update", false, "rewrite testdata/doctor/*.golden")

// goldenReport is a fixed synthetic report covering every status, section, value and sub-line case.
func goldenReport() Report {
	return Report{Hermes: "1.0.0", Profile: "dlmm", Checks: []Check{
		{"host", Pass, "linux/arm64", ""},
		{"env.permissions", Fail, "Configuration permissions must be 0600.", "Run chmod 600 on the selected .env."},
		{"env.schema", Pass, "Present settings and routing requirements match the schema.", ""},
		{"env.SOLANA_PUBLIC_KEY", Info, "Not required in the daemon env; it lives in the Hermes profile env file (not read by doctor).", ""},
		{"env.dry_run", Warn, "Dry-run safety is not enabled explicitly.", "Set DRY_RUN=true until ready for live operation."},
		{"tool.go", Pass, "Version 1.24 meets the minimum.", ""},
		{"tool.python3", Pass, "Version 3.12 meets the minimum.", ""},
		{"tool.hermes", Pass, "Hermes executable is installed.", ""},
		{"hermes.version", Pass, "Hermes 1.0.0.", ""},
		{"hermes.webhook.pin", Pass, "The dlmm-signal route is pinned to the generic (V2) signature.", ""},
		{"profile.skill", Pass, "Profile scripts symlink points into this checkout.", ""},
		{"redis", Pass, "Redis authenticated PING succeeded.", ""},
		{"rpc.1", Pass, "Read-only health request completed in 120 ms.", ""},
		{"wallet.balance", Info, "Balance not checked: SOLANA_PUBLIC_KEY lives in the profile, not the daemon env.", "Set SOLANA_PUBLIC_KEY in the daemon env to have doctor read the balance."},
		{"ai.probe", Pass, "Read-only AI health command succeeded.", ""},
		{"unit.azimuth.service", Pass, "User unit matches its expected installation state.", ""},
		{"unit.azimuth-sol-net-experiment.timer", Warn, "User unit is installed but is not both active and enabled.", "Review configuration, then enable and start azimuth-sol-net-experiment.timer when ready."},
		{"linger", Pass, "User linger is enabled.", ""},
		{"disk", Pass, "Available space meets the recommended threshold.", ""},
		{"memory", Pass, "Available space meets the recommended threshold.", ""},
		{"binary.azimuth", Pass, "Executable architecture matches the host.", ""},
	}, Values: map[string]string{
		"env.schema": "valid for solana, ai", "env.dry_run": "off (live trading)", "tool.go": "1.24.4", "tool.python3": "3.12.3",
		"tool.hermes": "1.0.0", "hermes.version": "1.0.0", "hermes.webhook.pin": "generic (V2)", "profile.skill": "linked to this checkout",
		"redis": "authenticated PING 2ms", "rpc.1": "healthy 120ms", "ai.probe": "model answered in 3.4s",
		"unit.azimuth.service": "active, enabled", "linger": "enabled", "disk": "81 GB free (42%)", "memory": "4.2 GB available",
		"binary.azimuth": "linux/arm64", "host": "linux/arm64",
	}}
}

var goldenModes = []struct {
	name string
	o    RenderOptions
}{
	{"utf8-color", RenderOptions{UTF8: true, Color: true}},
	{"utf8", RenderOptions{UTF8: true}},
	{"ascii", RenderOptions{}},
	{"quiet", RenderOptions{UTF8: true, Quiet: true}},
	{"ids", RenderOptions{UTF8: true, IDs: true}},
	{"narrow", RenderOptions{UTF8: true, Width: 50}},
}

func checkGolden(t *testing.T, name string, got []byte) {
	t.Helper()
	path := filepath.Join("testdata", "doctor", name+".golden")
	if *updateGolden {
		if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, got, 0o644); err != nil {
			t.Fatal(err)
		}
	}
	want, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("%v (run go test ./internal/setup -run Golden -update)", err)
	}
	if !bytes.Equal(got, want) {
		t.Fatalf("%s differs from %s:\n--- got ---\n%s\n--- want ---\n%s", name, path, got, want)
	}
}

func TestDoctorGolden(t *testing.T) {
	AzimuthVersion = "2.36.0"
	defer func() { AzimuthVersion = "dev" }()
	for _, m := range goldenModes {
		t.Run(m.name, func(t *testing.T) {
			o := m.o
			if o.Width == 0 {
				o.Width = 100
			}
			o.Elapsed = 12300 * time.Millisecond
			var b bytes.Buffer
			if err := goldenReport().WriteHuman(&b, o); err != nil {
				t.Fatal(err)
			}
			checkGolden(t, m.name, b.Bytes())
		})
	}
	var plain bytes.Buffer
	if err := goldenReport().Write(&plain, false); err != nil {
		t.Fatal(err)
	}
	checkGolden(t, "plain", plain.Bytes())
}

func TestDoctorRenderInvariants(t *testing.T) {
	r := goldenReport()
	for _, m := range goldenModes {
		o := m.o
		if o.Width == 0 {
			o.Width = 100
		}
		var b bytes.Buffer
		r.WriteHuman(&b, o)
		out := b.String()
		for _, line := range strings.Split(out, "\n") {
			if n := cols(stripANSI(line)); n > o.Width {
				t.Fatalf("%s: line of %d columns > %d: %q", m.name, n, o.Width, line)
			}
		}
		if !o.Color && strings.Contains(out, "\x1b[") {
			t.Fatalf("%s: ANSI escape without colour", m.name)
		}
		if !o.UTF8 {
			for _, ch := range out {
				if ch > 127 {
					t.Fatalf("%s: non-ASCII %q in the ASCII fallback", m.name, ch)
				}
			}
		}
		if o.Quiet && (strings.Contains(out, "Redis") || strings.Contains(out, "ℹ wallet")) {
			t.Fatalf("%s: --quiet must show only warn/fail rows", m.name)
		}
		if !o.Quiet && !strings.Contains(out, "Redis") {
			t.Fatalf("%s: default must list passing checks", m.name)
		}
	}
	// The plain table keeps "STATUS  check.id  detail" on one line for every check.
	var plain bytes.Buffer
	r.Write(&plain, false)
	for _, c := range r.Checks {
		found := false
		for _, line := range strings.Split(plain.String(), "\n") {
			f := strings.Fields(line)
			if len(f) >= 2 && f[0] == string(c.Status) && f[1] == c.Name {
				found = true
			}
		}
		if !found {
			t.Fatalf("--plain lost %s", c.Name)
		}
	}
}

func stripANSI(s string) string {
	var b strings.Builder
	for i := 0; i < len(s); i++ {
		if s[i] == 0x1b {
			for i < len(s) && s[i] != 'm' {
				i++
			}
			continue
		}
		b.WriteByte(s[i])
	}
	return b.String()
}

func TestDoctorCLIModes(t *testing.T) {
	diagnose := func(context.Context, DoctorOptions) Report { return goldenReport() }
	t.Setenv("LC_ALL", "")
	t.Setenv("LC_CTYPE", "")
	t.Setenv("LANG", "C")
	run := func(args ...string) (string, int) {
		var out, errOut bytes.Buffer
		code := runDoctorCLI(context.Background(), args, &out, &errOut, diagnose)
		return out.String(), code
	}
	if out, code := run(); code != 1 || !strings.HasPrefix(out, "azimuth doctor  [FAIL]") || !strings.Contains(out, "[ok]   Redis") {
		t.Fatalf("default (C locale, not a TTY): code %d\n%s", code, out)
	}
	if out, _ := run("--plain"); !strings.HasPrefix(out, "STATUS") {
		t.Fatalf("--plain must keep the legacy table:\n%s", out)
	}
	if out, _ := run("--json"); !strings.HasPrefix(out, "{") || strings.Contains(out, "Values") || strings.Contains(out, "PING 2ms") {
		t.Fatalf("--json must be unchanged:\n%s", out)
	}
	if out, _ := run("-q"); strings.Contains(out, "Redis") || !strings.Contains(out, "permissions") {
		t.Fatalf("-q must show only warn/fail:\n%s", out)
	}
	for _, alias := range []string{"--all", "-v"} {
		if out, code := run(alias); code != 1 || !strings.Contains(out, "Redis") {
			t.Fatalf("%s must stay accepted:\n%s", alias, out)
		}
	}
	if out, _ := run("--ids"); !strings.Contains(out, "env.permissions") {
		t.Fatalf("--ids must show check ids:\n%s", out)
	}
	if (Report{Checks: []Check{{"x", Info, "", ""}}}).ExitCode() != 0 {
		t.Fatal("INFO must not change the exit code")
	}
}

func TestUTF8Terminal(t *testing.T) {
	for _, tc := range []struct {
		lcAll, lang, term string
		want              bool
	}{
		{"", "en_US.UTF-8", "xterm", true},
		{"", "C.utf8", "xterm-256color", true},
		{"C", "en_US.UTF-8", "xterm", false}, // LC_ALL wins
		{"", "en_US.UTF-8", "dumb", false},
		{"", "", "xterm", false},
	} {
		t.Setenv("LC_ALL", tc.lcAll)
		t.Setenv("LC_CTYPE", "")
		t.Setenv("LANG", tc.lang)
		t.Setenv("TERM", tc.term)
		if got := utf8Terminal(); got != tc.want {
			t.Fatalf("%+v: got %v", tc, got)
		}
	}
}

func TestHumanBytesAndLabels(t *testing.T) {
	for in, want := range map[uint64]string{512 * 1000 * 1000: "512 MB", 4_200_000_000: "4.2 GB", 81_000_000_000: "81 GB", 900: "900 B"} {
		if got := humanBytes(in); got != want {
			t.Fatalf("humanBytes(%d) = %q, want %q", in, got, want)
		}
	}
	for id, want := range map[string]string{"rpc.2": "RPC #2", "unit.azimuth.service": "azimuth.service", "env.SOLANA_RPC_URLS": "SOLANA_RPC_URLS",
		"binary.azimuth-dashboard": "azimuth-dashboard", "hermes.version": "Hermes", "something.new": "something.new"} {
		if got := label(id); got != want {
			t.Fatalf("label(%q) = %q, want %q", id, got, want)
		}
	}
}
