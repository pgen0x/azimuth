package setup

import (
	"fmt"
	"io"
	"strings"
	"unicode/utf8"
)

// AzimuthVersion is shown in the doctor summary; main sets it from its release version.
var AzimuthVersion = "dev"

// RenderOptions controls the grouped human view of a Report.
type RenderOptions struct {
	All   bool // list every PASS row instead of one collapsed line per section
	Color bool // ANSI colour + Unicode marks; only for a TTY with NO_COLOR unset
	Width int  // wrap at this many columns; <= 0 means 100
}

type section struct {
	title, noun string
	match       func(name string) bool
}

// prefixed matches a check id equal to a bare name ("redis") or starting with a dotted prefix.
func prefixed(prefixes ...string) func(string) bool {
	return func(name string) bool {
		for _, p := range prefixes {
			if name == strings.TrimSuffix(p, ".") || (strings.HasSuffix(p, ".") && strings.HasPrefix(name, p)) {
				return true
			}
		}
		return false
	}
}

// sections is the fixed display order; a check that matches none lands in "Other".
var sections = []section{
	{"Environment", "settings", prefixed("env.")},
	{"Tools", "tools", prefixed("tool.")},
	{"Hermes", "checks", prefixed("hermes.", "profile.")},
	{"Redis/RPC/Wallet", "checks", prefixed("redis", "rpc.", "wallet.")},
	{"AI route", "checks", prefixed("ai.")},
	{"systemd units", "units", prefixed("unit.", "linger")},
	{"Host resources", "checks", prefixed("host", "memory", "disk")},
	{"Binaries", "binaries", prefixed("binary.")},
}

var singular = map[string]string{"settings": "setting", "tools": "tool", "checks": "check", "units": "unit", "binaries": "binary"}

func sectionOf(name string) int {
	for i, s := range sections {
		if s.match(name) {
			return i
		}
	}
	return len(sections)
}

// WriteHuman renders the grouped view: a summary line, then per section every FAIL/WARN/INFO row
// in full and the PASS rows collapsed into one line (all of them with o.All). The status word and
// the check id always share a line, so `grep 'WARN.*hermes.webhook.pin'` works on the output.
func (r Report) WriteHuman(w io.Writer, o RenderOptions) error {
	if o.Width <= 0 {
		o.Width = 100
	}
	if o.Width < 40 {
		o.Width = 40
	}
	var b strings.Builder
	counts := map[Status]int{}
	host := ""
	for _, c := range r.Checks {
		counts[c.Status]++
		if c.Name == "host" {
			host = c.Detail
		}
	}
	dash, dot := " - ", " | "
	if o.Color {
		dash, dot = " — ", " · "
	}
	summary := fmt.Sprintf("azimuth doctor%s%d pass%s%d warn%s%d fail", dash, counts[Pass], dot, counts[Warn], dot, counts[Fail])
	if counts[Info] > 0 {
		summary += fmt.Sprintf("%s%d info", dot, counts[Info])
	}
	b.WriteString(o.bold(wrapText(summary, o.Width, 0, "  ")) + "\n")
	var meta []string
	if host != "" {
		meta = append(meta, "host "+host)
	}
	meta = append(meta, "azimuth "+AzimuthVersion)
	if r.Hermes != "" {
		meta = append(meta, "Hermes "+r.Hermes)
	} else {
		meta = append(meta, "Hermes unknown")
	}
	b.WriteString(wrapText(strings.Join(meta, dot), o.Width, 0, "") + "\n")

	groups := make([][]Check, len(sections)+1)
	for _, c := range r.Checks {
		i := sectionOf(c.Name)
		groups[i] = append(groups[i], c)
	}
	for i, checks := range groups {
		if len(checks) == 0 {
			continue
		}
		title, noun := "Other", "checks"
		if i < len(sections) {
			title, noun = sections[i].title, sections[i].noun
		}
		b.WriteString("\n" + o.bold(title) + "\n")
		passed := 0
		for _, c := range checks {
			if c.Status == Pass && !o.All {
				passed++
				continue
			}
			o.row(&b, c)
		}
		if passed > 0 {
			if passed == 1 {
				noun = singular[noun]
			}
			label := fmt.Sprintf("%d %s OK", passed, noun)
			if passed == len(checks) {
				label = fmt.Sprintf("all %d %s OK", passed, noun)
			}
			b.WriteString("  " + o.mark(Pass) + "  " + wrapText(label, o.Width, 8, "        ") + "\n")
		}
	}
	if !o.All && counts[Pass] > 0 {
		b.WriteString("\n" + wrapText("Run with --all to list every passing check, --json for machine output.", o.Width, 0, "") + "\n")
	}
	_, err := io.WriteString(w, b.String())
	return err
}

