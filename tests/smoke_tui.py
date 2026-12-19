#!/usr/bin/env python3
import os, pty, subprocess, sys, fcntl, termios, struct, select, time
from pathlib import Path
path = Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
for kind in ("pve", "pbs"):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
    child = subprocess.Popen([sys.executable, str(path), "--demo", kind],
                             stdin=slave, stdout=slave, stderr=slave,
                             env={**os.environ, "TERM":"xterm-256color"})
    os.close(slave)
    capture = bytearray()
    def drain(seconds=0.35):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if select.select([master], [], [], 0.08)[0]:
                try:
                    capture.extend(os.read(master, 65536))
                except OSError:
                    break
    def send(key, wait=.32):
        os.write(master, key)
        drain(wait)
    # xterm cursor mode: CSI keys also accepted by most curses; use SS3 arrows.
    ESC=b"\x1b"
    DOWN=b"\x1bOB"
    UP=b"\x1bOA"
    ENTER=b"\n"
    try:
        drain(.8)
        for key in (b"\x1bOP",b"\x1bOQ",b"\x1bOR",b"\x1bOS",b"\x1b[15~",b"l",b"\x1bOP"):
            send(key)
        # Root config -> network -> edit hostname -> still in network submenu.
        send(b"\x1b[23~")
        send(b"demo\n")
        send(ENTER)
        send(ENTER)
        send(b"\x15lab-new\n")
        send(b"SAVE\n")
        send(ENTER)
        # Back to root, choose Services & SSH using arrow, test enable then back.
        send(ESC,1.2)
        send(DOWN)
        send(ENTER)
        send(DOWN)
        send(ENTER)
        send(b"ENABLE\n")
        send(ENTER)
        send(ESC,1.2)
        # Navigate Storage, open configured list, then back.
        send(DOWN)
        send(ENTER)
        send(ENTER)
        send(ESC,1.2)
        send(ESC,1.2)
        # Navigate diagnostics management test, back.
        send(DOWN)
        send(ENTER)
        send(ENTER)
        send(ESC,1.2)
        send(ESC,1.2)
        # Navigate logs; open journal, scroll, exit to submenu, lock.
        send(DOWN)
        send(ENTER)
        send(ENTER)
        send(DOWN)
        send(ESC,1.2)
        send(ESC,1.2)
        send(ESC,1.2)
        # F12 demands a new password and simulates reboot.
        send(b"\x1b[24~")
        send(b"demo\n")
        send(b"2")
        send(b"REBOOT\n")
        send(ENTER)
        send(b"q")
        child.wait(timeout=5)
        drain()
        assert child.returncode == 0, (kind, child.returncode, capture[-500:])
        for req in (b"F1 Home", b"F2 Network", b"F3 Services", b"F4 Storage", b"F5 Workloads",
                    b"ROOT LOGIN", b"Would stage hostname", b"SERVICES & SSH",
                    b"STORAGE CONFIGURATION", b"MANAGEMENT NETWORK TEST", b"SYSTEM JOURNAL",
                    b"Would request reboot"):
            assert req in capture,(kind,req,capture[-1200:])
        assert b"Traceback" not in capture,kind
        print(f"{kind.upper()} 80x24: sequential F keys, nested menus, diagnostics/logs, simulated SSH & power OK")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)
