package setup

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"text/tabwriter"
	"time"
)

type Status string

const (
	Pass Status = "PASS"
	Warn Status = "WARN"
	Fail Status = "FAIL"
	// Info is a finding that needs no action (e.g. a setting that lives in the profile, not here).
	// It never affects the exit code.
	Info Status = "INFO"
)

type Check struct {
	Name   string `json:"name"`
	Status Status `json:"status"`
	Detail string `json:"detail"`
	Hint   string `json:"hint"`
}

type Report struct {
	Checks []Check `json:"checks"`
	// Hermes is the installed Hermes version for the human summary; not part of --json.
	Hermes string `json:"-"`
	// Profile is the base name of the Hermes profile doctor inspected; not part of --json.
	Profile string `json:"-"`
	// Values holds a short fact per check id for the human view (a version, a latency, a size).
	// Never a configured value or a secret; not part of --json or --plain.
	Values map[string]string `json:"-"`
}

func (r Report) ExitCode() int {
	code := 0
	for _, c := range r.Checks {
		if c.Status == Fail {
			return 1
		}
		if c.Status == Warn {
			code = 2
		}
	}
	return code
}

func (r Report) Write(w io.Writer, asJSON bool) error {
	if asJSON {
		e := json.NewEncoder(w)
		e.SetIndent("", "  ")
		return e.Encode(r)
	}
	t := tabwriter.NewWriter(w, 0, 4, 2, ' ', 0)
	if _, err := fmt.Fprintln(t, "STATUS\tCHECK\tDETAIL\tFIX"); err != nil {
		return err
	}
	for _, c := range r.Checks {
		if _, err := fmt.Fprintf(t, "%s\t%s\t%s\t%s\n", c.Status, c.Name, c.Detail, c.Hint); err != nil {
			return err
		}
	}
	return t.Flush()
}

type CommandResult struct {
	Code   int
	Output string
}
type CommandRunner func(ctx context.Context, name string, args, env []string, dir string) (CommandResult, error)

// DoctorOptions names local inputs explicitly. Doctor never reads profile secrets.
// Run and LookPath allow callers to test against fixtures without host commands.
type DoctorOptions struct {
	RepoDir      string
	EnvFile      string
	ProfileDir   string
	HermesRoot   string
	HermesPython string
	HomeDir      string
	Timeout      time.Duration
	Run          CommandRunner
	LookPath     func(string) (string, error)
	HTTPClient   HTTPDoer
	BinaryPaths  []string
}

type doctor struct {
	opts   DoctorOptions
	report Report
	values map[string]string
	// hermesMajor is the installed Hermes major version from `hermes --version`;
	// -1 when Hermes is absent or its version could not be read.
	hermesMajor int
}

// Doctor performs diagnostics only: no deployment commands, key files or service changes.
// AI_HEALTH_CMD is the sole configured command executed; like the daemon it is
// whitespace-split, never passed through a shell. It must be a read-only probe.
func Doctor(ctx context.Context, opts DoctorOptions) Report {
	if opts.RepoDir == "" {
		opts.RepoDir = "."
	}
	// Absolute once, so every check compares like with like (profile symlinks
	// resolve to absolute paths; a relative RepoDir never would).
	if abs, err := filepath.Abs(opts.RepoDir); err == nil {
		opts.RepoDir = abs
	}
	explicitEnv := opts.EnvFile != ""
	if !explicitEnv {
		opts.EnvFile = filepath.Join(opts.RepoDir, ".env")
	}
	if opts.HomeDir == "" {
		opts.HomeDir, _ = os.UserHomeDir()
	}
	if opts.Timeout <= 0 {
		opts.Timeout = 5 * time.Second
	}
	if opts.Run == nil {
		opts.Run = runCommand
	}
	if opts.LookPath == nil {
		opts.LookPath = exec.LookPath
	}
	d := doctor{opts: opts, values: map[string]string{}, hermesMajor: -1}
	d.host()
	d.config(ctx, explicitEnv)
	d.resolveProfile()
	if d.opts.ProfileDir != "" {
		d.report.Profile = filepath.Base(d.opts.ProfileDir)
	}
	d.tools(ctx)
	d.redis(ctx)
	d.rpc(ctx)
	d.ai(ctx)
	d.services(ctx)
	d.skill()
	d.hermesScriptsDrift()
	d.hermesWebhookDrift()
	d.hermesWebhookPin()
	d.resources()
	d.binaries()
	return d.report
}

