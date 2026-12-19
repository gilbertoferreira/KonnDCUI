"""Safety and native-call tests: no host devices or real destructive commands."""
import importlib.util
import pathlib
import time
import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

SRC=pathlib.Path(__file__).resolve().parents[1]/"src"/"konndcui.py"
spec=importlib.util.spec_from_file_location("kdc5",SRC)
kdc=importlib.util.module_from_spec(spec)
spec.loader.exec_module(kdc)

def disk(n):
    return {"path":"/dev/sd"+chr(98+n),"size":107374182400,
            "model":"TEST","serial":str(n),"wwn":f"0x{n+1}",
            "dev":f"8:{16+n*16}","sysfs":f"/sys/devices/test/{n}","diskseq":str(n),"transport":"sata"}

DISKS=[disk(i) for i in range(6)]

class ZFSTests(unittest.TestCase):
    def test_layout_limits(self):
        for mode,valid,invalid in (
            ("single",[1],[0,2,3]),("mirror",[2,3,4],[0,1]),("raid10",[4,6],[0,2,3,5]),
            ("raidz",[3,4],[0,1,2]),("raidz2",[4,5],[1,2,3]),("raidz3",[5,6],[1,2,3,4])):
            for n in valid:
                self.assertTrue(kdc.zfs_layout_valid(mode,n),(mode,n))
            for n in invalid:
                self.assertFalse(kdc.zfs_layout_valid(mode,n),(mode,n))
        self.assertFalse(kdc.zfs_layout_valid("draid",10))

    def test_pool_names(self):
        for text in ("mirror1","RAIDZ2","draid-new","spare0","log","special","c1","a.b","../x","x;cmd","r"):
            with self.subTest(text=text),self.assertRaises(kdc.AdminError):
                kdc.zfs_pool_name(text)
        self.assertEqual(kdc.zfs_pool_name("POOL01"),"POOL01")

    def test_sector_size(self):
        with patch.object(kdc,"read",side_effect=["512","4096"]):
            self.assertEqual(kdc.zfs_sector_size("/dev/sdb"),4096)
        with patch.object(kdc,"read",side_effect=["","4096"]):
            with self.assertRaises(kdc.AdminError):
                kdc.zfs_sector_size("/dev/sdb")
        with patch.object(kdc,"read",side_effect=["520","4096"]):
            with self.assertRaises(kdc.AdminError):
                kdc.zfs_sector_size("/dev/sdb")

    def test_no_pools_and_unavailable(self):
        for response in (("",None),("no pools available",None),(None,"no pools available")):
            with patch.object(kdc,"command",return_value=response):
                self.assertEqual(kdc.zfs_existing_pools(),set())
        with patch.object(kdc,"command",return_value=("rpool\nPOOL01",None)):
            self.assertEqual(kdc.zfs_existing_pools(),{"rpool","POOL01"})
        with patch.object(kdc,"command",return_value=(None,"permission denied")):
            with self.assertRaises(kdc.AdminError):
                kdc.zfs_existing_pools()

    def setup_creation(self,stack,kind="PVE",selected=None,register=True,existing=(),configs=None,
                       changed=False,auth=True,health="ONLINE",mount_ok=True,reg_ok=True,
                       sectors=4096,collision=False,fail_native=False,compression="lz4"):
        selected=DISKS[:2] if selected is None else selected
        target="/POOL01" if kind=="PVE" else "/mnt/datastore/POOL01"
        stack.enter_context(patch.object(kdc,"provision_guard"))
        stack.enter_context(patch.object(kdc,"duplicate_storage"))
        stack.enter_context(patch.object(kdc,"zfs_existing_pools",return_value=set(existing)))
        stack.enter_context(patch.object(kdc,"zfs_sector_size",return_value=sectors))
        stack.enter_context(patch.object(kdc,"active_vt",return_value=True))
        stack.enter_context(patch.object(kdc.os.path,"lexists",return_value=collision))
        stack.enter_context(patch.object(kdc.Path,"resolve",autospec=True,side_effect=lambda self:self))
        stack.enter_context(patch.object(kdc,"mount_table",side_effect=[[],[(target,"zfs",["rw"])] if mount_ok else []]))
        disklist=[{**selected[0],"diskseq":"replaced"}]+selected[1:] if changed else selected
        inventory=stack.enter_context(patch.object(kdc,"disk_candidates",return_value=disklist))
        cfg={"storage":"POOL01","type":"zfspool","pool":"POOL01"} if kind=="PVE" else {"name":"POOL01","path":target}
        config_calls=([configs or []] if kind=="PVE" else [])+[[cfg] if register and reg_ok else []]
        stack.enter_context(patch.object(kdc,"storage_configurations",side_effect=config_calls))
        cmd=stack.enter_context(patch.object(kdc,"command",side_effect=[
            (None,"task failed") if fail_native else ("",None),
            (f"POOL01\t{health}",None),
            (f"POOL01\t{target}\tyes\t{compression}",None)]))
        return cmd,inventory,lambda:auth

    def test_pve_mirror_register(self):
        with ExitStack() as stack:
            cmd,inventory,auth=self.setup_creation(stack)
            out=kdc.provision_zfs("PVE",DISKS[:2],"POOL01","mirror","lz4",12,True,auth)
            self.assertIn("ONLINE",out)
            self.assertIn("Registered",out)
            self.assertEqual(cmd.call_args_list[0].args,("pvesh","create","/nodes/localhost/disks/zfs","--name","POOL01","--devices","/dev/sdb,/dev/sdc","--raidlevel","mirror","--compression","lz4","--ashift","12","--add_storage","1"))
            inventory.assert_called_once_with("PVE",("/dev/sdb","/dev/sdc"))

    def test_pbs_raidz2_register(self):
        selected=DISKS[:4]
        with ExitStack() as stack:
            cmd,inventory,auth=self.setup_creation(stack,kind="PBS",selected=selected)
            out=kdc.provision_zfs("PBS",selected,"POOL01","raidz2","lz4",12,True,auth)
            self.assertIn("/mnt/datastore/POOL01",out)
            self.assertEqual(cmd.call_args_list[0].args,("proxmox-backup-manager","disk","zpool","create","POOL01","--devices","sdb,sdc,sdd,sde","--raidlevel","raidz2","--compression","lz4","--ashift","12","--add-datastore","true"))

    def test_raid10_preserves_explicit_order_and_no_register(self):
        selected=[DISKS[i] for i in (2,0,3,1)]
        with ExitStack() as stack:
            cmd,inventory,auth=self.setup_creation(stack,selected=selected,register=False)
            self.assertIn("Not registered",kdc.provision_zfs("PVE",selected,"POOL01","raid10","lz4",12,False,auth))
            self.assertIn("/dev/sdd,/dev/sdb,/dev/sde,/dev/sdc",cmd.call_args_list[0].args)
            self.assertEqual(cmd.call_args_list[0].args[-2:],("--add_storage","0"))

    def test_single_exactly_one(self):
        with ExitStack() as stack:
            cmd,inventory,auth=self.setup_creation(stack,kind="PBS",selected=DISKS[:1],register=False)
            self.assertIn("Not registered",kdc.provision_zfs("PBS",DISKS[:1],"POOL01","single","lz4",12,False,auth))
            self.assertEqual(cmd.call_args_list[0].args[-2:],("--add-datastore","false"))

    def test_invalid_provision_parameters_never_call_native(self):
        invalid=[
            (DISKS[:2],"single","lz4",12,True),
            (DISKS[:3],"raid10","lz4",12,True),
            (DISKS[:5],"raid10","lz4",12,True),
            (DISKS[:3],"raidz2","lz4",12,True),
            ([DISKS[0],DISKS[0]],"mirror","lz4",12,True),
            ([DISKS[0],{**DISKS[1],"wwn":DISKS[0]["wwn"]}],"mirror","lz4",12,True),
            ([DISKS[0],{**DISKS[1],"dev":DISKS[0]["dev"]}],"mirror","lz4",12,True),
            ([DISKS[0],{**DISKS[1],"path":"/dev/sdc1"}],"mirror","lz4",12,True),
            (DISKS[:2],"mirror",";bad",12,True),
            (DISKS[:2],"mirror","lz4",8,True),
            (DISKS[:2],"mirror","lz4",12,"true"),
        ]
        for disks,level,compression,ashift,register in invalid:
            with self.subTest(level=level,disks=disks),patch.object(kdc,"provision_guard"),patch.object(kdc,"command") as cmd:
                with self.assertRaises(kdc.AdminError):
                    kdc.provision_zfs("PVE",disks,"POOL01",level,compression,ashift,register,lambda:True)
                cmd.assert_not_called()

    def test_changed_disk_name_collision_small_ashift_auth_and_referenced_pool_blocked(self):
        for params,match in (({"changed":True},"identities or usage changed"),
            ({"existing":["POOL01"]},"already exists"),
            ({"collision":True},"overlaps"),
            ({"sectors":8192},"too small"),
            ({"auth":False},"Authentication expired"),
            ({"configs":[{"storage":"old","type":"zfspool","pool":"POOL01/data"}]},"already references")):
            with self.subTest(params=params),ExitStack() as stack:
                cmd,inventory,auth=self.setup_creation(stack,**params)
                with self.assertRaisesRegex(kdc.AdminError,match):
                    kdc.provision_zfs("PVE",DISKS[:2],"POOL01","mirror","lz4",12,True,auth)
                cmd.assert_not_called()

    def test_partial_completion_report_no_auto_retry(self):
        for params,match in (({"fail_native":True},"partially completed"),
                             ({"health":"DEGRADED"},"ONLINE pool was not confirmed"),
                             ({"mount_ok":False},"dataset or compression"),
                             ({"reg_ok":False},"registration was not confirmed"),
                             ({"compression":"off"},"dataset or compression")):
            with self.subTest(params=params),ExitStack() as stack:
                cmd,_,auth=self.setup_creation(stack,**params)
                with self.assertRaisesRegex(kdc.AdminError,match):
                    kdc.provision_zfs("PVE",DISKS[:2],"POOL01","mirror","lz4",12,True,auth)
                creates=[c for c in cmd.call_args_list if c.args[0]=="pvesh"]
                self.assertEqual(len(creates),1)

    def test_demo_selection_toggle_and_cancel(self):
        m=MagicMock(kind="PVE",demo=True)
        screen=kdc.Screen(MagicMock(),m)
        screen.session_until=time.monotonic()+60
        with patch.object(screen,"working"),patch.object(screen,"choose",side_effect=[1,1,2,3,4,0,0,0,0]),patch.object(screen,"ask",return_value="POOL01"),patch.object(screen,"report",return_value=True) as review,patch.object(screen,"confirm",return_value=True) as confirm,patch.object(screen,"message") as message,patch.object(kdc,"provision_zfs") as actual,patch.object(kdc,"disk_candidates") as native:
            screen.provision_zfs_menu()
            self.assertIn("Mirror pairs: /dev/sdb + /dev/sdc, /dev/sdd + /dev/sde",review.call_args.args[1])
            self.assertEqual(confirm.call_args.args[2],"ERASE POOL01")
            self.assertIn("DEMO:",message.call_args.args[1])
            actual.assert_not_called()
            native.assert_not_called()
        with patch.object(screen,"working"),patch.object(screen,"choose",side_effect=[0,1,2,0,0,0,0]),patch.object(screen,"ask",return_value="POOL01"),patch.object(screen,"report",return_value=False),patch.object(screen,"confirm") as confirm,patch.object(kdc,"provision_zfs") as actual:
            screen.provision_zfs_menu()
            confirm.assert_not_called()
            actual.assert_not_called()

if __name__=="__main__":
    unittest.main()
