package setup

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"unicode/utf8"
)

func sampleReport() Report {
	return Report{Hermes: "1.0.0", Checks: []Check{
		{"host", Pass, "linux/arm64", ""},
		{"env.permissions", Fail, "Configuration permissions must be 0600.", "Run chmod 600 on the selected .env."},
		{"env.schema", Pass, "ok", ""},
		{"env.SOLANA_PUBLIC_KEY", Info, "Not required in the daemon env.", ""},
		{"tool.go", Pass, "ok", ""},
		{"unit.azimuth.service", Pass, "ok", ""},
		{"unit.azimuth-sol-monitor.service", Pass, "ok", ""},
		{"linger", Pass, "ok", ""},
		{"hermes.webhook.pin", Warn, strings.Repeat("a very long detail sentence that has to wrap ", 6) + "/home/someone/" + strings.Repeat("x", 150), "Re-run ./install.sh <profile>."},
		{"memory", Pass, "ok", ""},
		{"zzz.unknown", Pass, "ok", ""},
	}}
}

func render(t *testing.T, r Report, o RenderOptions) string {
	t.Helper()
	var b bytes.Buffer
	if err := r.WriteHuman(&b, o); err != nil {
		t.Fatal(err)
	}
	return b.String()
}

func TestWriteHumanGroupsAndCollapses(t *testing.T) {
	out := render(t, sampleReport(), RenderOptions{Width: 100})
	lines := strings.Split(out, "\n")
	if lines[0] != "azimuth doctor - 8 pass | 1 warn | 1 fail | 1 info" {
		t.Fatalf("summary: %q", lines[0])
	}
	if !strings.Contains(lines[1], "host linux/arm64") || !strings.Contains(lines[1], "Hermes 1.0.0") {
		t.Fatalf("meta line: %q", lines[1])
	}
	order := []string{"\nEnvironment\n", "\nTools\n", "\nHermes\n", "\nsystemd units\n", "\nHost resources\n", "\nOther\n"}
	last := -1
	for _, h := range order {
		i := strings.Index(out, h)
		if i < 0 || i < last {
			t.Fatalf("section %q missing or out of order:\n%s", h, out)
		}
		last = i
	}
	for _, want := range []string{"FAIL  env.permissions  Configuration", "-> fix: Run chmod 600", "INFO  env.SOLANA_PUBLIC_KEY", "WARN  hermes.webhook.pin",
		"PASS  1 setting OK", "PASS  all 3 units OK", "PASS  all 2 checks OK", "--all"} {
		if !strings.Contains(out, want) {
			t.Fatalf("missing %q:\n%s", want, out)
		}
	}
	if strings.Contains(out, "unit.azimuth.service") || strings.Contains(out, "env.schema") {
		t.Fatalf("PASS rows must collapse by default:\n%s", out)
	}
}

func TestWriteHumanAllListsPasses(t *testing.T) {
	out := render(t, sampleReport(), RenderOptions{All: true, Width: 100})
	for _, c := range sampleReport().Checks {
		found := false
		for _, line := range strings.Split(out, "\n") {
			if strings.Contains(line, string(c.Status)+"  "+c.Name) {
				found = true
			}
		}
		if !found {
			t.Fatalf("--all must show %s with its status on one line:\n%s", c.Name, out)
		}
	}
	if strings.Contains(out, " OK\n") {
		t.Fatalf("--all must not collapse:\n%s", out)
	}
}

func TestWriteHumanPlainASCIIAndColor(t *testing.T) {
	out := render(t, sampleReport(), RenderOptions{Width: 100})
	for _, r := range out {
		if r > 127 {
			t.Fatalf("non-TTY output must be plain ASCII, found %q", r)
		}
	}
	if strings.Contains(out, "\x1b[") {
		t.Fatal("non-TTY output must not carry ANSI escapes")
	}
	colored := render(t, sampleReport(), RenderOptions{Width: 100, Color: true})
	if !strings.Contains(colored, "\x1b[31m✗ FAIL\x1b[0m  env.permissions") || !strings.Contains(colored, " · ") {
		t.Fatalf("TTY output must colour the status and keep the id on its line:\n%s", colored)
	}
}

func TestWriteHumanWrapsToWidth(t *testing.T) {
	for _, width := range []int{40, 60, 100} {
		out := render(t, sampleReport(), RenderOptions{Width: width})
		for _, line := range strings.Split(out, "\n") {
			if n := utf8.RuneCountInString(line); n > width {
				t.Fatalf("width %d: line of %d columns: %q", width, n, line)
			}
		}
	}
}

