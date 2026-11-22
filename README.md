# Orbit

**[Landing page](https://anas255-exe.github.io/orbit/)** · **[▶ Watch the 29s launch film](docs/orbit-launch.mp4)**

[![Orbit launch film: the pulsar ignites, replying to a waiting chat, focus mode, the space view](docs/orbit-launch.gif)](docs/orbit-launch.mp4)

Mission control for your Claude Code sessions. *(Click the GIF to play the [29s launch film](docs/orbit-launch.mp4), recorded in demo mode with `tools/record-launch.mjs`.)*

Orbit is a menu-bar app and local web page for macOS. It shows which Claude Code chats need you (approval or a question), which are ready, which are working, and which you left behind with uncommitted changes, next to a small Now / Next / Later task list that fills itself from your sessions.

| Home | Focus | Space |
|---|---|---|
| ![Home](docs/home.png) | ![Focus](docs/focus.png) | ![Space](docs/space.png) |

*(Screenshots come from demo mode. Every project and chat in them is made up.)*

## Install (build from source)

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
