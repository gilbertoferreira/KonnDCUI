import importlib.util
import pathlib
import unittest
from unittest.mock import patch, MagicMock

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
spec = importlib.util.spec_from_file_location("kdc", SRC)
kdc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)
CONFIG = """auto lo
iface lo inet loopback
iface eno1 inet manual

auto vmbr0
iface vmbr0 inet static
    address 192.0.2.21/24
    gateway 192.0.2.1
    bridge-ports eno1
    bridge-stp off

iface vmbr0 inet6 static
    address 2001:db8::1/64
"""
HOSTS = "127.0.0.1 localhost\n192.0.2.21 pve01.example.test pve01 # management\n::1 localhost\n"

class AdminTests(unittest.TestCase):
    def test_hostname(self):
        for s in ("pve01", "a", "node-21"):
            self.assertTrue(kdc.hostname_valid(s))
        for s in ("-pve", "pve-", "pve.example", "PVE", "x;shutdown", "", "a"*64):
            self.assertFalse(kdc.hostname_valid(s))

    def test_hosts_rename(self):
        s=kdc.hosts_plan(HOSTS,"pve01",new="node2")
        self.assertIn("192.0.2.21\tnode2.example.test node2",s)
        self.assertIn("127.0.0.1 localhost",s)
        self.assertIn("::1 localhost",s)

    def test_hosts_ip(self):
        s=kdc.hosts_plan(HOSTS,"pve01",old_ip="192.0.2.21",new_ip="198.51.100.8")
        self.assertIn("198.51.100.8\tpve01.example.test pve01",s)
        with self.assertRaises(kdc.AdminError):
            kdc.hosts_plan(HOSTS,"pve01",old_ip="192.0.2.22",new_ip="198.51.100.8")

    def test_rename_duplicate(self):
        with self.assertRaises(kdc.AdminError):
            kdc.hosts_plan(HOSTS+"192.0.2.22 node2\n","pve01",new="node2")

    def test_network_preserves_bridge_and_ipv6(self):
        s,old,new=kdc.network_plan(CONFIG,"vmbr0","198.51.100.8/24","198.51.100.1")
        self.assertEqual(old,"192.0.2.21")
        self.assertEqual(new,"198.51.100.8")
        self.assertIn("address 198.51.100.8/24",s)
        self.assertIn("gateway 198.51.100.1",s)
        self.assertIn("bridge-ports eno1",s)
        self.assertIn("iface vmbr0 inet6 static\n    address 2001:db8::1/64",s)

    def test_netmask_legacy_and_gateway_delete(self):
        s=CONFIG.replace("192.0.2.21/24","192.0.2.21\n    netmask 255.255.255.0")
        updated,_,_=kdc.network_plan(s,"vmbr0","198.51.100.8/25","")
        self.assertIn("address 198.51.100.8",updated)
        self.assertIn("netmask 255.255.255.128",updated)
        self.assertNotIn("gateway",updated)

    def test_invalid_ip_and_gateway(self):
        for ip,gw in [("192.0.2.21","192.0.2.1"),("192.0.2.0/24","192.0.2.1"),
                      ("192.0.2.21/24","198.51.100.1"),("192.0.2.21/24","192.0.2.21"),
                      ("127.0.0.1/24","")]:
            with self.assertRaises(kdc.AdminError):
                kdc.network_plan(CONFIG,"vmbr0",ip,gw)

    def test_custom_hooks_rejected(self):
        s=CONFIG.replace("bridge-stp off","bridge-stp off\n    post-up ip route add 0.0.0.0/0")
        with self.assertRaises(kdc.AdminError):
            kdc.network_plan(s,"vmbr0","192.0.2.30/24","192.0.2.1")

    def test_cluster_refusal(self):
        for kind in ("cluster","unknown"):
            with patch.object(kdc,"topology",return_value=kind):
                with self.assertRaises(kdc.AdminError):
                    kdc.guard_config("PVE")
                with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"local_vt",return_value=True),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"command") as cmd:
                    with self.assertRaises(kdc.AdminError):
                        kdc.set_ssh("PVE",False)
                    cmd.assert_not_called()

    def test_ssh_no_remote_change(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"local_vt",return_value=False):
            with self.assertRaises(kdc.AdminError):
                kdc.set_ssh("PBS",True)

    def test_pam_refuse_not_local(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"local_vt",return_value=False):
            self.assertFalse(kdc.pam_root("not-a-real-password"))

    def test_auth_failure_never_powers(self):
        screen=kdc.Screen(MagicMock(), MagicMock())
        with patch.object(screen,"authenticated",return_value=False), patch.object(kdc,"command") as cmd:
            screen.power()
            cmd.assert_not_called()

    def test_demo_never_powers(self):
        monitor=MagicMock()
        monitor.demo=True
        screen=kdc.Screen(MagicMock(),monitor)
        with patch.object(screen,"authenticated",return_value=True),patch.object(screen,"choose",return_value=1),patch.object(screen,"confirm",return_value=True),patch.object(screen,"message"),patch.object(kdc,"command") as cmd:
            screen.power()
            cmd.assert_not_called()

if __name__=="__main__":
    unittest.main()
