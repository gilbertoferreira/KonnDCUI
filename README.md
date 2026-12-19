# KonnDCUI

**Local management console for Proxmox VE and Proxmox Backup Server**

KonnDCUI is a lightweight, keyboard-driven terminal interface designed for the
physical or virtual console of a Proxmox host. It provides a read-only system
dashboard and an authenticated administration menu, without requiring a graphical
desktop or web browser.

Developed by **Konnecta Consultoria Ltda.** — an independent project, not affiliated
with or endorsed by Proxmox.

[Documentação completa em português (Brasil)](README.pt-BR.md)

## Project credits

- **Gilberto Ferreira — Konnecta Consultoria Ltda.** — project creator and maintainer.
- **[ChatGPT (OpenAI)](https://chatgpt.com/)** — AI-assisted development collaborator, supporting implementation, automated testing, and documentation. Commit attribution uses the [official ChatGPT Codex Connector](https://github.com/apps/chatgpt-codex-connector).

## Screenshots

Proxmox VE dashboard (v0.5.1), captured from a test environment.

![KonnDCUI overview on Proxmox VE](docs/screenshots/pve-overview.webp)

Additional views: [Network (F2)](docs/screenshots/pve-network.webp) · [Services (F3)](docs/screenshots/pve-services.webp) · [Storage (F4)](docs/screenshots/pve-storage.webp) · [Workloads (F5)](docs/screenshots/pve-workloads.webp).

## Status

Current development version: **0.5.1** (experimental preview).

Validated using automated unit tests and simulated Linux pseudo-terminals. Native
PAM, systemd, networking, storage provisioning and power operations still require
integrated testing on disposable Proxmox VE and PBS hosts. Do not install directly
on production hosts without validation and a recovery console.

## Features

| Shortcut | Function |
| --- | --- |
| F1 | Overview: host, uptime, CPU, memory, filesystem, cluster status |
| F2 | Network: interfaces, addresses, gateways and DNS |
| F3 | Services: host and product service status |
| F4 | Storage: configured storage, local filesystem capacity, pool status |
| F5 | Workloads: PVE VMs/CTs or PBS datastore and task overview |
| F10 | Native Linux login / recovery |
| F11 | Root-authenticated local configuration |
| F12 | Root-authenticated reboot and shutdown |

Administration includes:

- Hostname and management IPv4 changes with checks and controlled staging.
- SSH service management, with restrictions for clustered nodes.
- Service recovery, connectivity diagnostics, SMART information and system logs.
- Registration of supported local storage and PBS datastores.
- New-disk provisioning using native Proxmox tools: ext4/XFS Directory on PVE
  and PBS, LVM-thin on PVE, and ZFS pools on both products.
- ZFS layout selection: single disk, mirror, RAID10, RAIDZ1/2/3, including
  compression, ashift, and optional storage/datastore registration.
- An authenticated review and explicit typed confirmation for destructive
  operations; no forced reuse or cleanup of existing disks.

The storage provisioning commands are deliberately restricted to verified
**standalone hosts** and eligible whole local disks. Shared SAN devices, disks
already in use, partitioned disks and detected existing filesystem signatures
are excluded. These checks cannot prove that disks are empty or unused on
another host; verify their identity and ownership before proceeding.

## Build

Requires Python 3.9 or newer, a Linux environment with dpkg-deb and standard
system utilities.

```bash
python3 -m unittest discover -s tests -v
./build.sh
```

The build generates `../konndcui_0.5.1_all.deb`. On GitHub, the CI workflow
runs the unit tests, builds a Debian package and uploads it as an Actions
artifact. Preview releases are published through the manually dispatched **Publish KonnDCUI
release preview** workflow. Maintainers select the exact package version on the
main branch; its matching release notes must exist in `.github/release-notes/`.
The workflow reruns the tests, builds the Debian package, verifies its checksum,
and publishes the preview with the package and `SHA256SUMS`. Regular CI runs
do not publish releases.

## Install and try it

From SSH or a separate virtual console on a disposable Proxmox test host:

```bash
apt install ./konndcui_0.5.1_all.deb
konndcui --demo pve
```

For PBS, use `konndcui --demo pbs` instead. The demo uses fictional data
and the password `demo` for F11/F12, without administrative host changes.
Press Q to quit a manually launched demo.

Use `konndcui` for a real read-only dashboard. Administrative access requires
root authentication and the active local Linux virtual terminal, not SSH.

To opt in to the dashboard on tty1, use SSH or tty2, **not tty1**:

```bash
konndcui-console enable
systemctl restart getty@tty1.service
```

The restart terminates any session on tty1. Ensure you have a working
alternative console (for example IPMI/KVM or tty2) first. Installing the
package alone neither replaces the default console nor modifies network or SSH
settings.

To restore the default tty1 login, from SSH or tty2:

```bash
konndcui-console disable
systemctl restart getty@tty1.service
```

See the [detailed Portuguese guide](README.pt-BR.md) for the complete
configuration, limitations, safety checks, recovery steps, and test commands.

## Platform and license

Target: Proxmox VE 9 and Proxmox Backup Server 4.2. The experimental status
and testing limitations apply to both.

Licensed under the [GNU General Public License v3.0](LICENSE).
See [CHANGELOG.md](CHANGELOG.md) for version history.
