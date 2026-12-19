#!/usr/bin/python3
"""KonnDCUI - local console for Proxmox hosts."""
import argparse
import concurrent.futures
import curses
import datetime as dt
import glob
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import unicodedata

VERSION = "0.5.1"
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
ENV = {"PATH": PATH, "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "HOME": "/root"}
INTERVAL = 30
PVE_SERVICES = ("pve-cluster", "pvedaemon", "pveproxy", "pvestatd", "corosync", "pve-ha-lrm")
PBS_SERVICES = ("proxmox-backup", "proxmox-backup-proxy")
PAGES = ("Overview", "Network", "Services", "Storage", "Workloads")
KEYS = (curses.KEY_F1, curses.KEY_F2, curses.KEY_F3, curses.KEY_F4, curses.KEY_F5)
TABS = ("F1 Home", "F2 Network", "F3 Services", "F4 Storage", "F5 Workloads")


def clean(value):
    # Never let host names, paths or command output inject terminal sequences.
    return "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in str(value))


def read(path, default=""):
    try:
        return Path(path).read_text(errors="replace").strip()
    except OSError:
        return default


def command(*args, timeout=4):
    """Collectors pass fixed read-only command lines; privileged menus use explicit fixed actions."""
    exe = shutil.which(args[0], path=PATH)
    if not exe:
        return None, "not installed"
    try:
        p = subprocess.run([exe, *args[1:]], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, errors="replace", env=ENV, cwd="/",
                           timeout=timeout, check=False)
        if p.returncode:
            err = (p.stderr or p.stdout).strip().splitlines()
            return None, clean(err[0])[:160] if err else f"exit {p.returncode}"
        return p.stdout.strip(), None
    except subprocess.TimeoutExpired:
        return None, "command timed out"
    except OSError as exc:
        return None, clean(exc)[:160]


def jcommand(*args, timeout=4):
    out, err = command(*args, timeout=timeout)
    if err:
        return None, err
    try:
        return json.loads(out), None
    except (TypeError, ValueError):
        return None, "unexpected JSON output"


def product():
    pve = bool(shutil.which("pveversion", path=PATH))
    pbs = bool(shutil.which("proxmox-backup-manager", path=PATH))
    if pve and pbs:
        return "PVE+PBS"
    return "PVE" if pve else "PBS" if pbs else "Linux"


def human_bytes(n):
    try:
        v = float(n)
        for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
            if abs(v) < 1024 or unit == "PiB":
                return f"{v:.1f} {unit}"
            v /= 1024
    except (ValueError, TypeError):
        return "unknown"


def row(label, value, state="normal"):
    return [str(label), str(value), state]


def unavailable(label, err):
    return row(label, f"Unavailable: {err or 'unknown'}", "warn")


def section(rows, **extra):
    return {"rows": rows, "at": time.time(), **extra}


def fmt_uptime(value):
    seconds = int(float(value))
    days, seconds = divmod(seconds, 86400)
    hours, seconds = divmod(seconds, 3600)
    minutes = seconds // 60
    return f"{days}d {hours:02}h {minutes:02}m"


def host_info(kind):
    rows = []
    if "PVE" in kind:
        out, err = command("pveversion")
        rows.append(row("PVE version", out) if out else unavailable("PVE version", err))
    if "PBS" in kind:
        out, err = command("dpkg-query", "-W", "-f=${Version}", "proxmox-backup-server")
        rows.append(row("PBS version", out) if out else unavailable("PBS version", err))
    rows += [row("Kernel", os.uname().release)]
    try:
        rows.append(row("Uptime", fmt_uptime(read("/proc/uptime").split()[0])))
    except (ValueError, IndexError):
        rows.append(unavailable("Uptime", "unreadable"))
    cpu = next((line.split(":", 1)[1].strip() for line in read("/proc/cpuinfo").splitlines()
                if line.startswith("model name") and ":" in line), os.uname().machine)
    rows.append(row("CPU", f"{os.cpu_count() or '?'} logical CPUs | {cpu}"))
    rows.append(row("Load average (1/5/15)", " / ".join(f"{x:.2f}" for x in os.getloadavg())))
    mem = {}
    for line in read("/proc/meminfo").splitlines():
        try:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0]) * 1024
        except (ValueError, IndexError):
            pass
    if mem.get("MemTotal") and "MemAvailable" in mem:
        total, available = mem["MemTotal"], mem["MemAvailable"]
        used = max(0, total - available)
        pct = 100 * used / total
        rows.append(row("RAM used (estimated)", f"{human_bytes(used)} / {human_bytes(total)} ({pct:.0f}%)",
                        "warn" if pct >= 90 else "normal"))
    else:
        rows.append(unavailable("RAM", "unreadable"))
    if mem.get("SwapTotal"):
        rows.append(row("Swap used", f"{human_bytes(mem['SwapTotal'] - mem.get('SwapFree', 0))} / {human_bytes(mem['SwapTotal'])}"))
    try:
        s = os.statvfs("/")
        used = (s.f_blocks - s.f_bfree) * s.f_frsize
        total = s.f_blocks * s.f_frsize
        pct = 100 * used / total if total else 0
        rows.append(row("Root filesystem", f"{human_bytes(used)} / {human_bytes(total)} ({pct:.0f}%)",
                        "warn" if pct >= 90 else "normal"))
    except OSError:
        rows.append(unavailable("Root filesystem", "stat failed"))
    temperatures = []
    for p in glob.glob("/sys/class/hwmon/hwmon*/temp*_input"):
        if read(Path(p).parent / "name") not in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            continue
        try:
            val = int(read(p)) / 1000
            if -30 <= val <= 130:
                temperatures.append(val)
        except ValueError:
            pass
    rows.append(row("CPU temp (highest sensor)", f"{max(temperatures):.1f} C") if temperatures else
                row("CPU temp", "No supported CPU sensor exposed", "muted"))
    return section(rows)


def network_info(kind):
    addresses, ae = jcommand("ip", "-j", "address", "show")
    routes, re_err = jcommand("ip", "-j", "route", "show", "default")
    v6_routes, re6_err = jcommand("ip", "-j", "-6", "route", "show", "default")
    rows, urls, ips = [], [], []
    routes = routes if isinstance(routes, list) else []
    v6_routes = v6_routes if isinstance(v6_routes, list) else []
    for ipv, data, error in (("IPv4", routes, re_err), ("IPv6", v6_routes, re6_err)):
        if error:
            rows.append(unavailable(f"{ipv} default route", error))
        elif not data:
            rows.append(row(f"{ipv} default route", "Not configured", "muted"))
        else:
            for route in data:
                rows.append(row(f"{ipv} default route",
                                f"{route.get('gateway', 'on-link')} via {route.get('dev', '?')}"))
    dns = [line.split()[1] for line in read("/etc/resolv.conf").splitlines()
           if line.startswith("nameserver ") and len(line.split()) >= 2]
    rows.append(row("DNS resolvers", ", ".join(dns) or "Not found"))
    if not isinstance(addresses, list):
        rows.append(unavailable("Interfaces", ae))
    else:
        for interface in addresses:
            name = interface.get("ifname", "?")
            if name == "lo":
                continue
            state = interface.get("operstate", "UNKNOWN")
            addrs = []
            for addr in interface.get("addr_info", []):
                try:
                    ip = ipaddress.ip_address(addr.get("local", ""))
                except ValueError:
                    continue
                if addr.get("scope") == "global":
                    addrs.append(f"{ip}/{addr.get('prefixlen', '?')}")
                    # Exclude down interfaces from management URL candidates.
                    if "UP" in interface.get("flags", []) and state != "DOWN":
                        ips.append((name, ip))
            rows.append(row(name, f"{state} | {', '.join(addrs) or 'no global address'}",
                            "good" if state == "UP" else "muted"))
    route_devs = {r.get("dev") for r in routes + v6_routes}
    ips.sort(key=lambda item: (item[0] not in route_devs, item[1].version, item[0], str(item[1])))
    for name, ip in ips:
        host = f"[{ip}]" if ip.version == 6 else str(ip)
        for name_product, port in (("PVE", 8006), ("PBS", 8007)):
            if name_product in kind:
                url = f"https://{host}:{port}"
                if url not in urls:
                    urls.append(url)
    return section(rows, urls=urls)


def services_info(kind):
    services = []
    if "PVE" in kind:
        services.extend((*PVE_SERVICES, "ssh"))
    if "PBS" in kind:
        services.extend((*PBS_SERVICES, "ssh"))
    if kind == "Linux":
        services.extend(("systemd-logind", "ssh"))
    rows = []
    # One systemctl query for all units; no restarts or service changes.
    names = [s + ".service" for s in dict.fromkeys(services)]
    out, err = command("systemctl", "show", "--no-pager", "--property=Id,LoadState,ActiveState,SubState", *names)
    if err:
        return section([unavailable("Service status", err)])
    units = {}
    for block in (out or "").split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        units[fields.get("Id")] = fields
    for name in names:
        unit = units.get(name, {})
        state = unit.get("ActiveState", "unknown")
        load = unit.get("LoadState", "unknown")
        optional = (name == "corosync.service" and not Path("/etc/pve/corosync.conf").exists())
        label = name.removesuffix(".service")
        if optional and state != "active":
            rows.append(row(label, f"{state} (standalone / config not visible)", "muted"))
        else:
            value = f"{state} / {unit.get('SubState', '?')}"
            if load != "loaded":
                value += f" ({load})"
            rows.append(row(label, value, "good" if state == "active" else "warn"))
    return section(rows)


def storage_info(kind):
    rows = []
    disks, err = jcommand("lsblk", "-b", "-d", "-J", "-o", "NAME,SIZE,TYPE,ROTA,MODEL")
    if isinstance(disks, dict):
        for d in disks.get("blockdevices", []):
            if d.get("type") != "disk":
                continue
            rows.append(row("/dev/" + str(d.get("name")), f"{human_bytes(d.get('size'))} | {d.get('model') or 'model unknown'}"))
        if not rows:
            rows.append(row("Local disks", "No physical disks reported", "muted"))
    else:
        rows.append(unavailable("Local disks", err))
    if shutil.which("zpool", path=PATH):
        out, err = command("zpool", "list", "-H", "-o", "name,health,size,alloc")
        if err:
            if "no pools available" in err.lower():
                rows.append(row("ZFS", "No imported pools", "muted"))
            else:
                rows.append(unavailable("ZFS pools", err))
        elif out:
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 4:
                    name, health, size, alloc = parts[:4]
                    rows.append(row("ZFS: " + name, f"{health} | {alloc} / {size}", "good" if health == "ONLINE" else "warn"))
        else:
            rows.append(row("ZFS", "No imported pools", "muted"))
    else:
        rows.append(row("ZFS", "Tools not installed", "muted"))
    ceph_config = any(Path(p).exists() for p in ("/etc/pve/ceph.conf", "/etc/ceph/ceph.conf"))
    if "PVE" in kind and ceph_config:
        data, err = jcommand("ceph", "-s", "--format", "json", timeout=5)
        if isinstance(data, dict):
            health = data.get("health", {}).get("status", "UNKNOWN")
            osds = data.get("osdmap", {})
            rows.insert(0, row("Ceph health", health, "good" if health == "HEALTH_OK" else "warn"))
            rows.insert(1, row("Ceph OSDs", f"{osds.get('num_up_osds', '?')} up / {osds.get('num_osds', '?')} total"))
        else:
            rows.insert(0, unavailable("Ceph health", err))
    if "PVE" in kind:
        # Configuration only; don't probe remote NFS, iSCSI or RBD allocations.
        data, err = jcommand("pvesh", "get", "/storage", "--output-format", "json")
        if isinstance(data, list):
            for s in data:
                rows.append(row("PVE storage: " + str(s.get("storage", "?")),
                                f"{s.get('type', '?')} | configured (not probed)", "muted"))
        else:
            rows.append(unavailable("PVE storage configuration", err))
    if "PBS" in kind:
        data, err = jcommand("proxmox-backup-manager", "datastore", "list", "--output-format", "json")
        if isinstance(data, list):
            if not data:
                rows.insert(0, row("PBS datastores", "None configured", "muted"))
            for s in reversed(data):
                rows.insert(0, row("PBS datastore: " + str(s.get("name", "?")),
                                   f"{s.get('path', '?')} | configured (not probed)", "muted"))
        else:
            rows.insert(0, unavailable("PBS datastores", err))
    return section(rows)


def workload_info(kind):
    rows = []
    summary = []
    if "PVE" in kind:
        data, err = jcommand("pvesh", "get", "/cluster/status", "--output-format", "json")
        if isinstance(data, list):
            cluster = next((d for d in data if d.get("type") == "cluster"), None)
            if cluster:
                q = cluster.get("quorate")
                quorum = "YES" if q in (1, "1", True) else "NO" if q in (0, "0", False) else "UNKNOWN"
                r = row("Cluster / quorum", f"{cluster.get('name', '?')} | {quorum} ({cluster.get('nodes', '?')} nodes)",
                        "good" if quorum == "YES" else "warn")
            elif any(d.get("type") == "node" for d in data):
                r = row("Cluster / quorum", "Standalone node", "muted")
            else:
                r = row("Cluster / quorum", "Unknown", "warn")
            rows.append(r)
            summary.append(r)
            for d in data:
                if d.get("type") == "node":
                    online = d.get("online") in (1, "1", True)
                    rows.append(row("Node: " + str(d.get("name", "?")), "Online" if online else "Offline / unknown",
                                    "good" if online else "warn"))
        else:
            r = unavailable("Cluster / quorum", err)
            rows.append(r)
            summary.append(r)
        data, err = jcommand("pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json", timeout=5)
        if isinstance(data, list):
            local_name = socket.gethostname().split(".")[0]
            for typ, label in (("qemu", "VMs"), ("lxc", "CTs")):
                all_items = [x for x in data if x.get("type") == typ]
                loc = [x for x in all_items if x.get("node") == local_name]
                def counts(items):
                    running = sum(x.get("status") == "running" for x in items)
                    unknown = sum(x.get("status") not in ("running", "stopped") for x in items)
                    return f"{running}/{len(items)} running" + (f", {unknown} other/unknown" if unknown else "")
                r = row(f"{label} (this node)", counts(loc))
                rows.append(r)
                summary.append(r)
                rows.append(row(f"{label} (cluster resources)", counts(all_items)))
            for d in sorted(data, key=lambda x: (str(x.get("node", "")), str(x.get("vmid", "")))):
                status = d.get("status", "unknown")
                rows.append(row(f"{d.get('type', '?')} {d.get('vmid', '?')} {d.get('name', '')}",
                                f"{d.get('node', '?')} | {status}", "good" if status == "running" else "muted"))
        else:
            r = unavailable("VM / CT inventory", err)
            rows.append(r)
            summary.append(r)
    if "PBS" in kind:
        data, err = jcommand("proxmox-backup-manager", "task", "list", "--all", "true", "--limit", "25", "--output-format", "json")
        if isinstance(data, list):
            running = sum(not task.get("endtime") for task in data)
            r = row("Recent tasks (up to 25)", f"{running} without end time / {len(data)} listed")
            summary.append(r)
            rows.append(r)
            for task in data:
                typ = task.get("worker-type", task.get("worker_type", "task"))
                task_id = task.get("worker-id", task.get("worker_id", ""))
                status = task.get("status") or ("running / unknown" if not task.get("endtime") else "finished / unknown")
                rows.append(row(f"{typ}: {task_id}", status,
                                "good" if status == "OK" else "normal"))
        else:
            r = unavailable("Recent PBS tasks", err)
            rows.append(r)
            summary.append(r)
        data, err = jcommand("proxmox-backup-manager", "garbage-collection", "list", "--output-format", "json")
        if isinstance(data, list):
            for gc in data:
                rows.append(row("GC: " + str(gc.get("store", gc.get("name", "?"))),
                                gc.get("last-run-state") or gc.get("status") or "listed; inspect task history"))
        else:
            rows.append(unavailable("GC jobs", err))
        data, err = jcommand("proxmox-backup-manager", "sync-job", "list", "--output-format", "json", "--sync-direction", "all")
        if isinstance(data, list):
            rows.append(row("Sync jobs", f"{len(data)} configured (all directions)"))
            for job in data:
                rows.append(row("Sync: " + str(job.get("id", "?")), f"{job.get('store', '?')} | {job.get('schedule', 'manual')}"))
        else:
            rows.append(unavailable("Sync jobs", err))
    if kind == "Linux":
        rows.append(row("Proxmox not detected", "Generic Linux diagnostic mode", "muted"))
    return section(rows, summary=summary)


