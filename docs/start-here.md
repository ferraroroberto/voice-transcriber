# Start here: install and run Voice Transcriber

This page takes Voice Transcriber from a fresh clone to a running app, one step at a time. Each step has a command, a check that it worked, and what to do if it did not. Commands run in PowerShell, from the repo folder once it is cloned. How the app works once it runs: [quick-reference.md](quick-reference.md). Updating and moving to another PC: [install.md](install.md).

Steps 1 to 6 give a working app on this PC. Steps 7 to 12 add HTTPS and phone access and are optional.

## 1. Check the prerequisites

You need Windows 10 or 11, `git`, Python 3.11 or newer, a microphone and about 2 GB of free disk.

```powershell
git --version
py -3 --version
```

- **Check:** both print a version, and Python is 3.11 or newer.
- **If it fails:** install the missing tool (git from git-scm.com, Python from python.org), open a new terminal and run the check again.

## 2. Clone and set up

```powershell
git clone https://github.com/ferraroroberto/voice-transcriber.git
cd voice-transcriber
.\setup.bat
```

- **Check:** the run ends with `Setup complete: every required item is ok.` and exits 0. An optional feature listed as `off` is fine at this point.
- **If it fails:** the report names the item that is `missing` or `unknown`. Fix it and run `.\setup.bat` again; a second run leaves what is already done alone. What setup does, item by item: [install](install.md#install).

## 3. Install ffmpeg (human)

ffmpeg converts the browser's recordings. The F8 hotkey works without it.

```powershell
winget install --id Gyan.FFmpeg --exact --source winget
```

- **Check:** `.\.venv\Scripts\python.exe -P src\audio\ffmpeg_tool.py; $LASTEXITCODE` prints `0`.
- **If it fails:** a "failed to update the source" warning before the install is harmless. If the check still prints `1`, open a new terminal and run it again, then read the install output.

## 4. Check the configuration

Setup creates the ignored configs from their samples. The language, microphone and hotkey are in the tracked `config\config.json`; the defaults are English and F8, with a listed microphone when one matches, else the first input device. Edit it if you need other values ([configuration](configuration.md)).

```powershell
.\.venv\Scripts\python.exe -c "from src import load_app_config; c = load_app_config(); print(c.language, c.hotkey)"
```

- **Check:** it prints the language and the hotkey, `english <F8>` by default.
- **If it fails:** the error names what does not parse in `config\config.json`. Correct that line; `git diff config/config.json` shows what differs from the shipped file.

## 5. Start the app

```powershell
.\tray.bat
```

- **Check:** a tray icon appears, `curl.exe -s http://127.0.0.1:8443/healthz` answers with `"ok":true`, and the `git_sha` from `curl.exe -s http://127.0.0.1:8443/api/version` matches `git rev-parse --short HEAD`. The address is `https://` (use `curl.exe -sk`) once step 7 has created the certificate.
- **If it fails:** quit the tray icon if there is one, then run `.\.venv\Scripts\python.exe scripts\launcher.py tray` to read the log lines in the terminal. A port that is already taken is covered in [troubleshooting](troubleshooting.md).

## 6. Dictate once

```powershell
.\scripts\server.bat status
```

Then click into any text field, tap F8, speak, and tap F8 again.

- **Check:** the status shows `running` on `:8090`, and what you said is pasted at the caret. If setup's checklist showed **Hub speech recognition** as `available`, the hub transcribes and no server needs to run on `:8090`.
- **If it fails:** the model takes a while to load on the first start, so run the status again. `.\scripts\server.bat logs` shows what a server started by this app printed. For the wrong microphone, set `machine_specific_mics` ([configuration](configuration.md#configconfigjson--app-level)).

## 7. Optional: create the HTTPS certificate (human)

Windows may ask you to confirm that you trust the new certificate authority.

```powershell
.\.venv\Scripts\python.exe scripts\gen_ssl_cert.py
```

Then right-click the tray icon, choose **Quit**, and run `.\tray.bat`.

- **Check:** `curl.exe -sk https://127.0.0.1:8443/healthz` answers with `"ok":true`, and the browser opens `https://127.0.0.1:8443` without a warning.
- **If it fails:** run the command again and accept the Windows prompt. A browser warning after the PC's name or address changes also means: run it again, then restart the tray.

## 8. Optional: create the access token (human)

Do this before any other device needs the app: with no token only this PC is served, and every other caller that reaches port `8443` is refused. The command prints the token, a secret.

```powershell
.\.venv\Scripts\python.exe scripts\gen_token.py
```

- **Check:** it reports that a new `auth_token` was written. Running it again reports that one is already set and prints no value.
- **If it fails:** the message names the problem with `config\webapp_config.json`. Fix the file and run the command again.

## 9. Optional: set the sign-in password (human)

You type the password twice, at least 8 characters. Only a salted hash is stored.

```powershell
.\.venv\Scripts\python.exe -m src.password set
```

Then right-click the tray icon, choose **Quit**, and run `.\tray.bat`.

- **Check:** `.\.venv\Scripts\python.exe src\password.py status; $LASTEXITCODE` ends with `0`.
- **If it fails:** the status prints `1` when no usable password is stored and `2` when the file cannot be read. Run the set command again ([password gate](remote-access.md#password-gate-companion-to-the-token)).

## 10. Optional: install cloudflared (human)

A Cloudflare tunnel is how a phone reaches the app from anywhere. It needs a Cloudflare account and a domain on it.

```powershell
winget install Cloudflare.cloudflared
```

- **Check:** `cloudflared --version` in a new terminal prints a version.
- **If it fails:** read the winget output, then run the command again.

## 11. Optional: create the tunnel (human)

```powershell
cloudflared tunnel login
```

Then follow the rest of the [one-time setup](remote-access.md#one-time-setup), which creates the tunnel, points your subdomain at it and writes `webapp\cloudflared.yml`. Add the [Cloudflare Access policy](remote-access.md#cloudflare-access-policy-recommended), then quit the tray and run `.\tray.bat`.

- **Check:** your public address opens the app from a device that is not on this network.
- **If it fails:** the tunnel does not start without the token from step 8. Other causes are in [troubleshooting](troubleshooting.md).

## 12. Optional: put the app on the phone (human)

The address below carries the token, so share it only with your own device.

```powershell
Get-Content webapp\last_tunnel_url.txt
```

Open that address in Safari on the phone, then **Share**, **Add to Home Screen**, and open the app from the new icon.

- **Check:** the icon opens the app, and one take records and transcribes.
- **If it fails:** with no such file the tunnel is not running (step 11). For `401`, an Access block or a repeating microphone prompt, see [troubleshooting](troubleshooting.md).

Without a tunnel, a phone on the same network or VPN installs this PC's certificate from `https://<pc-address>:8443/install-ca` (after steps 7 to 9), enables it under **Settings › General › About › Certificate Trust Settings**, and opens the app at the same address.

## Next

- How the app works behind the screens: [quick-reference.md](quick-reference.md).
- Start at log on, update, migrate, uninstall: [install.md](install.md).

## For an agent

Work the steps in order and run each success check before the next step. Steps 1, 2, 4 and 5 are yours, and so is the status command in step 6. Stop and ask the owner at every step marked **human**:

- step 3, installing ffmpeg;
- step 6, speaking the test dictation;
- step 7, the certificate and its trust prompt;
- steps 8 and 9, the access token and the sign-in password;
- steps 10 and 11, the Cloudflare account and its sign-in;
- step 12, the phone.

The app reads no `.env`. Its secrets are in `config\webapp_config.json`, `config\app_password.json` and `webapp\certificates\`: never print them, never invent one, never write a value the owner has not given, and never delete a file to get past a failed step.
