package node

import (
	"regexp"
	"strings"
)

// Redactor removes secrets from log lines: the configured auth key itself,
// anything shaped like a Tailscale or Headscale key, private keys, and the
// one-time code of a login URL (whoever opens it first may attach the node
// to *their* tailnet, so it is a secret too).
type Redactor struct {
	literal []string
}

var secretPatterns = []struct {
	re   *regexp.Regexp
	repl string
}{
	{regexp.MustCompile(`tskey-[A-Za-z0-9_-]+`), "tskey-<redacted>"},
	{regexp.MustCompile(`hskey-[A-Za-z0-9_-]+`), "hskey-<redacted>"},
	{regexp.MustCompile(`(privkey|nlpriv|discopriv):[0-9a-fA-F]+`), "$1:<redacted>"},
	{regexp.MustCompile(`(/a/)[A-Za-z0-9]+`), "${1}<redacted>"},
	{regexp.MustCompile(`(/register/)[A-Za-z0-9_-]+`), "${1}<redacted>"},
	{regexp.MustCompile(`\b[0-9a-f]{48}\b`), "<redacted-key>"}, // legacy Headscale pre-auth keys
	{regexp.MustCompile(`(?i)(auth_?key["=: ]+)[^\s",}]+`), "${1}<redacted>"},
}

// NewRedactor knows the given literal secrets in addition to the patterns.
func NewRedactor(secrets ...string) *Redactor {
	r := &Redactor{}
	for _, s := range secrets {
		if len(s) >= 8 {
			r.literal = append(r.literal, s)
		}
	}
	return r
}

// Redact returns line without secrets.
func (r *Redactor) Redact(line string) string {
	for _, s := range r.literal {
		line = strings.ReplaceAll(line, s, "<redacted>")
	}
	for _, p := range secretPatterns {
		line = p.re.ReplaceAllString(line, p.repl)
	}
	return line
}
