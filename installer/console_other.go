//go:build !windows

package main

import "os"

type plainConsole struct{}

func newConsole() Console { return plainConsole{} }

func (plainConsole) Print(line string, _ LineKind) { os.Stdout.WriteString(line + "\n") }
func (plainConsole) Title(string)                  {}
