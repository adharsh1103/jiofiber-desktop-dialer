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

## Download & Install on Another Laptop
Because this repository is **private**, anyone downloading the app needs access to it (either signed into your GitHub account, or added as a collaborator under **Settings → Collaborators**).

1. Sign in to GitHub on the other Windows laptop.
2. Open the latest release: [Releases → Latest](https://github.com/adharsh1103/jio-calls/releases/latest)
3. Download **`JioCallsSetup.exe`** (recommended one-click installer, no admin rights required) — or **`JioCalls.exe`** for portable use.
4. Connect the laptop to your **JioFiber Wi-Fi** and run `JioCallsSetup.exe` (if Windows SmartScreen shows *"Windows protected your PC"*, click **More info → Run anyway**).
5. When Windows Firewall prompts once, allow access on **Private networks** so incoming calls can reach your laptop.
6. Follow the **4-step Setup Wizard**:
   - Auto-detects your JioFiber router (`192.168.29.1`).
   - Sends an **SMS OTP** to your registered Jio mobile number.
   - Optional: Import your **Google Contacts** CSV / vCard from `contacts.google.com`.
   - Test your ringtone and click **Finish & Open**.

*(Note: Each laptop gets its own deterministic virtual MAC and DPAPI-encrypted credentials in `%APPDATA%\JioCalls\`, so you don't need to copy any config files between laptops.)*

## How It Works
JioFiber's router uses a local IMS TLS proxy (port `5068`), mandatory `+sip.instance` headers, and **AMR-WB / AMR-NB** codecs. `JioCalls.exe` silently manages the lightweight MIT-licensed `b2bua_msvc.exe` bridge ([`sidhantjohnaind/sipserver`](https://github.com/sidhantjohnaind/sipserver)) on loopback (`127.0.0.1:5061`) inside a Windows Job Object, plus a built-in local **SIP-TLS relay** (`127.0.0.1:15068` / LAN `:5069`) with a self-signed RSA-2048 cert so routers like `JCOW411/JUICEJFV-2.2` can deliver incoming calls and real caller IDs (`P-Asserted-Identity` / `From`) cleanly. It also provides outgoing ringback (`400+450 Hz`), soft-limited speaker/mic boost sliders, sleep/wake auto-reconnect, contacts, and call history locally.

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

## Credits, Acknowledgements & License
`JioCalls` is written **from scratch** (not a fork) — the Windows UI, Setup Wizard, incoming popup, system tray, local SIP/RTP/G.711 engine, outgoing ringback, speaker/mic boost, Google Contacts CSV/vCard & OAuth2 sync, DPAPI credential storage, sleep/wake recovery, local SIP-TLS relay (with real caller-ID extraction), installer, and automated test suite were built specifically for this project.

Full attribution goes to the open-source developers whose work makes JioFiber calling possible:
- **[`sidhantjohnaind/sipserver`](https://github.com/sidhantjohnaind/sipserver)** (MIT License) — unmodified prebuilt `b2bua_msvc.exe` (v1.4.0) bundled inside `JioCalls.exe` / `JioCallsSetup.exe` as the local loopback SIP B2BUA engine (`127.0.0.1:5061`) handling Jio IMS signaling, `+sip.instance` headers, and AMR-NB/AMR-WB ↔ G.711 transcoding.
- **[`JFC-Group`](https://github.com/JFC-Group)** (Ankan Pal `@itsyourap` and contributors — [`JFC-SIP-Configuration-Tool`](https://github.com/JFC-Group/JFC-SIP-Configuration-Tool), [`JFC-microsip`](https://github.com/JFC-Group/JFC-microsip), [`JFC-RusTone`](https://github.com/JFC-Group/JFC-RusTone)) — foundational JioFiber/AirFiber JUICE/IMS reverse-engineering, `+sip.instance` format, and raw HTTP header-quirk documentation.
- **[`ankurpandeyvns/jiofiber-sip-proxy`](https://hub.docker.com/r/ankurpandeyvns/jiofiber-sip-proxy)** & **[`sivatheja10/jiofiber-bridge`](https://github.com/sivatheja10/jiofiber-bridge)** — early JioFiber router API, OTP authorization flow, and SIP bridge research.
- **[PJSIP / pjproject](https://www.pjsip.org/)** and **[opencore-amr](https://sourceforge.net/projects/opencore-amr/)** — the underlying SIP stack and AMR codecs compiled inside `b2bua_msvc.exe`.

See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for the full upstream MIT license text and notices. `JioCalls` source code is released under the [MIT License](LICENSE).
