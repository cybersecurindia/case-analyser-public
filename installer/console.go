package main

// Console is the progress window: coloured lines and a window title.
type Console interface {
	Print(line string, kind LineKind)
	Title(text string)
}
