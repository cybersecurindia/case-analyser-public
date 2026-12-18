package main

import (
	"bytes"
	"io"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

// LineKind drives the console colour of one output line.
type LineKind int

const (
	KindPlain LineKind = iota
	KindStep
	KindOK
	KindWarn
	KindError
)

var stepRe = regexp.MustCompile(`^\s*\[(\d+)/(\d+)\s+(\d+)%\]`)

// Classify recognises the line formats printed by install.ps1.
func Classify(line string) (LineKind, int) {
	if m := stepRe.FindStringSubmatch(line); m != nil {
		p, _ := strconv.Atoi(m[3])
		if p > 100 {
			p = 100
		}
		return KindStep, p
	}
	t := strings.TrimSpace(line)
	switch {
	case strings.HasPrefix(t, "SETUP STOPPED"), strings.HasPrefix(t, "ERROR"), strings.HasPrefix(t, "Full log:"):
		return KindError, -1
	case strings.HasPrefix(t, "OK "), t == "OK":
		return KindOK, -1
	case strings.HasPrefix(t, "! "):
		return KindWarn, -1
	}
	return KindPlain, -1
}

// Sanitize makes one line safe for the console and the log: no control characters, no CR.
func Sanitize(b []byte) string {
	var sb strings.Builder
	for _, c := range b {
		switch {
		case c == '\t':
			sb.WriteString("    ")
		case c < 0x20 || c == 0x7f:
		case c >= 0x80:
			sb.WriteByte('?') // console code page text from tools; the script itself is ASCII-only
		default:
			sb.WriteByte(c)
		}
	}
	return strings.TrimRight(sb.String(), " ")
}

// LineSink splits a byte stream into lines, writes every line (time-stamped) to the log and hands it to show().
// It is safe for concurrent writers; partial last lines are emitted by Flush.
type LineSink struct {
	mu       sync.Mutex
	buf      []byte
	log      io.Writer
	show     func(line string, kind LineKind, percent int)
	now      func() time.Time
	Lines    int
	Percent  int
	LastErr  string
	captured []string
}

func NewLineSink(log io.Writer, show func(string, LineKind, int)) *LineSink {
	return &LineSink{log: log, show: show, now: time.Now}
}

func (s *LineSink) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.buf = append(s.buf, p...)
	for {
		i := bytes.IndexByte(s.buf, '\n')
		if i < 0 {
			break
		}
		s.emit(s.buf[:i])
		s.buf = s.buf[i+1:]
	}
	if len(s.buf) > 64*1024 { // a tool printing megabytes without a newline
		s.emit(s.buf)
		s.buf = s.buf[:0]
	}
	return len(p), nil
}

func (s *LineSink) Flush() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.buf) > 0 {
		s.emit(s.buf)
		s.buf = s.buf[:0]
	}
}

// Line writes one line produced by the installer itself.
func (s *LineSink) Line(text string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.emit([]byte(text))
}

// Contains reports whether any line seen so far contains one of the given fragments (case-insensitive).
func (s *LineSink) Contains(fragments ...string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, l := range s.captured {
		ll := strings.ToLower(l)
		for _, f := range fragments {
			if strings.Contains(ll, strings.ToLower(f)) {
				return true
			}
		}
	}
	return false
}

func (s *LineSink) emit(raw []byte) {
	line := Sanitize(raw)
	kind, pct := Classify(line)
	if pct >= 0 {
		s.Percent = pct
	}
	if kind == KindError && strings.Contains(line, "SETUP STOPPED") {
		s.LastErr = strings.TrimSpace(line)
	}
	s.Lines++
	if len(s.captured) < 400 {
		s.captured = append(s.captured, line)
	}
	if s.log != nil {
		_, _ = io.WriteString(s.log, s.now().Format("2006-01-02 15:04:05")+"  "+line+"\r\n")
	}
	if s.show != nil {
		s.show(line, kind, s.Percent)
	}
}