func TestColorForNonTTYAndNoColor(t *testing.T) {
	if colorFor(&bytes.Buffer{}) {
		t.Fatal("a buffer is not a terminal")
	}
	f, err := os.CreateTemp(t.TempDir(), "out")
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	if colorFor(f) {
		t.Fatal("a regular file is not a terminal")
	}
	t.Setenv("NO_COLOR", "")
	if colorFor(os.Stdout) {
		t.Fatal("NO_COLOR (even empty) disables colour")
	}
	t.Setenv("COLUMNS", "72")
	if terminalWidth() != 72 {
		t.Fatal("COLUMNS ignored")
	}
	t.Setenv("COLUMNS", "junk")
	if terminalWidth() != 100 {
		t.Fatal("default width must be 100")
	}
}

func TestDoctorCLIModes(t *testing.T) {
	diagnose := func(context.Context, DoctorOptions) Report { return sampleReport() }
	var out, errOut bytes.Buffer
	if code := runDoctorCLI(context.Background(), nil, &out, &errOut, diagnose); code != 1 || !strings.HasPrefix(out.String(), "azimuth doctor - ") {
		t.Fatalf("default: code %d\n%s", code, out.String())
	}
	out.Reset()
	runDoctorCLI(context.Background(), []string{"--plain"}, &out, &errOut, diagnose)
	if !strings.HasPrefix(out.String(), "STATUS") {
		t.Fatalf("--plain must keep the old table:\n%s", out.String())
	}
	out.Reset()
	runDoctorCLI(context.Background(), []string{"--json"}, &out, &errOut, diagnose)
	if !strings.HasPrefix(out.String(), "{") || strings.Contains(out.String(), "Hermes") {
		t.Fatalf("--json must be unchanged:\n%s", out.String())
	}
	out.Reset()
	runDoctorCLI(context.Background(), []string{"-v"}, &out, &errOut, diagnose)
	if !strings.Contains(out.String(), "PASS  unit.azimuth.service") {
		t.Fatalf("-v must list passes:\n%s", out.String())
	}
	if (Report{Checks: []Check{{"x", Info, "", ""}}}).ExitCode() != 0 {
		t.Fatal("INFO must not change the exit code")
	}
}

func TestSplitSystemdAssignments(t *testing.T) {
	got := splitSystemdAssignments(`A=1 "B=two words" C=x\y`)
	if len(got) != 3 || got[0] != "A=1" || got[1] != "B=two words" || got[2] != `C=x\y` {
		t.Fatalf("%q", got)
	}
}

// unitFixture makes the fixture's systemctl report an azimuth.service that loads the repo env
// file, one drop-in file and one Environment= setting.
func unitFixture(t *testing.T, dropin string) DoctorOptions {
	opts := fixture(t)
	envFile := opts.EnvFile
	opts.EnvFile = "" // not explicit: doctor must follow the unit
	conf := filepath.Join(t.TempDir(), "ai-health.conf")
	if err := os.WriteFile(conf, []byte(dropin), 0600); err != nil {
		t.Fatal(err)
	}
	base := opts.Run
	opts.Run = func(ctx context.Context, name string, args, env []string, dir string) (CommandResult, error) {
		if name == "systemctl" && len(args) > 3 && args[3] == "--property=EnvironmentFiles" {
			return CommandResult{Output: "EnvironmentFiles=" + envFile + " (ignore_errors=no)\nEnvironmentFiles=" + conf +
				" (ignore_errors=no)\nEnvironment=REENTRY_SHADOW_PATH=/tmp/x\n"}, nil
		}
		return base(ctx, name, args, env, dir)
	}
	return opts
}

func TestDoctorFollowsUnitEnvForAIProbe(t *testing.T) {
	// The repo env file names a broken probe; the drop-in (what the daemon runs) overrides it.
	opts := unitFixture(t, "AI_HEALTH_CMD=good-probe\n")
	if err := os.WriteFile(filepath.Join(opts.RepoDir, ".env"), []byte("HERMES_WEBHOOK_SECRET=s3cr3t-value\nDRY_RUN=true\nAI_HEALTH_CMD=bad-probe\n"), 0600); err != nil {
		t.Fatal(err)
	}
	var probeEnv []string
	base := opts.Run
	opts.Run = func(ctx context.Context, name string, args, env []string, dir string) (CommandResult, error) {
		switch name {
		case "bad-probe":
			return CommandResult{Code: 14}, os.ErrInvalid
		case "good-probe":
			probeEnv = env
			return CommandResult{}, nil
		}
		return base(ctx, name, args, env, dir)
	}
	r := Doctor(context.Background(), opts)
	if c := findCheck(t, r, "ai.probe"); c.Status != Pass {
		t.Fatalf("probe must be the unit's effective AI_HEALTH_CMD: %+v", c)
	}
	if !strings.Contains(strings.Join(probeEnv, "\n"), "REENTRY_SHADOW_PATH=/tmp/x") {
		t.Fatal("probe must run with the daemon's environment")
	}
	if c := findCheck(t, r, "env.effective"); c.Status != Pass || !strings.Contains(c.Detail, "1 drop-in") {
		t.Fatalf("effective env not reported: %+v", c)
	}
	var out bytes.Buffer
	r.WriteHuman(&out, RenderOptions{All: true})
	r.Write(&out, true)
	if strings.Contains(out.String(), "s3cr3t-value") {
		t.Fatal("secret value printed")
	}
}

