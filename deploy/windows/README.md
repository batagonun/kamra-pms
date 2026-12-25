# KAMRA for Windows (one-file installer)

`KAMRA-Setup.exe` installs KAMRA on a Windows 10/11 office PC like any other
program: one setup file, a desktop icon, KAMRA opens in its own window. Staff
never see Docker, a terminal or a server.

## How it works

Frappe (and so Kamra) runs only on Linux, with MariaDB and Redis next to it.
The installer carries a ready Linux filesystem with everything already in
place, and runs it with WSL (Windows Subsystem for Linux), which is part of
Windows:

| Piece | Where | What it does |
|---|---|---|
| `rootfs/Containerfile` | built in CI | layered Frappe image (frappe + payments + kamra) plus MariaDB, two Redis, nginx, supervisord, and the site `localhost`, exported as `kamra-rootfs.tar.gz` |
| `installer/KAMRA.iss` | Inno Setup | copies the files, turns on WSL (and installs Microsoft's WSL package offline when the PC has none), icons, uninstaller |
| `launcher/KAMRA.cs` | .NET Framework 4 (in every Windows) | first run: asks for the Administrator password, `wsl --import`, replaces all secrets; then starts the server hidden and opens `http://localhost:8780/kamra` in an Edge app window |

WSL 2 is used when the PC supports it; without hardware virtualization the
launcher falls back to WSL 1 (MariaDB is configured to run under both).

On first start every secret baked into the image is replaced
(`rootfs/files/bin/kamra-firstboot`): MariaDB root and site passwords, the
site encryption key and the Administrator password.

Data lives in the WSL distribution `KAMRA` under
`%LOCALAPPDATA%\KAMRA\wsl` of the Windows user who set it up. Uninstalling
keeps it unless the user says to delete it.

## Launcher switches

`KAMRA.exe` alone opens KAMRA. Others: `--server`, `--stop`,
`--backup [folder]`, `--restore [folder]`, `--remove-data`, `--setup`,
`--admin-password PW`, `--wsl-version 1|2`, `--quiet`, `--no-browser`.

## Build

`.github/workflows/windows-installer.yml` builds and tests everything:
Linux image and Docker smoke test, then on `windows-2022` the launcher, the
installer and a silent install → setup → sign in → backup → restore →
stop/start → uninstall run. GitHub's Windows runners have no nested
virtualization, so that test runs under WSL 1.

## Limits of this first version

- One PC. Other PCs on the network can't reach it yet (WSL 2 keeps the
  server on the PC itself); a later step for a front desk + accounts setup.
- Installing a newer KAMRA-Setup.exe keeps the existing data and the old
  Linux side; upgrading the app itself is backup → uninstall with data
  removal → install → restore for now.
- The installer is not code-signed, so Windows SmartScreen asks before it
  runs.
