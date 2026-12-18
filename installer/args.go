package main

import (
	"fmt"
	"regexp"
	"strings"
)

// Options are the installer switches. They are passed on to install.ps1 both as parameters
// (-File mode) and as CA_* environment variables (fallback mode, same as "irm | iex").
type Options struct {
	Quiet        bool
	Dir          string
	NoShortcuts  bool
	NoAutoUpdate bool
	NoLaunch     bool
	Ref          string // /version=<branch, tag or commit>
	Payload      string // /payload=<folder with pre-downloaded files>
	Repo         string // /repo=<https://github.com/owner/name> (testing)
	Help         bool
}

var (
	refRe  = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._/\-]{0,99}$`)
	repoRe = regexp.MustCompile(`^https://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$`)
	dirRe  = regexp.MustCompile(`^([A-Za-z]:\\|\\\\)[^<>"|?*\x00-\x1f]*$`)
)

// ParseArgs accepts /name, -name or --name, case-insensitive, with values as /name=value or /name:value.
func ParseArgs(args []string) (Options, error) {
	var o Options
	for _, raw := range args {
		a := strings.TrimSpace(raw)
		if a == "" {
			continue
		}
		body := ""
		switch {
		case strings.HasPrefix(a, "--"):
			body = a[2:]
		case strings.HasPrefix(a, "/"), strings.HasPrefix(a, "-"):
			body = a[1:]
		default:
			return o, fmt.Errorf("unknown argument %q", raw)
		}
		key, val, hasVal := body, "", false
		if i := strings.IndexAny(body, "=:"); i >= 0 {
			key, val, hasVal = body[:i], strings.Trim(strings.TrimSpace(body[i+1:]), `"`), true
		}
		key = strings.ToLower(key)
		flag := func(dst *bool) error {
			if hasVal {
				return fmt.Errorf("/%s does not take a value", key)
			}
			*dst = true
			return nil
		}
		value := func(dst *string, re *regexp.Regexp, what string) error {
			if !hasVal || val == "" {
				return fmt.Errorf("/%s needs a value: /%s=<%s>", key, key, what)
			}
			if re != nil && !re.MatchString(val) {
				return fmt.Errorf("/%s: %q is not a valid %s", key, val, what)
			}
			*dst = val
			return nil
		}
		var err error
		switch key {
		case "quiet", "q", "silent", "s":
			err = flag(&o.Quiet)
		case "noshortcuts":
			err = flag(&o.NoShortcuts)
		case "noupdate", "noautoupdate":
			err = flag(&o.NoAutoUpdate)
		case "nolaunch":
			err = flag(&o.NoLaunch)
		case "help", "h", "?":
			err = flag(&o.Help)
		case "dir":
			if err = value(&o.Dir, dirRe, "absolute folder path"); err == nil {
				if len(o.Dir) > 3 {
					o.Dir = strings.TrimRight(o.Dir, `\`)
				}
				if len(o.Dir) <= 3 {
					err = fmt.Errorf("/dir: choose a folder, not the root of a drive")
				}
			}
		case "version", "ref":
			if err = value(&o.Ref, refRe, "branch, tag or commit"); err == nil && strings.Contains(o.Ref, "..") {
				err = fmt.Errorf("/version: %q is not a valid branch, tag or commit", o.Ref)
			}
		case "payload":
			err = value(&o.Payload, dirRe, "absolute folder path")
		case "repo":
			err = value(&o.Repo, repoRe, "https://github.com/owner/name address")
		default:
			err = fmt.Errorf("unknown argument %q", raw)
		}
		if err != nil {
			return o, err
		}
	}
	return o, nil
}

// PowerShellArgs is the parameter list for "powershell.exe -File install.ps1 ...".
func (o Options) PowerShellArgs(edition, payload string) []string {
	a := []string{"-Edition", edition}
	if o.Dir != "" {
		a = append(a, "-InstallDir", o.Dir)
	}
	if o.Ref != "" {
		a = append(a, "-Ref", o.Ref)
	}
	if payload != "" {
		a = append(a, "-PayloadDir", payload)
	}
	if o.NoAutoUpdate {
		a = append(a, "-NoAutoUpdate")
	}
	if o.NoShortcuts {
		a = append(a, "-NoShortcuts")
	}
	if o.Quiet {
		a = append(a, "-Quiet")
	}
	if !o.Quiet && !o.NoLaunch {
		a = append(a, "-Launch")
	}
	return a
}

// Env is the same information as CA_* variables (read by install.ps1 when no parameter is given).
func (o Options) Env(edition, payload string) []string {
	b := func(v bool) string {
		if v {
			return "1"
		}
		return ""
	}
	e := []string{
		"CA_EDITION=" + edition,
		"CA_DIR=" + o.Dir,
		"CA_REF=" + o.Ref,
		"CA_PAYLOAD=" + payload,
		"CA_NO_AUTOUPDATE=" + b(o.NoAutoUpdate),
		"CA_NO_SHORTCUTS=" + b(o.NoShortcuts),
		"CA_QUIET=" + b(o.Quiet),
		"CA_LAUNCH=" + b(!o.Quiet && !o.NoLaunch),
	}
	if o.Repo != "" {
		e = append(e, "CA_REPO="+o.Repo)
	}
	return e
}

func Usage(exe, product string) string {
	return product + ` - setup

  ` + exe + ` [options]

  /quiet            no questions, no "press Enter" at the end, do not start the application
  /dir=<folder>     install folder (default C:\CaseAnalyser)
  /noshortcuts      no desktop shortcuts (Start-menu entries are still created)
  /noupdate         no automatic updates - the installed version stays fixed (recommended for demos)
  /version=<ref>    install exactly this branch, tag or commit and keep it (implies no automatic updates)
  /nolaunch         do not start the application when setup has finished
  /payload=<folder> use pre-downloaded files from this folder (default: "payload" next to this exe)
  /help             this text

  Log file: %LOCALAPPDATA%\CaseAnalyser\setup.log
`
}
