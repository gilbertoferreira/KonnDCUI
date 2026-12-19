import importlib.util
import pathlib
import time
import unittest
from unittest.mock import patch, MagicMock

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
spec = importlib.util.spec_from_file_location("kdc", SRC)
kdc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)

class V03Tests(unittest.TestCase):
    def test_keys_match_tabs(self):
        self.assertEqual(kdc.KEYS,tuple(kdc.curses.KEY_F0+i for i in range(1,6)))
        self.assertEqual([s.split()[0] for s in kdc.TABS],["F1","F2","F3","F4","F5"])

    def test_submenu_returns_to_parent_and_remembers_cursor(self):
        screen=kdc.Screen(MagicMock(),MagicMock())
        screen.session_until=time.monotonic()+60
        a,b=MagicMock(),MagicMock()
        with patch.object(screen,"choose",side_effect=[1,0,None]) as choose:
            screen.submenu("Test",["A","B"],[a,b])
        a.assert_called_once()
        b.assert_called_once()
        self.assertEqual([c.kwargs["initial"] for c in choose.call_args_list],[0,1,0])

    def test_idle_locks_parent(self):
        screen=kdc.Screen(MagicMock(),MagicMock())
        screen.session_until=time.monotonic()+60
        self.assertFalse(screen.wait_allowed(time.monotonic()-1))
        self.assertFalse(screen.still_unlocked())

    def test_inactive_vt_cannot_reactivate(self):
        m=MagicMock();m.demo=False
        screen=kdc.Screen(MagicMock(),m)
        screen.session_until=time.monotonic()+60
        with patch.object(kdc,"active_vt",side_effect=[False,True]):
            self.assertFalse(screen.still_unlocked())
            self.assertFalse(screen.still_unlocked())

    def test_storage_add_locked_to_standalone(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"topology",return_value="cluster"),patch.object(kdc,"command") as cmd:
            with self.assertRaises(kdc.AdminError):
                kdc.storage_add("PVE","test","/mnt/data/test","dir")
            cmd.assert_not_called()

    def test_storage_id_path(self):
        for name in ("-bad","../volume","bad name","x;rm"):
            with self.assertRaises(kdc.AdminError):
                kdc.store_id(name)
        for path in ("/mnt/../etc","relative","/mnt/foo bar","//mnt/foo"):
            with self.assertRaises(kdc.AdminError):
                kdc.simple_absolute_path(path)

    def test_duplicate_storage_path(self):
        with patch.object(kdc,"storage_configurations",return_value=[{"storage":"existing","path":"/mnt/data"}]):
            with self.assertRaises(kdc.AdminError):
                kdc.duplicate_storage("PVE","other","/mnt/data/child")
            with self.assertRaises(kdc.AdminError):
                kdc.duplicate_storage("PVE","existing","/mnt/other")

    def test_dir_mountpoint_native_command(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"topology",return_value="standalone"),patch.object(kdc,"local_empty_storage_directory",return_value="/mnt/data"),patch.object(kdc,"storage_configurations",side_effect=[[],[{"storage":"extra"}]]),patch.object(kdc.socket,"gethostname",return_value="pve01"),patch.object(kdc,"command",return_value=("",None)) as cmd:
            self.assertIn("registered",kdc.storage_add("PVE","extra","/mnt/data/extra","dir"))
            cmd.assert_called_once_with("pvesm","add","dir","extra","--path","/mnt/data/extra","--content","backup","--is_mountpoint","/mnt/data","--nodes","pve01",timeout=40)

    def test_pbs_register_never_reuses_data(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"topology",return_value="standalone"),patch.object(kdc,"local_empty_storage_directory",return_value="/mnt/data"),patch.object(kdc,"storage_configurations",side_effect=[[],[{"name":"extra"}]]),patch.object(kdc,"command",return_value=("",None)) as cmd:
            kdc.storage_add("PBS","extra","/mnt/data/extra","datastore")
            cmd.assert_called_once_with("proxmox-backup-manager","datastore","create","extra","/mnt/data/extra",timeout=180)

    def test_diagnostics_validation(self):
        with patch.object(kdc,"report_command") as cmd:
            with self.assertRaises(kdc.AdminError):
                kdc.ping_target("--help")
            with self.assertRaises(kdc.AdminError):
                kdc.valid_dns_name("a;systemctl")
            cmd.assert_not_called()

    def test_recovery_allowlist_and_pbs_busy(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"local_vt",return_value=True),patch.object(kdc,"task_idle",return_value=False),patch.object(kdc,"command") as cmd:
            with self.assertRaises(kdc.AdminError):
                kdc.recover_service("PVE","pve-cluster")
            with self.assertRaises(kdc.AdminError):
                kdc.recover_service("PBS","proxmox-backup")
            cmd.assert_not_called()

    def test_recovery_selected_pve_proxy(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"local_vt",return_value=True),patch.object(kdc,"unit_state",return_value={"LoadState":"loaded","ActiveState":"active"}),patch.object(kdc,"command",return_value=("",None)) as cmd:
            self.assertIn("active",kdc.recover_service("PVE","pveproxy"))
            cmd.assert_called_once_with("systemctl","restart","pveproxy.service",timeout=25)

if __name__=="__main__":
    unittest.main()
