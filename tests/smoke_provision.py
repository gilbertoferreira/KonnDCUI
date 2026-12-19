#!/usr/bin/env python3
"""Exercise provisioning through curses PTY, with fictitious disks only."""
import fcntl
import os
import pathlib
import pty
import select
import struct
import subprocess
import sys
import termios
import time

src = pathlib.Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
for kind, mode in (("pve", "directory"), ("pve", "lvmthin"), ("pbs", "directory")):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
    child = subprocess.Popen([sys.executable,str(src),"--demo",kind],stdin=slave,
                             stdout=slave,stderr=slave,env={**os.environ,"TERM":"xterm-256color"})
    os.close(slave)
    capture = bytearray()
    def drain(wait=.15):
        until=time.monotonic()+wait
        while time.monotonic()<until:
            if select.select([master],[],[],.05)[0]:
                try:
                    capture.extend(os.read(master,65536))
                except OSError:
                    return
    def send(s,wait=.2):
        os.write(master,s)
        drain(wait)
    try:
        drain(.6)
        send(b"\x1b[23~")
        send(b"demo\n")
        send(b"3")                        # Storage management
        send(b"7" if kind=="pve" else b"6") # Provision new disk
        send(b"2" if mode=="lvmthin" else b"1")
        send(b"1")                        # first fictitious disk
        send(b"\x15disk2\n")
        if mode=="directory":
            send(b"1")                    # ext4
        send(b"1")                        # register
        send(b"\n")                       # proceed from review
        send(b"ERASE /dev/sdb\n")
        send(b"\n")
        for _ in range(3):
            send(b"\x1b",1.1)
        send(b"q")
        child.wait(timeout=5)
        drain()
        for text in (b"PROVISION NEW DISK",b"/dev/sdb",b"CREATE",b"REVIEW",b"ERASE /dev/sdb",b"DEMO: would create"):
            assert text in capture,(kind,mode,text,capture[-1800:])
        assert child.returncode == 0 and b"Traceback" not in capture
        print(f"{kind.upper()} {mode}: authenticated selection/review/confirmation DEMO OK")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)
