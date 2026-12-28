# Third-Party Notices

`JioCalls` is written from scratch under the [MIT License](LICENSE), and **is not a fork** of any repository. However, the packaged Windows builds (`JioCalls.exe` and `JioCallsSetup.exe`) bundle the unmodified prebuilt `b2bua_msvc.exe` binary from `sidhantjohnaind/sipserver` (v1.4.0), and the JioFiber OTP provisioning protocol follows prior open-source community research credited below.

---

## 1. `sidhantjohnaind/sipserver` (Bundled Binary: `b2bua_msvc.exe` v1.4.0)
- **Repository:** https://github.com/sidhantjohnaind/sipserver
- **SHA-256 (`b2bua_msvc.exe` v1.4.0):** `46E183AC411B1B5BA18F55946C9DEF1246AC4561E9C0DCFE70B7E223484F7C22`
- **Role:** Unmodified local loopback SIP B2BUA engine (`127.0.0.1:5061`) handling Jio IMS signaling, `+sip.instance` headers, and AMR-NB/AMR-WB ↔ G.711 audio transcoding.
- **License:** MIT License

```text
MIT License

Copyright (c) 2026

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

---

## 2. Prior JioFiber VoIP / IMS Research & Inspiration
`JioCalls`'s local router OTP provisioning client follows the documented JioFiber JUICE/IMS protocol mapped out by:

- **JFC-Group** (Ankan Pal `@itsyourap` and contributors)
  - https://github.com/JFC-Group
  - https://github.com/JFC-Group/JFC-SIP-Configuration-Tool
  - https://github.com/JFC-Group/JFC-microsip
  - https://github.com/JFC-Group/JFC-RusTone
- **Ankur Pandey (`ankurpandeyvns/jiofiber-sip-proxy`)** — https://hub.docker.com/r/ankurpandeyvns/jiofiber-sip-proxy
- **Siva Theja (`sivatheja10/jiofiber-bridge`)** — https://github.com/sivatheja10/jiofiber-bridge

---

## 3. Underlying Telephony & Python Libraries
- **PJSIP / pjproject** — https://www.pjsip.org/ (compiled into `b2bua_msvc.exe`)
- **opencore-amr** — https://sourceforge.net/projects/opencore-amr/ (AMR-NB/AMR-WB codec compiled into `b2bua_msvc.exe`)
- Python packages listed in [`requirements.txt`](requirements.txt): `customtkinter`, `pystray`, `Pillow`, `sounddevice`, `numpy`, `requests`, `xmltodict`, `pywin32`, `google-api-python-client`, `google-auth-oauthlib`, `google-auth-httplib2`, and `cryptography`.