// row writes "  FAIL  check.id  detail" with the detail wrapped under itself, then the fix on its
// own indented "-> fix:" line.
func (o RenderOptions) row(b *strings.Builder, c Check) {
	head := "  " + o.mark(c.Status) + "  " + c.Name
	headCols := 2 + o.markCols() + 2 + utf8.RuneCountInString(c.Name)
	indent := strings.Repeat(" ", 8)
	if headCols+2+24 <= o.Width && headCols <= o.Width/2 {
		pad := strings.Repeat(" ", headCols+2)
		b.WriteString(head + "  " + wrapText(c.Detail, o.Width, headCols+2, pad) + "\n")
	} else {
		b.WriteString(head + "\n" + indent + wrapText(c.Detail, o.Width, len(indent), indent) + "\n")
	}
	if c.Hint != "" {
		arrow := "-> fix: "
		if o.Color {
			arrow = "→ fix: "
		}
		lead := indent + arrow
		b.WriteString(lead + o.dim(wrapText(c.Hint, o.Width, utf8.RuneCountInString(lead), indent+"        ")) + "\n")
	}
}

var statusIcon = map[Status]string{Fail: "✗", Warn: "!", Pass: "✓", Info: "i"}
var statusColor = map[Status]string{Fail: "31", Warn: "33", Pass: "32", Info: "36"}

// mark is the status label: the plain word without colour (grep-friendly), an icon plus the
// coloured word on a terminal. The word is always there.
func (o RenderOptions) mark(s Status) string {
	if !o.Color {
		return string(s)
	}
	return "\x1b[" + statusColor[s] + "m" + statusIcon[s] + " " + string(s) + "\x1b[0m"
}

func (o RenderOptions) markCols() int {
	if o.Color {
		return 6
	}
	return 4
}

func (o RenderOptions) bold(s string) string {
	if !o.Color {
		return s
	}
	return "\x1b[1m" + s + "\x1b[0m"
}

func (o RenderOptions) dim(s string) string {
	if !o.Color {
		return s
	}
	return "\x1b[2m" + s + "\x1b[0m"
}

// wrapText greedily wraps s so no line exceeds width columns. used is how many columns the first
// line already has; continuation lines start with indent. A word longer than the room left (a
// path, a URL) is hard-split rather than allowed to overflow.
func wrapText(s string, width, used int, indent string) string {
	var out strings.Builder
	col := used
	indentCols := utf8.RuneCountInString(indent)
	lineStart := true
	for _, word := range strings.Fields(s) {
		n := utf8.RuneCountInString(word)
		if !lineStart && col+1+n > width {
			out.WriteString("\n" + indent)
			col, lineStart = indentCols, true
		}
		if !lineStart {
			out.WriteString(" ")
			col++
		}
		for col+n > width && width-col > 0 {
			runes := []rune(word)
			cut := width - col
			out.WriteString(string(runes[:cut]) + "\n" + indent)
			word = string(runes[cut:])
			n = utf8.RuneCountInString(word)
			col = indentCols
		}
		out.WriteString(word)
		col += n
		lineStart = false
	}
	return out.String()
}