COLLECTORS = {"host": host_info, "network": network_info, "services": services_info,
              "storage": storage_info, "workloads": workload_info}


def demo_data(kind):
    host = [row("PVE version" if kind == "PVE" else "PBS version", "9.3 (sample)" if kind == "PVE" else "4.2 (sample)"),
            row("Kernel", "7.x (sample)"), row("Uptime", "12d 04h 21m"),
            row("CPU", "32 logical CPUs | AMD EPYC"),
            row("Load average (1/5/15)", "1.41 / 1.20 / 1.09"),
            row("RAM used (estimated)", "89.6 GiB / 256.0 GiB (35%)"),
            row("Root filesystem", "24.5 GiB / 96.0 GiB (26%)"),
            row("CPU temp (highest sensor)", "48.0 C")]
    url = "https://192.0.2.21:" + ("8006" if kind == "PVE" else "8007")
    net = [row("IPv4 default route", "192.0.2.1 via vmbr0"), row("IPv6 default route", "Not configured", "muted"),
           row("DNS resolvers", "192.0.2.53"), row("vmbr0", "UP | 192.0.2.21/24", "good"),
           row("eno1", "UP | no global address", "good")]
    svc = [row(s, "active / running", "good") for s in (PVE_SERVICES if kind == "PVE" else PBS_SERVICES)]
    if kind == "PVE":
        storage = [row("Ceph health", "HEALTH_OK", "good"), row("Ceph OSDs", "24 up / 24 total"),
                   row("/dev/sda", "1.8 TiB | Enterprise SSD"), row("/dev/sdb", "1.8 TiB | Enterprise SSD"),
                   row("ZFS: rpool", "ONLINE | 35G / 475G", "good"),
                   row("PVE storage: ceph", "rbd | configured (not probed)", "muted")]
        summary = [row("Cluster / quorum", "production | YES (3 nodes)", "good"),
                   row("VMs (this node)", "24/26 running"), row("CTs (this node)", "3/3 running")]
        work = summary + [row("VMs (cluster resources)", "72/78 running"), row("CTs (cluster resources)", "9/9 running"),
                          row("qemu 100 app01", "pve01 | running", "good")]
    else:
        storage = [row("PBS datastore: local", "/mnt/datastore/local | configured (not probed)", "muted"),
                   row("PBS datastore: offsite", "/mnt/datastore/offsite | configured (not probed)", "muted"),
                   row("/dev/sda", "7.3 TiB | Enterprise HDD"), row("ZFS: backup", "ONLINE | 2.1T / 7.3T", "good")]
        summary = [row("Recent tasks (up to 25)", "1 without end time / 25 listed")]
        work = summary + [row("backup: local", "OK", "good"), row("garbage_collection: local", "OK", "good"),
                          row("Sync jobs", "1 configured (all directions)"), row("Sync: offsite", "offsite | 05:00")]
    return {"host": section(host), "network": section(net, urls=[url]), "services": section(svc),
            "storage": section(storage), "workloads": section(work, summary=summary)}


def collect_safe(fn, kind):
    try:
        return fn(kind)
    except Exception as exc:
        return section([unavailable("Collector", type(exc).__name__)], error=True)


class Monitor:
    def __init__(self, kind, demo=False):
        self.kind, self.demo = kind, demo
        self.data = demo_data(kind) if demo else {}
        self.lock, self.trigger = threading.Lock(), threading.Event()
        self.busy = False
        if not demo:
            threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            with self.lock:
                self.busy = True
            # Independent collectors: a failing Proxmox command never blocks the UI.
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                futures = {pool.submit(collect_safe, func, self.kind): key for key, func in COLLECTORS.items()}
                for future in concurrent.futures.as_completed(futures):
                    with self.lock:
                        self.data[futures[future]] = future.result()
            with self.lock:
                self.busy = False
            self.trigger.wait(INTERVAL)
            self.trigger.clear()

    def snapshot(self):
        with self.lock:
            return dict(self.data), self.busy

    def refresh(self):
        if self.demo:
            with self.lock:
                self.data = demo_data(self.kind)
        else:
            self.trigger.set()


def tty_is_console():
    try:
        return os.ttyname(0) == "/dev/tty1"
    except OSError:
        return False


def login_console():
    if os.geteuid() != 0 or not tty_is_console():
        return "Use Ctrl+Alt+F2 at the host, or log in via SSH."
    _, err = command("systemctl", "start", "getty@tty2.service", timeout=5)
    if err:
        return f"Could not start tty2: {err}. Try Ctrl+Alt+F3."
    _, err = command("chvt", "2", timeout=5)
    return ("Could not switch: " + err) if err else "On tty2, log in; logout before returning with Ctrl+Alt+F1."


# Local administration. No administrative operations are available from a pty.
class AdminError(Exception):
    pass


def local_vt():
    try:
        return bool(re.fullmatch(r"/dev/tty[1-9][0-9]*", os.ttyname(0)))
    except OSError:
        return False


def pam_root(password):
    """Authenticate the root *password*, not the effective UID, through Linux PAM."""
    import ctypes as c
    if os.geteuid() != 0 or not local_vt() or not password or "\x00" in password:
        return False
    if not Path("/etc/pam.d/konndcui").is_file():
        return False
    try:
        pam = c.CDLL("libpam.so.0")
        libc = c.CDLL("libc.so.6")
        class Message(c.Structure):
            _fields_ = [("msg_style", c.c_int), ("msg", c.c_char_p)]
        class Response(c.Structure):
            _fields_ = [("resp", c.c_void_p), ("resp_retcode", c.c_int)]
        RespP = c.POINTER(Response)
        Callback = c.CFUNCTYPE(c.c_int, c.c_int, c.POINTER(c.POINTER(Message)),
                              c.POINTER(RespP), c.c_void_p)
        class Conv(c.Structure):
            _fields_ = [("conv", Callback), ("appdata_ptr", c.c_void_p)]
        libc.calloc.argtypes = [c.c_size_t, c.c_size_t]
        libc.calloc.restype = c.c_void_p
        libc.strdup.argtypes = [c.c_char_p]
        libc.strdup.restype = c.c_void_p
        libc.free.argtypes = [c.c_void_p]
        libc.free.restype = None
        secret = password.encode("utf-8")
        used = False
        @Callback
        def converse(n, messages, response, _):
            nonlocal used
            if not 0 < n <= 32:
                return 19  # PAM_CONV_ERR
            addr = libc.calloc(n, c.sizeof(Response))
            if not addr:
                return 5   # PAM_BUF_ERR
            arr = c.cast(addr, RespP)
            try:
                for i in range(n):
                    style = messages[i].contents.msg_style
                    if style == 1 and not used:   # PAM_PROMPT_ECHO_OFF
                        arr[i].resp = libc.strdup(secret)
                        if not arr[i].resp:
                            raise MemoryError
                        used = True
                    elif style == 2:  # PAM_PROMPT_ECHO_ON: username only
                        arr[i].resp = libc.strdup(b"root")
                        if not arr[i].resp:
                            raise MemoryError
                    elif style not in (3, 4):  # Reject unhandled / additional secret prompts.
                        raise ValueError
                response[0] = arr
                return 0
            except Exception:
                for i in range(n):
                    if arr[i].resp:
                        libc.free(arr[i].resp)
                libc.free(addr)
                return 19
        conv = Conv(converse, None)
        handle = c.c_void_p()
        pam.pam_start.argtypes = [c.c_char_p, c.c_char_p, c.POINTER(Conv), c.POINTER(c.c_void_p)]
        pam.pam_set_item.argtypes = [c.c_void_p, c.c_int, c.c_char_p]
        pam.pam_authenticate.argtypes = [c.c_void_p, c.c_int]
        pam.pam_acct_mgmt.argtypes = [c.c_void_p, c.c_int]
        pam.pam_end.argtypes = [c.c_void_p, c.c_int]
        result = pam.pam_start(b"konndcui", b"root", c.byref(conv), c.byref(handle))
        if result:
            return False
        try:
            result = pam.pam_set_item(handle, 3, os.ttyname(0).encode())
            if result == 0:
                result = pam.pam_authenticate(handle, 1)  # PAM_DISALLOW_NULL_AUTHTOK
            if result == 0:
                if not used:
                    return False
                result = pam.pam_acct_mgmt(handle, 0)
            return result == 0
        finally:
            pam.pam_end(handle, result)
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def unit_state(name):
    out, err = command("systemctl", "show", "--no-pager", "--property=LoadState,ActiveState,UnitFileState", name)
    if err or not out:
        return None
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def topology(kind):
    """Never infer standalone PVE merely because corosync is down."""
    if any(Path(p).exists() for p in ("/etc/pve/corosync.conf", "/etc/corosync/corosync.conf")):
        return "cluster"
    corosync = unit_state("corosync.service")
    if corosync and corosync.get("ActiveState") in ("active", "activating", "reloading"):
        return "cluster"
    if "PVE" in kind:
        data, err = jcommand("pvesh", "get", "/cluster/status", "--output-format", "json")
        if not isinstance(data, list) or err:
            return "unknown"
        if any(d.get("type") == "cluster" for d in data):
            return "cluster"
        nodes = [d for d in data if d.get("type") == "node"]
        return "standalone" if len(nodes) == 1 and nodes[0].get("name") == socket.gethostname().split(".")[0] else "unknown"
    if kind == "PBS":
        return "standalone"
    return "unknown"


def guard_config(kind, rename=False):
    if topology(kind) != "standalone":
        raise AdminError("Blocked: host is clustered or its standalone status cannot be verified.")
    if any(Path(p).exists() for p in ("/etc/pve/ceph.conf", "/etc/ceph/ceph.conf")):
        raise AdminError("Blocked: Ceph configuration exists. Review dependencies manually first.")
    if Path("/etc/network/interfaces.new").exists():
        raise AdminError("Pending Proxmox network changes exist. Apply or revert them first.")
    if "PVE" in kind:
        resources, err = jcommand("pvesh", "get", "/cluster/resources", "--type", "vm", "--output-format", "json")
        if err or not isinstance(resources, list):
            raise AdminError("Cannot verify VM/CT state; no changes made.")
        if rename and resources:
            raise AdminError("Hostname rename requires an empty PVE node (no VMs or CTs, including stopped).")
        if not rename and any(x.get("status") != "stopped" for x in resources):
            raise AdminError("Stop/verify all VMs and CTs before staging a management IP change.")
        if rename:
            try:
                nodes = list(Path("/etc/pve/nodes").iterdir())
            except OSError:
                raise AdminError("Cannot inspect pmxcfs nodes.")
            if [p.name for p in nodes] != [socket.gethostname().split(".")[0]]:
                raise AdminError("Multiple or unexpected pmxcfs node directories. Rename manually.")
            for p in nodes[0].iterdir():
                if p.name not in ("qemu-server", "lxc", "openvz", "pve-ssl.pem", "pve-ssl.key",
                                  "pveproxy-ssl.pem", "pveproxy-ssl.key", "lrm_status", "priv"):
                    raise AdminError("Custom PVE node configuration detected; rename manually.")
            if (nodes[0] / "pveproxy-ssl.pem").exists():
                raise AdminError("Custom node TLS certificate detected; rename manually.")
            for cfg in ("/etc/pve/storage.cfg", "/etc/pve/jobs.cfg", "/etc/pve/replication.cfg",
                        "/etc/pve/ha/resources.cfg", "/etc/pve/ha/groups.cfg"):
                if re.search(r"(?<![\w.-])" + re.escape(nodes[0].name) + r"(?![\w.-])", read(cfg)):
                    raise AdminError(f"Node-specific configuration in {cfg}; rename manually.")
    if "PBS" in kind:
        tasks, err = jcommand("proxmox-backup-manager", "task", "list", "--output-format", "json")
        if err or not isinstance(tasks, list) or tasks:
            raise AdminError("PBS tasks running or task status unavailable. Retry when idle.")


def hostname_valid(value):
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", value))


