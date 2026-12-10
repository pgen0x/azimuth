package setup

import (
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"strconv"
	"time"
)

// RunDoctorCLI owns only argument parsing and rendering; diagnostics live in Doctor.
func RunDoctorCLI(ctx context.Context, args []string, out, errOut io.Writer) int {
	return runDoctorCLI(ctx, args, out, errOut, Doctor)
}

func runDoctorCLI(ctx context.Context, args []string, out, errOut io.Writer, diagnose func(context.Context, DoctorOptions) Report) int {
	flags := flag.NewFlagSet("azimuth doctor", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	var opts DoctorOptions
	asJSON := flags.Bool("json", false, "emit a JSON report")
	plain := flags.Bool("plain", false, "flat one-row-per-check table (the layout before 2.36)")
	all := flags.Bool("all", false, "list every passing check instead of one line per section")
	flags.BoolVar(all, "v", false, "same as --all")
	flags.StringVar(&opts.RepoDir, "repo", ".", "repository root")
	flags.StringVar(&opts.EnvFile, "env-file", "", "literal dotenv file, read alone (default: <repo>/.env plus azimuth.service's drop-ins when the unit loads it)")
	flags.StringVar(&opts.ProfileDir, "profile", "", "profile to inspect (default: detected from DEPLOY_CMD/REPORT_CMD or the only installed one; no profile secrets are read)")
	flags.StringVar(&opts.HermesRoot, "hermes-root", "", "Hermes source checkout (default: <HERMES_HOME_BASE>/hermes-agent)")
	flags.StringVar(&opts.HermesPython, "hermes-python", "", "Hermes bundled Python executable")
	flags.DurationVar(&opts.Timeout, "timeout", 5*time.Second, "timeout per command or network check (AI probe uses 65s)")
	if err := flags.Parse(args); err != nil {
		if err == flag.ErrHelp {
			fmt.Fprintln(out, "Usage: azimuth doctor [--all|-v] [--plain] [--json] [--repo DIR] [--env-file FILE] [--profile DIR]")
			flags.SetOutput(out)
			flags.PrintDefaults()
			fmt.Fprintln(out, "Exit codes: 0 all PASS; 1 any FAIL; 2 WARN without FAIL (INFO never counts). Read-only; no transactions or service changes.")
			return 0
		}
		fmt.Fprintln(errOut, "Invalid doctor arguments. Use azimuth doctor --help.")
		return 1
	}
	if flags.NArg() != 0 || opts.Timeout <= 0 {
		fmt.Fprintln(errOut, "Doctor requires flag arguments and a positive timeout.")
		return 1
	}
	report := diagnose(ctx, opts)
	var err error
	if *asJSON || *plain {
		err = report.Write(out, *asJSON)
	} else {
		err = report.WriteHuman(out, RenderOptions{All: *all, Color: colorFor(out), Width: terminalWidth()})
	}
	if err != nil {
		fmt.Fprintln(errOut, "Cannot write doctor report.")
		return 1
	}
	return report.ExitCode()
}

// colorFor is true only for a terminal with NO_COLOR unset (https://no-color.org).
func colorFor(out io.Writer) bool {
	if _, set := os.LookupEnv("NO_COLOR"); set {
		return false
	}
	f, ok := out.(*os.File)
	return ok && isTerminal(f)
}

// terminalWidth is $COLUMNS when it is a sane number, else 100.
func terminalWidth() int {
	if n, err := strconv.Atoi(os.Getenv("COLUMNS")); err == nil && n >= 20 && n <= 1000 {
		return n
	}
	return 100
}