// value records a short fact for a check's one-line human view; never a configured value.
func (d *doctor) value(name, v string) {
	if d.report.Values == nil {
		d.report.Values = map[string]string{}
	}
	d.report.Values[name] = v
}

func (d *doctor) add(name string, status Status, detail, hint string) {
	d.report.Checks = append(d.report.Checks, Check{name, status, detail, hint})
}

func (d *doctor) host() {
	s := Pass
	hint := ""
	if runtime.GOOS != "linux" {
		s = Warn
		hint = "Use Linux for the systemd user services; foreground execution is available."
	}
	d.add("host", s, runtime.GOOS+"/"+runtime.GOARCH, hint)
	d.value("host", runtime.GOOS+"/"+runtime.GOARCH)
}

// resolveProfile picks the profile when --profile was not given: the one the daemon's commands
// name or the only installed one, else ~/.hermes/profiles/dlmm when it exists. With none found
// the profile checks report INFO "no profile selected" instead of a missing symlink.
func (d *doctor) resolveProfile() {
	if d.opts.ProfileDir != "" {
		return
	}
	if p := d.detectProfile(); p != "" {
		d.opts.ProfileDir = p
		return
	}
	if p := filepath.Join(d.opts.HomeDir, ".hermes", "profiles", "dlmm"); isDir(p) {
		d.opts.ProfileDir = p
	}
}

// config reads the selected env file. Without an explicit --env-file, when azimuth.service loads
// this checkout's file, the unit's drop-in EnvironmentFiles and Environment= are layered on, so
// every check judges the values the daemon actually runs with.
func (d *doctor) config(ctx context.Context, explicitEnv bool) {
	info, err := os.Lstat(d.opts.EnvFile)
	if err != nil {
		d.add("env.file", Fail, "Configuration file is missing or unreadable.", "Create the selected .env from .env.example and set its permissions to 0600.")
		return
	}
	if !info.Mode().IsRegular() {
		d.add("env.file", Fail, "Configuration must be a regular file, not a symlink.", "Select a regular .env file.")
		return
	}
	if info.Mode().Perm() != 0600 {
		d.add("env.permissions", Fail, "Configuration permissions must be 0600.", "Run chmod 600 on the selected .env.")
	} else {
		d.add("env.permissions", Pass, "Configuration permissions are 0600.", "")
		d.value("env.permissions", "0600")
	}
	f, err := os.Open(d.opts.EnvFile)
	if err != nil {
		d.add("env.file", Fail, "Cannot open configuration.", "Check file ownership and read permission.")
		return
	}
	defer f.Close()
	values, err := ParseEnv(io.LimitReader(f, 1024*1024+1))
	if err != nil || info.Size() > 1024*1024 {
		d.add("env.syntax", Fail, "Cannot parse literal dotenv assignments.", "Use NAME=value or quoted literal values; shell expansion is not supported.")
		return
	}
	if !explicitEnv {
		if u, ok := d.loadUnitEnv(ctx); ok {
			values = d.overlayUnitEnv(u, values)
		}
	}
	d.values = values
	modes := ActiveModes(values)
	issues := ValidateConfig(values, modes)
	failed := 0
	for _, issue := range issues {
		if profileEnvKeys[issue.Name] && strings.TrimSpace(values[issue.Name]) == "" {
			// The daemon never reads these; the pipeline it execs reads them from the profile.
			d.add("env."+issue.Name, Info, "Not required in the daemon env; it lives in the Hermes profile env file (not read by doctor).", "")
			continue
		}
		d.add("env."+issue.Name, Fail, issue.Message, issue.Hint)
		failed++
	}
	if failed == 0 {
		d.add("env.schema", Pass, "Present settings and routing requirements match the schema.", "")
		d.value("env.schema", "valid for "+strings.Join(modes, ", "))
	}
	if values["DRY_RUN"] != "true" {
		d.add("env.dry_run", Warn, "Dry-run safety is not enabled explicitly.", "Set DRY_RUN=true until ready for live operation.")
		d.value("env.dry_run", "off (live trading)")
	} else {
		d.add("env.dry_run", Pass, "Selected config requests dry runs; profile executor settings are not inspected.", "")
		d.value("env.dry_run", "on")
	}
}

