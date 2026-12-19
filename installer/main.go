// Arcanix MIRA / Arcanix MIRA Examine setup bootstrapper.
//
// One small exe: it carries windows/install.ps1 and windows/versions.json, runs the script with Windows
// PowerShell, shows its progress in a console window, keeps a full log in
// %LOCALAPPDATA%\CaseAnalyser\setup.log and returns the script's exit code.
// The edition ("full" = Processor + Examiner, "reader" = free MIRA Examine) is baked in by build.sh.
package main

import (
	"embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

//go:embed embedded/install.ps1 embedded/versions.json
var embedded embed.FS

// set by build.sh:  -ldflags "-X main.edition=reader -X main.version=0.1.0+abc1234"
var (
	edition = "full"
	version = "dev"
)

const (
	exitOK        = 0
	exitUsage     = 2
	exitNoPS      = 3
	exitInternal  = 4
	waitDelay     = 5 * time.Second
	policyRetryOK = true
)

func productName() string {
	if edition == "reader" {
		return "Arcanix MIRA Examine (free reader)"
	}
	return "Arcanix MIRA"
}

func dataDir() string {
	base := os.Getenv("LOCALAPPDATA")
	if base == "" {
		base = os.TempDir()
	}
	return filepath.Join(base, "CaseAnalyser")
}

func findPowerShell() (string, error) {
	if p := os.Getenv("CA_SETUP_POWERSHELL"); p != "" { // tests only
		return p, nil
	}
	var cands []string
	for _, v := range []string{"SystemRoot", "windir"} {
		if r := os.Getenv(v); r != "" {
			// Sysnative first: a 32-bit parent would otherwise get the 32-bit PowerShell
			cands = append(cands, filepath.Join(r, "Sysnative", "WindowsPowerShell", "v1.0", "powershell.exe"),
				filepath.Join(r, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"))
		}
	}
	for _, c := range cands {
		if st, err := os.Stat(c); err == nil && !st.IsDir() {
			return c, nil
		}
	}
	if p, err := exec.LookPath("powershell.exe"); err == nil {
		return p, nil
	}
	return "", fmt.Errorf("Windows PowerShell (powershell.exe) was not found on this computer")
}

// writeEmbedded puts install.ps1 and versions.json into a fresh temp folder (CRLF line ends).
func writeEmbedded() (dir, script string, err error) {
	dir, err = os.MkdirTemp("", "CaseAnalyserSetup-")
	if err != nil {
		return "", "", err
	}
	for _, name := range []string{"install.ps1", "versions.json"} {
		b, e := embedded.ReadFile("embedded/" + name)
		if e != nil {
			return dir, "", e
		}
		s := strings.ReplaceAll(strings.ReplaceAll(string(b), "\r\n", "\n"), "\n", "\r\n")
		if e := os.WriteFile(filepath.Join(dir, name), []byte(s), 0o600); e != nil {
			return dir, "", e
		}
	}
	return dir, filepath.Join(dir, "install.ps1"), nil
}

func exeDir() string {
	p, err := os.Executable()
	if err != nil {
		return "."
	}
	if r, err := filepath.EvalSymlinks(p); err == nil {
		p = r
	}
	return filepath.Dir(p)
}

func payloadDir(o Options) string {
	if o.Payload != "" {
		return o.Payload
	}
	p := filepath.Join(exeDir(), "payload")
	if st, err := os.Stat(p); err == nil && st.IsDir() {
		return p
	}
	return ""
}

// runScript runs powershell.exe and streams everything it prints into sink. Returns the exit code.
func runScript(ps string, psArgs []string, env []string, sink *LineSink) (int, error) {
	cmd := exec.Command(ps, psArgs...)
	cmd.Env = append(os.Environ(), env...)
	cmd.Stdout = sink
	cmd.Stderr = sink
	cmd.Stdin = nil
	cmd.WaitDelay = waitDelay // a tool may leave a background process holding our pipe: do not wait for it
	if err := cmd.Start(); err != nil {
		return exitNoPS, err
	}
	err := cmd.Wait()
	sink.Flush()
	if cmd.ProcessState != nil {
		if c := cmd.ProcessState.ExitCode(); c >= 0 {
			if c == 0 && err != nil && err != exec.ErrWaitDelay {
				return exitInternal, err
			}
			return c, nil
		}
	}
	if err != nil {
		return exitInternal, err
	}
	return 0, nil
}

func fileModeArgs(script string, o Options, payload string) []string {
	a := []string{"-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script}
	return append(a, o.PowerShellArgs(edition, payload)...)
}

// commandModeArgs runs the script text without a script file, for computers where a policy forbids running
// .ps1 files. This is the same way "irm ... | iex" runs it; the options travel in CA_* variables.
func commandModeArgs() []string {
	c := "$ErrorActionPreference='Stop'; try { Invoke-Expression ([IO.File]::ReadAllText($env:CA_SETUP_SCRIPT)); exit 0 } " +
		"catch { Write-Host ('ERROR ' + $_.Exception.Message); exit 1 }"
	return []string{"-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", c}
}

func run(args []string, con Console, stdin io.Reader) int {
	exe := filepath.Base(os.Args[0])
	opt, err := ParseArgs(args)
	if err != nil {
		con.Print("ERROR "+err.Error(), KindError)
		con.Print("", KindPlain)
		con.Print(Usage(exe, productName()), KindPlain)
		pause(con, stdin, false)
		return exitUsage
	}
	if opt.Help {
		con.Print(Usage(exe, productName()), KindPlain)
		return exitOK
	}

	data := dataDir()
	_ = os.MkdirAll(data, 0o755)
	logPath := filepath.Join(data, "setup.log")
	logFile, lerr := os.OpenFile(logPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	var logW io.Writer
	if lerr == nil {
		defer logFile.Close()
		logW = logFile
	}
	title := productName() + " Setup"
	con.Title(title)
	sink := NewLineSink(logW, func(line string, kind LineKind, pct int) {
		con.Print(line, kind)
		if kind == KindStep {
			con.Title(fmt.Sprintf("%s - %d%%", title, pct))
		}
	})

	sink.Line("")
	sink.Line("==================================================================")
	sink.Line(fmt.Sprintf("  %s - Setup %s", productName(), version))
	sink.Line("==================================================================")
	sink.Line(fmt.Sprintf("  started %s   options: %s", time.Now().Format("2006-01-02 15:04:05"), strings.Join(args, " ")))
	sink.Line("  This window shows the progress. Setup downloads what it needs from the")
	sink.Line("  internet; the first installation takes about 5-15 minutes.")
	if lerr != nil {
		sink.Line("! could not open the log file " + logPath + ": " + lerr.Error())
	} else {
		sink.Line("  Log file: " + logPath)
	}

	finish := func(code int, problem string) int {
		sink.Line("")
		sink.Line("==================================================================")
		if code == 0 {
			sink.Line("OK  SETUP FINISHED SUCCESSFULLY")
			if edition == "reader" {
				sink.Line("  Open \"Arcanix MIRA Examine\" from the desktop or the Start menu.")
			} else {
				sink.Line("  Open \"Arcanix MIRA Process\" or \"Arcanix MIRA Examine\" from the desktop or the Start menu.")
			}
		} else {
			sink.Line(fmt.Sprintf("ERROR SETUP DID NOT FINISH (code %d)", code))
			if problem == "" {
				problem = sink.LastErr
			}
			if problem != "" {
				sink.Line("  " + problem)
			}
			sink.Line("  Nothing was removed. You can run this setup again to continue/repair.")
			sink.Line("  Please send this log file to support:")
		}
		sink.Line("  Log file: " + logPath)
		sink.Line("==================================================================")
		con.Title(title)
		pause(con, stdin, opt.Quiet)
		return code
	}

	if runtime.GOOS != "windows" && os.Getenv("CA_SETUP_POWERSHELL") == "" {
		return finish(exitNoPS, "This setup runs on Windows 10/11 only.")
	}
	ps, err := findPowerShell()
	if err != nil {
		return finish(exitNoPS, err.Error())
	}
	tmp, script, err := writeEmbedded()
	if tmp != "" {
		defer os.RemoveAll(tmp)
	}
	if err != nil {
		return finish(exitInternal, "Could not unpack the setup script: "+err.Error())
	}
	payload := payloadDir(opt)
	if payload != "" {
		sink.Line("  Offline files folder: " + payload)
	}
	env := append(opt.Env(edition, payload),
		"CA_SETUP_SCRIPT="+script,
		"CA_VERSIONS="+filepath.Join(tmp, "versions.json"),
		"CA_SETUP_VERSION="+version)

	code, err := runScript(ps, fileModeArgs(script, opt, payload), env, sink)
	if err != nil && code == exitNoPS {
		return finish(exitNoPS, "Could not start Windows PowerShell: "+err.Error())
	}
	if policyRetryOK && code != 0 && sink.Percent == 0 &&
		sink.Contains("running scripts is disabled", "PSSecurityException", "is not digitally signed", "UnauthorizedAccess") {
		sink.Line("! this computer does not allow script files - trying the direct method")
		code, err = runScript(ps, commandModeArgs(), env, sink)
	}
	if err != nil {
		sink.Line("! " + err.Error())
	}
	return finish(code, "")
}

func pause(con Console, stdin io.Reader, quiet bool) {
	if quiet || stdin == nil {
		return
	}
	con.Print("", KindPlain)
	con.Print("Press Enter to close this window...", KindPlain)
	buf := make([]byte, 1)
	for {
		n, err := stdin.Read(buf)
		if err != nil || (n == 1 && buf[0] == '\n') {
			return
		}
	}
}

func main() {
	os.Exit(run(os.Args[1:], newConsole(), os.Stdin))
}
