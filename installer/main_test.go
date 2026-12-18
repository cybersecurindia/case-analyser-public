package main

import (
	"bytes"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestParseArgs(t *testing.T) {
	o, err := ParseArgs([]string{"/quiet", "/DIR=D:\\Tools\\Case Analyser\\", "--noupdate", "-noshortcuts", "/version=v0.1.0", "/nolaunch"})
	if err != nil {
		t.Fatal(err)
	}
	want := Options{Quiet: true, Dir: `D:\Tools\Case Analyser`, NoShortcuts: true, NoAutoUpdate: true, NoLaunch: true, Ref: "v0.1.0"}
	if !reflect.DeepEqual(o, want) {
		t.Fatalf("got %+v\nwant %+v", o, want)
	}
	if o, err = ParseArgs(nil); err != nil || !reflect.DeepEqual(o, Options{}) {
		t.Fatalf("no arguments: %+v %v", o, err)
	}
	if o, err = ParseArgs([]string{`/dir:"C:\X Y"`, "/version:bb9dc2be92b539fcefcc25c8e012eb9d5c794488"}); err != nil || o.Dir != `C:\X Y` || len(o.Ref) != 40 {
		t.Fatalf("colon form: %+v %v", o, err)
	}
	if o, err = ParseArgs([]string{"/?"}); err != nil || !o.Help {
		t.Fatalf("help: %+v %v", o, err)
	}
}

func TestParseArgsRejects(t *testing.T) {
	for _, bad := range [][]string{
		{"/bogus"}, {"install"}, {"/dir"}, {"/dir="}, {"/dir=relative\\path"}, {"/dir=C:\\"}, {"/quiet=yes"},
		{"/version=a b"}, {"/version=../x"}, {"/version=a..b"}, {"/version=x;calc"}, {"/version=$(calc)"}, {"/version=`calc`"},
		{"/dir=C:\\a\"b"}, {"/dir=C:\\a|b"}, {"/repo=http://github.com/a/b"}, {"/repo=https://evil.example/a/b"},
		{"/payload=x"},
	} {
		if _, err := ParseArgs(bad); err == nil {
			t.Errorf("%v: expected an error", bad)
		}
	}
}

func TestPowerShellArgsAndEnv(t *testing.T) {
	o := Options{Dir: `D:\CA`, Ref: "v1", NoAutoUpdate: true}
	got := o.PowerShellArgs("reader", `E:\payload`)
	want := []string{"-Edition", "reader", "-InstallDir", `D:\CA`, "-Ref", "v1", "-PayloadDir", `E:\payload`, "-NoAutoUpdate", "-Launch"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("got %v\nwant %v", got, want)
	}
	q := Options{Quiet: true}.PowerShellArgs("full", "")
	if !reflect.DeepEqual(q, []string{"-Edition", "full", "-Quiet"}) {
		t.Fatalf("quiet must not launch: %v", q)
	}
	env := strings.Join(o.Env("reader", `E:\payload`), "\n")
	for _, w := range []string{"CA_EDITION=reader", `CA_DIR=D:\CA`, "CA_REF=v1", `CA_PAYLOAD=E:\payload`, "CA_NO_AUTOUPDATE=1", "CA_QUIET=\n", "CA_LAUNCH=1"} {
		if !strings.Contains(env+"\n", w) {
			t.Errorf("env lacks %q:\n%s", w, env)
		}
	}
}

func TestClassifyAndSanitize(t *testing.T) {
	cases := []struct {
		line string
		kind LineKind
		pct  int
	}{
		{"[3/9  15%] Python runtime", KindStep, 15},
		{"[9/9 100%] Done", KindStep, 100},
		{"      OK  libraries installed", KindOK, -1},
		{"      !   could not download", KindWarn, -1},
		{"  SETUP STOPPED: no internet", KindError, -1},
		{"      downloading python", KindPlain, -1},
		{"OKAY not a status", KindPlain, -1},
	}
	for _, c := range cases {
		k, p := Classify(c.line)
		if k != c.kind || p != c.pct {
			t.Errorf("%q: got (%v,%d) want (%v,%d)", c.line, k, p, c.kind, c.pct)
		}
	}
	if s := Sanitize([]byte("a\tb\x1b[31m\r\x00\xe9 ")); s != "a    b[31m?" {
		t.Errorf("sanitize: %q", s)
	}
}

func TestLineSink(t *testing.T) {
	var log bytes.Buffer
	var shown []string
	s := NewLineSink(&log, func(l string, k LineKind, p int) { shown = append(shown, l) })
	s.now = func() time.Time { return time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC) }
	s.Write([]byte("[1/9   2%] Prep"))
	s.Write([]byte("aring\r\n      OK  fine\r\n  SETUP STOPPED: x\npart"))
	if len(shown) != 3 || shown[0] != "[1/9   2%] Preparing" {
		t.Fatalf("shown: %q", shown)
	}
	s.Flush()
	if len(shown) != 4 || shown[3] != "part" || s.Percent != 2 || s.LastErr != "SETUP STOPPED: x" {
		t.Fatalf("after flush: %q pct=%d err=%q", shown, s.Percent, s.LastErr)
	}
	if !strings.Contains(log.String(), "2026-01-02 03:04:05  [1/9   2%] Preparing\r\n") || strings.Count(log.String(), "\r\n") != 4 {
		t.Fatalf("log:\n%s", log.String())
	}
	if !s.Contains("setup stopped") || s.Contains("nothing like this") {
		t.Fatal("Contains")
	}
	big := bytes.Repeat([]byte("x"), 70*1024)
	s.Write(big) // no newline: must not grow without bound
	if len(s.buf) != 0 {
		t.Fatalf("buffer not flushed: %d", len(s.buf))
	}
}

