# UCopy

> **A lightweight Windows background tool that copies files from inserted USB drives to a folder you choose.** No tray icon, no taskbar clutter, and no visible UI element at all.

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-blue.svg)
![Python](https://img.shields.io/badge/Python-3.11%2B-yellow.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

[中文文档](./README.zh-CN.md) · [Releases](https://github.com/Mofan2020/UCopy-Windows/releases)

> **⚠ Legal notice:** Do not use this tool to copy or modify storage devices that do not belong to you or that you are not explicitly authorized to access. The author takes no responsibility for misuse.

## Highlights

- **Auto-detect** — Listens to Windows device notifications; no polling.
- **Silent background copy** — Preserves the original directory structure; creates `<label>_<serial>` subfolders per drive.
- **Configurable rules:** target directory, per-drive file count / size limits, per-file size limit, free-space floor, extension filter, filename regex.
- **Blacklist / Whitelist dual mode** — one list, two modes, switchable at any time.
- **Optional auto-start** via the registry; every launch rewrites stale paths or old arguments and re-enables an entry disabled in Task Manager.
- **USB key authentication** — the settings panel only opens when an authorized USB drive is inserted, then three clicks in an invisible top-right hotspot. The hotspot window exists only while an authorized drive is inserted, so it never blocks other windows' close buttons. Passwords and security questions are gone.
- **Silent auto-update** — checks GitHub Releases for stable builds and installs them when idle without any prompt; can be turned off in the settings panel.
- **Smart diff copy** — unchanged files (same size + mtime) are skipped; changed files are overwritten; files only present in the target are never deleted.
- **Single-file build** — PyInstaller packages it into one EXE.

## Install & Run

```sh
pip install pywin32
python ucopy.py
```

On first launch UCopy guides you through creating an authentication USB drive: pick a drive, optionally enable strict mode, click "Create authentication USB". A `ucprotect.key` file is written to the drive root, then a 32-character backup code is shown once. The settings panel opens afterwards.

Prebuilt `UCopy.exe` is available on the [Releases](https://github.com/Mofan2020/UCopy-Windows/releases) page (AMD64).

## Command-Line Options

| Option | Effect |
|---|---|
| none | Normal background start |
| `-h` / `--help` | Show help |
| `--recovery <code>` | Disable authentication with the backup code and restart setup |
| `autostart` (legacy) | Silently ignored; old startup entries used it and still launch normally |

Unrecognized arguments are ignored silently and UCopy starts normally; argument parsing never opens an error dialog.

UCopy is single-instance: every start checks `%USERPROFILE%\ucopy.pid`. If the PID in the file is alive and identified as UCopy, the new process exits; if the PID is dead, the file is corrupt, or the process is not UCopy, the file is treated as stale and replaced. The owner deletes the file on exit. Identification does not use the executable name: it first checks a mutex created by the program, then falls back to the executable path or a content hash, so renaming the EXE still works.

The packaged EXE is a windowed program, so `--help` shows a help dialog; console builds print to stdout as well.

## Usage

### First run

1. Double-click `UCopy.exe` (or run `python ucopy.py`). There is no main window; the "Create authentication USB" dialog opens.
2. Insert a USB drive, click "Refresh", and select it. Enable strict mode if you want the drive identifier bound to the key.
3. Click "Create authentication USB". `ucprotect.key` is written to the drive root and a 32-character backup code is shown once. Copy it, tick "I have saved the backup code", then click "Done".
4. The settings panel opens: choose the target folder, adjust filters if needed, and click "Save and hide".
5. UCopy keeps running in the background with nothing visible in the top-right corner.

### Day to day

- Inserting a USB drive starts a copy into `<target>\<label>_<serial>\`, preserving the directory structure.
- Re-inserting the same drive only processes new or changed files (same size and mtime are skipped; different ones are overwritten). Extra files already in the target are never deleted.
- If free space is below the configured floor, that insertion is skipped and the reason is written to the log.

### Quitting

Open the settings panel and click "Quit". The `%USERPROFILE%\ucopy.pid` file is removed on exit. If the process is killed from Task Manager, the file may remain; the next start detects the stale PID and takes over.

### Upgrading

Packaged builds check GitHub Releases for stable versions in the background, download the new `UCopy.exe` to `%LOCALAPPDATA%\UCopy\update`, and replace and restart themselves once no settings panel or copy job is active. The whole flow is silent: no dialogs, no tray notifications. Turn it off with "Auto-update" in the settings panel if you prefer manual upgrades.

To upgrade manually, quit UCopy, replace `UCopy.exe`, and start it again. Settings, authentication state, and authorized drives are preserved. Do not keep two UCopy builds running from different folders; the single-instance lock only tracks the PID file in the user profile.

### Uninstalling

1. Open the settings panel and click "Quit".
2. Delete `UCopy.exe`, `%USERPROFILE%\.ucopy_settings.json`, `%USERPROFILE%\ucopy.pid`, and `%USERPROFILE%\.ucopy_ucprotect.state`.
3. If auto-start was enabled, disable it in the settings or remove the `UCopy` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`.
4. Optionally delete `%APPDATA%\UCopy`, `%LOCALAPPDATA%\UCopy`, and the `HKCU\Software\Skyc8266\UCopy` registry key. Removing those removes the authentication state; a fresh install will ask you to create a new authorized drive.

## Opening the Settings Panel

1. Insert an authorized USB drive (its root contains a `ucprotect.key` accepted by this machine).
2. Go to the top-right corner of the screen and click three times inside a roughly 40×40 px area, with less than 1.2 s between clicks.

Nothing is drawn there: no dot, no color, no tooltip. The invisible click window is created only while an authorized USB drive is present; without one there is no window at all, so the top-right corner (for example a maximized window's close button) stays clickable. Without a valid key, the triple-click opens nothing; recovery is done with the `--recovery` command-line option.

## USB Key Authentication

### First run

UCopy creates a machine-specific instance and writes `ucprotect.key` to the drive. The file contains the instance ID, key ID, drive identifier and an HMAC-SHA256 signature. It does not contain the instance secret, so copying it to another machine does not help.

### Strict mode

When enabled, the drive identifier (volume GUID, falling back to serial) must match the value recorded at creation. Copying `ucprotect.key` to another drive fails. Reformatting the drive changes its identifier; reinstall authentication afterwards.

### Installing authentication on another drive

Insert one authorized drive plus the target drive, then use "Install authentication on another USB drive" in the settings panel. The backup code does not change and existing drives keep working.

### Backup code

Shown once after creation: 32 hex characters, grouped in eights. Only a PBKDF2-SHA256 hash is stored.

If every authorized drive is lost, quit the running UCopy and run:

```powershell
UCopy.exe --recovery "your-backup-code"
```

With a valid code UCopy disables authentication and guides you through creating a new authorized drive; a new backup code is issued afterwards. If an instance is still running, the command asks before closing it. The code will appear in your shell history, so clear it afterwards if that matters.

**If both the drives and the backup code are lost, there is no recovery.** That is deliberate: any backdoor that bypasses authentication can also be used by someone else.

### Removal resistance

The authentication state is stored in several places at once:

- the `ucprotect` section of `%USERPROFILE%\.ucopy_settings.json`
- `%USERPROFILE%\.ucopy_ucprotect.state`
- `%APPDATA%\UCopy\ucprotect.state`
- `%LOCALAPPDATA%\UCopy\ucprotect.state`
- `%PROGRAMDATA%\UCopy\ucprotect.state` (when writable)
- registry value `HKCU\Software\Skyc8266\UCopy\ProtectState`

Every copy except the config file is DPAPI-encrypted and bound to the current Windows user. Deleting the config file (or one copy) does not disable authentication — it is restored from the remaining copies on next launch, and the config is rewritten. The config file is also marked hidden after writing and saved atomically.

## Configuration

Settings live in `%USERPROFILE%\.ucopy_settings.json`:

| Setting | Description |
| --- | --- |
| Target directory | Root directory for copied files — **required** |
| Max file count | Skip the whole drive if its file count exceeds this; `0` = no limit |
| Max total size (MB) | Skip the whole drive if its total size exceeds this; `0` = no limit |
| Skip files larger than (MB) | Skip individual files larger than this; `0` = no limit |
| Target free space (MB) | Refuse copy below this much free space; `0` = no limit |
| Extensions | Comma-separated, e.g. `.jpg,.png,.pdf`; empty = no filter |
| Filename regex | Only files matching this regex are copied; empty = no filter |
| Auto-start | Registry entry for auto-start |
| Auto-update | Silent background update check and install; on by default |
| List mode | `blacklist` or `whitelist` |
| ucprotect | USB authentication state — do not edit by hand |

## USB Drive List

| Mode | Meaning | Listed drives | Unlisted drives |
| --- | --- | --- | --- |
| **Blacklist** (default) | Listed drives are blocked | Not copied | Copied |
| **Whitelist** | Only listed drives are copied | Copied | Not copied |

Switching modes takes effect immediately and auto-saves. In whitelist mode, newly inserted drives are not copied until you add them.

## Backup Folder Layout

Given a target directory `D:\Backup`, drive label `MyDrive`, serial `1234ABCD`:

```
D:\Backup\MyDrive_1234ABCD\
├── Documents\
│   └── report.docx
├── Photos\
│   └── landscape.jpg
└── ...
```

## Building from Source

```sh
pip install pyinstaller pywin32
pyinstaller --onefile --windowed --name UCopy --icon assets/blank.ico ucopy.py
```

Output: `dist\UCopy.exe`. `assets/blank.ico` is a fully transparent icon used to avoid the PyInstaller default.

`.github/workflows/build.yml` builds on every push using a Windows runner and publishes a prerelease on tag push.

## UCopy Server

A standalone Python program (standard library only, PyInstaller-friendly) providing HTTPS/HTTP, multi-user access, quotas and a web GUI for uploads and configuration sync.

| Platform | Artifact | HTTPS | Autostart manager |
|---|---|---|---|
| macOS arm64 | `UCopy-Server-macos-arm64` | System openssl | launchd |
| Windows x64 | `UCopy-Server-Windows-x64.exe` | Needs OpenSSL or Git for Windows; falls back to HTTP with a log warning | None (`--detach` for background) |
| Linux | Run from source | System openssl | None |

Install [Git for Windows](https://git-scm.com/download/win) (ships `openssl.exe`) or OpenSSL to enable HTTPS on Windows, or pass `--disable-https` for plain HTTP on a trusted LAN.

### Data directory

`~/UCopyServer/` on macOS/Linux; `%USERPROFILE%\UCopyServer\` on Windows. Contains `server.json`, `server.db`, `server.log`, `server.pid`, `cert.pem` / `key.pem`, and `files/<username>/`.

### Options

| Option | Default | Description |
|---|---|---|
| `--port PORT` | 8443 | Listening port |
| `--bind-host HOST` | `::` (IPv6 dual-stack) | `0.0.0.0` for IPv4-only, `127.0.0.1` for localhost, or a specific IPv6 address |
| `--data-dir DIR` | `~/UCopyServer/` | Data directory |
| `--detach` | — | Run in background (fork on macOS/Linux, DETACHED_PROCESS on Windows); logs to `<data-dir>/server.log` |
| `--stop` | — | Stop a detached process (SIGTERM → SIGKILL on macOS/Linux, taskkill on Windows) |
| `--log-file PATH` | `<data-dir>/server.log` | Custom log path |
| `--pid-file PATH` | `<data-dir>/server.pid` | Custom PID file |
| `--init-only` | — | Initialize only (cert + admin password) |
| `--print-admin-password` | — | Print the current admin password |
| `--no-autostart` | — | Do not register macOS launchd autostart |
| `--disable-https` | — | Force HTTP; persisted to `server.json`, effective after restart |

### Build

```sh
bash build_macos.sh                                        # macOS arm64
python build_windows.py  # Windows x64
```

`.github/workflows/build-server.yml` builds both platforms and uploads both artifacts to the same release on tag push.

## Remote Mode

UCopy can upload copied files to the server and sync configuration across machines. Clients authenticate with an API key (`<token>.<secret>`) created in the web GUI; the account password never leaves the server.

1. Start the server; the first launch prints a random admin password.
2. In the web GUI, open "API Keys" → create a key → copy it (shown once).
3. In UCopy's settings panel, fill in server address, API key and client name; click "Test Connection" and trust the self-signed certificate fingerprint.
4. Tick "Enable Remote Mode" and complete the three mandatory confirmations. UCopy verifies the connection before enabling.
5. Copied files are uploaded in the background with SHA-256 dedup.

### Key lock and heartbeat

- One key serves one client at a time.
- The client heartbeats every 40 s; the lock is released after 2 minutes of silence.
- Signing in from a new machine takes over the connection; the old client is told it lost the lock.
- The web GUI can kick a client or delete a key.

### Security notes

- Server stores only a token hash and a PBKDF2-SHA256 (200k iterations) secret hash.
- Client key storage: DPAPI on Windows, Keychain on macOS, machine-id derived key on Linux; if none is available the key is not persisted.
- Self-signed HTTPS with fingerprint pinning after the first trust.
- Config sync strips `security.*` and the entire `ucprotect` section (USB authentication state is never uploaded).
- Plain HTTP triggers a one-time warning in the client.

Full API contract: [`ucopy_server/PROTOCOL.md`](ucopy_server/PROTOCOL.md).

## Tech Stack

- Python 3.11+
- `pywin32` — Windows API calls
- `tkinter` — settings UI and the invisible click hotspot
- `hashlib` / `hmac` / `secrets` — USB authentication and backup code
- `http.server` + `sqlite3` + `ssl` (stdlib) — companion server
- `PyInstaller` — packaging