def hosts_plan(content, old, new=None, old_ip=None, new_ip=None):
    """Change only the unique non-loopback mapping containing current hostname."""
    if new is None and new_ip is None:
        raise AdminError("No host change requested.")
    lines = content.splitlines(keepends=True)
    matches = []
    for i, raw in enumerate(lines):
        body, sep, comment = raw.rstrip("\r\n").partition("#")
        parts = body.split()
        if len(parts) < 2:
            continue
        names = parts[1:]
        if not any(n.split(".")[0].lower() == old.lower() for n in names):
            continue
        try:
            addr = ipaddress.ip_address(parts[0])
        except ValueError:
            continue
        if addr.is_loopback:
            # Change a local mapping during renaming, but never turn loopback into management IP.
            if new:
                matches.append((i, addr, names, sep, comment))
            continue
        if old_ip is None or str(addr) == old_ip:
            matches.append((i, addr, names, sep, comment))
    if old_ip is not None and len(matches) != 1:
        raise AdminError("Expected one /etc/hosts mapping for the current management IP and hostname.")
    if new and len(matches) != 1:
        raise AdminError("Expected one unique hostname mapping in /etc/hosts; review manually.")
    if new:
        for raw in lines:
            names = raw.partition("#")[0].split()[1:]
            if any(n.split(".")[0].lower() == new for n in names):
                raise AdminError("New hostname already occurs in /etc/hosts.")
    for i, addr, names, sep, comment in matches:
        if new:
            names = [new + ("." + n.split(".", 1)[1] if "." in n else "")
                     if n.split(".")[0].lower() == old.lower() else n for n in names]
        lines[i] = f"{new_ip or addr}\t{' '.join(names)}" + ("  #" + comment if sep else "") + "\n"
    return "".join(lines)


def interface_blocks(content):
    """Find editable static IPv4 stanzas. Preserve every unrelated line."""
    lines = content.splitlines(keepends=True)
    blocks = {}
    for i, raw in enumerate(lines):
        m = re.fullmatch(r"\s*iface\s+([\w.:-]+)\s+inet\s+static\s*(?:#.*)?", raw.rstrip("\r\n"))
        if not m:
            continue
        iface = m.group(1)
        if iface in blocks:
            raise AdminError("Duplicate IPv4 static interface stanzas.")
        end = i + 1
        while end < len(lines) and not re.match(r"^\s*(?:iface|auto|allow-\S+|source(?:-directory)?|mapping)\s", lines[end]):
            end += 1
        vals = {}
        for j in range(i+1, end):
            v = re.match(r"^(\s+)(address|netmask|gateway)\s+(\S+)(.*)$", lines[j].rstrip("\r\n"))
            if v:
                if v.group(2) in vals:
                    vals = None
                    break
                vals[v.group(2)] = (j, v.group(3), v.group(1), v.group(4))
        if not vals or "address" not in vals:
            continue
        try:
            ip = vals["address"][1]
            if "/" not in ip:
                ip += "/" + vals.get("netmask", (None, ""))[1]
            parsed = ipaddress.IPv4Interface(ip)
            if parsed.ip.is_loopback or parsed.ip.is_link_local:
                continue
            if "/" in vals["address"][1] and "netmask" in vals:
                continue
        except ValueError:
            continue
        blocks[iface] = (i, end, vals, parsed)
    return lines, blocks


def network_plan(content, interface, cidr, gateway):
    lines, blocks = interface_blocks(content)
    if interface not in blocks:
        raise AdminError("Interface is not an editable static IPv4 stanza.")
    start, end, vals, old = blocks[interface]
    if any(re.match(r"^\s*(?:pre-up|up|post-up|pre-down|down|post-down|pointopoint)\s", s)
           for s in lines[start+1:end]):
        raise AdminError("Interface contains custom hooks or point-to-point configuration.")
    try:
        if "/" not in cidr:
            raise ValueError
        ip = ipaddress.IPv4Interface(cidr)
        if ip.ip.is_loopback or ip.ip.is_multicast or ip.ip.is_unspecified or ip.ip.is_link_local:
            raise ValueError
        if ip.network.prefixlen < 31 and ip.ip in (ip.network.network_address, ip.network.broadcast_address):
            raise ValueError
        gw = ipaddress.IPv4Address(gateway) if gateway else None
        if gw and (gw not in ip.network or gw == ip.ip or gw.is_multicast or gw.is_unspecified or
                   (ip.network.prefixlen < 31 and gw in (ip.network.network_address, ip.network.broadcast_address))):
            raise ValueError
    except ValueError:
        raise AdminError("Invalid IPv4/CIDR or gateway outside the selected subnet.")
    if gw and any(re.match(r"^\s*iface\s+\S+\s+inet\s+dhcp\b", line) for line in lines):
        raise AdminError("DHCP interface may supply another default route; review routing manually.")
    if gw and any(name != interface and "gateway" in block[2] for name, block in blocks.items()):
        raise AdminError("Another static IPv4 stanza has a gateway; review routing manually.")
    for name, block in blocks.items():
        if name != interface and ip.ip == block[3].ip:
            raise AdminError("IP already configured on another static interface.")
    def substitute(key, value):
        j, _, indent, tail = vals[key]
        lines[j] = f"{indent}{key} {value}{tail}\n"
    if "netmask" in vals:
        substitute("address", str(ip.ip))
        substitute("netmask", str(ip.netmask))
    else:
        substitute("address", str(ip))
    if "gateway" in vals:
        if gw:
            substitute("gateway", str(gw))
        else:
            del lines[vals["gateway"][0]]
    elif gw:
        lines.insert(vals["address"][0]+1, f"{vals['address'][2]}gateway {gw}\n")
    return "".join(lines), str(old.ip), str(ip.ip)


def hold_config_file(path):
    """Refuse special/symlink files and anything not owned by root."""
    import stat
    p = Path(path)
    st = p.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0:
        raise AdminError(f"Refusing non-regular or non-root-owned file: {path}")
    return p.read_text(), st


def atomic_config(path, text, original_stat):
    import tempfile
    import stat
    directory = str(Path(path).parent)
    fd, tmp = tempfile.mkstemp(prefix=".konndcui-", dir=directory)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fchown(f.fileno(), original_stat.st_uid, original_stat.st_gid)
            os.fchmod(f.fileno(), stat.S_IMODE(original_stat.st_mode))
            os.fsync(f.fileno())
        os.replace(tmp, path)
        dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def commit_files(changes):
    """Back up and replace files. No live network or hostname changes."""
    import tempfile
    import fcntl
    if os.geteuid() != 0 or not local_vt() or not active_vt():
        raise AdminError("Active local root console required.")
    root = Path("/var/lib/konndcui")
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != 0 or root.stat().st_mode & 0o077:
        raise AdminError("Unsafe backup-directory permissions.")
    with open("/run/lock/konndcui-config.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        originals = {}
        for path, (expected, replacement) in changes.items():
            actual, st = hold_config_file(path)
            if actual != expected:
                raise AdminError("Configuration changed externally. Retry.")
            originals[path] = (actual, st)
        backup = Path(tempfile.mkdtemp(prefix="config-", dir=root))
        for n, path in enumerate(originals):
            (backup / (str(n) + "-" + Path(path).name)).write_text(originals[path][0])
        (backup / "manifest.json").write_text(json.dumps(list(originals), indent=2) + "\n")
        # Preserve the new content as well to aid manual verification/rollback.
        for n, (path, (_, replacement)) in enumerate(changes.items()):
            (backup / (str(n) + "-" + Path(path).name + ".new")).write_text(replacement)
        done = []
        try:
            for path, (_, replacement) in changes.items():
                done.append(path)
                atomic_config(path, replacement, originals[path][1])
        except Exception as exc:
            failures = []
            for path in reversed(done):
                try:
                    atomic_config(path, originals[path][0], originals[path][1])
                except Exception:
                    failures.append(path)
            if failures:
                raise AdminError(f"Rollback incomplete! Restore from {backup}") from exc
            raise AdminError(f"Write failed; originals restored. Backup: {backup}") from exc
        return str(backup)


def config_content(path):
    try:
        return hold_config_file(path)[0]
    except OSError as exc:
        raise AdminError(f"Cannot read {path}: {exc.strerror}")


def ensure_no_includes(content):
    for line in content.splitlines():
        parts = line.partition("#")[0].split()
        if not parts or parts[0] not in ("source", "source-directory"):
            continue
        # Default empty interfaces.d glob is harmless; refuse all other includes.
        if parts == ["source", "/etc/network/interfaces.d/*"] and not glob.glob("/etc/network/interfaces.d/*"):
            continue
        raise AdminError("Interface include files present; edit manually to preserve routing.")


def ssh_state():
    states = {name: unit_state(name) for name in ("ssh.service", "ssh.socket")}
    if states["ssh.service"] is None:
        return "unknown", states
    loaded = [s for s in states.values() if s and s.get("LoadState") == "loaded"]
    if not loaded:
        return "not installed", states
    active = any(s.get("ActiveState") in ("active", "activating", "reloading") for s in loaded)
    enabled = any(s.get("UnitFileState") in ("enabled", "enabled-runtime", "linked", "linked-runtime") for s in loaded)
    return ("running" if active else "stopped") + (" / enabled" if enabled else " / not enabled"), states


def set_ssh(kind, enable):
    if os.geteuid() != 0 or not local_vt() or not active_vt():
        raise AdminError("Active local root console required.")
    if not enable and topology(kind) != "standalone":
        raise AdminError("SSH cannot be disabled on clustered or unknown PVE hosts.")
    state, states = ssh_state()
    if state in ("unknown", "not installed"):
        raise AdminError("SSH service is unavailable.")
    if enable:
        sock = states.get("ssh.socket")
        if sock and sock.get("LoadState") == "loaded" and sock.get("ActiveState") == "active":
            _, err = command("systemctl", "enable", "--now", "ssh.socket", timeout=15)
        else:
            _, err = command("systemctl", "enable", "--now", "ssh.service", timeout=15)
        if err:
            raise AdminError("SSH enable failed: " + err)
    else:
        # Disable socket activation before the daemon so it cannot restart it.
        for name in ("ssh.socket", "ssh.service"):
            unit = states.get(name)
            if unit and unit.get("LoadState") == "loaded":
                _, err = command("systemctl", "disable", "--now", name, timeout=15)
                if err:
                    raise AdminError("SSH disable incomplete: " + err)
    result, _ = ssh_state()
    if enable and result != "running / enabled" or not enable and result != "stopped / not enabled":
        raise AdminError("SSH state not as expected: " + result + ". Check systemctl.")
    return result


# On-demand diagnostics: no automatic probing of remote storage.
def report_command(*args, timeout=8):
    import signal
    exe = shutil.which(args[0], path=PATH)
    if not exe:
        return f"{args[0]}: command not installed"
    try:
        p = subprocess.Popen([exe, *args[1:]], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors="replace", env=ENV, cwd="/",
                             start_new_session=True)
        try:
            output, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # A read-only probe can block in uninterruptible I/O. Don't wait
            # indefinitely after signalling its own process group.
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            if p.stdout:
                p.stdout.close()
            threading.Thread(target=p.wait, daemon=True).start()
            return f"{args[0]}: timed out; probe cancelled (kernel I/O may still be blocked)"
        data = output.splitlines()[-400:]
        return "\n".join(data + [f"[exit status: {p.returncode}]"])
    except OSError as exc:
        return f"{args[0]}: {clean(exc)}"


def active_vt():
    """Fail closed on VT changes during an unlocked physical session."""
    try:
        terminal = os.ttyname(0).rsplit("/", 1)[-1]
        active = Path("/sys/class/tty/tty0/active").read_text().strip()
        return local_vt() and terminal == active
    except OSError:
        return False


def ping_target(value):
    try:
        addr = ipaddress.ip_address(value)
        if addr.is_multicast or addr.is_unspecified:
            raise ValueError
    except ValueError:
        raise AdminError("Enter a valid unicast IPv4 or IPv6 address.")
    return report_command("ping", "-n", "-c", "2", "-W", "2", str(addr), timeout=7)


def valid_dns_name(value):
    if not value or len(value) > 253 or any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?",part)
                                             for part in value.rstrip(".").split(".")):
        raise AdminError("Invalid DNS hostname.")
    return value


def management_test():
    result = []
    for family in (("-4",), ("-6",)):
        routes, err = jcommand("ip", "-j", *family, "route", "show", "default")
        if err or not isinstance(routes, list):
            result.append(f"Default route ({family[0]}): unavailable")
            continue
        gateways = list(dict.fromkeys(r.get("gateway") for r in routes if r.get("gateway")))[:2]
        if not gateways:
            result.append(f"No gateway for {family[0]}")
        for gw in gateways:
            result.append(f"Gateway {gw}:")
            try:
                result.append(ping_target(gw))
            except AdminError as exc:
                result.append(str(exc))
    resolvers = []
    for line in read("/etc/resolv.conf").splitlines():
        parts = line.partition("#")[0].split()
        if len(parts) == 2 and parts[0] == "nameserver":
            resolvers.append(parts[1])
    for dns in list(dict.fromkeys(resolvers))[:3]:
        result.append(f"Resolver {dns}: ICMP (not a DNS query)")
        try:
            result.append(ping_target(dns))
        except AdminError as exc:
            result.append(str(exc))
    result.append("Local hostname lookup (NSS; may consult hosts/DNS):")
    result.append(report_command("getent", "ahosts", socket.gethostname(), timeout=6))
    return "\n".join(result)


RECOVERY_SERVICES = {"PVE": ("pveproxy", "pvestatd", "pvedaemon"),
                     "PBS": ("proxmox-backup-proxy", "proxmox-backup")}
def recovery_choices(kind):
    return [service for prod, names in RECOVERY_SERVICES.items() if prod in kind for service in names]


def task_idle(kind):
    if "PVE" in kind:
        # The Proxmox task endpoint is queried for the local node only.
        node = socket.gethostname().split(".")[0]
        tasks, err = jcommand("pvesh", "get", f"/nodes/{node}/tasks", "--source", "active", "--output-format", "json", timeout=6)
        if err or not isinstance(tasks, list) or tasks:
            return False
    if "PBS" in kind:
        tasks, err = jcommand("proxmox-backup-manager", "task", "list", "--output-format", "json", timeout=6)
        if err or not isinstance(tasks, list) or tasks:
            return False
    return True


def recover_service(kind, service):
    if os.geteuid() != 0 or not local_vt() or not active_vt():
        raise AdminError("Active local root console required.")
    if service not in recovery_choices(kind):
        raise AdminError("Service is not on the management recovery allowlist.")
    # Proxy/monitor agents on PVE can be recovered even if API unavailable.
    # pvedaemon and PBS workers/proxy may have active tasks, fail closed.
    if service in ("pvedaemon", "proxmox-backup-proxy", "proxmox-backup") and not task_idle(kind):
        raise AdminError("Active tasks exist or their state cannot be verified. Restart blocked.")
    unit = service + ".service"
    state = unit_state(unit)
    if not state or state.get("LoadState") != "loaded":
        raise AdminError("Service not installed or state unavailable.")
    _, err = command("systemctl", "restart", unit, timeout=25)
    if err:
        raise AdminError(f"Restart failed/uncertain: {err}. Check service status before retrying.")
    state = unit_state(unit)
    if not state or state.get("ActiveState") != "active":
        raise AdminError("Restart requested, but service is not confirmed active.")
    return f"{unit}: active after restart."


