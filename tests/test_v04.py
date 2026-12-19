import importlib.util
import pathlib
import stat
import time
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "konndcui.py"
spec = importlib.util.spec_from_file_location("kdc4", SRC)
kdc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)

DISK = {"path":"/dev/sdb","size":107374182400,"serial":"SAMPLE","model":"SSD","wwn":"0x123",
        "dev":"8:16","sysfs":"/sys/devices/pci0000:00/ata1","diskseq":"3","transport":"sata"}
ENTRY = {"name":"/dev/sdb","type":"disk","size":DISK["size"],"serial":"SAMPLE","model":"SSD",
         "wwn":"0x123","maj:min":"8:16","tran":"sata","ro":False,"rm":False,
         "pkname":None,"fstype":None,"pttype":None,"mountpoints":[None]}
NATIVE = {"/dev/sdb":{"size":DISK["size"],"used":"unused","osdid":-1}}


class V04Tests(unittest.TestCase):
    def test_native_only_unused(self):
        with patch.object(kdc,"jcommand",return_value=([
            {"devpath":"/dev/sdb","used":"unused","size":100,"osdid":-1,"gpt":0},
            {"devpath":"/dev/sdc","used":"LVM","size":100},
            {"devpath":"/dev/sdd","used":"unused","size":100,"osdid":3},
            {"devpath":"/dev/sde","used":"unused","size":100,"gpt":1},
            {"devpath":"/dev/sdf","size":100},
            {"devpath":"/dev/mapper/mpatha","used":"unused","size":100}
        ],None)) as cmd:
            self.assertEqual(set(kdc.native_unused_disks("PVE")), {"/dev/sdb","/dev/sdf"})
            self.assertIn("unused",cmd.call_args.args)
        with patch.object(kdc,"jcommand",return_value=([
            {"name":"sdb","used":"unused","size":100}, {"name":"sdc","used":"lvm","size":100},
            {"name":"sdd","size":100}],None)):
            self.assertEqual(set(kdc.native_unused_disks("PBS")), {"/dev/sdb"})

    def test_native_inventory_error_fails_closed(self):
        with patch.object(kdc,"jcommand",return_value=(None,"failed")):
            with self.assertRaises(kdc.AdminError):
                kdc.native_unused_disks("PVE")

    def test_busy_entries_rejected_before_probe(self):
        for changes in ({"type":"part"}, {"children":[{"name":"/dev/sdb1"}]}, {"pkname":"/dev/sda"},
                        {"ro":True}, {"rm":True}, {"fstype":"ceph_bluestore"}, {"pttype":"gpt"},
                        {"mountpoints":["/"]}, {"mountpoints":["[SWAP]"]}, {"mountpoints":None},
                        {"name":"/dev/sda"}, {"size":1}):
            with self.subTest(changes=changes),patch.object(kdc,"jcommand") as cmd:
                self.assertIsNone(kdc.safe_disk_identity({**ENTRY,**changes},NATIVE,[ENTRY]))
                cmd.assert_not_called()

    def probe(self, changes=None, signatures=None, holder=False, transport=None, exclusive=True, duplicate=False):
        e={**ENTRY,**(changes or {})}
        with ExitStack() as stack:
            stack.enter_context(patch.object(kdc.Path,"exists",return_value=False))
            stack.enter_context(patch.object(kdc.Path,"iterdir",return_value=iter(["dm-0"] if holder else [])))
            stack.enter_context(patch.object(kdc.Path,"resolve",return_value=pathlib.Path("/sys/devices/pci0000:00/ata1")))
            stack.enter_context(patch.object(kdc,"read",side_effect=["8:16","3"]))
            stack.enter_context(patch.object(kdc.os,"stat",return_value=MagicMock(st_mode=stat.S_IFBLK,st_rdev=kdc.os.makedev(8,16))))
            stack.enter_context(patch.object(kdc.os,"open",side_effect=None if exclusive else OSError("busy"),return_value=123))
            stack.enter_context(patch.object(kdc.os,"close"))
            stack.enter_context(patch.object(kdc,"jcommand",return_value=({"signatures":signatures if signatures is not None else []},None)))
            return kdc.safe_disk_identity(e,NATIVE,[e,e] if duplicate else [e])

    def test_blank_identity(self):
        self.assertEqual(self.probe(),DISK)

    def test_holders_signature_duplicate_wwn_busy_and_san(self):
        for kwargs in ({"holder":True},{"signatures":[{"type":"LVM2_member"}]},
                       {"signatures":[{"type":"zfs_member"}]},{"duplicate":True},
                       {"exclusive":False},{"changes":{"tran":"iscsi"}},{"changes":{"tran":"fc"}},
                       {"changes":{"tran":None}},{"changes":{"tran":"usb"}}):
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(self.probe(**kwargs))

    def test_candidates_exclude_raw_vm_config_and_open_fd(self):
        with patch.object(kdc,"provision_guard"),patch.object(kdc,"native_unused_disks",return_value=NATIVE),patch.object(kdc,"jcommand",return_value=({"blockdevices":[ENTRY]},None)),patch.object(kdc,"configured_raw_devices",return_value={"/dev/sdb"}),patch.object(kdc,"open_raw_devices",return_value=set()),patch.object(kdc,"safe_disk_identity") as check:
            self.assertEqual(kdc.disk_candidates("PVE"),[])
            check.assert_not_called()
        with patch.object(kdc,"provision_guard"),patch.object(kdc,"native_unused_disks",return_value=NATIVE),patch.object(kdc,"jcommand",return_value=({"blockdevices":[ENTRY]},None)),patch.object(kdc,"configured_raw_devices",return_value=set()),patch.object(kdc,"open_raw_devices",return_value={"8:16"}),patch.object(kdc,"safe_disk_identity") as check:
            self.assertEqual(kdc.disk_candidates("PVE"),[])
            check.assert_not_called()

    def setup_creation(self,stack,kind="PVE",changed=False,auth=True,register=True,mode="directory"):
        stack.enter_context(patch.object(kdc,"provision_guard"))
        stack.enter_context(patch.object(kdc,"duplicate_storage"))
        stack.enter_context(patch.object(kdc,"disk_candidates",return_value=[{**DISK,"diskseq":"4"}] if changed else [DISK]))
        stack.enter_context(patch.object(kdc,"active_vt",return_value=True))
        stack.enter_context(patch.object(kdc.os.path,"lexists",return_value=False))
        stack.enter_context(patch.object(kdc.Path,"resolve",autospec=True,side_effect=lambda self:self))
        path="/mnt/pve/disk2" if kind=="PVE" else "/mnt/datastore/disk2"
        stack.enter_context(patch.object(kdc,"mount_table",side_effect=[[],[(path,"ext4",["rw"])]]))
        cfg=({"storage":"disk2","type":"lvmthin"} if mode=="lvmthin" else
             {"storage":"disk2","type":"dir","path":path} if kind=="PVE" else {"name":"disk2","path":path})
        stack.enter_context(patch.object(kdc,"storage_configurations",return_value=[cfg] if register else []))
        cmd=stack.enter_context(patch.object(kdc,"command",side_effect=[("",None),("",None),("disk2 disk2 twi-a-tz--",None)] if mode=="lvmthin" else [("",None)]))
        return cmd,lambda:auth

    def test_pve_directory_native_and_verified(self):
        with ExitStack() as stack:
            cmd,auth=self.setup_creation(stack)
            self.assertIn("registered",kdc.provision_disk("PVE",DISK,"disk2","directory","ext4",True,auth))
            cmd.assert_called_once_with("pvesh","create","/nodes/localhost/disks/directory","--device","/dev/sdb","--name","disk2","--add_storage","1","--filesystem","ext4",timeout=300)

    def test_pbs_directory_native_no_registration(self):
        with ExitStack() as stack:
            cmd,auth=self.setup_creation(stack,kind="PBS",register=False)
            self.assertIn("not registered",kdc.provision_disk("PBS",DISK,"disk2","directory","ext4",False,auth))
            cmd.assert_called_once_with("proxmox-backup-manager","disk","fs","create","disk2","--disk","sdb","--filesystem","ext4","--add-datastore","false",timeout=300)

    def test_lvmthin_native(self):
        with ExitStack() as stack:
            cmd,auth=self.setup_creation(stack,mode="lvmthin")
            self.assertIn("LVM-thin",kdc.provision_disk("PVE",DISK,"disk2","lvmthin",None,True,auth))
            self.assertEqual(cmd.call_args_list[1].args,("pvesh","create","/nodes/localhost/disks/lvmthin","--device","/dev/sdb","--name","disk2","--add_storage","1"))

    def test_changed_identity_never_writes(self):
        with ExitStack() as stack:
            cmd,auth=self.setup_creation(stack,changed=True)
            with self.assertRaisesRegex(kdc.AdminError,"identity or usage changed"):
                kdc.provision_disk("PVE",DISK,"disk2","directory","ext4",True,auth)
            cmd.assert_not_called()

    def test_expired_session_never_writes(self):
        with ExitStack() as stack:
            cmd,auth=self.setup_creation(stack,auth=False)
            with self.assertRaisesRegex(kdc.AdminError,"Authentication expired"):
                kdc.provision_disk("PVE",DISK,"disk2","directory","ext4",True,auth)
            cmd.assert_not_called()

    def test_cluster_and_pbs_lvmthin_blocked(self):
        with patch.object(kdc.os,"geteuid",return_value=0),patch.object(kdc,"local_vt",return_value=True),patch.object(kdc,"active_vt",return_value=True),patch.object(kdc,"topology",return_value="cluster"):
            with self.assertRaises(kdc.AdminError):
                kdc.provision_guard("PVE")
        with patch.object(kdc,"provision_guard"),patch.object(kdc,"command") as cmd:
            with self.assertRaises(kdc.AdminError):
                kdc.provision_disk("PBS",DISK,"disk2","lvmthin",None,True,lambda:True)
            cmd.assert_not_called()

    def test_demo_never_touches_host_and_cancellation(self):
        m=MagicMock(kind="PVE",demo=True)
        screen=kdc.Screen(MagicMock(),m)
        screen.session_until=time.monotonic()+60
        with patch.object(screen,"working"),patch.object(screen,"choose",side_effect=[0,0,0]),patch.object(screen,"ask",return_value="disk2"),patch.object(screen,"report",return_value=True),patch.object(screen,"confirm",return_value=True) as confirm,patch.object(screen,"message") as message,patch.object(kdc,"provision_disk") as actual,patch.object(kdc,"disk_candidates") as inventory:
            screen.provision_new_disk("directory")
            self.assertEqual(confirm.call_args.args[-1],"ERASE /dev/sdb")
            self.assertIn("DEMO:",message.call_args.args[-1])
            actual.assert_not_called()
            inventory.assert_not_called()
        with patch.object(screen,"working"),patch.object(screen,"choose",side_effect=[0,0]),patch.object(screen,"ask",return_value="disk2"),patch.object(screen,"report",return_value=False),patch.object(screen,"confirm") as confirm,patch.object(kdc,"provision_disk") as actual:
            screen.provision_new_disk("lvmthin")
            confirm.assert_not_called()
            actual.assert_not_called()

if __name__ == "__main__":
    unittest.main()
