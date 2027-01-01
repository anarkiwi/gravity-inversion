"""C64 device model, machine oracle, bank maps and replay frames."""

from retrochipmap import machine

#: The C64's registers and what their reads answer, over both SID models and PAL or NTSC.
MODEL = machine("c64").spaces["memory"].devices
