package setup

import (
	"context"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

// unitEnv is what systemd hands azimuth.service: Environment= assignments, then each
// EnvironmentFile= in order (a file overrides Environment=). Read from
// `systemctl --user show`, never from the unit files themselves.
type unitEnv struct {
	assignments []string // KEY=value, in order
	files       []unitEnvFile
}

type unitEnvFile struct {
	path     string
	optional bool // "-" prefix: systemd ignores a missing file
}

var unitEnvFileLine = regexp.MustCompile(`^EnvironmentFiles=(.+) \(ignore_errors=(yes|no)\)$`)

// loadUnitEnv returns azimuth.service's environment sources, and whether it names THIS checkout's
// env file. Only then is the unit's environment the one this checkout's daemon runs with; a
// worktree or a second clone keeps reading its own .env alone.
func (d *doctor) loadUnitEnv(ctx context.Context) (unitEnv, bool) {
	res, err := d.command(ctx, d.opts.Timeout, "systemctl", "--user", "show", "azimuth.service", "--property=EnvironmentFiles", "--property=Environment")
	if err != nil || res.Code != 0 {
		return unitEnv{}, false
	}
	var u unitEnv
	for _, line := range strings.Split(res.Output, "\n") {
		line = strings.TrimSpace(line)
		if m := unitEnvFileLine.FindStringSubmatch(line); m != nil {
			u.files = append(u.files, unitEnvFile{path: m[1], optional: m[2] == "yes"})
		} else if rest, ok := strings.CutPrefix(line, "Environment="); ok {
			u.assignments = append(u.assignments, splitSystemdAssignments(rest)...)
		}
	}
	own := filepath.Clean(d.opts.EnvFile)
	return u, slices.ContainsFunc(u.files, func(f unitEnvFile) bool { return filepath.Clean(f.path) == own })
}

// splitSystemdAssignments splits `systemctl show -p Environment` output: space-separated
// KEY=value words; a word containing spaces is double-quoted.
func splitSystemdAssignments(s string) []string {
	var out []string
	var cur strings.Builder
	quoted, escaped, started := false, false, false
	for _, r := range s {
		switch {
		case escaped:
			cur.WriteRune(r)
			escaped = false
		case r == '\\' && quoted:
			escaped = true
		case r == '"':
			quoted = !quoted
			started = true
		case r == ' ' && !quoted:
			if started {
				out = append(out, cur.String())
				cur.Reset()
				started = false
			}
		default:
			cur.WriteRune(r)
			started = true
		}
	}
	if started {
		out = append(out, cur.String())
	}
	return out
}

// overlayUnitEnv merges, in systemd's order, the unit's Environment= settings, the primary file's
// values and every other EnvironmentFile. Values are never printed; a drop-in that cannot be read
// is reported by path only.
func (d *doctor) overlayUnitEnv(u unitEnv, primary map[string]string) map[string]string {
	merged := map[string]string{}
	for _, a := range u.assignments {
		if k, v, ok := strings.Cut(a, "="); ok && k != "" {
			merged[k] = v
		}
	}
	extra := 0
	for _, f := range u.files {
		if filepath.Clean(f.path) == filepath.Clean(d.opts.EnvFile) {
			for k, v := range primary {
				merged[k] = v
			}
			continue
		}
		file, err := os.Open(f.path)
		if err != nil {
			if !f.optional {
				d.add("env.dropin", Warn, "Cannot read the unit's EnvironmentFile "+filepath.Base(f.path)+"; the daemon will not start.", "Fix or remove the drop-in that names it.")
			}
			continue
		}
		values, err := ParseEnv(file)
		file.Close()
		if err != nil {
			d.add("env.dropin", Warn, "Cannot parse the unit's EnvironmentFile "+filepath.Base(f.path)+".", "Use NAME=value lines.")
			continue
		}
		for k, v := range values {
			merged[k] = v
		}
		extra++
	}
	if extra > 0 || len(u.assignments) > 0 {
		d.add("env.effective", Pass, "Judged azimuth.service's effective environment: the .env plus "+
			strconv.Itoa(extra)+" drop-in file(s) and "+strconv.Itoa(len(u.assignments))+" Environment= setting(s).", "")
		d.value("env.effective", "as azimuth.service: + "+strconv.Itoa(extra)+" drop-in(s), "+strconv.Itoa(len(u.assignments))+" Environment=")
	}
	return merged
}

// profileEnvKeys live in the Hermes profile .env, which the daemon never loads and doctor never
// opens (it also holds the private key). The pipeline the daemon execs reads them there.
var profileEnvKeys = map[string]bool{"SOLANA_PUBLIC_KEY": true, "SOLANA_RPC_URLS": true}

// detectProfile finds the installed Hermes profile when none was given: the profile a configured
// DEPLOY_CMD / REPORT_CMD / AI_HEALTH_CMD names, else the only profile under
// <HERMES_HOME_BASE>/profiles with the solana-dlmm skill. "" when absent or ambiguous.
func (d *doctor) detectProfile() string {
	base := os.Getenv("HERMES_HOME_BASE")
	if base == "" {
		base = filepath.Join(d.opts.HomeDir, ".hermes")
	}
	marker := string(filepath.Separator) + filepath.Join("skills", "solana-dlmm")
	for _, key := range []string{"DEPLOY_CMD", "REPORT_CMD", "AI_HEALTH_CMD"} {
		fields := strings.Fields(d.values[key])
		for i, f := range fields {
			if dir, _, ok := strings.Cut(f, marker); ok && filepath.IsAbs(dir) && isDir(dir) {
				return dir
			}
			if (f == "-p" || f == "--profile") && i+1 < len(fields) {
				if dir := filepath.Join(base, "profiles", fields[i+1]); isDir(dir) {
					return dir
				}
			}
		}
	}
	matches, _ := filepath.Glob(filepath.Join(base, "profiles", "*", "skills", "solana-dlmm"))
	if len(matches) == 1 {
		return filepath.Dir(filepath.Dir(matches[0]))
	}
	return ""
}

func isDir(p string) bool {
	info, err := os.Stat(p)
	return err == nil && info.IsDir()
}