func (d *doctor) command(ctx context.Context, timeout time.Duration, name string, args ...string) (CommandResult, error) {
	return d.commandInDir(ctx, timeout, "", name, args...)
}

func (d *doctor) commandInDir(ctx context.Context, timeout time.Duration, dir, name string, args ...string) (CommandResult, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	return d.opts.Run(ctx, name, args, []string{"PYTHONDONTWRITEBYTECODE=1"}, dir)
}

var versionPattern = regexp.MustCompile(`(?:^|[^0-9])([0-9]+)\.([0-9]+)(?:\.[0-9]+)?`)

var bundledPythonVersionPattern = regexp.MustCompile(`^python-([0-9]+)\.([0-9]+)\.([0-9]+)(?:\+([0-9]+))?-`)

func newestBundledPython(base string) string {
	paths, _ := filepath.Glob(filepath.Join(base, "tools", "python-*", "bin", "python3"))
	var newest [4]uint64
	var selected string
	for _, path := range paths {
		name := filepath.Base(filepath.Dir(filepath.Dir(path)))
		match := bundledPythonVersionPattern.FindStringSubmatch(name)
		if match == nil {
			continue
		}
		var version [4]uint64
		valid := true
		for i := range version {
			if match[i+1] == "" {
				continue
			}
			n, err := strconv.ParseUint(match[i+1], 10, 64)
			if err != nil {
				valid = false
				break
			}
			version[i] = n
		}
		if !valid {
			continue
		}
		if info, err := os.Stat(path); err != nil || info.IsDir() {
			continue
		}
		if selected == "" || slices.Compare(version[:], newest[:]) > 0 {
			selected, newest = path, version
		}
	}
	return selected
}

