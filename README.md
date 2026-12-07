# Orbit

**[Landing page](https://anas255-exe.github.io/orbit/)** · **[▶ Watch the 29s launch film](docs/orbit-launch.mp4)**

[![Orbit launch film: a Slack ask becomes a task, Start a chat hands it to an agent, replying to a waiting chat, the space view](docs/orbit-launch.gif)](docs/orbit-launch.mp4)

**Every ask, a task. Every task, an agent.**

Asks from Slack, Teams and Telegram become tasks on one calm desk. Hand one to an agent in a click, then see which agent is waiting on you. No more copying messages into a to-do app and pasting them into one of ten terminals.

**Try it with fake data first** (reads nothing from your disk, never calls an AI): clone the repo and run `python3 server.py --demo` (`py -3 server.py --demo` on Windows).

- **Tasks from anywhere.** Slack is built in through a routine you set up; Teams, Telegram, WhatsApp, email or any script can post tasks to Orbit's local address (see [Routines](#routines)).
- **Hand it to an agent.** *Start a chat* on any task opens your agent in that task's project, with the task as the first message.
- **Every agent chat, one inbox.** Chats waiting for your approval or answer come first, then ready, working, and chats you left behind with uncommitted changes. Reply inline.
- **A to-do list that fills itself.** Now / Next / Later, with tasks pulled from your messages, agent chats, project docs and a brain dump. Focus mode shows one task, a timer and only its chats.
- **Small helpers:** plan my day, break it down, brief me, weekly review, repeating tasks.
- **A desk people ask about.** The Space view turns projects into planets, chats into moons and finished tasks into comets.

Runs on macOS and Windows. Works with Claude Code today; Codex CLI and opencode are next. Orbit reads the session files agents already write, read-only, so there's nothing to set up per repo. *(Click the GIF above to play the [29s launch film](docs/orbit-launch.mp4).)*

| Home | Focus | Space |
|---|---|---|
| ![Home](docs/home.png) | ![Focus](docs/focus.png) | ![Space](docs/space.png) |

*(Screenshots come from demo mode. Every project and chat in them is made up.)*

## Install

**With your agent (macOS or Windows).** Paste this into Claude Code, Codex or Cursor:

```
Install Orbit on this computer by following https://github.com/Anas255-exe/orbit/blob/main/INSTALL.md. Only touch the folders it lists, and tell me what you ran.
```

**Windows, one line** in PowerShell. No Git needed, and it offers to install Python if it's missing. Orbit then opens from the Start menu, or with Ctrl+Alt+O. ([Read the script first](windows/get.ps1): it downloads Orbit to `%LOCALAPPDATA%\Orbit`, asks before installing Python with winget if it's missing, and adds a Start menu shortcut.)

```powershell
irm https://raw.githubusercontent.com/Anas255-exe/orbit/main/windows/get.ps1 | iex
```

From a Git checkout instead: `powershell -ExecutionPolicy Bypass -File windows\install.ps1` (`-Startup` runs it at sign-in, `-Uninstall` removes it).

**macOS, by hand:**

```sh
git clone https://github.com/Anas255-exe/orbit.git && cd orbit
./mac/build.sh              # → ./build/Orbit.app
./mac/build.sh --install    # same, then copies it to ~/Applications
```

The app bundles `server.py` and the pages, picks a free localhost port and starts the server itself. Press ⌃⌥Space or click the menu-bar icon.

You can skip the app and run only the server:

```sh
python3 server.py                  # http://127.0.0.1:4321  (ORBIT_PORT=… to change)
```

## Routines

Anything on your Mac can add a task with one local request (the header keeps other websites from posting):

```sh
curl -X POST http://127.0.0.1:4321/api/task -H 'X-Console: 1' \
  -d '{"title": "Reply to Priya about the API keys", "lane": "now"}'
```

Slack → tasks is built in: turn it on in Review → Settings, and a Claude routine with the Slack connector posts new messages to `/api/slack-ingest`; Orbit keeps only real asks aimed at you. Orbit never logs into your accounts. Note: the menu-bar app picks a free port on first launch; run the server with `ORBIT_PORT=4321` if your routines need a fixed address.

## Demo mode

```sh
python3 server.py --demo           # or ORBIT_DEMO=1
```

This serves made-up projects, chats and tasks whose statuses drift every minute or so. It reads nothing from `~/.claude`, writes only to a temp dir that is deleted on exit, and never calls Claude. Replies and actions are accepted and faked. A small "demo data" tag shows in the UI.

## Privacy

100% local, no telemetry. Orbit reads Claude Code's own session files read-only and keeps its data in `~/Library/Application Support/Orbit/` (`data.json` for tasks, `usage.jsonl` for a local click log with hashed ids and no titles). Set `ORBIT_DATA` to move `data.json`. The usage log stays on your Mac. The only outside request is the pages loading the Geist / DM Mono fonts from Google Fonts. Without a connection, system fonts are used instead.

Optional features that call the `claude` CLI (AI task titles, "plan my day", "Brief me", "break it down") send the relevant task titles or chat text to Claude, exactly like running `claude -p` yourself. Slack → tasks is off by default (Review → Settings).

## Requirements

- macOS 12+, Xcode Command Line Tools (for `swiftc` and `/usr/bin/python3`)
- Python 3.9+ (stdlib only)
- Claude Code (CLI and/or desktop app). Without it, Orbit shows a "Claude Code not found" note. Without the `claude` CLI on your PATH, tasks keep the titles you type and the AI buttons are off.

## Unofficial

Orbit is not affiliated with or endorsed by Anthropic. It relies on Claude Code internals (session file layout, live-session files, the inbox socket) that may change in any release.

## Tests

```sh
HOME=$(mktemp -d) python3 server.py --check --demo
python3 server.py --check
```

## Roadmap

- Adapters for other agents: Codex CLI, opencode
- Multi-monitor desktop mode
- Signed and notarised release builds

## Licence

MIT, see [LICENSE](LICENSE). `vendor/hairline` keeps its own MIT licence.
