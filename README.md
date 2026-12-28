# JioCalls

A simple, friendly Windows desktop softphone for **JioFiber / AirFiber Wi-Fi voice calling** — no emulator, no Docker, no complex setup.

## Features
- **One-Click Install**: Runs as a normal Windows installer (`JioCallsSetup.exe`) with **no administrator rights required**, or as standalone `JioCalls.exe`.
- **Incoming & Outgoing Landline Calls**: Make and receive calls over your JioFiber Wi-Fi directly using your laptop microphone and speakers.
- **Rings Whenever Awake**: Minimizes cleanly to the Windows system tray, rings with a pleasant built-in tone + always-on-top **Answer / Decline** popup + Windows notification.
- **Automatic Sleep/Wake Recovery**: Hooks Windows power events (`WM_POWERBROADCAST`) so waking your laptop automatically reconnects and re-registers your line.
- **Start with Windows (Minimized to Tray)**: Enabled by default and toggleable in Settings.
- **Light, Dark & System Themes**: Clean, uncluttered UI with a 1-click theme switcher.
- **Google Contacts Support**:
  - **Instant Offline Import**: Export your contacts from [contacts.google.com](https://contacts.google.com) as **Google CSV** or **vCard (.vcf)** and import in one click.
  - **Optional Live Google Sync**: Supply your own Google OAuth Desktop `client_secret.json` in Settings to sync directly via the Google People API.
- **Private & Secure Local Storage**: Your JioFiber SIP credentials and Google token are encrypted with **Windows DPAPI** (`%APPDATA%\JioCalls\`) — bound to your Windows user profile and never stored in plaintext or committed to Git.

## Quick Start (End Users)
1. Connect your laptop to your **JioFiber Wi-Fi**.
2. Run **`JioCallsSetup.exe`** (one-click install, no admin prompt).
3. Follow the friendly **4-step Setup Wizard**:
   - Auto-detects your JioFiber router (`192.168.29.1`).
   - Sends an **SMS OTP** to your registered Jio mobile number.
   - Optional: Import your **Google Contacts** CSV / vCard.
   - Test your ringtone and click **Finish & Open**.

## How It Works
JioFiber's router uses a local IMS TLS proxy (port `5068`), mandatory `+sip.instance` headers, and **AMR-WB / AMR-NB** codecs. `JioCalls.exe` silently manages the lightweight MIT-licensed `b2bua_msvc.exe` bridge ([`sidhantjohnaind/sipserver`](https://github.com/sidhantjohnaind/sipserver)) on loopback (`127.0.0.1:5061`) inside a Windows Job Object, while handling all UI, ringing, contacts, call history, sleep/wake recovery, and G.711 audio locally.

## Building From Source
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\build_exe.ps1
```
Pass `-BuildInstaller` if Inno Setup 6 is installed to also produce `installer_out\JioCallsSetup.exe`.

## Running Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Security Notes
Never commit `.env`, `*.dpapi`, `*provisioning*.xml`, `client_secret*.json`, `token.json`, `*.db`, or `logs/`. All are excluded in `.gitignore`.

## Acknowledgements & License
- Calling bridge binary: [`sidhantjohnaind/sipserver`](https://github.com/sidhantjohnaind/sipserver) (MIT License), built on PJSIP and OpenCORE-AMR, with protocol research pioneered by [JFC-Group](https://github.com/JFC-Group).
- `JioCalls` source code is released under the [MIT License](LICENSE).