func (d *doctor) tools(ctx context.Context) {
	for _, name := range []string{"npm", "redis-cli", "git"} {
		if _, err := d.opts.LookPath(name); err != nil {
			d.add("tool."+name, Warn, "Optional tool is not installed.", "Install "+name+" if its installation or operator features are needed.")
		} else {
			d.add("tool."+name, Pass, "Optional tool is installed.", "")
			d.value("tool."+name, "installed")
		}
	}
	for _, tool := range []struct {
		name         string
		args         []string
		major, minor int
		required     bool
	}{
		{"go", []string{"version"}, 1, 22, false}, {"python3", []string{"--version"}, 3, 10, true}, {"node", []string{"--version"}, 18, 0, true},
	} {
		status := Warn
		if tool.required {
			status = Fail
		}
		path, err := d.opts.LookPath(tool.name)
		if err != nil {
			d.add("tool."+tool.name, status, "Tool is not installed.", "Install "+tool.name+" and add it to PATH.")
			continue
		}
		res, err := d.command(ctx, d.opts.Timeout, path, tool.args...)
		m := versionPattern.FindStringSubmatch(res.Output)
		if err != nil || res.Code != 0 || len(m) < 3 {
			d.add("tool."+tool.name, status, "Cannot determine the installed version.", "Install a host-compatible "+tool.name+" binary.")
			continue
		}
		major, _ := strconv.Atoi(m[1])
		minor, _ := strconv.Atoi(m[2])
		if major < tool.major || (major == tool.major && minor < tool.minor) {
			d.add("tool."+tool.name, status, "Installed version is below the supported minimum.", fmt.Sprintf("Install %s %d.%d or newer.", tool.name, tool.major, tool.minor))
			continue
		}
		d.add("tool."+tool.name, Pass, fmt.Sprintf("Version %d.%d meets the minimum.", major, minor), "")
		d.value("tool."+tool.name, strings.TrimLeftFunc(m[0], func(r rune) bool { return r < '0' || r > '9' }))
	}
	hermes, err := d.opts.LookPath("hermes")
	if err != nil {
		d.add("tool.hermes", Warn, "Hermes is not installed.", "Install Hermes for the AI route and messaging integrations.")
	} else {
		d.add("tool.hermes", Pass, "Hermes executable is installed.", "")
		d.hermesVersion(ctx, hermes)
	}
	python := d.opts.HermesPython
	legacy := false
	base := os.Getenv("HERMES_HOME_BASE")
	if base == "" {
		base = filepath.Join(d.opts.HomeDir, ".hermes")
	}
	root := d.opts.HermesRoot
	if root == "" {
		root = filepath.Join(base, "hermes-agent")
		if info, err := os.Stat(root); err != nil || !info.IsDir() {
			if hermes != "" {
				if real, err := filepath.EvalSymlinks(hermes); err == nil {
					root = filepath.Dir(filepath.Dir(real))
				}
			}
		}
	}
	if absolute, err := filepath.Abs(root); err == nil {
		root = absolute
	}
	if python == "" {
		python = newestBundledPython(base)
	}
	if python == "" && root != "" {
		for _, venv := range []string{"venv", ".venv"} {
			p := filepath.Join(root, venv, "bin", "python")
			if info, e := os.Stat(p); e == nil && info.Mode().IsRegular() {
				python = p
				legacy = true
				break
			}
		}
	}
	if python == "" {
		d.add("hermes.runtime", Warn, "Bundled Python runtime was not located.", "Install Hermes' bundled runtime under HERMES_HOME_BASE/tools or pass --hermes-python.")
		return
	}
	if !filepath.IsAbs(python) && strings.ContainsRune(python, os.PathSeparator) {
		if absolute, err := filepath.Abs(python); err == nil {
			python = absolute
		}
	}
	d.opts.HermesPython = python
	code := "import sys; sys.path.insert(0, sys.argv[1]); import hermes_bootstrap; from hermes_cli.config import load_config; from hermes_cli.runtime_provider import resolve_runtime_provider"
	args := []string{"-I", "-c", code, root}
	if legacy {
		code = "import sys; sys.path.insert(0, sys.argv[1]); import dotenv; from hermes_cli.config import load_config; from hermes_cli.runtime_provider import resolve_runtime_provider"
		args = []string{"-c", code, root}
	}
	res, err := d.commandInDir(ctx, d.opts.Timeout, root, python, args...)
	if err != nil || res.Code != 0 {
		d.add("hermes.runtime", Fail, "Selected Hermes runtime cannot import the AI provider dependencies.", "Check --hermes-root, repair Hermes' bundled runtime, and point AI_HEALTH_CMD at that interpreter.")
	} else if legacy {
		d.add("hermes.runtime", Warn, "legacy venv; AI_HEALTH_CMD should use the bundled runtime", "Install Hermes' bundled runtime under HERMES_HOME_BASE/tools or pass --hermes-python.")
	} else {
		d.add("hermes.runtime", Pass, "Selected runtime imports hermes_bootstrap and the Hermes provider resolver.", "")
		d.value("hermes.runtime", "bundled Python, provider imports OK")
	}
}

func (d *doctor) ai(ctx context.Context) {
	args := strings.Fields(d.values["AI_HEALTH_CMD"])
	if len(args) == 0 {
		d.add("ai.probe", Pass, "AI route is not configured.", "")
		d.value("ai.probe", "not configured")
		return
	}
	// Run it the way the daemon does: with the daemon's environment (the effective unit env when
	// doctor read it), so a wrapper the daemon relies on resolves the same interpreter and profile.
	// The values go to the child only and are never printed.
	env := []string{"PYTHONDONTWRITEBYTECODE=1"}
	for k, v := range d.values {
		env = append(env, k+"="+v)
	}
	probeCtx, cancel := context.WithTimeout(ctx, 65*time.Second)
	defer cancel()
	started := time.Now()
	res, err := d.opts.Run(probeCtx, args[0], args[1:], env, "")
	took := time.Since(started)
	if res.Code == 17 {
		d.add("ai.probe", Warn, "AI route marked faulty by recent agent-turn outcomes (exit 17); the daemon routes deterministic entry for up to 2h.", "Expected after a burst of agent-turn faults; it clears on its own. Check dlmm_ai_turns.jsonl if it persists.")
		return
	}
	if res.Code == 14 {
		d.add("ai.probe", Fail, "AI probe returned config_error (exit 14); runtime dependencies or configuration are missing.", "Run the probe with Hermes' bundled interpreter and repair its configuration; fallback would hide this error.")
		return
	}
	if err != nil || res.Code != 0 {
		d.add("ai.probe", Fail, "AI health command could not complete successfully.", "Check the probe interpreter, provider availability and timeout locally.")
		return
	}
	d.add("ai.probe", Pass, "Read-only AI health command succeeded.", "")
	d.value("ai.probe", fmt.Sprintf("model answered in %.1fs", took.Seconds()))
}