func TestDoctorExplicitEnvFileIgnoresUnit(t *testing.T) {
	opts := unitFixture(t, "AI_HEALTH_CMD=good-probe\n")
	opts.EnvFile = filepath.Join(opts.RepoDir, ".env")
	r := Doctor(context.Background(), opts)
	for _, c := range r.Checks {
		if c.Name == "env.effective" {
			t.Fatal("--env-file must be read alone")
		}
	}
	if c := findCheck(t, r, "ai.probe"); c.Detail != "AI route is not configured." {
		t.Fatalf("drop-in leaked into an explicit --env-file run: %+v", c)
	}
}

func TestDoctorProfileKeysAreInfo(t *testing.T) {
	opts := fixture(t)
	if err := os.WriteFile(opts.EnvFile, []byte("HERMES_WEBHOOK_SECRET=s\nDRY_RUN=true\nDEPLOY_CMD=python3 x.py\n"), 0600); err != nil {
		t.Fatal(err)
	}
	r := Doctor(context.Background(), opts)
	for _, name := range []string{"env.SOLANA_PUBLIC_KEY", "env.SOLANA_RPC_URLS", "rpc", "wallet.balance"} {
		if c := findCheck(t, r, name); c.Status != Info {
			t.Fatalf("%s must be INFO when the key lives in the profile: %+v", name, c)
		}
	}
	if findCheck(t, r, "env.schema").Status != Pass {
		t.Fatal("profile-owned keys must not fail the schema")
	}
}

func TestDoctorAIProbeFaultyRouteIsWarn(t *testing.T) {
	opts := fixture(t)
	if err := os.WriteFile(opts.EnvFile, []byte("HERMES_WEBHOOK_SECRET=s\nDRY_RUN=true\nAI_HEALTH_CMD=probe\n"), 0600); err != nil {
		t.Fatal(err)
	}
	base := opts.Run
	opts.Run = func(ctx context.Context, name string, args, env []string, dir string) (CommandResult, error) {
		if name == "probe" {
			return CommandResult{Code: 17}, os.ErrInvalid
		}
		return base(ctx, name, args, env, dir)
	}
	if c := findCheck(t, Doctor(context.Background(), opts), "ai.probe"); c.Status != Warn {
		t.Fatalf("exit 17 is a routing state, not a broken probe: %+v", c)
	}
}

func TestDoctorProfileDetection(t *testing.T) {
	opts := fixture(t)
	home := t.TempDir()
	opts.HomeDir = home
	opts.ProfileDir = ""
	t.Setenv("HERMES_HOME_BASE", "")
	r := Doctor(context.Background(), opts)
	if c := findCheck(t, r, "profile.skill"); c.Status != Info || !strings.Contains(c.Detail, "No Hermes profile") {
		t.Fatalf("no profile must be INFO: %+v", c)
	}
	// One installed profile with the skill is picked up.
	prof := filepath.Join(home, ".hermes", "profiles", "solo")
	if err := os.MkdirAll(filepath.Join(prof, "skills", "solana-dlmm"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(opts.RepoDir, "assets", "skill", "scripts"), filepath.Join(prof, "skills", "solana-dlmm", "scripts")); err != nil {
		t.Fatal(err)
	}
	if c := findCheck(t, Doctor(context.Background(), opts), "profile.skill"); c.Status != Pass {
		t.Fatalf("single installed profile must be detected: %+v", c)
	}
	// A command that names a profile wins over the glob.
	other := filepath.Join(home, ".hermes", "profiles", "other")
	if err := os.MkdirAll(filepath.Join(other, "skills", "solana-dlmm"), 0700); err != nil {
		t.Fatal(err)
	}
	d := doctor{opts: opts, values: map[string]string{"DEPLOY_CMD": "python3 " + filepath.Join(prof, "skills", "solana-dlmm", "scripts", "dlmm_pipeline.py")}}
	if got := d.detectProfile(); got != prof {
		t.Fatalf("DEPLOY_CMD profile: %q", got)
	}
	d.values = map[string]string{"REPORT_CMD": "hermes -p other send -t telegram"}
	if got := d.detectProfile(); got != other {
		t.Fatalf("REPORT_CMD profile: %q", got)
	}
	d.values = map[string]string{}
	if got := d.detectProfile(); got != "" {
		t.Fatalf("two installed profiles are ambiguous: %q", got)
	}
}
