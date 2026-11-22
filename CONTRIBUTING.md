# Contributing

- Keep it small: Python 3.9+ stdlib only for the server, no build step for the pages, no new dependencies.
- Run `HOME=$(mktemp -d) python3 server.py --check --demo` and `python3 server.py --check` before a PR. Both must pass.
- UI changes: check them in demo mode (`python3 server.py --demo`) so screenshots never contain your real chats.
- Never commit `data.json`, `usage.jsonl` or screenshots of real sessions.
- Claude Code's session files are an internal format. If a Claude Code update breaks parsing, a PR that fixes `sessions()` / `tail_info()` is the most useful contribution there is.