def store_id(value):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{1,31}", value):
        raise AdminError("Use a storage ID of 2-32 characters: letters, digits, period, underscore, hyphen.")
    return value


def simple_absolute_path(value):
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", value) or value.startswith("//") or str(Path(value)) != value or ".." in Path(value).parts:
        raise AdminError("Use a normalized absolute path, without spaces or '..'.")
    return value


def mount_table():
    mounts = []
    for line in read("/proc/self/mountinfo").splitlines():
        left, sep, right = line.partition(" - ")
        p, q = left.split(), right.split()
        if not sep or len(p) < 6 or len(q) < 3:
            continue
        # Only decode kernel mountinfo escaping, no shell interpretation.
        target = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1),8)), p[4])
        mounts.append((target, q[0], p[5].split(",")))
    return mounts


def local_empty_storage_directory(value):
    """Only register a dedicated, already-present, empty path on a local mounted FS."""
    simple_absolute_path(value)
    path = Path(value)
    if not any(str(path).startswith(prefix) for prefix in ("/mnt/", "/srv/")) or str(path) in ("/mnt/pve","/mnt/datastore"):
        raise AdminError("Choose a dedicated existing directory under /mnt or /srv.")
    candidates = [m for m in mount_table() if value == m[0] or value.startswith(m[0].rstrip("/")+"/")]
    if not candidates:
        raise AdminError("Cannot find the backing mount; no filesystem guessed.")
    target, fstype, opts = max(candidates, key=lambda m: len(m[0]))
    if target == "/" or fstype not in ("ext4", "xfs", "zfs") or "rw" not in opts:
        raise AdminError("A dedicated writable local ext4/xfs/ZFS mount is required; root and remote mounts refused.")
    if not path.is_dir() or path.resolve() != path:
        raise AdminError("Existing directory is missing or contains a symlink.")
    if any(path.iterdir()):
        raise AdminError("Directory is not empty; existing data will not be repurposed.")
    return target


def storage_configurations(kind):
    if kind == "PVE":
        data, err = jcommand("pvesh", "get", "/storage", "--output-format", "json", timeout=7)
    elif kind == "PBS":
        data, err = jcommand("proxmox-backup-manager", "datastore", "list", "--output-format", "json", timeout=7)
    else:
        raise AdminError("Storage configuration is supported on PVE/PBS only.")
    if err or not isinstance(data, list):
        raise AdminError("Storage configuration unavailable; operation refused.")
    return data


def duplicate_storage(kind, name, path=None):
    field = "storage" if kind == "PVE" else "name"
    for storage in storage_configurations(kind):
        if storage.get(field) == name:
            raise AdminError("Storage ID is already configured.")
        existing = storage.get("path")
        if path and existing and isinstance(existing, str) and existing.startswith("/"):
            a,b = Path(path),Path(existing)
            if a == b or a in b.parents or b in a.parents:
                raise AdminError("Directory overlaps an already-configured storage.")
    return False


def storage_add(kind, name, path, mode, server=None, export=None, content="backup"):
    if os.geteuid() != 0 or not active_vt():
        raise AdminError("Active local root console required.")
    if topology(kind) != "standalone":
        raise AdminError("Storage changes are restricted to verified standalone hosts.")
    if kind not in ("PVE","PBS"):
        raise AdminError("Combined PVE+PBS installation is not supported for storage changes.")
    name = store_id(name)
    if content not in ("backup","iso,vztmpl","images,rootdir"):
        raise AdminError("Unsupported PVE storage content selection.")
    if mode == "dir" and kind == "PVE":
        mount = local_empty_storage_directory(path)
        duplicate_storage(kind, name, path)
        # Set the actual backing mountpoint, not an arbitrary root-mounted directory.
        args = ("pvesm","add","dir",name,"--path",path,"--content",content,
                "--is_mountpoint",mount,"--nodes",socket.gethostname().split(".")[0])
    elif mode == "nfs" and kind == "PVE":
        # Native PVE driver owns the mount. No credentials or arbitrary mount options.
        if not isinstance(server,str) or not isinstance(export,str):
            raise AdminError("NFS server and export required.")
        try:
            ipaddress.ip_address(server)
        except ValueError:
            valid_dns_name(server)
        simple_absolute_path(export)
        path = "/mnt/pve/" + name
        duplicate_storage(kind, name, path)
        # Existing mount path may contain data; refuse rather than take it over.
        if any(m[0] == path for m in mount_table()) or Path(path).exists():
            raise AdminError("NFS mount path already exists. Select another ID or inspect it manually.")
        args=("pvesm","add","nfs",name,"--server",server,"--export",export,
              "--path",path,"--content",content,"--nodes",socket.gethostname().split(".")[0])
    elif mode == "datastore" and kind == "PBS":
        local_empty_storage_directory(path)
        duplicate_storage(kind,name,path)
        # No reuse/overwrite flags: never adopt existing PBS chunk data.
        args=("proxmox-backup-manager","datastore","create",name,path)
    else:
        raise AdminError("Unsupported storage operation.")
    if not active_vt():
        raise AdminError("Local console is no longer active; request cancelled.")
    _, err = command(*args, timeout=180 if mode=="datastore" else 40)
    if err:
        raise AdminError(f"Create request failed or timed out: {err}. Native tool may have partially created storage. Inspect its configuration before retrying.")
    field = "storage" if kind=="PVE" else "name"
    if not any(s.get(field)==name for s in storage_configurations(kind)):
        raise AdminError("Create request returned, but storage configuration could not be confirmed.")
    return f"{name}: registered. Verify health/capacity before assigning workloads."


# Provisioning uses the same native disk APIs as the Proxmox web UI. Never wipe
# signatures or partitions to make a disk eligible, and refuse unknown state.
DISK_NAME = re.compile(r"(?:sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme[0-9]+n[0-9]+)")


def provision_guard(kind):
    if kind not in ("PVE", "PBS"):
        raise AdminError("Disk provisioning requires a dedicated PVE or PBS installation.")
    if os.geteuid() != 0 or not local_vt() or not active_vt():
        raise AdminError("Active local root console required.")
    if topology(kind) != "standalone":
        raise AdminError("Disk provisioning is restricted to verified standalone hosts.")


def native_unused_disks(kind):
    if kind == "PVE":
        data, err = jcommand("pvesh", "get", "/nodes/localhost/disks/list",
                             "--type", "unused", "--skipsmart", "1",
                             "--output-format", "json", timeout=20)
    elif kind == "PBS":
        data, err = jcommand("proxmox-backup-manager", "disk", "list",
                             "--output-format", "json", timeout=30)
    else:
        raise AdminError("Unsupported product.")
    if err or not isinstance(data, list) or any(not isinstance(d, dict) for d in data):
        raise AdminError("Native Proxmox disk inventory unavailable; no disks can be selected.")
    unused = {}
    for d in data:
        # PVE's type=unused filter excludes used devices even on versions that
        # omit the 'used' field for unused disks. PBS reports the explicit enum.
        use = str(d.get("used") or "").lower()
        if use != "unused" and not (kind == "PVE" and use == ""):
            continue
        if d.get("osdid") not in (None, -1, "-1") or d.get("gpt") not in (None, False, 0, "0"):
            continue
        path = d.get("devpath") if kind == "PVE" else d.get("name")
        if not isinstance(path, str):
            continue
        path = path if path.startswith("/dev/") else "/dev/" + path
        if DISK_NAME.fullmatch(path.removeprefix("/dev/")) and isinstance(d.get("size"), (int, str)):
            unused[path] = d
    return unused


def safe_disk_identity(entry, native, all_entries):
    """Return the selected device identity, or None if ANY safety check fails."""
    if not isinstance(entry, dict):
        return None
    path = entry.get("name")
    if not isinstance(path, str) or not path.startswith("/dev/"):
        return None
    name = path[5:]
    if not DISK_NAME.fullmatch(name) or path not in native:
        return None
    if (entry.get("type") != "disk" or entry.get("children") or entry.get("pkname")
            or entry.get("ro") not in (False, 0, "0") or entry.get("rm") not in (False, 0, "0")
            or entry.get("fstype") or entry.get("pttype")
            or not isinstance(entry.get("mountpoints"), list)
            or any(entry["mountpoints"])):
        return None
    try:
        size = int(entry["size"])
        if size <= 0 or int(native[path]["size"]) != size:
            return None
        sysdev = Path("/sys/class/block") / name
        if (sysdev/"partition").exists() or any((sysdev/"holders").iterdir()) or any((sysdev/"slaves").iterdir()):
            return None
        device = (sysdev/"device").resolve(strict=True)
        # A local bus or explicitly virtual disk only. Never offer network
        # storage, USB, multipath, or an ambiguous SCSI transport.
        transport = str(entry.get("tran") or "").lower()
        bus = str(device).lower()
        if not (transport in ("ata","sata","sas","nvme") or
                (not transport or transport == "virtio") and "virtio" in bus):
            return None
        if (not bus.startswith("/sys/devices/") or "/virtual/" in bus
                or any(x in bus for x in ("/session", "/rport", "/fc_", "/usb", "/nvme-fabrics"))):
            return None
        wwn = entry.get("wwn") or ""
        if wwn and sum(1 for d in all_entries if d.get("wwn") == wwn) != 1:
            return None
        st = os.stat(path, follow_symlinks=False)
        major_minor = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
        if not stat.S_ISBLK(st.st_mode) or major_minor != entry.get("maj:min") or read(sysdev/"dev") != major_minor:
            return None
        # Non-destructive exclusive-open probe. A holder that isn't reported
        # by lsblk (e.g. a process) may make this fail; native APIs recheck too.
        fd = os.open(path, os.O_RDONLY | os.O_EXCL | os.O_CLOEXEC | os.O_NONBLOCK)
        os.close(fd)
        signatures, err = jcommand("wipefs", "--no-act", "--json",
                                   "--output", "DEVICE,OFFSET,TYPE", path, timeout=10)
        if err or not isinstance(signatures, dict) or signatures.get("signatures") != []:
            return None
        return {"path":path, "size":size, "model":str(entry.get("model") or native[path].get("model") or ""),
                "serial":str(entry.get("serial") or native[path].get("serial") or ""),
                "wwn":str(wwn), "dev":major_minor, "sysfs":str(device),
                "diskseq":read(sysdev/"diskseq"), "transport":transport}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def configured_raw_devices(kind):
    if kind != "PVE":
        return set()
    devices = set()
    for directory in (Path("/etc/pve/qemu-server"), Path("/etc/pve/lxc")):
        try:
            configs = list(directory.iterdir())
        except OSError as exc:
            raise AdminError("Cannot inspect local VM/CT configuration for raw disk references.") from exc
        for cfg in configs:
            if cfg.suffix != ".conf":
                continue
            try:
                text = cfg.read_text(errors="replace")
            except OSError as exc:
                raise AdminError("Cannot read VM/CT configuration for raw disk references.") from exc
            for match in re.finditer(r"/dev/[A-Za-z0-9_./:+-]+",text):
                # Covers direct /dev/sdX and /dev/disk/by-id passthrough.
                candidate = Path(match.group())
                try:
                    resolved = candidate.resolve(strict=True)
                except (OSError, RuntimeError):
                    # A stale direct device reference still reserves its name.
                    if DISK_NAME.fullmatch(candidate.name) and candidate.parent == Path("/dev"):
                        devices.add(str(candidate))
                    continue
                if resolved.parent == Path("/dev") and DISK_NAME.fullmatch(resolved.name):
                    devices.add(str(resolved))
    return devices


def open_raw_devices():
    """Read host process fd links for raw block devices; fail closed on access errors."""
    devices = set()
    try:
        pids = list(Path("/proc").iterdir())
        for pid in pids:
            if not pid.name.isdecimal():
                continue
            try:
                fds = list((pid/"fd").iterdir())
            except (FileNotFoundError, ProcessLookupError):
                continue
            for fd in fds:
                try:
                    info = fd.stat()
                except (FileNotFoundError, ProcessLookupError):
                    continue
                if stat.S_ISBLK(info.st_mode):
                    devices.add(f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}")
    except OSError as exc:
        raise AdminError("Cannot verify raw block-device use by local processes.") from exc
    return devices


def disk_candidates(kind, selected=None):
    provision_guard(kind)
    native = native_unused_disks(kind)
    data, err = jcommand("lsblk", "--json", "--bytes", "--paths", "--output",
                         "NAME,TYPE,SIZE,MODEL,SERIAL,WWN,RO,RM,PKNAME,FSTYPE,PTTYPE,MOUNTPOINTS,MAJ:MIN,TRAN",
                         timeout=12)
    if err or not isinstance(data, dict) or not isinstance(data.get("blockdevices"), list):
        raise AdminError("Linux block-device inventory unavailable. No disk changes allowed.")
    entries = data["blockdevices"]
    if any(not isinstance(d, dict) for d in entries):
        raise AdminError("Unexpected Linux block-device inventory.")
    raw_devices = configured_raw_devices(kind)
    open_devices = open_raw_devices()
    selected_paths = None if selected is None else {selected} if isinstance(selected,str) else set(selected)
    devices = [safe_disk_identity(d,native,entries) for d in entries
               if (selected_paths is None or d.get("name") in selected_paths)
               and d.get("name") not in raw_devices and d.get("maj:min") not in open_devices]
    return sorted((d for d in devices if d), key=lambda d:d["path"])


def provision_path(kind, name):
    return ("/mnt/pve/" if kind == "PVE" else "/mnt/datastore/") + store_id(name)