// Only bounded output is retained, and callers never echo command errors.
type boundedOutput struct{ data []byte }

func (b *boundedOutput) Write(p []byte) (int, error) {
	n := len(p)
	if left := 4096 - len(b.data); left > 0 {
		if len(p) > left {
			p = p[:left]
		}
		b.data = append(b.data, p...)
	}
	return n, nil
}

func runCommand(ctx context.Context, name string, args, extraEnv []string, dir string) (CommandResult, error) {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), extraEnv...)
	cmd.WaitDelay = time.Second
	var out boundedOutput
	cmd.Stdout = &out
	cmd.Stderr = &out
	err := cmd.Run()
	code := 0
	if err != nil {
		code = -1
		if e, ok := err.(*exec.ExitError); ok {
			code = e.ExitCode()
		}
	}
	return CommandResult{code, string(out.data)}, err
}

// hermesScriptsDrift compares assets/hermes/scripts with the copies install.sh
// placed in <profile>/scripts. Those are copied (with __PROFILE__ rewritten),
// not symlinked, so a merged change does not reach the profile until install.sh
// is re-run. Skips silently when there is nothing to compare. Never prints
// file contents.
func (d *doctor) hermesScriptsDrift() {
	srcDir := filepath.Join(d.opts.RepoDir, "assets", "hermes", "scripts")
	if info, err := os.Stat(d.opts.ProfileDir); err != nil || !info.IsDir() {
		return
	}
	entries, err := os.ReadDir(srcDir)
	if err != nil {
		return
	}
	var drifted, missing []string
	checked := 0
	for _, e := range entries {
		src := filepath.Join(srcDir, e.Name())
		if info, err := os.Stat(src); err != nil || !info.Mode().IsRegular() {
			continue // install.sh copies regular files only
		}
		want, err := os.ReadFile(src)
		if err != nil {
			continue
		}
		checked++
		// Mirror install.sh: sed "s#__PROFILE__#$PROFILE#g".
		want = bytes.ReplaceAll(want, []byte("__PROFILE__"), []byte(d.opts.ProfileDir))
		got, err := os.ReadFile(filepath.Join(d.opts.ProfileDir, "scripts", e.Name()))
		switch {
		case err != nil:
			missing = append(missing, e.Name())
		case !bytes.Equal(got, want):
			drifted = append(drifted, e.Name())
		}
	}
	if checked == 0 {
		return
	}
	if len(drifted) == 0 && len(missing) == 0 {
		d.add("hermes.scripts.drift", Pass, "Installed Hermes scripts match the repo.", "")
		d.value("hermes.scripts.drift", "in sync")
		return
	}
	var parts []string
	if len(drifted) > 0 {
		parts = append(parts, "drifted: "+strings.Join(drifted, ", "))
	}
	if len(missing) > 0 {
		parts = append(parts, "missing: "+strings.Join(missing, ", "))
	}
	d.add("hermes.scripts.drift", Warn, "Installed Hermes scripts differ from the repo ("+strings.Join(parts, "; ")+").", "Re-run ./install.sh <profile> (or ./azimuth setup --install).")
}

// hermesVersionPattern reads "Hermes Agent v1.0.0 (...)"; the leading v keeps it off the
// Python/SDK versions `hermes --version` prints on later lines.
var hermesVersionPattern = regexp.MustCompile(`\bv([0-9]+)\.([0-9]+)\.([0-9]+)`)

// hermesVersion reports the installed Hermes version. 1.0.0 is the tested release; it rejects the
// body-only V1 webhook signature, so a daemon older than 2.34.7 (V1 only) stops delivering after
// `hermes update`. Below 1.0 is supported but warned, because that upgrade is the trap.
func (d *doctor) hermesVersion(ctx context.Context, hermes string) {
	res, err := d.command(ctx, d.opts.Timeout, hermes, "--version")
	m := hermesVersionPattern.FindStringSubmatch(res.Output)
	if err != nil || res.Code != 0 || m == nil {
		d.add("hermes.version", Warn, "Cannot determine the installed Hermes version.", "Run `hermes --version`; 1.0.0 is the tested release.")
		return
	}
	d.hermesMajor, _ = strconv.Atoi(m[1])
	version := m[1] + "." + m[2] + "." + m[3]
	d.report.Hermes = version
	d.value("hermes.version", version)
	d.value("tool.hermes", version)
	if d.hermesMajor < 1 {
		d.add("hermes.version", Warn, "Hermes "+version+" predates 1.0.0. Hermes 1.0 rejects the V1-only webhook signature that azimuth before 2.34.7 sent.",
			"Keep azimuth at 2.34.7 or newer before running `hermes update`, then re-run ./install.sh <profile>.")
		return
	}
	d.add("hermes.version", Pass, "Hermes "+version+".", "")
}

