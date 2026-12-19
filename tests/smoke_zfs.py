#!/usr/bin/env python3
"""Exercise ZFS provisioning via curses PTY, with fictitious disks only."""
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

src=pathlib.Path(__file__).resolve().parents[1]/"src"/"konndcui.py"
for kind,layout in (("pve","RAID 10"),("pbs","RAIDZ2")):
    master,slave=pty.openpty()
    fcntl.ioctl(slave,termios.TIOCSWINSZ,struct.pack("HHHH",40,120,0,0))
    child=subprocess.Popen([sys.executable,str(src),"--demo",kind],stdin=slave,
                           stdout=slave,stderr=slave,env={**os.environ,"TERM":"xterm-256color"})
    os.close(slave)
    capture=bytearray()
    def drain(wait=.20):
        until=time.monotonic()+wait
        while time.monotonic()<until:
            if select.select([master],[],[],.05)[0]:
                try:
                    capture.extend(os.read(master,65536))
                except OSError:
                    return
    def send(s,wait=.25):
        os.write(master,s)
        drain(wait)
    try:
        drain(.7)
        send(b"\x1b[23~")                       # F11
        send(b"demo\n")
        send(b"3")                              # storage management
        send(b"7" if kind=="pve" else b"6")      # provision new disk
        send(b"3" if kind=="pve" else b"2")      # Create ZFS pool
        send(b"2" if kind=="pve" else b"4")      # RAID10 / RAIDZ2
        # Four disks, deliberately choose out of order. Test deselection.
        send(b"4")
        send(b"2")
        send(b"3")
        send(b"3")
        send(b"5")
        send(b"3")
        send(b"1")                              # continue
        send(b"\x15POOL01\n")
        send(b"1")                              # lz4
        send(b"1")                              # ashift 12
        send(b"1")                              # register
        send(b"\n")                             # confirm review
        send(b"ERASE POOL01\n")
        send(b"\n")
        for _ in range(3):
            send(b"\x1b",1.1)
        send(b"q")
        child.wait(timeout=5)
        drain()
        markers=(b"CREATE ZFS POOL",layout.encode(),b"REVIEW",b"POOL01",b"ERASE POOL01",b"DEMO: would create ZFS pool")
        for marker in markers:
            assert marker in capture,(kind,marker,capture[-2200:])
        if kind=="pve":
            assert b"Mirror pairs:" in capture
        assert child.returncode==0 and b"Traceback" not in capture
        print(f"{kind.upper()} {layout}: authenticated multi-disk selection/review/confirmation DEMO OK")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        os.close(master)
