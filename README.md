<div align="center">

<img src="assets/banner.jpg" alt="PocketServer — Turn Any Android Phone Into a 24/7 Headless Linux Home Server" width="100%" />

<br />
<br />

# PocketServer

**Turn any spare Android smartphone into a 24/7 headless Ubuntu Linux home server — no root required.**

[![License: MIT](https://img.shields.io/badge/License-MIT-34d399?style=for-the-badge)](LICENSE)
[![Root Required: No](https://img.shields.io/badge/Root_Required-No-38bdf8?style=for-the-badge)](#)
[![Android: Termux + Ubuntu](https://img.shields.io/badge/Runtime-Termux_%2B_Ubuntu-a855f7?style=for-the-badge)](#)
[![SSH: Key-Only](https://img.shields.io/badge/SSH-Ed25519_Hardened-f59e0b?style=for-the-badge)](#)

[Architecture](#-architecture) • [Features](#-key-features) • [Quick Start](#-quick-start) • [Port Map](#-service-port-map) • [Client Tools](#-windows--desktop-client-tools) • [24/7 Tuning](#-247-stability--battery-tuning)

</div>

---

## ✨ Overview

Old or spare Android phones pack **8-core ARM64 CPUs, 8+ GB of RAM, fast UFS storage, Wi-Fi, and a built-in UPS (battery)** — making them dramatically faster and more power-efficient than many single-board computers.

**PocketServer** gives you a production-ready blueprint and toolkit to transform any unrooted Android phone into a silent, headless **Raspberry Pi-style Linux server** running **Ubuntu via `proot-distro`**, complete with:
- Hardened key-only **SSH** (`port 8022`) with automatic login into Ubuntu
- **24/7 Watchdog & `Termux:Boot`** auto-recovery
- **USB-C ADB tunneling** & screen-off **`scrcpy`** emergency control
- **Resilient chunked media uploader** (auto-switches between USB 16 MB chunks and Wi-Fi 8 MB chunks with auto-resume)
- **Autonomous FFmpeg Subtitle Muxer** (`sub_automux.py`) for lossless subtitle embedding

---

## 🏗 Architecture

<div align="center">
  <img src="assets/architecture.jpg" alt="PocketServer System Architecture" width="100%" />
</div>

### How It Works
1. **Android Host Layer (`Termux` + `Termux:Boot`):** Acquires `termux-wake-lock`, runs hardened `sshd` on port `8022`, and spawns a `60s` watchdog daemon that automatically revives crashed services.
2. **Linux Layer (`proot-distro` Ubuntu):** Runs headless CLI services inside `tmux` sessions (Dashboard, Media Manager, Jellyfin, qBittorrent, FileBrowser, and Python automation daemons) with shared access to `/sdcard`.
3. **Client Layer (`Windows / Mac / iPad`):** Connects over Wi-Fi LAN or falls back to a **USB-C ADB tunnel** (`127.0.0.1:18082`) when Wi-Fi is unavailable or when transferring multi-gigabyte media files at USB speeds.

---

## 🚀 Key Features

| Feature | Description |
| :--- | :--- |
| 🔒 **Zero-Root & Hardened SSH** | Runs on stock Android. Disables password & interactive SSH auth (`PasswordAuthentication no`), enforcing Ed25519/RSA key-only access on port `8022`. |
| 🛡️ **24/7 Watchdog & Auto-Boot** | `start-server.sh` + `Termux:Boot` + `watchdog.sh` ensure your server recovers automatically after reboots or Android memory pressure. |
| ⚡ **USB-C + Wi-Fi Hybrid Uploader** | `bg_upload.py` prevents PC sleep, probes USB ADB first (`16 MB` chunks), falls back to Wi-Fi (`8 MB` chunks), and resumes `.part` transfers seamlessly. |
| 🎬 **Lossless Auto-Subtitle Muxer** | `sub_automux.py` watches media folders 24/7, fetches missing subtitles, normalizes encoding to UTF-8, and losslessly embeds them via `ffmpeg -c copy`. |
| 🖥️ **Screen-Off USB Control** | Emergency `scrcpy-off.bat` launches mirrored control with the phone display turned completely off (`-S --power-off-on-close`) to prevent OLED burn-in. |
| 📡 **Network Keepalive Daemon** | `network_keepalive.sh` probes endpoints in parallel and writes atomic latency JSON metrics to prevent aggressive Wi-Fi/carrier idle sleep. |

---

## 🔌 Service Port Map

| Service | Default Port | Purpose |
| :--- | :---: | :--- |
| **OpenSSH** | `8022` | Key-only terminal & SFTP access (auto-enters Ubuntu) |
| **FileBrowser** | `8080` | Web-based file manager for `/sdcard` & server directories |
| **Server Dashboard** | `8081` | System telemetry, service status & quick-launch hub |
| **Media Manager** | `8082` | Chunked upload / `.part` resume & media organizer |
| **qBittorrent WebUI** | `8083` | Direct downloads into `/sdcard/Media/Movies` |
| **Jellyfin** | `8096` | Hardware-friendly media streaming to TV, iPad, and browsers |

> **USB Tunnel:** When connected via USB-C, `usb-autoforward.ps1` forwards local port `18082` → `8082` automatically.

---

## ⚡ Quick Start

### 1. Prepare the Android Phone (Server)
1. Install **[Termux](https://f-droid.org/en/packages/com.termux/)** and **[Termux:Boot](https://f-droid.org/en/packages/com.termux.boot/)** from **F-Droid** *(avoid the outdated Google Play builds)*.
2. *(Optional)* Copy your PC's SSH public key (`~/.ssh/id_ed25519.pub`) to your phone as `/sdcard/Download/pc_key.pub`.
3. Open **Termux**, grant storage permission, and run the automated setup script:
   ```bash
   termux-setup-storage
   curl -fsSL https://raw.githubusercontent.com/sofyanol/PocketServer/main/server/setup.sh -o setup.sh
   bash setup.sh
   ```
4. Once complete, your phone is running hardened SSH on port `8022` with Ubuntu installed and `watchdog.sh` active.

### 2. Configure Your PC (Client)
1. Clone this repository:
   ```bash
   git clone https://github.com/sofyanol/PocketServer.git
   cd PocketServer
   ```
2. Copy `.env.example` to `.env` and set your phone's local Wi-Fi IP:
   ```env
   POCKETSERVER_IP=192.168.1.100
   POCKETSERVER_SSH_PORT=8022
   POCKETSERVER_SSH_USER=server
   ```
3. Launch any helper script from `client/`:
   - `client/ssh/connect-ssh.bat` — Instant SSH into Ubuntu
   - `client/ssh/open-dashboard.bat` — Open Server Dashboard
   - `client/ssh/open-files.bat` — Open FileBrowser
   - `client/media-manager/upload-background.bat` — Resilient background media uploader

### 3. Configure Auto-Subtitle Muxer *(Optional)*
Copy `server/config.example.json` to `/var/lib/sub_automux/config.json` inside Ubuntu and add your API keys (or export `SUBSOURCE_API_KEY` and `JELLYFIN_API_KEY` as environment variables).

---

## 🔋 24/7 Stability & Battery Tuning

To prevent Android / OEMs (EMUI, MIUI, OneUI, ColorOS) from killing background processes:
1. **Airplane Mode + Wi-Fi ON:** Eliminates cellular modem drain and thermal heat.
2. **Disable Battery Optimization:** Exclude **Termux** and **Termux:Boot** from battery optimization / app launch management (set to *Manage Manually* → allow Auto-launch, Secondary launch, and Run in background).
3. **Keep Screen Off:** Set screen timeout to `10s–15s` and disable Always-On Display, Raise-to-Wake, and Double-Tap-to-Wake.
4. **Protect Battery Health:** Enable your OEM's *Smart Charge / Battery Care* limit (or use a smart plug scheduled to cycle charging between 40%–80%).
5. **No `systemd` / No `Docker`:** Inside unrooted `proot-distro`, run background services inside **`tmux`** sessions and register them in `~/start-server.sh`.

---

## 📁 Project Structure

```text
PocketServer/
├── assets/
│   ├── banner.jpg                      # Hero banner
│   └── architecture.jpg                # System architecture diagram
├── server/
│   ├── setup.sh                        # One-shot Termux + Ubuntu + SSH hardening setup
│   ├── network_keepalive.sh            # Parallel latency probe & keepalive daemon
│   ├── sub_automux.py                  # Autonomous FFmpeg subtitle downloader & muxer
│   └── config.example.json             # Template for subtitle & Jellyfin API keys
├── client/
│   ├── ssh/
│   │   ├── connect.ps1                 # PowerShell SSH & SCP upload/download CLI
│   │   ├── connect-ssh.bat             # One-click SSH launcher
│   │   ├── open-dashboard.bat          # Open Web Dashboard (:8081)
│   │   ├── open-files.bat              # Open FileBrowser (:8080)
│   │   └── usb-autoforward.ps1         # Auto ADB port-forwarding daemon
│   ├── media-manager/
│   │   ├── bg_upload.py                # Resilient chunked uploader (USB + Wi-Fi)
│   │   ├── launch-media-manager.bat    # Smart USB/Wi-Fi web UI launcher
│   │   ├── upload-background.bat       # Drag-and-drop / dialog background uploader
│   │   └── README.md                   # Optional ADB setup guide
│   ├── mobaxterm/
│   │   ├── PocketServer.mxtsessions.template
│   │   └── open-mobaxterm.bat
│   └── scrcpy/
│       ├── scrcpy-off.bat              # Screen-off emergency USB control
│       └── README.md                   # scrcpy binary placement guide
├── .env.example                        # Environment configuration template
├── .gitignore                          # Excludes .env, secrets, logs, and binaries
└── LICENSE                             # MIT License
```

---

## 🔐 Security & Privacy

- **Zero hardcoded secrets:** All IP addresses, API keys, and local paths are parameterized via `.env` and `config.example.json`.
- **Key-only SSH:** Password authentication is explicitly disabled in `sshd_config.d/server-hardening.conf`.
- **Local-first:** All services bind to your private LAN or USB ADB loopback by default.

---

## 📄 License

Distributed under the **MIT License**. See [LICENSE](LICENSE) for more information.

---

## ☕ Support the Project

If this project helps you, please consider supporting its ongoing development and maintenance!

<div align="center">

[![Donate with PayPal](https://www.paypalobjects.com/en_US/i/btn/btn_donateCC_LG.gif)](https://www.paypal.com/ncp/payment/HZXA4F94TEA2A)

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-00457C?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/ncp/payment/HZXA4F94TEA2A)

*Your contributions help keep this project 100% free, privacy-first, and ad-free.*

</div>