// hermesWebhookPin checks the dlmm-signal route's `signature` pin in the file the gateway serves
// ($HERMES_HOME/webhook_subscriptions.json). The daemon signs V2, which only the `generic` pin
// accepts; an unpinned route on Hermes >= 1.0 still accepts a captured V1 MAC relabelled as a
// GitHub/Linear signature. Skips when the file or route is absent.
func (d *doctor) hermesWebhookPin() {
	root := os.Getenv("HERMES_HOME")
	if root == "" {
		root = filepath.Join(d.opts.HomeDir, ".hermes")
	}
	path := filepath.Join(root, "webhook_subscriptions.json")
	raw, err := os.ReadFile(path)
	if err != nil {
		return
	}
	var subs map[string]map[string]any
	if json.Unmarshal(raw, &subs) != nil || subs["dlmm-signal"] == nil {
		return
	}
	pin, set := subs["dlmm-signal"]["signature"]
	switch {
	case set && pin == "generic":
		d.add("hermes.webhook.pin", Pass, "The dlmm-signal route is pinned to the generic (V2) signature.", "")
		d.value("hermes.webhook.pin", "generic (V2)")
	case set:
		d.add("hermes.webhook.pin", Fail, fmt.Sprintf("The dlmm-signal route is pinned to %v in %s; Hermes will reject the daemon's V2 signature.", pin, path),
			`Set "signature": "generic" on the dlmm-signal route.`)
	case d.hermesMajor >= 1:
		d.add("hermes.webhook.pin", Warn, "The dlmm-signal route in "+path+" has no signature pin, so a captured V1 signature can be replayed under another header.",
			"Re-run ./install.sh <profile>; it adds \"signature\": \"generic\" and keeps secret/delivery/model.")
	}
}

// hermesWebhookDrift compares the dlmm-signal prompt in <profile>/webhook_subscriptions.json
// (what install.sh writes) with the one in $HERMES_HOME/webhook_subscriptions.json (default
// ~/.hermes), which is the file the gateway actually serves. A stale root prompt kept the agent on
// an old STEP 5 after the repo was fixed. Skips silently when either file or entry is absent; never
// prints the prompt.
func (d *doctor) hermesWebhookDrift() {
	if d.opts.ProfileDir == "" {
		return
	}
	root := os.Getenv("HERMES_HOME")
	if root == "" {
		root = filepath.Join(d.opts.HomeDir, ".hermes")
	}
	prompt := func(path string) (string, bool) {
		raw, err := os.ReadFile(path)
		if err != nil {
			return "", false
		}
		var subs map[string]struct {
			Prompt *string `json:"prompt"`
		}
		if json.Unmarshal(raw, &subs) != nil || subs["dlmm-signal"].Prompt == nil {
			return "", false
		}
		return *subs["dlmm-signal"].Prompt, true
	}
	profilePath := filepath.Join(d.opts.ProfileDir, "webhook_subscriptions.json")
	rootPath := filepath.Join(root, "webhook_subscriptions.json")
	if filepath.Clean(profilePath) == filepath.Clean(rootPath) {
		return
	}
	want, ok1 := prompt(profilePath)
	got, ok2 := prompt(rootPath)
	if !ok1 || !ok2 {
		return
	}
	if want == got {
		d.add("hermes.webhook.drift", Pass, "The gateway's dlmm-signal prompt matches the profile's.", "")
		d.value("hermes.webhook.drift", "in sync")
		return
	}
	d.add("hermes.webhook.drift", Warn, "The gateway serves a different dlmm-signal prompt ("+rootPath+") than the profile's ("+profilePath+").",
		"Re-run ./install.sh <profile>; it merges the prompt into both files and keeps secret/delivery/model.")
}
