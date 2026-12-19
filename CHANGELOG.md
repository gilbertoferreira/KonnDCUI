# Changelog

All releases listed below are development previews. The historical versions
were built during local development; only versions explicitly tagged on GitHub
should be treated as GitHub releases.

## 0.5.1
- Use bold yellow text on a black background for selected tabs and menu items.
- Retain the keyboard selection marker and render highlighting in one refresh.
- Add automated tests for selection colors and rendering.

## 0.5.0
- Create ZFS pools using native Proxmox VE and PBS tooling.
- Multi-disk selection, mirror, RAID10, RAIDZ1/2/3 and single-disk layouts.
- Select compression and sector-size-aligned ashift, and optionally register storage.
- Verify disk identities before creation and verify the resulting pool and registration.

## 0.4.0
- Provision eligible new disks as ext4/XFS Directory storage and PBS datastores.
- Add local LVM-thin creation on PVE.
- Add blank-disk inventory, signature/usage safety checks and explicit confirmation.

## 0.3.0
- Align F1–F5 labels and keyboard navigation.
- Add hierarchical root-administration menus, storage registration, network
  diagnostics, selective service recovery and system logs.

## 0.2.0
- Add authenticated configuration and shutdown/reboot controls.
- Add guarded hostname, management IP and SSH service management.

## 0.1.0
- Initial local read-only Proxmox console and optional tty1 integration.