func TestEmbeddedScript(t *testing.T) {
	dir, script, err := writeEmbedded()
	if dir != "" {
		defer os.RemoveAll(dir)
	}
	if err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(script)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Contains(b, []byte("param(")) || !bytes.Contains(b, []byte("Invoke-Setup")) {
		t.Fatal("install.ps1 content missing")
	}
	if bytes.Contains(bytes.ReplaceAll(b, []byte("\r\n"), nil), []byte("\n")) {
		t.Fatal("line ends must be CRLF")
	}
	for _, c := range b {
		if c > 126 {
			t.Fatal("install.ps1 must be ASCII only")
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "versions.json")); err != nil {
		t.Fatal(err)
	}
}

type recConsole struct{ lines []string }

func (r *recConsole) Print(l string, _ LineKind) { r.lines = append(r.lines, l) }
func (r *recConsole) Title(string)               {}

// End to end with a stand-in for powershell.exe: arguments, environment, streaming, log file, exit code.
func TestRunWithStubPowerShell(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("uses a shell script as stand-in for powershell.exe")
	}
	tmp := t.TempDir()
	stub := filepath.Join(tmp, "powershell.exe")
	body := "#!/bin/sh\necho \"ARGS $*\"\necho \"ENV $CA_EDITION|$CA_DIR|$CA_REF|$CA_NO_AUTOUPDATE\"\n" +
		"test -f \"$CA_SETUP_SCRIPT\" && test -f \"$CA_VERSIONS\" && echo '      OK  files there'\n" +
		"echo '[4/9  25%] Python libraries'\necho '  SETUP STOPPED: stub failure' 1>&2\n( sleep 30 ) &\nexit 7\n"
	if err := os.WriteFile(stub, []byte(body), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("CA_SETUP_POWERSHELL", stub)
	t.Setenv("SystemRoot", "")
	t.Setenv("windir", "")
	t.Setenv("PATH", "/usr/bin:/bin")
	t.Setenv("LOCALAPPDATA", tmp)
	con := &recConsole{}
	start := time.Now()
	code := run([]string{"/quiet", `/dir=D:\CA`, "/version=v9", "/noupdate"}, con, nil)
	if code != 7 {
		t.Fatalf("exit code %d, want 7\n%s", code, strings.Join(con.lines, "\n"))
	}
	if time.Since(start) > 20*time.Second {
		t.Fatal("waited for a background process holding the pipe")
	}
	out := strings.Join(con.lines, "\n")
	for _, w := range []string{"-ExecutionPolicy Bypass -File", `-Edition full -InstallDir D:\CA -Ref v9 -NoAutoUpdate -Quiet`,
		`ENV full|D:\CA|v9|1`, "OK  files there", "SETUP DID NOT FINISH (code 7)", "SETUP STOPPED: stub failure", "setup.log"} {
		if !strings.Contains(out, w) {
			t.Errorf("output lacks %q", w)
		}
	}
	logged, err := os.ReadFile(filepath.Join(tmp, "CaseAnalyser", "setup.log"))
	if err != nil || !bytes.Contains(logged, []byte("[4/9  25%] Python libraries")) || !bytes.Contains(logged, []byte("code 7")) {
		t.Fatalf("log file: %v\n%s", err, logged)
	}
}

func TestRunUsageError(t *testing.T) {
	con := &recConsole{}
	if code := run([]string{"/wrong"}, con, nil); code != exitUsage {
		t.Fatalf("code %d", code)
	}
	if !strings.Contains(strings.Join(con.lines, "\n"), "/noupdate") {
		t.Fatal("usage not shown")
	}
}
