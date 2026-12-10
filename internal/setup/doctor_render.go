package setup

import (
	"fmt"
	"io"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// AzimuthVersion is shown in the doctor header; main sets it from its release version.
var AzimuthVersion = "dev"

// RenderOptions controls the human view of a Report.
type RenderOptions struct {
	Quiet   bool          // only WARN and FAIL rows
	IDs     bool          // show each check id (dim, right side)
	Color   bool          // ANSI colour; a TTY with NO_COLOR unset
	UTF8    bool          // icons and box drawing; a UTF-8 locale and TERM != dumb
	Width   int           // wrap at this many columns; <= 0 means 100
	Elapsed time.Duration // run time for the footer; 0 omits it
}

type section struct {
	title string
	match func(name string) bool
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
	{"Environment", prefixed("env.")},
	{"Tools", prefixed("tool.")},
	{"Hermes", prefixed("hermes.", "profile.")},
	{"Redis / RPC / Wallet", prefixed("redis", "rpc.", "wallet.")},
	{"AI route", prefixed("ai.")},
	{"systemd units", prefixed("unit.", "linger")},
	{"Host resources", prefixed("host", "memory", "disk")},
	{"Binaries", prefixed("binary.")},
}

func sectionOf(name string) int {
	for i, s := range sections {
		if s.match(name) {
			return i
		}
	}
	return len(sections)
}

// fixedLabels are short human names for check ids; prefix rules in label() cover the rest.
var fixedLabels = map[string]string{
	"host": "host", "memory": "memory", "disk": "disk", "linger": "linger", "redis": "Redis", "rpc": "RPC",
	"env.file": "env file", "env.permissions": "permissions", "env.syntax": "syntax", "env.schema": "schema",
	"env.dry_run": "DRY_RUN", "env.effective": "effective env", "env.dropin": "drop-in",
	"hermes.version": "Hermes", "hermes.runtime": "Hermes runtime", "hermes.scripts.drift": "profile scripts",
	"hermes.webhook.drift": "webhook prompt", "hermes.webhook.pin": "webhook pin", "profile.skill": "skill symlink",
	"wallet.balance": "wallet balance", "ai.probe": "AI probe", "tool.hermes": "hermes",
}

func label(id string) string {
	if l, ok := fixedLabels[id]; ok {
		return l
	}
	if n, ok := strings.CutPrefix(id, "rpc."); ok {
		return "RPC #" + n
	}
	for _, p := range []string{"env.", "tool.", "unit.", "binary.", "hermes.", "ai."} {
		if rest, ok := strings.CutPrefix(id, p); ok {
			return rest
		}
	}
	return id
}

type glyphs struct {
	icon                map[Status]string
	iconCols            int // widest icon, so labels and values align across statuses
	section, arrow, dot string
}

var utf8Glyphs = glyphs{icon: map[Status]string{Pass: "✓", Warn: "⚠", Fail: "✗", Info: "ℹ"}, iconCols: 1, section: "◆", arrow: "→", dot: " · "}
var asciiGlyphs = glyphs{icon: map[Status]string{Pass: "[ok]", Warn: "[warn]", Fail: "[FAIL]", Info: "[info]"}, iconCols: 6, section: "*", arrow: "->", dot: " | "}

var statusColor = map[Status]string{Fail: "31", Warn: "33", Pass: "32", Info: "34"}

type painter struct{ on bool }

func (p painter) c(code, s string) string {
	if !p.on || s == "" {
		return s
	}
	return "\x1b[" + code + "m" + s + "\x1b[0m"
}
func (p painter) status(st Status, s string) string { return p.c(statusColor[st], s) }
func (p painter) bold(s string) string              { return p.c("1", s) }
func (p painter) dim(s string) string               { return p.c("2", s) }

// cols is the display width of plain text: one column per rune, two for pictographs.
func cols(s string) int {
	n := 0
	for _, r := range s {
		if r >= 0x1F300 {
			n += 2
		} else {
			n++
		}
	}
	return n
}

func plural(n int, one, many string) string {
	if n == 1 {
		return "1 " + one
	}
	return strconv.Itoa(n) + " " + many
}

// WriteHuman renders the report like a status screen: a header with the verdict, one short line
// per check grouped into sections with a tally, "→" sub-lines for anything that needs attention,
// and a footer with the counts and the run time. Check ids stay in --plain and --json; --ids
// shows them here too.
func (r Report) WriteHuman(w io.Writer, o RenderOptions) error {
	if o.Width <= 0 {
		o.Width = 100
	}
	if o.Width < 40 {
		o.Width = 40
	}
	cw := min(o.Width, 80) // content width: alignment target, never wider than the terminal
	g := asciiGlyphs
	if o.UTF8 {
		g = utf8Glyphs
	}
	p := painter{o.Color}
	var b strings.Builder

	counts := map[Status]int{}
	host := ""
	for _, c := range r.Checks {
		counts[c.Status]++
		if c.Name == "host" {
			host = c.Detail
		}
	}
	verdictStatus, verdict := Pass, "healthy"
	if counts[Fail] > 0 {
		verdictStatus, verdict = Fail, plural(counts[Fail], "failure", "failures")
		if counts[Warn] > 0 {
			verdict += ", " + plural(counts[Warn], "warning", "warnings")
		}
	} else if counts[Warn] > 0 {
		verdictStatus, verdict = Warn, plural(counts[Warn], "warning", "warnings")
	}
	badge := g.icon[verdictStatus] + " " + verdict
	meta := []string{"azimuth " + AzimuthVersion}
	if r.Hermes != "" {
		meta = append(meta, "Hermes "+r.Hermes)
	} else {
		meta = append(meta, "Hermes unknown")
	}
	if host != "" {
		meta = append(meta, host)
	}
	if r.Profile != "" {
		meta = append(meta, "profile "+r.Profile)
	} else {
		meta = append(meta, "no profile")
	}
	writeHeader(&b, o, g, p, cw, strings.Join(meta, g.dot), badge, verdictStatus)

	groups := make([][]Check, len(sections)+1)
	for _, c := range r.Checks {
		i := sectionOf(c.Name)
		groups[i] = append(groups[i], c)
	}
	shown := 0
	for i, checks := range groups {
		var rows []Check
		tally := map[Status]int{}
		for _, c := range checks {
			tally[c.Status]++
			if !o.Quiet || c.Status == Warn || c.Status == Fail {
				rows = append(rows, c)
			}
		}
		if len(rows) == 0 {
			continue
		}
		shown += len(rows)
		title := "Other"
		if i < len(sections) {
			title = sections[i].title
		}
		writeSectionHeader(&b, g, p, cw, title, tally)
		// Values align on the longest label that has one, capped so one long unit name cannot
		// push every value to the right edge.
		labelWidth := 0
		for _, c := range rows {
			if r.Values[c.Name] != "" {
				labelWidth = max(labelWidth, min(cols(label(c.Name)), 32))
			}
		}
		for _, c := range rows {
			r.writeRow(&b, o, g, p, cw, labelWidth, c)
		}
	}
	if shown == 0 {
		b.WriteString("\n  " + p.status(Pass, g.icon[Pass]) + " nothing to report\n")
	}

	foot := []string{plural(counts[Pass], "passed", "passed"), plural(counts[Warn], "warning", "warnings"),
		plural(counts[Fail], "failure", "failures")}
	if counts[Info] > 0 {
		foot = append(foot, plural(counts[Info], "info", "info"))
	}
	if o.Elapsed > 0 {
		foot = append(foot, fmt.Sprintf("%.1fs", o.Elapsed.Seconds()))
	}
	b.WriteString("\n" + p.dim(wrapText(strings.Join(foot, g.dot), o.Width, 0, "")) + "\n")
	_, err := io.WriteString(w, b.String())
	return err
}

func writeHeader(b *strings.Builder, o RenderOptions, g glyphs, p painter, cw int, status, badge string, verdict Status) {
	if !o.UTF8 {
		b.WriteString(p.bold("azimuth doctor") + "  " + p.status(verdict, badge) + "\n")
		b.WriteString(wrapText(status, cw, 0, "  ") + "\n")
		b.WriteString(strings.Repeat("=", cw) + "\n")
		return
	}
	inner := cw - 4 // "│ " + text + " │"
	center := func(s string) string {
		gap := max(inner-cols(s), 0)
		return strings.Repeat(" ", gap/2) + s + strings.Repeat(" ", gap-gap/2)
	}
	boxLine := func(plain, painted string) {
		pad := max(inner-cols(plain), 0)
		b.WriteString("│ " + painted + strings.Repeat(" ", pad) + " │\n")
	}
	b.WriteString("┌" + strings.Repeat("─", cw-2) + "┐\n")
	title := center("🩺 azimuth doctor")
	boxLine(title, p.bold(title))
	for _, line := range strings.Split(wrapText(status, inner, 0, ""), "\n") {
		c := center(line)
		boxLine(c, c)
	}
	c := center(badge)
	boxLine(c, strings.Replace(c, badge, p.bold(p.status(verdict, badge)), 1))
	b.WriteString("└" + strings.Repeat("─", cw-2) + "┘\n")
}

func writeSectionHeader(b *strings.Builder, g glyphs, p painter, cw int, title string, tally map[Status]int) {
	var plain, painted []string
	for _, st := range []Status{Pass, Warn, Fail, Info} {
		if tally[st] == 0 {
			continue
		}
		s := strconv.Itoa(tally[st]) + " " + g.icon[st]
		plain = append(plain, s)
		painted = append(painted, p.status(st, s))
	}
	head := g.section + " " + title
	gap := max(cw-cols(head)-cols(strings.Join(plain, " ")), 2)
	b.WriteString("\n" + p.bold(head) + strings.Repeat(" ", gap) + strings.Join(painted, " ") + "\n")
}

// writeRow is "  ✓ label  value", the label padded within its section, then "→" sub-lines for
// anything not passing: the detail and the fix. A passing check's value is its useful fact.
func (r Report) writeRow(b *strings.Builder, o RenderOptions, g glyphs, p painter, cw, labelWidth int, c Check) {
	icon := g.icon[c.Status]
	iconPad := strings.Repeat(" ", max(g.iconCols-cols(icon), 0))
	lbl := label(c.Name)
	lead := "  " + icon + iconPad + " "
	out := "  " + p.status(c.Status, icon) + iconPad + " " + lbl
	used := cols(lead) + cols(lbl)
	if value := r.Values[c.Name]; value != "" {
		pad := max(labelWidth-cols(lbl), 0) + 2
		valueCol := used + pad
		wrapped := wrapText(value, o.Width, valueCol, strings.Repeat(" ", valueCol))
		out += strings.Repeat(" ", pad) + wrapped
		if i := strings.LastIndex(wrapped, "\n"); i >= 0 {
			used = cols(wrapped[i+1:])
		} else {
			used = valueCol + cols(wrapped)
		}
	}
	if o.IDs {
		gap := cw - used - cols(c.Name)
		if gap < 2 || used+2+cols(c.Name) > o.Width {
			out += "\n" + strings.Repeat(" ", cols(lead)) + p.dim(c.Name)
		} else {
			out += strings.Repeat(" ", gap) + p.dim(c.Name)
		}
	}
	b.WriteString(out + "\n")
	if c.Status == Pass {
		return
	}
	sub := strings.Repeat(" ", cols(lead))
	arrow := g.arrow + " "
	indent := sub + strings.Repeat(" ", cols(arrow))
	if c.Detail != "" {
		text := wrapText(c.Detail, o.Width, cols(indent), indent)
		if c.Status == Info {
			text = p.dim(text)
		}
		b.WriteString(sub + p.dim(arrow) + text + "\n")
	}
	if c.Hint != "" {
		const fix = "fix: "
		b.WriteString(sub + p.dim(arrow) + p.status(c.Status, fix) + wrapText(c.Hint, o.Width, cols(indent)+len(fix), indent+"     ") + "\n")
	}
}

// latency is a short duration: "<1ms", "2ms", "1.4s".
func latency(d time.Duration) string {
	switch {
	case d < time.Millisecond:
		return "<1ms"
	case d < time.Second:
		return strconv.FormatInt(d.Milliseconds(), 10) + "ms"
	}
	return fmt.Sprintf("%.1fs", d.Seconds())
}

// humanBytes is a short decimal size: "81 GB", "4.2 GB", "512 MB".
func humanBytes(n uint64) string {
	units := []string{"B", "KB", "MB", "GB", "TB"}
	v := float64(n)
	i := 0
	for v >= 1000 && i < len(units)-1 {
		v /= 1000
		i++
	}
	if v < 10 && i > 0 {
		return fmt.Sprintf("%.1f %s", v, units[i])
	}
	return fmt.Sprintf("%.0f %s", v, units[i])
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
