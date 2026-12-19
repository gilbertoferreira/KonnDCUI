import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import unittest
from unittest.mock import patch

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
spec = importlib.util.spec_from_file_location("kdc", SRC)
kdc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)


class Collectors(unittest.TestCase):
    def test_format(self):
        self.assertEqual(kdc.human_bytes(1024**3), "1.0 GiB")
        self.assertEqual(kdc.fmt_uptime("90061.0"), "1d 01h 01m")
        self.assertNotIn("\x1b", kdc.clean("\x1b[31m"))
        self.assertEqual(kdc.clean("a\nb"), "a b")

    def test_detect_product(self):
        for pve, pbs, expected in [(True, False, "PVE"), (False, True, "PBS"),
                                   (True, True, "PVE+PBS"), (False, False, "Linux")]:
            with patch.object(kdc.shutil, "which", side_effect=lambda name, **kwargs:
                 "/bin/mock" if {"pveversion": pve, "proxmox-backup-manager": pbs}[name] else None):
                self.assertEqual(kdc.product(), expected)

    def test_network_prefers_route_and_ipv6_brackets(self):
        addresses = [
            {"ifname":"eno2","operstate":"UP","flags":["UP"],
             "addr_info":[{"local":"198.51.100.2","prefixlen":24,"scope":"global"}]},
            {"ifname":"vmbr0","operstate":"UP","flags":["UP"],
             "addr_info":[{"local":"192.0.2.2","prefixlen":24,"scope":"global"},
                          {"local":"2001:db8::2","prefixlen":64,"scope":"global"}]},
            {"ifname":"bad","operstate":"DOWN","flags":[],
             "addr_info":[{"local":"192.0.2.99","prefixlen":24,"scope":"global"}]}]
        with patch.object(kdc, "jcommand", side_effect=[(addresses,None),
                            ([{"dev":"vmbr0","gateway":"192.0.2.1"}],None),([],None)]):
            data = kdc.network_info("PVE+PBS")
        self.assertEqual(data["urls"][0], "https://192.0.2.2:8006")
        self.assertIn("https://[2001:db8::2]:8007", data["urls"])
        self.assertFalse(any("192.0.2.99" in u for u in data["urls"]))

    def test_pve_local_vs_cluster(self):
        status = [{"type":"cluster","name":"lab","quorate":1,"nodes":2},
                  {"type":"node","name":"pve01","online":1}]
        resources = [{"type":"qemu","node":"pve01","vmid":100,"status":"running"},
                     {"type":"qemu","node":"pve02","vmid":101,"status":"stopped"},
                     {"type":"lxc","node":"pve01","vmid":102,"status":"unknown"}]
        with patch.object(kdc, "jcommand", side_effect=[(status,None),(resources,None)]), \
             patch.object(kdc.socket, "gethostname", return_value="pve01.example"):
            data = kdc.workload_info("PVE")
        values = {r[0]: r[1] for r in data["rows"]}
        self.assertIn("YES", values["Cluster / quorum"])
        self.assertEqual(values["VMs (this node)"], "1/1 running")
        self.assertEqual(values["VMs (cluster resources)"], "1/2 running")
        self.assertIn("other/unknown", values["CTs (this node)"])

    def test_pve_failure_is_not_zero(self):
        with patch.object(kdc, "jcommand", return_value=(None,"command timed out")):
            values = kdc.workload_info("PVE")["rows"]
        self.assertEqual(len(values), 2)
        self.assertTrue(all(v[2] == "warn" and "Unavailable" in v[1] for v in values))

    def test_pbs(self):
        tasks = [{"worker-type":"backup","worker-id":"test","endtime":123,"status":"OK"},
                 {"worker-type":"sync","worker-id":"test"}]
        gc = [{"store":"local","last-run-state":"OK"}]
        sync = [{"id":"offsite","store":"local","schedule":"05:00"}]
        with patch.object(kdc, "jcommand", side_effect=[(tasks,None),(gc,None),(sync,None)]):
            values = {r[0]:r[1] for r in kdc.workload_info("PBS")["rows"]}
        self.assertEqual(values["Recent tasks (up to 25)"], "1 without end time / 2 listed")
        self.assertEqual(values["GC: local"], "OK")
        self.assertEqual(values["Sync jobs"], "1 configured (all directions)")

    def test_pbs_storage_config_not_assumed_online(self):
        with patch.object(kdc.shutil, "which", return_value=None), \
             patch.object(kdc, "jcommand", side_effect=[({"blockdevices":[]},None),
                         ([{"name":"local","path":"/mnt/datastore/local"}],None)]):
            data = kdc.storage_info("PBS")
        self.assertIn("configured (not probed)", data["rows"][0][1])

    def test_demo_and_error(self):
        for kind in ("PVE","PBS"):
            data = kdc.demo_data(kind)
            self.assertEqual(set(data), set(kdc.COLLECTORS))
            self.assertIn("192.0.2.21", data["network"]["urls"][0])
        def fail(_):
            raise RuntimeError("simulated failure")
        self.assertTrue(kdc.collect_safe(fail, "PVE")["error"])

    def test_command_timeout(self):
        with patch.object(kdc.shutil,"which",return_value="/bin/mock"), \
             patch.object(kdc.subprocess,"run",side_effect=subprocess.TimeoutExpired("mock",4)):
            self.assertEqual(kdc.command("mock"), (None,"command timed out"))

    def test_admin_cancelled_never_requests_power(self):
        with patch.object(kdc.os, "geteuid", return_value=0), \
             patch.object(kdc.sys.stdin, "isatty", return_value=True), \
             patch.object(kdc.sys.stdout, "isatty", return_value=True), \
             patch.object(kdc, "tty_is_console", return_value=False), \
             patch("builtins.input", side_effect=["2", "wrong", "0"]), \
             patch("builtins.print"), patch.object(kdc, "command") as command:
            self.assertEqual(kdc.admin(), 0)
            command.assert_not_called()

    def test_admin_refuses_nonroot(self):
        with patch.object(kdc.os, "geteuid", return_value=1000), patch("builtins.print"), \
                patch.object(kdc, "command") as command:
            self.assertEqual(kdc.admin(), 1)
            command.assert_not_called()

    def test_cli_demo_snapshot(self):
        for kind in ("pve","pbs"):
            p = subprocess.run([sys.executable, str(SRC), "--demo", kind, "--snapshot"],
                               capture_output=True, text=True, check=True)
            data = json.loads(p.stdout)
            self.assertTrue(data["demo"])
            self.assertEqual(data["product"], kind.upper())


if __name__ == "__main__":
    unittest.main()