def provision_disk(kind, disk, name, mode, filesystem, register, authorized):
    provision_guard(kind)
    name = store_id(name)
    if mode not in ("directory","lvmthin") or (mode == "lvmthin" and kind != "PVE"):
        raise AdminError("Unsupported disk provisioning mode.")
    if type(register) is not bool or (mode == "directory" and filesystem not in ("ext4","xfs")):
        raise AdminError("Invalid creation parameters.")
    path = provision_path(kind,name) if mode == "directory" else None
    duplicate_storage(kind,name,path)
    if path:
        parent = Path(path).parent
        if (os.path.lexists(path) or any(m[0] == path for m in mount_table())
                or parent.resolve() != parent):
            raise AdminError("Mount path already exists or contains a symlink; choose another ID.")
    else:
        # LVM names are intentionally more restrictive here than storage IDs.
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,31}", name):
            raise AdminError("LVM-thin ID must use letters, digits, underscores or hyphens.")
        vgs, err = command("vgs","--noheadings","-o","vg_name",timeout=12)
        if err or vgs is None:
            raise AdminError("Cannot verify existing LVM volume groups.")
        if name in vgs.split():
            raise AdminError("LVM volume group already exists; choose another ID.")
    if disk not in disk_candidates(kind, disk.get("path")):
        raise AdminError("Disk identity or usage changed. Return to disk selection; no changes made.")
    device = disk["path"]
    if not DISK_NAME.fullmatch(device.removeprefix("/dev/")) or not device.startswith("/dev/"):
        raise AdminError("Invalid device.")
    if kind == "PVE":
        args = ("pvesh","create","/nodes/localhost/disks/"+mode,"--device",device,
                "--name",name,"--add_storage","1" if register else "0")
        if mode == "directory":
            args += ("--filesystem",filesystem)
    else:
        args = ("proxmox-backup-manager","disk","fs","create",name,"--disk",device[5:],
                "--filesystem",filesystem,"--add-datastore","true" if register else "false")
    # Recheck authenticated session and local console after the final probes.
    if not authorized() or not active_vt():
        raise AdminError("Authentication expired or console no longer active; request cancelled.")
    _,err = command(*args,timeout=300)
    if err:
        raise AdminError(f"Native creation failed or timed out: {err}. It may have partially completed; inspect native tasks, disk and storage before retrying.")
    # The CLI waits on the native task in supported releases. Independently
    # verify the resulting mount or pool and, if requested, registration.
    if mode == "directory":
        if not any(t == path and f == filesystem and "rw" in opts for t,f,opts in mount_table()):
            raise AdminError("Creation returned but the requested mounted filesystem was not confirmed. Inspect native tasks before retrying.")
    else:
        out,err = command("lvs","--noheadings","-o","vg_name,lv_name,lv_attr",name,timeout=15)
        if err or not any(len(parts := line.split()) == 3 and parts[0] == name and parts[2].startswith("t")
                          for line in (out or "").splitlines()):
            raise AdminError("Creation returned but the LVM thin pool was not confirmed. Inspect native tasks before retrying.")
    if register:
        field = "storage" if kind == "PVE" else "name"
        expected = "lvmthin" if mode == "lvmthin" else "dir"
        if not any(d.get(field)==name and
                   (kind != "PVE" or d.get("type")==expected) and
                   (path is None or d.get("path")==path)
                   for d in storage_configurations(kind)):
            raise AdminError("Disk prepared, but storage registration was not confirmed. Inspect configuration; do not reformat.")
    destination = path or ("LVM-thin VG " + name)
    return f"{device}: created {destination}" + (" and registered." if register else " (not registered).") + " Verify health and capacity."



# Standard ZFS layouts supported by the native creation endpoints on both
# products. RAID 10 is constrained to at least two two-disk mirrors.
ZFS_LAYOUTS = (
    ("mirror", "Mirror (RAID 1) - 2 or more disks", 2),
    ("raid10", "RAID 10 - even number of disks, minimum 4", 4),
    ("raidz", "RAIDZ1 - minimum 3 disks", 3),
    ("raidz2", "RAIDZ2 - minimum 4 disks", 4),
    ("raidz3", "RAIDZ3 - minimum 5 disks", 5),
    ("single", "Single disk (no redundancy)", 1),
)
ZFS_COMPRESSIONS = ("lz4","zstd","on","off","gzip","lzjb","zle")
ZFS_ASHIFTS = (12,13,14,15,16,9,10,11)


def zfs_pool_name(value):
    store_id(value)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,31}",value):
        raise AdminError("ZFS pool ID must use letters, digits, underscores or hyphens.")
    lower=value.lower()
    if (lower.startswith(("mirror","raidz","draid","spare")) or lower in ("log","special","dedup")
            or re.match(r"c[0-9]",lower)):
        raise AdminError("Reserved ZFS pool name. Choose another ID.")
    return value


def zfs_layout_valid(level,count):
    minimum=next((minimum for code,_,minimum in ZFS_LAYOUTS if code==level),None)
    return (minimum is not None and count>=minimum and (level!="raid10" or count%2==0)
            and (level!="single" or count==1))


def zfs_mountpoint(kind,name):
    return ("/" if kind=="PVE" else "/mnt/datastore/")+zfs_pool_name(name)


def zfs_sector_size(device):
    """Never accept ashift smaller than the kernel-reported sector sizes."""
    if not isinstance(device,str) or not device.startswith("/dev/") or not DISK_NAME.fullmatch(device[5:]):
        raise AdminError("Invalid whole-disk device.")
    sysdev=Path("/sys/class/block")/device[5:]/"queue"
    try:
        sizes=[int(read(sysdev/x)) for x in ("logical_block_size","physical_block_size")]
    except (TypeError,ValueError) as exc:
        raise AdminError(f"Cannot verify sector size of {device}.") from exc
    if any(n<512 or n>65536 or n & (n-1) for n in sizes):
        raise AdminError(f"Unsupported or unknown sector size on {device}.")
    return max(sizes)


def zfs_existing_pools():
    out,err=command("zpool","list","-H","-o","name",timeout=15)
    if err and err.strip().lower()=="no pools available":
        return set()
    if err or out is None:
        raise AdminError("Cannot verify existing ZFS pools. Check that ZFS tools and kernel support are available.")
    # zpool list returns an empty result or this informational text when
    # there are no imported pools (depending on the ZFS build).
    if out.strip().lower()=="no pools available":
        return set()
    names=out.split()
    if any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]*",x) for x in names):
        raise AdminError("Unexpected ZFS pool inventory. No changes made.")
    return set(names)


def provision_zfs(kind,disks,name,level,compression,ashift,register,authorized):
    provision_guard(kind)
    name=zfs_pool_name(name)
    if (not isinstance(disks,(list,tuple)) or not zfs_layout_valid(level,len(disks))
            or type(register) is not bool or compression not in ZFS_COMPRESSIONS
            or type(ashift) is not int or ashift not in ZFS_ASHIFTS):
        raise AdminError("Invalid ZFS layout, disk count, compression, ashift or registration parameter.")
    if any(not isinstance(d,dict) or not isinstance(d.get("path"),str) for d in disks):
        raise AdminError("Invalid disk selection.")
    paths=[d["path"] for d in disks]
    if any(not path.startswith("/dev/") or not DISK_NAME.fullmatch(path[5:]) for path in paths):
        raise AdminError("Only whole local disks can be used.")
    if len(set(paths))!=len(paths) or len({d.get("dev") for d in disks})!=len(disks) or any(not d.get("dev") for d in disks):
        raise AdminError("Duplicate or unidentified block devices in ZFS selection.")
    if len({d["wwn"] for d in disks if d.get("wwn")})!=sum(bool(d.get("wwn")) for d in disks):
        raise AdminError("Duplicate WWN in ZFS disk selection.")
    target=zfs_mountpoint(kind,name)
    duplicate_storage(kind,name,target)
    if name in zfs_existing_pools():
        raise AdminError("ZFS pool name already exists; choose another name.")
    if kind=="PVE":
        for cfg in storage_configurations(kind):
            pool=cfg.get("pool")
            if isinstance(pool,str) and (pool==name or pool.startswith(name+"/")):
                raise AdminError("A configured PVE storage already references this ZFS pool/dataset.")
    parent=Path(target).parent
    if (os.path.lexists(target) or parent.resolve()!=parent
            or any(t==target or t.startswith(target+"/") for t,_,_ in mount_table())):
        raise AdminError("ZFS mountpoint overlaps an existing path or mount; choose another name.")
    for path in paths:
        if zfs_sector_size(path)>2**ashift:
            raise AdminError(f"ashift={ashift} is too small for {path}'s reported sectors.")
    # Validate every chosen disk again, without changing the selected ordering:
    # the native RAID10 implementation groups consecutive disks into mirrors.
    current={d["path"]:d for d in disk_candidates(kind,tuple(paths))}
    if any(current.get(d["path"])!=d for d in disks):
        raise AdminError("One or more selected disk identities or usage changed. No changes made.")
    if kind=="PVE":
        args=("pvesh","create","/nodes/localhost/disks/zfs","--name",name,
              "--devices",",".join(paths),"--raidlevel",level,
              "--compression",compression,"--ashift",str(ashift),
              "--add_storage","1" if register else "0")
    else:
        args=("proxmox-backup-manager","disk","zpool","create",name,
              "--devices",",".join(p[5:] for p in paths),"--raidlevel",level,
              "--compression",compression,"--ashift",str(ashift),
              "--add-datastore","true" if register else "false")
    if not authorized() or not active_vt():
        raise AdminError("Authentication expired or console no longer active; request cancelled.")
    _,err=command(*args,timeout=300)
    if err:
        raise AdminError(f"Native ZFS creation failed or timed out: {err}. It may have partially completed; inspect native tasks and zpool status before retrying.")
    out,err=command("zpool","list","-H","-o","name,health",name,timeout=15)
    if err or not out or out.split()!=[name,"ONLINE"]:
        raise AdminError("ZFS creation returned but an ONLINE pool was not confirmed. Inspect native tasks and zpool status; do not retry blindly.")
    out,err=command("zfs","list","-H","-o","name,mountpoint,mounted,compression",name,timeout=15)
    fields=out.split() if out else []
    # ZFS may report the canonical name of a default compression level.
    accepted_compression={"on":{"on","lz4","lzjb"},"gzip":{"gzip","gzip-6"},
                          "zstd":{"zstd","zstd-3"}}.get(compression,{compression})
    if (err or len(fields)!=4 or fields[:3]!=[name,target,"yes"]
            or fields[3] not in accepted_compression
            or not any(t==target and f=="zfs" and "rw" in opts for t,f,opts in mount_table())):
        raise AdminError("Pool is ONLINE but the expected mounted ZFS dataset or compression was not confirmed. Inspect zfs list and native tasks.")
    if register:
        configs=storage_configurations(kind)
        if kind=="PVE":
            verified=any(c.get("storage")==name and c.get("type")=="zfspool" and c.get("pool")==name for c in configs)
        else:
            verified=any(c.get("name")==name and c.get("path")==target for c in configs)
        if not verified:
            raise AdminError("ZFS pool created, but storage/datastore registration was not confirmed. Inspect configuration; do not recreate the pool.")
    return f"ZFS pool {name}: ONLINE, mounted at {target}." + (" Registered." if register else " Not registered.") + " Verify zpool status and available capacity."


def local_mount_report():
    return "\n".join(f"{t} | {f} | {','.join(o)}" for t,f,o in mount_table()
                     if not t.startswith(("/proc","/sys","/dev","/run"))) or "No mounts listed."

