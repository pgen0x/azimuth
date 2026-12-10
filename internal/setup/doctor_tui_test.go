package setup

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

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
	r.WriteHuman(&out, RenderOptions{IDs: true, UTF8: true})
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
