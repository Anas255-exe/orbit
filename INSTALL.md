# Installing Orbit

This file is written for **coding agents** (Claude Code, Codex, Cursor and others) installing Orbit for their user. People can follow it too.

> **Agent:** follow the section for this computer's OS. Only create or change files in the places listed under "What gets touched". Don't use `sudo` or administrator rights. Explain each install step to the user before you run it. Stop and ask before installing anything that's missing (Python, Xcode tools). When you're done, tell the user what you ran and how to open Orbit.

## What gets touched

| | macOS | Windows |
|---|---|---|
| Source | `~/orbit` | `%LOCALAPPDATA%\Orbit\src` (one-line install) or `%USERPROFILE%\orbit` (Git) |
| App | `~/Applications/Orbit.app` | `%LOCALAPPDATA%\Orbit\app` plus a Start menu shortcut |
| Your tasks (created on first run) | `~/Library/Application Support/Orbit` | `%APPDATA%\Orbit` |

Orbit only reads the session files that Claude Code writes (`~/.claude`). It never changes them, and it sends nothing off your machine.

## macOS

Requirements: macOS 12 or later, Python 3.9 or later, Xcode Command Line Tools.

1. Check the tools:
   ```sh
   sw_vers -productVersion
   python3 -c "import sys; print(sys.version)"
   xcode-select -p
   ```
   If `xcode-select -p` fails, ask the user, then run `xcode-select --install`. It opens a system dialog that the user has to click through. Wait until it finishes.
2. Get the code and build:
   ```sh
   git clone https://github.com/Anas255-exe/orbit ~/orbit
   cd ~/orbit && ./mac/build.sh --install
   ```
   If `~/orbit` already exists, run `git -C ~/orbit pull` instead of cloning.
3. Open it: `open ~/Applications/Orbit.app`. Orbit lives in the menu bar, and **⌃⌥Space** opens it from anywhere.

## Windows

Requirements: Windows 10 or 11 and Python 3.9 or later. Git isn't needed. Microsoft Edge comes with Windows; Chrome also works.

**Easiest (one line in PowerShell):**

```powershell
irm https://raw.githubusercontent.com/Anas255-exe/orbit/main/windows/get.ps1 | iex
```

It downloads Orbit to `%LOCALAPPDATA%\Orbit`. If Python is missing, it asks before installing it with winget. Then it adds Orbit to the Start menu and opens it. Running the same line again updates Orbit.

> **Agent:** this line waits for a Y/n answer when Python is missing. If you can't answer prompts, check `py -3 --version` first. If that fails, ask the user, then run `winget install -e --id Python.Python.3.12 --scope user`. (The `python` that ships with Windows is only a Microsoft Store placeholder and doesn't count.)

**Or from a Git checkout:**

```powershell
git clone https://github.com/Anas255-exe/orbit "$env:USERPROFILE\orbit"
powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\orbit\windows\install.ps1"
```

Adding `-Startup` starts Orbit when the user signs in. Ask the user before adding it.

Orbit opens in its own window. After that, open it from the Start menu (search "Orbit") or press **Ctrl+Alt+O** from anywhere. If another app already uses that shortcut, Orbit uses **Ctrl+Alt+Shift+O** instead, and the installer prints which one it got.

To uninstall, run `powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Orbit\src\windows\install.ps1" -Uninstall` (or the same script in your Git checkout). Your tasks are kept in `%APPDATA%\Orbit`.

## Check that it works

- Orbit answers at `http://127.0.0.1:4321` (the macOS app may pick another free port; it's shown in the app).
- If the user has no Claude Code chats yet, show them demo mode: `python3 server.py --demo` on macOS, `py -3 server.py --demo` on Windows, run from the checkout.
- AI buttons (plan my day, brief me, tidy task titles) and Slack filtering need the `claude` CLI on PATH. On Windows, only the native `claude.exe` is used. The Claude desktop app alone is not enough.

## Optional: send Slack messages to Orbit

Offer this only after the install works, and only if the user wants it.

1. In Orbit, open **Review → Settings** and turn on Slack.
2. In the Claude desktop app, create a scheduled task (a routine) with the Slack connector enabled. It has to run on this computer, because Orbit only listens on `127.0.0.1`. Give it instructions like:
   > Every 30 minutes, read new Slack messages that mention me or are in my DMs. POST them as JSON to `http://127.0.0.1:4321/api/slack-ingest` with the header `X-Console: 1`, in this shape: `{"me": "<my Slack name>", "messages": [{"ts", "channel", "from", "text", "permalink", "thread"}]}`.
3. Orbit keeps only real asks aimed at the user and promises they made. Anything Orbit isn't sure about waits in its inbox.

Messages from other apps (WhatsApp, Telegram, email, scripts) can become tasks the same way: POST `{"title": "...", "lane": "now"}` to `/api/task` with the header `X-Console: 1`.