class Screen:
    def __init__(self, win, monitor, is_console=False):
        self.win, self.monitor, self.is_console = win, monitor, is_console
        self.page = self.scroll = 0
        self.notice = ""
        self.colors = {}
        self.session_until = None

    def start(self):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.win.keypad(True)
        self.win.timeout(300)
        if curses.has_colors():
            curses.start_color()
            bg = curses.COLOR_BLACK
            for n, (name, fg, back) in enumerate((
                    ("normal", curses.COLOR_WHITE, bg), ("muted", curses.COLOR_CYAN, bg),
                    ("good", curses.COLOR_GREEN, bg), ("warn", curses.COLOR_YELLOW, bg),
                    ("accent", curses.COLOR_YELLOW, bg), ("header", curses.COLOR_BLACK, curses.COLOR_CYAN),
                    ("selected", curses.COLOR_YELLOW, bg)), 1):
                try:
                    curses.init_pair(n, fg, back)
                    self.colors[name] = curses.color_pair(n)
                except curses.error:
                    pass
        while True:
            self.draw()
            key = self.win.getch()
            if key == -1:
                continue
            if key in KEYS or key in map(ord, "12345"):
                self.page = KEYS.index(key) if key in KEYS else key - ord("1")
                self.scroll = 0
                self.notice = ""
            elif key in (curses.KEY_F6, curses.KEY_F8):
                # Compatibility for the old storage/workloads shortcuts.
                self.page, self.scroll = (3 if key == curses.KEY_F6 else 4), 0
                self.notice = ""
            elif key in (ord("r"), ord("R")):
                self.monitor.refresh()
                self.notice = "Refresh requested"
            elif key == curses.KEY_UP:
                self.scroll = max(0, self.scroll - 1)
            elif key == curses.KEY_DOWN:
                self.scroll += 1
            elif key == curses.KEY_PPAGE:
                self.scroll = max(0, self.scroll - 10)
            elif key == curses.KEY_NPAGE:
                self.scroll += 10
            elif key == curses.KEY_F10 or key in (ord("l"), ord("L")):
                self.notice = ("DEMO: login disabled" if self.monitor.demo else login_console())
            elif key == curses.KEY_F11 or key in (ord("c"), ord("C")):
                self.configure()
            elif key == curses.KEY_F12 or key in (ord("p"), ord("P")):
                self.power()
            elif not self.is_console and key in (ord("q"), ord("Q"), 27):
                return

    def modal(self, title, lines, footer="Esc: cancel", selected_line=None):
        """Redraw a self-contained screen; prevents accidental exposure of the password."""
        self.win.erase()
        h, w = self.win.getmaxyx()
        self.band(0, " KONNDCUI / " + title, "header")
        self.put(2, 2, "DEMO - no host actions" if self.monitor.demo else "LOCAL ROOT ADMINISTRATION", "accent", True)
        for i, line in enumerate(lines[:max(0,h-7)]):
            # Paint the selection in the same refresh as the rest of the
            # menu; a second refresh would briefly show it in normal colors.
            self.put(4+i, 2, line, "selected" if i == selected_line else ("normal" if i else "accent"),
                     i == 0 or i == selected_line)
        self.band(h-2, " " + footer, "header")
        self.put(h-1, 2, "Konnecta Consultoria", "muted")
        self.win.refresh()

    def ask(self, title, prompt, default="", secret=False, hint="", timeout=120):
        chars = list(default)
        deadline = time.monotonic()+timeout
        while self.wait_allowed(deadline):
            field = ("*" * len(chars)) if secret else "".join(chars)
            _, w = self.win.getmaxyx()
            self.modal(title, [prompt, "", "  " + field[-max(1,w-6):] + "_", "", hint],
                       "Enter: accept   Ctrl+U: clear   Esc: cancel")
            try:
                k = self.win.get_wch()
            except curses.error:
                continue
            if not self.still_unlocked() or k == "\x1b":
                return None
            deadline = time.monotonic()+timeout
            if k in ("\n","\r",curses.KEY_ENTER):
                return "".join(chars)
            if k in (curses.KEY_BACKSPACE,"\b","\x7f"):
                if chars:
                    chars.pop()
            elif k == "\x15":
                chars.clear()
            elif isinstance(k, str) and k.isprintable() and len(chars) < 256:
                chars.append(k)
        return None

    def choose(self, title, header, options, hint="", timeout=120, initial=0, back=False):
        cursor = initial
        deadline = time.monotonic()+timeout
        while self.wait_allowed(deadline):
            h, _ = self.win.getmaxyx()
            count = max(1,h-10)
            first = min(max(0, cursor-count+1),max(0,len(options)-count))
            lines = [header, hint, ""] + [
                (" > " if n == cursor else "   ") + str(n+1) + ". " + options[n]
                for n in range(first, min(len(options), first+count))]
            self.modal(title, lines, "Up/Down + Enter | Esc: " + ("back" if back else "lock/cancel"),
                       selected_line=3+cursor-first)
            k = self.win.getch()
            if k == -1:
                continue
            if not self.still_unlocked() or k in (27, ord("q"), ord("Q"), curses.KEY_LEFT):
                return None
            deadline = time.monotonic()+timeout
            if k in (10,13,curses.KEY_ENTER,curses.KEY_RIGHT):
                return cursor
            if k == curses.KEY_UP:
                cursor = (cursor-1) % len(options)
            elif k == curses.KEY_DOWN:
                cursor = (cursor+1) % len(options)
            elif ord("1") <= k <= ord("9") and k-ord("1") < len(options):
                return k-ord("1")
        return None

    def message(self, title, message):
        import textwrap
        _, w = self.win.getmaxyx()
        lines = textwrap.wrap(str(message), width=max(20,w-5)) or [""]
        deadline = time.monotonic()+90
        self.modal(title, lines, "Enter or Esc: continue")
        while self.wait_allowed(deadline):
            k = self.win.getch()
            if k != -1:
                return

    def confirm(self, title, prompt, exact):
        return self.ask(title, prompt, hint="Type exactly: " + exact) == exact

    def authenticated(self, mode):
        if not self.monitor.demo and (os.geteuid() != 0 or not local_vt() or not active_vt()):
            self.notice = "F11/F12 require an active local virtual console (tty1/tty2), not SSH."
            return False
        # Always authenticate afresh. Demo accepts only the published demo password.
        value = self.ask("ROOT LOGIN / " + mode, "Username: root",
                         secret=True, hint="Password (demo: demo)" if self.monitor.demo else "Enter the Linux root password")
        if value is None:
            self.notice = "Authentication cancelled."
            return False
        ok = (value == "demo") if self.monitor.demo else (active_vt() and pam_root(value))
        del value
        if not ok:
            self.message("AUTHENTICATION FAILED", "Access denied. Check the root password and PAM account policy.")
            # Rate-limit guesses even if the PAM stack has no configured delay.
            time.sleep(2)
            self.notice = "Authentication failed."
        return ok

    def hostname_menu(self):
        kind = self.monitor.kind
        demo = self.monitor.demo
        if not demo:
            guard_config(kind, rename=True)
            original_hostname = config_content("/etc/hostname")
            old = original_hostname.strip()
            if old != socket.gethostname().split(".")[0] or not hostname_valid(old):
                raise AdminError("Pending or nonstandard hostname; reboot/review manually first.")
            hosts = config_content("/etc/hosts")
        else:
            old = "pve01" if kind == "PVE" else "pbs01"
            hosts = f"127.0.0.1 localhost\n192.0.2.21 {old}.example.test {old}\n"
        new = self.ask("HOSTNAME", "New short hostname (lowercase letters, digits, hyphens)", old,
                       hint="Changes are staged for the next reboot, not applied live.")
        if new is None or new == old:
            return
        if not hostname_valid(new):
            raise AdminError("Invalid hostname (1-63 characters; no dots or leading/trailing hyphen).")
        changed_hosts = hosts_plan(hosts, old, new=new)
        if "PVE" in kind and not any(line.split() and not line.split()[0].startswith("127.") and new in line.split()
                                         for line in changed_hosts.splitlines()):
            raise AdminError("PVE requires its new hostname to resolve to a non-loopback address.")
        if not self.confirm("CONFIRM HOSTNAME", f"{old} -> {new} | reboot and certificate review required.", "SAVE"):
            return
        if demo:
            self.message("DEMO", f"Would stage hostname {new}; no files were changed.")
            return
        guard_config(kind, rename=True)
        if not self.still_unlocked():
            return
        backup = commit_files({"/etc/hostname": (original_hostname, new+"\n"), "/etc/hosts": (hosts, changed_hosts)})
        self.monitor.refresh()
        self.message("HOSTNAME STAGED", f"Saved for next reboot. Backup: {backup}. Review node name and TLS certificates after reboot.")

    def network_menu(self):
        demo = self.monitor.demo
        kind = self.monitor.kind
        if demo:
            data = "auto lo\niface lo inet loopback\n\nauto vmbr0\niface vmbr0 inet static\n    address 192.0.2.21/24\n    gateway 192.0.2.1\n    bridge-ports eno1\n"
            hostname = "pve01" if kind == "PVE" else "pbs01"
            hosts = f"127.0.0.1 localhost\n192.0.2.21 {hostname}.example.test {hostname}\n"
        else:
            guard_config(kind, rename=False)
            data = config_content("/etc/network/interfaces")
            ensure_no_includes(data)
            hosts = config_content("/etc/hosts")
            hostname = config_content("/etc/hostname").strip()
            if hostname != socket.gethostname().split(".")[0]:
                raise AdminError("Pending hostname change; reboot first.")
        _, blocks = interface_blocks(data)
        if not blocks:
            raise AdminError("No supported static IPv4 interface. DHCP/complex configurations must be edited manually.")
        names = sorted(blocks)
        index = self.choose("MANAGEMENT IP", "Select the management interface",
                            [f"{name}: {blocks[name][3]}" for name in names],
                            "Existing bridges, bonds, ports and IPv6 lines are preserved.")
        if index is None:
            return
        name = names[index]
        _, _, vals, old = blocks[name]
        gw = vals.get("gateway", (None,""))[1]
        address = self.ask("MANAGEMENT IP", f"{name}: New IPv4/CIDR", str(old),
                           hint="Example: 192.0.2.21/24")
        if address is None:
            return
        gateway = self.ask("MANAGEMENT IP", "IPv4 gateway (blank = no gateway)", gw,
                           hint="Use Ctrl+U to clear the existing value.")
        if gateway is None:
            return
        updated, oldip, newip = network_plan(data, name, address, gateway)
        changed_hosts = hosts_plan(hosts, hostname, old_ip=oldip, new_ip=newip) if oldip != newip else hosts
        if updated == data and changed_hosts == hosts:
            return
        if not self.confirm("CONFIRM NETWORK",
                            f"{name}: {old} -> {address}. Gateway: {gateway or 'none'}. Reboot required.",
                            "SAVE"):
            return
        if demo:
            self.message("DEMO", f"Would stage {name}: {address}; no files changed.")
            return
        guard_config(kind, rename=False)
        if not self.still_unlocked():
            return
        backup = commit_files({"/etc/network/interfaces": (data, updated), "/etc/hosts": (hosts, changed_hosts)})
        self.monitor.refresh()
        self.message("NETWORK STAGED", f"Saved for next reboot. Backup: {backup}. Verify IP uniqueness, VLAN and access before reboot.")

    def still_unlocked(self):
        if self.session_until is None:
            return True
        if time.monotonic() >= self.session_until or (not self.monitor.demo and not active_vt()):
            self.session_until = 0
            return False
        return True

    def wait_allowed(self, deadline):
        allowed = time.monotonic() < deadline and self.still_unlocked()
        if not allowed and self.session_until is not None:
            # A timed-out or backgrounded administrative session cannot return to its parent.
            self.session_until = 0
        return allowed

    def working(self, title, text="Running command. Please wait..."):
        self.modal(title, [text], "Operation in progress")

    def report(self, title, output):
        """Authenticated scrollable output reader, without a shell or external pager."""
        import textwrap
        position = 0
        deadline = time.monotonic()+90
        raw = str(output).splitlines() or ["No output"]
        while self.wait_allowed(deadline):
            h,w = self.win.getmaxyx()
            if h < 12 or w < 44:
                self.modal(title,["Resize terminal to at least 44x12."],"Esc: back")
                k=self.win.getch()
                if k in (27,ord("q"),ord("Q")):
                    return
                continue
            width = max(20,w-5)
            lines = []
            for item in raw:
                lines.extend(textwrap.wrap(clean(item),width=width,replace_whitespace=False,
                                           drop_whitespace=False) or [""])
            count = max(1,h-7)
            position = min(position,max(0,len(lines)-count))
            self.modal(title,lines[position:position+count],
                       f"Up/Down PgUp/PgDn | {position+1}-{min(len(lines),position+count)}/{len(lines)} | Esc: back")
            k=self.win.getch()
            if k in (27,ord("q"),ord("Q"),curses.KEY_LEFT,10,13,curses.KEY_ENTER):
                return k in (10,13,curses.KEY_ENTER)
            if k == curses.KEY_UP:
                position=max(0,position-1)
            elif k == curses.KEY_DOWN:
                position+=1
            elif k == curses.KEY_PPAGE:
                position=max(0,position-count)
            elif k == curses.KEY_NPAGE:
                position+=count
            elif k == curses.KEY_HOME:
                position=0
            elif k == curses.KEY_END:
                position=max(0,len(lines)-count)
            if k != -1:
                deadline=time.monotonic()+90

    def action(self, function):
        try:
            if self.still_unlocked():
                function()
        except (AdminError, OSError, ValueError) as exc:
            self.message("OPERATION NOT COMPLETED", str(exc))

    def submenu(self, title, options, handlers, hint=""):
        """Re-enter the same menu after an action; Escape/Back returns to its parent."""
        cursor=0
        while self.still_unlocked():
            selected=self.choose(title,"Authenticated as root",options+["Back to main menu"],
                                 hint() if callable(hint) else hint,timeout=90,initial=cursor,back=True)
            if selected is None or selected==len(options):
                return
            cursor=selected
            self.action(handlers[selected])

    def configure_network(self):
        self.submenu("CONFIGURATION > NETWORK & IDENTITY",
                     ["Configure hostname","Configure management IPv4 / gateway",
                      "Show current DNS / routes","Test management network",
                      "Ping a custom IP","Resolve a hostname"],
                     [self.hostname_menu,self.network_menu,self.show_network,self.test_network,
                      self.custom_ping,self.resolve_name],
                     "Network changes are staged for reboot; cluster/Ceph guards apply.")

    def show_network(self):
        if self.monitor.demo:
            data=self.monitor.snapshot()[0]["network"]
        else:
            self.working("NETWORK")
            data=network_info(self.monitor.kind)
        self.report("NETWORK / DNS", "\n".join(f"{r[0]}: {r[1]}" for r in data.get("rows",[])))

    def test_network(self):
        if self.monitor.demo:
            text="Gateway 192.0.2.1: 2/2 replies (sample)\nResolver 192.0.2.53: 2/2 replies (sample)\nLocal hostname: 192.0.2.21 (sample)"
        else:
            self.working("MANAGEMENT NETWORK TEST","Testing routes, configured resolvers and hostname...")
            text=management_test()
        self.report("MANAGEMENT NETWORK TEST",text)

    def custom_ping(self):
        value=self.ask("PING","Destination IPv4 or IPv6 address",hint="Two packets; ICMP replies are not proof of service health.")
        if value is None:
            return
        if self.monitor.demo:
            try:
                ipaddress.ip_address(value)
            except ValueError:
                raise AdminError("Enter a valid IP address.")
            text=f"{value}: simulated ping; no packets sent."
        else:
            self.working("PING")
            text=ping_target(value)
        self.report("PING",text)

    def resolve_name(self):
        value=self.ask("NAME RESOLUTION","Hostname to resolve",hint="Uses system NSS (hosts/DNS), with timeout.")
        if value is None:
            return
        value=valid_dns_name(value)
        self.working("NAME RESOLUTION")
        self.report("NAME RESOLUTION",f"{value}: simulated lookup" if self.monitor.demo else report_command("getent","ahosts",value,timeout=8))

    def configure_services(self):
        kind=self.monitor.kind
        demo=self.monitor.demo
        def status():
            top="standalone" if demo else topology(kind)
            ssh="stopped / not enabled (sample)" if demo else ssh_state()[0]
            return f"{top.upper()} | SSH: {ssh}"
        self.submenu("CONFIGURATION > SERVICES & SSH",
                     ["Show service status","Enable SSH","Disable SSH (standalone default)",
                      "Restart management service"],
                     [self.show_services,lambda: self.change_ssh(True),lambda: self.change_ssh(False),self.service_recovery],
                     status)

    def show_services(self):
        if self.monitor.demo:
            data=self.monitor.snapshot()[0]["services"]
        else:
            self.working("SERVICE STATUS")
            data=services_info(self.monitor.kind)
        self.report("SERVICE STATUS","\n".join(f"{r[0]}: {r[1]}" for r in data.get("rows",[])))

    def change_ssh(self, enable):
        kind=self.monitor.kind
        demo=self.monitor.demo
        if not enable and not demo and topology(kind)!="standalone":
            raise AdminError("Cannot disable SSH: cluster membership is present or unknown.")
        verb="ENABLE" if enable else "DISABLE"
        if not self.confirm("SSH SERVICE",f"{verb} SSH persistently? Remote access may change.",verb):
            return
        if not self.still_unlocked():
            return
        self.working("SSH SERVICE")
        result="DEMO - no host actions" if demo else set_ssh(kind,enable)
        self.monitor.refresh()
        self.message("SSH",result)

    def service_recovery(self):
        kind=self.monitor.kind
        choices=recovery_choices(kind)
        if not choices:
            raise AdminError("Management services unavailable.")
        idx=self.choose("SERVICE RECOVERY","Select a single management service to restart",
                        choices,"Never restarts Corosync, HA, cluster filesystem or Ceph.",back=True)
        if idx is None:
            return
        service=choices[idx]
        if self.confirm("RESTART SERVICE",f"Restart {service}? May interrupt management or jobs.","RESTART") and self.still_unlocked():
            self.working("SERVICE RECOVERY",f"Restarting {service}...")
            self.message("SERVICE RECOVERY",f"DEMO: would restart {service}" if self.monitor.demo else recover_service(kind,service))
            self.monitor.refresh()

    def configure_storage(self):
        options=["Configured storage","Local filesystem capacity","Disks & SMART",
                 "ZFS / LVM / Ceph / multipath"]
        handlers=[self.storage_inventory,lambda:self.storage_report("LOCAL CAPACITY","df","-h","-l","-T",timeout=12),
                  self.disk_menu,self.pool_menu]
        if "PVE" in self.monitor.kind:
            options.append("Probe PVE storage status")
            handlers.append(self.probe_storage)
        if self.monitor.kind in ("PVE","PBS"):
            options.append("Register storage / datastore")
            handlers.append(self.storage_registration)
            options.append("Provision new disk")
            handlers.append(self.provision_menu)
        self.submenu("CONFIGURATION > STORAGE",options,handlers,
                     "Diagnostics, registration and provisioning of unused disks only.")

    def disk_menu(self):
        self.submenu("STORAGE > DISKS & SMART",["Disks, filesystems & mounts","SMART health (selected disk)"],
                     [self.storage_disks,self.storage_smart],"Read-only disk diagnostics.")

    def pool_menu(self):
        self.submenu("STORAGE > POOLS",
                     ["ZFS pool status","LVM / LVM-thin inventory","Ceph health / OSDs","Multipath mappings"],
                     [lambda:self.storage_report("ZFS POOLS","zpool","status","-P"),
                      lambda:self.storage_report("LVM VOLUMES","lvs","-a","-o","vg_name,lv_name,lv_size,lv_attr,data_percent,metadata_percent"),
                      lambda:self.storage_report("CEPH HEALTH","ceph","-s"),
                      lambda:self.storage_report("MULTIPATH","multipath","-ll")],
                     "Read-only; tools must already be installed.")

    def probe_storage(self):
        if self.confirm("STORAGE STATUS","Query PVE storage status? Unreachable remote storage may time out.","PROBE"):
            self.storage_report("PVE STORAGE STATUS","pvesm","status",timeout=15)

    def storage_registration(self):
        if self.monitor.kind=="PVE":
            options=["Register existing local directory","Add NFS storage"]
            handlers=[lambda:self.register_storage("dir"),lambda:self.register_storage("nfs")]
        elif self.monitor.kind=="PBS":
            options=["Register new local PBS datastore"]
            handlers=[lambda:self.register_storage("datastore")]
        else:
            raise AdminError("Storage registration unavailable for this product.")
        self.submenu("STORAGE > REGISTER",options,handlers,"Standalone only. No pool initialization or deletion.")

    def provision_menu(self):
        kind=self.monitor.kind
        options=["Create Directory (format and mount disk)" if kind=="PVE" else "Create filesystem / PBS datastore"]
        handlers=[lambda:self.provision_new_disk("directory")]
        if kind=="PVE":
            options.append("Create LVM-thin (local VM / CT storage)")
            handlers.append(lambda:self.provision_new_disk("lvmthin"))
        options.append("Create ZFS pool (one or more disks)")
        handlers.append(self.provision_zfs_menu)
        self.submenu("STORAGE > PROVISION NEW DISK",options,handlers,
                     "Standalone only. Existing signatures, partitions and busy disks are refused.")

    def provision_zfs_menu(self):
        kind=self.monitor.kind
        demo=self.monitor.demo
        title="CREATE ZFS POOL"
        self.working(title,"Checking unused disks and filesystem signatures...")
        disks=([{"path":"/dev/sd"+chr(98+i),"size":536870912000,"model":"QEMU HARDDISK",
                 "serial":f"demo-scsi{i+1}","wwn":""} for i in range(6)]
               if demo else disk_candidates(kind))
        if not disks:
            raise AdminError("No eligible blank local disks for ZFS.")
        layouts=[(level,label) for level,label,minimum in ZFS_LAYOUTS if len(disks)>=minimum]
        idx=self.choose(title,"Select ZFS layout",[label for _,label in layouts],
                        "Only layouts possible with the available unused disks are shown.",back=True)
        if idx is None:
            return
        level,label=layouts[idx]
        selected=[]
        cursor=1
        while self.still_unlocked():
            labels=[f"Continue ({len(selected)} selected)"]+[
                f"[{str(selected.index(i)+1) if i in selected else ' '}] {d['path']} | {human_bytes(d['size'])} | {d['model']} | {d['serial'] or d['wwn'] or 'no serial'}"
                for i,d in enumerate(disks)]
            idx=self.choose(title, f"{label}: select disks",
                            labels,"Enter toggles a disk; numbers in brackets show selection order. Esc cancels.",
                            initial=cursor,back=True)
            if idx is None:
                return
            cursor=idx
            if idx==0:
                if zfs_layout_valid(level,len(selected)):
                    break
                self.message(title,"Invalid disk count for the selected layout. Select additional disks or remove a disk to meet the requirement.")
            elif idx-1 in selected:
                selected.remove(idx-1)
            else:
                if level=="single" and selected:
                    self.message(title,"The native single-disk mode accepts exactly one disk. Unselect the first disk before selecting another.")
                else:
                    selected.append(idx-1)
        if not self.still_unlocked():
            return
        chosen=[disks[i] for i in selected]
        name=self.ask(title,"New ZFS pool / storage name","zfs-local",hint="Use a unique pool and storage ID.")
        if name is None:
            return
        zfs_pool_name(name)
        idx=self.choose(title,"Compression",list(ZFS_COMPRESSIONS),"LZ4 is the default choice. Select the dataset compression.",back=True)
        if idx is None:
            return
        compression=ZFS_COMPRESSIONS[idx]
        minimum=max(zfs_sector_size(d["path"]) for d in chosen) if not demo else 4096
        ashifts=[a for a in ZFS_ASHIFTS if 2**a>=minimum]
        if not ashifts:
            raise AdminError("No valid ashift for the selected disks' sector sizes.")
        idx=self.choose(title,"ashift (sector-size alignment)",[f"{a} ({2**a} bytes)" for a in ashifts],
                        f"Largest reported sector: {minimum} bytes. ashift cannot be changed for existing vdevs.",back=True)
        if idx is None:
            return
        ashift=ashifts[idx]
        idx=self.choose(title,"Register with Proxmox?",
                        ["Create and register ZFS storage" if kind=="PVE" else "Create and register PBS datastore",
                         "Create pool only (no registration)"],back=True)
        if idx is None:
            return
        register=idx==0
        target=zfs_mountpoint(kind,name)
        lines=[f"Pool: {name}",f"Layout: {label}",f"Compression: {compression} | ashift: {ashift}",
               f"Mountpoint: {target}",f"Registration: {'yes' if register else 'no'}",
               f"Disks: {len(chosen)} (listed in selected order)",""]
        for n,d in enumerate(chosen,1):
            lines.extend([f"{n}. {d['path']} | {human_bytes(d['size'])} | {d['model']}",
                          f"   Serial: {d['serial'] or '(not reported)'} | WWN: {d['wwn'] or '(not reported)'}"])
        if level=="raid10":
            lines.append("Mirror pairs: "+", ".join(f"{chosen[i]['path']} + {chosen[i+1]['path']}" for i in range(0,len(chosen),2)))
        if level=="single":
            lines.append("WARNING: no redundancy. Losing ANY selected disk can destroy the entire pool.")
        if len({d["size"] for d in chosen})>1:
            lines.append("WARNING: mixed disk sizes; redundancy groups may be limited by their smallest disk.")
        lines+=["","WARNING: all contents of every selected disk will be destroyed.",
                "Use only new, dedicated, local disks; never use SAN LUNs.",
                "Enter proceeds to typed confirmation; Esc cancels."]
        if not self.report(title+" / REVIEW","\n".join(lines)) or not self.still_unlocked():
            return
        if not self.confirm(title,f"DESTROY CONTENTS OF {len(chosen)} DISKS? Create pool {name}.","ERASE "+name) or not self.still_unlocked():
            return
        self.working(title,"Rechecking every selected disk and creating ZFS via Proxmox. Do not interrupt.")
        result=(f"DEMO: would create ZFS pool {name} ({level}) on {len(chosen)} disks" + (" and register." if register else ".")
                if demo else provision_zfs(kind,chosen,name,level,compression,ashift,register,self.still_unlocked))
        self.monitor.refresh()
        self.message(title,result)

    def provision_new_disk(self,mode):
        kind=self.monitor.kind
        demo=self.monitor.demo
        title="CREATE LVM-THIN" if mode=="lvmthin" else "CREATE DIRECTORY"
        self.working(title,"Checking unused disks and filesystem signatures...")
        disks=([{"path":"/dev/sdb","size":214748364800,"model":"QEMU HARDDISK","serial":"demo-scsi1","wwn":""},
                {"path":"/dev/sdc","size":536870912000,"model":"QEMU HARDDISK","serial":"demo-scsi2","wwn":""}]
               if demo else disk_candidates(kind))
        if not disks:
            raise AdminError("No eligible blank local disks. Disks with partitions, signatures, uncertain transport or usage are excluded.")
        idx=self.choose(title,"Select an unused whole disk",
                        [f"{d['path']} | {human_bytes(d['size'])} | {d['model']} | {d['serial'] or d['wwn'] or 'no serial'}" for d in disks],
                        "All existing contents on the selected disk will be lost.",back=True)
        if idx is None:
            return
        disk=disks[idx]
        name=self.ask(title,"New storage / volume name","local-thin2" if mode=="lvmthin" else "disk2",
                      hint="Use a new, unique name.")
        if name is None:
            return
        store_id(name)
        fs=None
        if mode=="directory":
            idx=self.choose(title,"Filesystem",["ext4","XFS"],"The entire selected disk will be formatted.",back=True)
            if idx is None:
                return
            fs=("ext4","xfs")[idx]
        idx=self.choose(title,"Register with Proxmox?",
                        ["Create and register storage" if kind=="PVE" else "Create and register datastore","Create only (no registration)"],
                        "This uses the native Proxmox disk creation API.",back=True)
        if idx is None:
            return
        register=idx==0
        destination=provision_path(kind,name) if mode=="directory" else "LVM-thin VG "+name
        # A scrollable review includes stable identifiers and the destructive
        # effect, even on terminals where a long single-line prompt would clip.
        if not self.report(title+" / REVIEW",
                    f"Disk: {disk['path']} | {human_bytes(disk['size'])}\nModel: {disk['model']}\n"
                    f"Serial: {disk['serial'] or '(not reported)'}\nWWN: {disk['wwn'] or '(not reported)'}\n"
                    f"Destination: {destination}\nFilesystem: {fs or 'LVM thin pool'}\n"
                    f"Registration: {'yes' if register else 'no'}\n\n"
                    "WARNING: formatting destroys all contents of the selected disk. "
                    "Confirm it is new, local and not used on another host. "
                    "Enter proceeds to typed confirmation; Esc cancels."):
            return
        if not self.still_unlocked():
            return
        if not self.confirm(title,f"DESTROY CONTENTS OF {disk['path']}? Create {name}.","ERASE "+disk["path"]):
            return
        if not self.still_unlocked():
            return
        self.working(title,"Rechecking disk identity and creating via Proxmox. Do not interrupt.")
        result=(f"DEMO: would create {destination} on {disk['path']}"+(" and register." if register else ".")
                if demo else provision_disk(kind,disk,name,mode,fs,register,self.still_unlocked))
        self.monitor.refresh()
        self.message(title,result)

    def storage_inventory(self):
        demo=self.monitor.demo
        kind=self.monitor.kind
        if demo:
            rows=self.monitor.snapshot()[0]["storage"]["rows"]
            text="\n".join(f"{r[0]}: {r[1]}" for r in rows)
        else:
            self.working("STORAGE CONFIGURATION")
            groups=[]
            for prod in ("PVE","PBS"):
                if prod in kind:
                    for item in storage_configurations(prod):
                        name=item.get("storage") or item.get("name","?")
                        # Don't display arbitrary configuration objects (may contain secrets).
                        groups.append(f"{prod}: {name} | {item.get('type','datastore')} | {item.get('path','')} | disabled={item.get('disable',0)}")
            text="\n".join(groups) or "No configured storage."
            text+="\n\nMounted filesystem table (no remote stat):\n"+local_mount_report()
        self.report("STORAGE CONFIGURATION",text)

    def storage_disks(self):
        self.storage_report("DISKS & FILESYSTEMS","lsblk","-o","NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS,MODEL,SERIAL")

    def storage_report(self,title,*args,timeout=12):
        self.working(title)
        demo_output={
            "zpool":"pool: rpool\nstate: ONLINE\n  mirror-0 ONLINE (sample)",
            "lvs":"VG LV LSize Attr Data% Meta%\npve data 200g twi-a-tz-- 35.0 2.1 (sample)",
            "ceph":"HEALTH_OK\n24 OSDs up/in (sample)",
            "multipath":"mpatha (sample) dm-1\n  active ready running",
            "lsblk":"sda 1.8T disk Enterprise SSD (sample)\n  sda1 1.8T part ext4 /mnt/data",
            "pvesm":"Name Type Status Total Used Available\nlocal dir active 100G 24G 76G (sample)",
            "df":"Filesystem Type Size Used Avail Mounted on\n/dev/sda1 ext4 200G 32G 168G /mnt/data (sample)",
        }
        text=demo_output.get(args[0],"Simulated command result") if self.monitor.demo else report_command(*args,timeout=timeout)
        self.report(title,text)

    def storage_smart(self):
        demo=self.monitor.demo
        if demo:
            names=["sda","sdb"]
        else:
            data,err=jcommand("lsblk","-d","-J","-o","NAME,TYPE")
            if err or not isinstance(data,dict):
                raise AdminError("Cannot enumerate block devices.")
            names=[d["name"] for d in data.get("blockdevices",[]) if d.get("type")=="disk" and re.fullmatch(r"[A-Za-z0-9_-]+",str(d.get("name","")))]
        if not names:
            raise AdminError("No disks detected.")
        idx=self.choose("SMART","Select disk (read-only health and attributes)",["/dev/"+n for n in names],
                        "Does not run SMART tests; skips sleeping SATA disks where supported.",back=True)
        if idx is None:
            return
        self.working("SMART")
        text="SMART overall-health: PASSED (sample)\nTemperature: 32 C (sample)" if demo else report_command("smartctl","-n","standby,0","-H","-A","/dev/"+names[idx],timeout=15)
        self.report("SMART / "+names[idx],text)

    def register_storage(self,mode):
        kind=self.monitor.kind
        demo=self.monitor.demo
        if not demo and topology(kind)!="standalone":
            raise AdminError("Storage registration is restricted to verified standalone hosts.")
        title="ADD NFS" if mode=="nfs" else "REGISTER PBS DATASTORE" if mode=="datastore" else "ADD DIRECTORY"
        name=self.ask(title,"New storage ID","local-extra" if mode=="dir" else "backup-store" if mode=="datastore" else "nfs-extra")
        if name is None:
            return
        store_id(name)
        server=export=None
        if mode=="nfs":
            server=self.ask(title,"NFS server IP or hostname","192.0.2.40" if demo else "",hint="Enter the actual NFS host.")
            if server is None:
                return
            export=self.ask(title,"Export path","/export/backup" if demo else "",hint="Example: /export/backup")
            if export is None:
                return
            try:
                ipaddress.ip_address(server)
            except ValueError:
                valid_dns_name(server)
            simple_absolute_path(export)
            path="/mnt/pve/"+name
        else:
            path=self.ask(title,"Existing dedicated, empty directory","/mnt/data/"+name if demo else "",
                          hint="Only an already-mounted local ext4/XFS/ZFS filesystem, not root.")
            if path is None:
                return
            simple_absolute_path(path)
            if not demo:
                local_empty_storage_directory(path)
        content="backup"
        if kind=="PVE":
            idx=self.choose(title,"Content type",["Backup","ISO & container templates","VM images & containers"],
                            "Only selected content types will be enabled.",back=True)
            if idx is None:
                return
            content=("backup","iso,vztmpl","images,rootdir")[idx]
        detail=f"{name}: {server}:{export} -> {path}" if mode=="nfs" else f"{name}: {path}"
        if not self.confirm(title,detail+" | register, no disk format","ADD") or not self.still_unlocked():
            return
        self.working(title,"Native storage tool running. Do not interrupt.")
        msg=f"DEMO: would register {detail}" if demo else storage_add(kind,name,path,mode,server,export,content)
        self.monitor.refresh()
        self.message("STORAGE",msg)

    def configure_diagnostics(self):
        self.submenu("CONFIGURATION > DIAGNOSTICS",
                     ["Test management network","Interface counters & MTU","Ping a custom IP","Resolve a hostname",
                      "Cluster / Corosync status","Ceph health","Local disk inventory"],
                     [self.test_network,lambda:self.storage_report("LINK COUNTERS","ip","-s","-d","link"),
                      self.custom_ping,self.resolve_name,self.cluster_report,
                      lambda:self.storage_report("CEPH HEALTH","ceph","-s"),self.storage_disks],
                     "Read-only checks; commands are run only when selected.")

    def cluster_report(self):
        if "PVE" not in self.monitor.kind:
            raise AdminError("Corosync status applies to PVE.")
        self.working("CLUSTER")
        text="Quorate: Yes\nNodes: 3 (sample)" if self.monitor.demo else report_command("pvecm","status",timeout=6)+"\n\n"+report_command("corosync-cfgtool","-s",timeout=6)
        self.report("CLUSTER / COROSYNC",text)

    def configure_logs(self):
        units=list(dict.fromkeys(recovery_choices(self.monitor.kind)+
              (["pve-cluster","corosync","pve-ha-lrm"] if "PVE" in self.monitor.kind else [])))
        options=["System journal (current boot)","Kernel journal","Warnings and errors"]
        handlers=[lambda:self.journal_report("SYSTEM JOURNAL"),
                  lambda:self.journal_report("KERNEL JOURNAL","-k"),
                  lambda:self.journal_report("WARNINGS & ERRORS","-p","warning")]
        for unit in units:
            options.append(unit+".service")
            handlers.append(lambda u=unit:self.journal_report(u.upper(),"-u",u+".service"))
        self.submenu("CONFIGURATION > LOGS",options,handlers,
                     "Last 150 messages, current boot. Scroll using arrows or PgUp/PgDn.")

    def journal_report(self,title,*filters):
        self.working(title)
        text="2026-12-19 12:00:01 sample INFO Console started\n2026-12-19 12:00:02 sample INFO Management service ready" if self.monitor.demo else report_command("journalctl","-b","--no-pager","-n","150","-o","short-iso",*filters,timeout=8)
        self.report(title,text)

    def configure(self):
        self.session_until=None
        if not self.authenticated("CONFIGURATION"):
            return
        self.session_until=time.monotonic()+300
        cursor=0
        options=["Network & hostname","Services & SSH","Storage management","Diagnostics","System logs","Lock and return to dashboard"]
        handlers=[self.configure_network,self.configure_services,self.configure_storage,self.configure_diagnostics,self.configure_logs]
        try:
            while self.still_unlocked():
                option=self.choose("CONFIGURATION","Authenticated as root",options,
                                   "Select a category. Enter opens a submenu; Esc locks.",timeout=90,initial=cursor)
                if option is None or option==len(handlers):
                    break
                cursor=option
                self.action(handlers[option])
        finally:
            self.session_until=None
            self.notice="Configuration locked. F11 to authenticate again."

    def power(self):
        self.session_until=None
        if not self.authenticated("POWER"):
            return
        self.session_until=time.monotonic()+120
        try:
            self.power_menu()
        finally:
            self.session_until=None

    def power_menu(self):
        option = self.choose("POWER", "Authenticated as root",
                             ["Cancel / lock", "Reboot host", "Shut down host"],
                             "Check running VMs, PBS jobs, HA and quorum before power operations.")
        if option is None or option == 0:
            self.notice = "Power menu locked."
            return
        action = "reboot" if option == 1 else "poweroff"
        expected = action.upper()
        if not self.confirm("CONFIRM " + expected, "This will interrupt the host and its workloads.", expected):
            self.notice = "Power operation cancelled."
            return
        if self.monitor.demo:
            self.message("DEMO", f"Would request {action}; no host action taken.")
            self.notice = "DEMO: no power request issued."
            return
        if not self.still_unlocked() or os.geteuid() != 0 or not local_vt() or not active_vt():
            self.notice = "Local root console required."
            return
        _, err = command("systemctl", action, timeout=12)
        if err:
            self.message("POWER REQUEST FAILED", err)
        else:
            self.notice = f"{expected} request accepted by systemd."

    def put(self, y, x, value, style="normal", bold=False, limit=None):
        h, w = self.win.getmaxyx()
        if y < 0 or y >= h or x < 0 or x >= w - 1:
            return
        value = clean(value)
        # Keep only printable ASCII in the console: predictable cell widths.
        value = unicodedata.normalize("NFKD", value).encode("ascii", "replace").decode()
        max_len = w - x - 1 if limit is None else min(limit, w - x - 1)
        if max_len <= 0:
            return
        if len(value) > max_len and max_len > 3:
            value = value[:max_len - 3] + "..."
        try:
            self.win.addnstr(y, x, value, max_len,
                             self.colors.get(style, 0) | (curses.A_BOLD if bold else 0))
        except curses.error:
            pass

    def band(self, y, text, style):
        _, w = self.win.getmaxyx()
        self.put(y, 0, text.ljust(max(0, w - 1)), style, True)

    def headline_rows(self, data):
        host = data.get("host", {}).get("rows", [])
        # Essential host metrics first, followed by workload and network facts.
        essentials = [r for r in host if r[0] not in ("Kernel", "CPU", "Swap used")]
        rows = essentials.copy()
        net = data.get("network", {})
        urls = net.get("urls", [])
        if urls:
            rows.append(row("Web URL (candidate)", urls[0], "accent"))
            if len(urls) > 1:
                rows.append(row("Other URL candidates", "Network page lists all", "muted"))
        elif net:
            rows.append(row("Web URL (candidate)", "No usable global address", "warn"))
        else:
            rows.append(row("Web URL (candidate)", "Collecting...", "muted"))
        rows += data.get("workloads", {}).get("summary", [])
        ceph = [r for r in data.get("storage", {}).get("rows", []) if r[0] == "Ceph health"]
        rows += ceph
        if not rows:
            rows = [row("Status", "Collecting host data...", "muted")]
        rows += [r for r in host if r not in essentials]
        return rows

    def draw(self):
        win = self.win
        win.erase()
        h, w = win.getmaxyx()
        if h < 12 or w < 44:
            self.put(0, 0, "KonnDCUI: resize terminal (min 44x12)")
            self.put(1, 0, "Ctrl+Alt+F2: login console")
            win.refresh()
            return
        data, busy = self.monitor.snapshot()
        kind = self.monitor.kind
        label = {"PVE": "Proxmox VE", "PBS": "Proxmox Backup Server",
                 "PVE+PBS": "Proxmox VE + PBS", "Linux": "Linux host"}[kind]
        name = "pve01" if self.monitor.demo and kind == "PVE" else "pbs01" if self.monitor.demo else socket.gethostname()
        self.band(0, f" KONNDCUI  /  {label}", "header")
        right = f"v{VERSION} "
        if w >= 55:
            self.put(0, w-len(right)-1, right, "header", True)
        self.put(1, 2, f"{name}  |  {'DEMO - fictional data' if self.monitor.demo else 'LOCAL CONSOLE - READ ONLY'}", "accent", True)
        tabs = TABS
        x = 1
        if sum(len(tab)+3 for tab in tabs) + 1 > w:
            self.put(3, 1, f"[{tabs[self.page]}]   F1-F5: switch page", "selected", True)
            tabs = ()
        for i, tab in enumerate(tabs):
            if x + len(tab) + 2 >= w:
                break
            self.put(3, x, " " + tab + " ", "selected" if i == self.page else "muted", True)
            x += len(tab) + 3
        self.put(4, 1, "-" * (w - 2), "muted")
        section_key = ("host", "network", "services", "storage", "workloads")[self.page]
        selected = data.get(section_key)
        if self.page == 0:
            rows = self.headline_rows(data)
        elif selected:
            rows = selected["rows"].copy()
            if self.page == 1:
                rows = [row("Web URL (candidate)", u, "accent") for u in selected.get("urls", [])] + rows
            if self.page == 3:
                rows = [row("Scope", "Local disks / pool health / configured stores", "muted")] + rows
            if self.page == 4:
                rows = [row("Scope", "Reported resources / recent tasks (not a backup audit)", "muted")] + rows
        else:
            rows = [row("Status", "Collecting data...", "muted")]
        updated = selected.get("at") if selected else None
        age = int(time.time() - updated) if updated else None
        stamp = "collecting..." if age is None else f"updated {max(age, 0)}s ago"
        if age is not None and age > 2 * INTERVAL:
            stamp += " [STALE]"
        self.put(5, 2, PAGES[self.page], "accent", True)
        if w >= 60:
            self.put(5, max(25, w - len(stamp) - 2), stamp, "warn" if age is not None and age > 2 * INTERVAL else "muted")
        visible = max(1, h - 11)
        self.scroll = min(self.scroll, max(0, len(rows) - visible))
        split = min(29, max(16, w // 3))
        for i, (title, value, style) in enumerate(rows[self.scroll:self.scroll+visible]):
            y = 7 + i
            self.put(y, 2, title, "muted", limit=split-3)
            self.put(y, split, value, style, style in ("good", "warn", "accent"))
        if len(rows) > visible:
            self.put(h-4, 2, f"Rows {self.scroll+1}-{min(self.scroll+visible, len(rows))}/{len(rows)} | Up/Down/PgUp/PgDn", "muted")
        else:
            self.put(h-4, 2, "Refreshing..." if busy else "R Refresh   |   Ctrl+Alt+F2: Linux login", "muted")
        self.put(h-3, 2, self.notice or ("F10 Login | F11 Configure | F12 Power" + ("" if self.is_console else " | Q Quit")), "accent")
        self.band(h-2, " " + "  ".join(TABS), "header")
        self.put(h-1, 2, "Konnecta Consultoria | F11 Configure (C) | F12 Power (P)", "muted")
        win.refresh()


def admin():
    if os.geteuid() != 0 or not sys.stdin.isatty() or not sys.stdout.isatty():
        print("This mode requires an authenticated root shell and an interactive terminal.", file=sys.stderr)
        return 1
    if tty_is_console():
        print("Use an authenticated shell on tty2 or SSH, not the dashboard.")
        return 1
    while True:
        print("\nKonnDCUI | authenticated local administration")
        print("1. Network diagnostics (read only)")
        print("2. Reboot host")
        print("3. Power off host")
        print("0. Return to shell")
        try:
            c = input("Select: ").strip()
            if c == "0":
                return 0
            if c == "1":
                info = network_info(product())
                for label, value, _ in info["rows"]:
                    print(f"{clean(label)}: {clean(value)}")
                print("\nNetwork configuration is not changed by KonnDCUI in this shell menu.")
                print("Review /etc/network/interfaces and /etc/resolv.conf via the authenticated shell.")
                continue
            if c not in ("2", "3"):
                continue
            action = "reboot" if c == "2" else "poweroff"
            hostname = socket.gethostname()
            print(f"WARNING: {action} will interrupt this host, its VMs/CTs or backup tasks.")
            print("Check HA, quorum, running workloads and backup jobs before continuing.")
            expected = f"{action.upper()} {hostname}"
            if input(f"Type exactly '{clean(expected)}' to proceed: ") != expected:
                print("Cancelled.")
                continue
            _, err = command("systemctl", action, timeout=10)
            if err:
                print(f"Power request failed or result unknown: {err}")
                return 1
            print("Power request accepted by systemd.")
            return 0
        except (EOFError, KeyboardInterrupt):
            print("\nCancelled.")
            return 0


def main():
    p = argparse.ArgumentParser(description="KonnDCUI - local Proxmox console")
    p.add_argument("--version", action="version", version=f"KonnDCUI {VERSION}")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--demo", choices=["pve", "pbs"], help="Use fictional data; no host actions")
    mode.add_argument("--console", action="store_true", help="Managed tty1 dashboard")
    mode.add_argument("--admin", action="store_true", help="Separate authenticated root-shell menu")
    p.add_argument("--snapshot", action="store_true", help="Print one JSON snapshot instead of curses")
    args = p.parse_args()
    if args.admin:
        if args.snapshot:
            p.error("--snapshot cannot be combined with --admin")
        return admin()
    if args.console and (args.snapshot or not tty_is_console() or os.geteuid() != 0):
        p.error("--console requires root and /dev/tty1")
    kind = args.demo.upper() if args.demo else product()
    if args.snapshot:
        if args.demo:
            data = demo_data(kind)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                futures = {key: pool.submit(collect_safe, fn, kind) for key, fn in COLLECTORS.items()}
                data = {key: future.result() for key, future in futures.items()}
        print(json.dumps({"product": kind, "demo": bool(args.demo), "version": VERSION, "sections": data}, indent=2, ensure_ascii=True))
        return 0
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        p.error("An interactive terminal is required (or use --snapshot)")
    monitor = Monitor(kind, bool(args.demo))
    try:
        curses.wrapper(lambda win: Screen(win, monitor, args.console).start())
    except KeyboardInterrupt:
        if args.console:
            return 1  # wrapper returns to agetty, not a privileged shell
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
