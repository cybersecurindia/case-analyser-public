//go:build windows

package main

import (
	"os"
	"syscall"
	"unsafe"
)

var (
	kernel32                    = syscall.NewLazyDLL("kernel32.dll")
	procSetConsoleTitleW        = kernel32.NewProc("SetConsoleTitleW")
	procSetConsoleTextAttribute = kernel32.NewProc("SetConsoleTextAttribute")
	procGetConsoleScreenBufInfo = kernel32.NewProc("GetConsoleScreenBufferInfo")
)

type winConsole struct {
	h      syscall.Handle
	colour bool
	normal uint16
}

// CONSOLE_SCREEN_BUFFER_INFO
type consoleInfo struct {
	sizeX, sizeY     int16
	cursorX, cursorY int16
	attributes       uint16
	window           [4]int16
	maxX, maxY       int16
}

func newConsole() Console {
	c := &winConsole{h: syscall.Handle(os.Stdout.Fd()), normal: 7}
	var info consoleInfo
	// fails when stdout is a file or a pipe: then no colours are used
	if r, _, _ := procGetConsoleScreenBufInfo.Call(uintptr(c.h), uintptr(unsafe.Pointer(&info))); r != 0 {
		c.colour = true
		c.normal = info.attributes
	}
	return c
}

func (c *winConsole) Print(line string, kind LineKind) {
	attr := c.normal
	switch kind {
	case KindStep:
		attr = 11 // bright cyan
	case KindOK:
		attr = 10 // bright green
	case KindWarn:
		attr = 14 // bright yellow
	case KindError:
		attr = 12 // bright red
	}
	if c.colour && attr != c.normal {
		procSetConsoleTextAttribute.Call(uintptr(c.h), uintptr(attr))
	}
	os.Stdout.WriteString(line + "\r\n")
	if c.colour && attr != c.normal {
		procSetConsoleTextAttribute.Call(uintptr(c.h), uintptr(c.normal))
	}
}

func (c *winConsole) Title(text string) {
	if !c.colour {
		return
	}
	if p, err := syscall.UTF16PtrFromString(text); err == nil {
		procSetConsoleTitleW.Call(uintptr(unsafe.Pointer(p)))
	}
}
