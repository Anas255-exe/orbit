#!/usr/bin/env python3
"""Orbit: mission control for your Claude Code sessions. A local server that reads Claude Code's own session
files (read-only) and keeps your tasks in data.json. Python 3.9+ stdlib only.

Run:  python3 server.py                -> http://127.0.0.1:4321 (ORBIT_PORT to change)
      python3 server.py --demo         -> fake, drifting data; reads nothing from ~/.claude (also ORBIT_DEMO=1)
      python3 server.py --check        -> builds state once, runs the self-checks, prints a summary
      python3 server.py --usage-report [--days N]  -> how Orbit gets used, from usage.jsonl
"""
import sys
if sys.version_info < (3, 9): sys.exit("Orbit needs Python 3.9 or newer (found %d.%d)." % sys.version_info[:2])
import glob, hashlib, json, os, random, re, shlex, shutil, socket, subprocess, tempfile, threading, time, uuid
from datetime import datetime
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEMO = "--demo" in sys.argv or os.environ.get("ORBIT_DEMO") == "1"
WIN = os.name == "nt"
HOME = str(Path.home())
HERE = os.path.dirname(os.path.abspath(__file__))
if WIN:  # no console window flashing up for every git / claude call when Orbit runs windowless (pythonw)
    _run = subprocess.run
    def _quiet_run(*a, **k):
        k.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
        return _run(*a, **k)
    subprocess.run = _quiet_run
APPDATA = os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming")
LOCALAPPDATA = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
# your data lives outside the repo / app bundle; demo mode writes only to a fresh temp dir
DATA_DIR = tempfile.mkdtemp(prefix="orbit-demo-") if DEMO else os.path.join(APPDATA, "Orbit") if WIN else os.path.join(HOME, "Library/Application Support/Orbit")
if DEMO: import atexit; atexit.register(shutil.rmtree, DATA_DIR, True)
DATA = (not DEMO and os.environ.get("ORBIT_DATA")) or os.path.join(DATA_DIR, "data.json")  # env var = tests use a temp file
USAGE_LOG = (not DEMO and os.environ.get("ORBIT_USAGE_LOG")) or os.path.join(DATA_DIR, "usage.jsonl")  # local only: what gets clicked / pressed, no titles
PORT = int(os.environ.get("ORBIT_PORT") or 4321)
CLAUDE_DIR = os.path.join(HOME, ".claude")
CLAUDE_BIN = None if DEMO else shutil.which("claude")  # demo never calls Claude.  None = no taskify / plan / brief; tasks keep the titles you typed
if WIN and CLAUDE_BIN and not CLAUDE_BIN.lower().endswith(".exe"):
    CLAUDE_BIN = None  # a claude.cmd shim would run prompts through cmd.exe parsing; only the native claude.exe is used
# Claude desktop app data: macOS, Windows (classic install), Windows (Store / MSIX install: Claude-Data\<package>)
DESK_DIRS = [os.path.join(APPDATA, "Claude"), *glob.glob(os.path.join(LOCALAPPDATA, "Claude-Data", "*"))] if WIN \
    else [os.path.join(HOME, "Library/Application Support/Claude")]
DESK_GLOBS = [os.path.join(d, "claude-code-sessions", "*", "*", "local_*.json") for d in DESK_DIRS]
desk_files = lambda: [f for g in DESK_GLOBS for f in glob.glob(g)]
LIVE_GLOB = os.path.join(HOME, ".claude/sessions/*.json")
CLI_GLOB = os.path.join(HOME, ".claude/projects/*/*.jsonl")
SKIP = ("/scratch-workspaces/", "/.claude/", os.path.realpath(tempfile.gettempdir()).replace("\\", "/") + "/")  # matched against the path with / separators


def pid_alive(pid):
    """Is this process still running? (On Windows os.kill(pid, 0) is not a probe: signal 0 is CTRL_C_EVENT.)"""
    pid = int(pid)
    if pid <= 0: return False
    if not WIN:
        try: os.kill(pid, 0); return True
        except PermissionError: return True
        except OSError: return False
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h: return ctypes.GetLastError() == 5  # access denied = exists
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally: k.CloseHandle(h)


def copy_text(text):
    if WIN: subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True)
    else: subprocess.run(["pbcopy"], input=text, text=True, check=True)


def open_thing(target):
    """A file, folder or URL, with the system's default handler."""
    if WIN: os.startfile(target)
    else: subprocess.run(["open", target], check=True)
H, D = 3600_000, 86400_000
lock = threading.RLock()  # re-entrant: some routes read state() while holding it


def now(): return int(time.time() * 1000)


# ---------- per-file parse cache: a file is re-read only when its mtime or size moved ----------
_pc = {}  # ponytail: never evicts deleted files' entries; a few KB per file, add pruning if it ever matters


def cached(path, fn):
    """fn(path), memoised on (path, st_mtime_ns, st_size). Errors are not cached (the caller sees them every time)."""
    st = os.stat(path)
    key, hit = (st.st_mtime_ns, st.st_size), _pc.get((fn, path))
    if hit and hit[0] == key: return hit[1]
    v = fn(path)
    _pc[(fn, path)] = (key, v)
    return v


def read_json(path):
    with open(path, encoding="utf-8") as f: return json.load(f)


# ---------- data.json ----------
def load():
    try:
        with open(DATA, encoding="utf-8") as f: return json.load(f)
    except FileNotFoundError:
        t = time.localtime()
        start = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)) * 1000)
        # ponytail: sessions started before today are history, not tasks
        return {"installedAt": start, "tasks": [], "projects": {}}


def save(d):
    os.makedirs(os.path.dirname(DATA), exist_ok=True)
    tmp = DATA + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(d, f, indent=1)
    os.replace(tmp, DATA)


# ---------- git (cached 30s per repo) ----------
_git = {}


def git(path, *args):
    try:
        return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""


def repo_root(cwd):
    """Main repo for a cwd (worktrees fold into their parent repo). None = skip."""
    if not cwd or cwd == HOME or any(s in cwd.replace("\\", "/") + "/" for s in SKIP) or not os.path.isdir(cwd): return None
    key = ("root", cwd)
    if key not in _git:
        common = git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        _git[key] = os.path.normpath(os.path.dirname(common)) if common.endswith("/.git") else cwd
    return _git[key]


def repo_info(path):
    key = ("info", path)
    hit = _git.get(key)
    if hit and time.time() - hit[0] < 30: return hit[1]
    dirty = git(path, "status", "--porcelain")
    info = {
        "git": bool(git(path, "rev-parse", "--git-dir")),
        "dirty": len(dirty.splitlines()) if dirty else 0,
        "branch": git(path, "branch", "--show-current"),
        "lastCommit": int(git(path, "log", "-1", "--format=%ct") or 0) * 1000,
    }
    _git[key] = (time.time(), info)
    return info


def docs(path):
    out = []
    for f in glob.glob(os.path.join(path, "*.md")) + glob.glob(os.path.join(path, "docs/**/*.md"), recursive=True):
        out.append({"name": os.path.relpath(f, path), "path": f, "mtime": int(os.path.getmtime(f) * 1000)})
    return sorted(out, key=lambda d: -d["mtime"])[:30]


# ---------- sessions ----------
def live_map():
    """cli session id / local id -> status, for processes that are still running."""
    out = {}
    for f in glob.glob(LIVE_GLOB):
        try:
            d = cached(f, read_json)
            if not pid_alive(d["pid"]): continue
        except Exception:
            continue
        st = d.get("status")
        st = "working" if st == "busy" else "idle" if st == "idle" else "waiting"
        for k in (d.get("sessionId"), d.get("hostSessionId")):
            if k: out[k] = {"status": st, "updated": d.get("updatedAt", 0), "peer": bool(d.get("messagingSocketPath"))}
    return out


def first_prompt(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i > 300: break
                if '"type":"user"' not in line: continue
                c = json.loads(line).get("message", {}).get("content")
                if isinstance(c, list): c = next((x.get("text") for x in c if x.get("type") == "text"), None)
                if isinstance(c, str) and c.strip() and not c.lstrip().startswith(("<", "This session is being continued")):
                    return " ".join(c.split())[:90]
    except Exception:
        pass
    return None


def cli_cwd(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i > 50: break
                m = re.search(r'"cwd":"((?:[^"\\]|\\.)*)"', line)
                if m: return json.loads('"' + m.group(1) + '"')
    except Exception:
        pass
    return None


def sessions():
    live, out, seen = live_map(), [], set()
    logs = {os.path.basename(f)[:-6]: f for f in glob.glob(CLI_GLOB)}
    for f in desk_files():
        try: d = cached(f, read_json)  # read-only here: the cache hands back the same dict each time
        except Exception: continue
        sid, cli = d.get("sessionId"), d.get("cliSessionId")
        seen.add(cli)
        if d.get("scheduledTaskId") == "orbit-slack-sync": continue  # Orbit's own (opt-in) Slack routine
        lv = live.get(sid) or live.get(cli)
        out.append({
            "id": sid, "title": d.get("title") or "Untitled session", "cwd": d.get("cwd"),
            "created": d.get("createdAt", 0), "last": max(d.get("lastActivityAt") or 0, lv["updated"] if lv else 0),
            "archived": bool(d.get("isArchived")), "live": bool(lv), "status": lv["status"] if lv else "ended",
            "kind": "app", "cli": cli, "file": logs.get(cli), "peer": bool(lv and lv["peer"]),
        })
    cutoff = now() - 14 * D
    for cli, f in logs.items():
        try: st = os.stat(f)
        except OSError: continue
        mtime = int(st.st_mtime * 1000)
        if cli in seen or mtime < cutoff: continue
        lv = live.get(cli)
        title = cached(f, first_prompt) or "Terminal session"
        if title.startswith("Split this brain dump"): continue  # console's own call from before --no-session-persistence
        out.append({
            "id": cli, "title": title, "cwd": cached(f, cli_cwd),
            "created": int(st.st_birthtime * 1000) if hasattr(st, "st_birthtime") else mtime,
            "last": mtime, "archived": False, "live": bool(lv), "status": lv["status"] if lv else "ended",
            "kind": "cli", "cli": cli, "file": f, "peer": bool(lv and lv["peer"]),
        })
    for s in out:
        s["repo"] = repo_root(s["cwd"])
    return out


# ---------- what a session is doing (read from the end of its log) ----------
_tail, _usage = {}, {}


def _blocks(d):
    c = d.get("message", {}).get("content")
    return c if isinstance(c, list) else [{"type": "text", "text": c}] if isinstance(c, str) else []


def doing(name, inp):
    """A tool call in plain words: what a session is doing right now."""
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash": return "Running: " + " ".join(str(inp.get("command", "")).split())[:60]
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"): return "Editing " + os.path.basename(str(inp.get("file_path") or inp.get("notebook_path") or ""))
    if name == "Read": return "Reading " + os.path.basename(str(inp.get("file_path", "")))
    if name in ("Grep", "Glob"): return "Searching: " + " ".join(str(inp.get("pattern", "")).split())[:60]
    return "Calling " + str(name).split("__")[-1]


def plan_step(name, inp):
    """{n, of, text} for the in-progress item of a TodoWrite / update_plan call, else None."""
    xs = (inp or {}).get("todos" if name == "TodoWrite" else "items") if isinstance(inp, dict) else None
    if not isinstance(xs, list): return None
    i = next((i for i, x in enumerate(xs) if isinstance(x, dict) and x.get("status") == "in_progress"), None)
    return None if i is None else {"n": i + 1, "of": len(xs), "text": " ".join(str(xs[i].get("content", "")).split())[:80]}


def tail_info(path):
    """{"lastSaid", "lastFull", "ask": "question" | "approval" | None, "doing", "step"}. Cached by file size+mtime."""
    try: st = os.stat(path)
    except (OSError, TypeError): return {}
    key = (st.st_mtime, st.st_size)
    hit = _tail.get(path)
    if hit and hit[0] == key: return hit[1]
    with open(path, "rb") as f:
        f.seek(max(0, st.st_size - 400_000))
        lines = f.read().decode("utf8", "replace").splitlines()[1:]
    msgs = []
    for line in lines:
        if '"type":"assistant"' not in line and '"type":"user"' not in line: continue
        try: d = json.loads(line)
        except Exception: continue
        if d.get("type") in ("assistant", "user") and not d.get("isSidechain"): msgs.append(d)
    info = {"lastSaid": "", "lastFull": "", "ask": None, "lastAt": 0, "doing": "", "step": None}
    asst = next((d for d in reversed(msgs) if d["type"] == "assistant"), None)
    if asst:  # when Claude last spoke: drives `ready` (newer than when you last looked)
        try: info["lastAt"] = int(datetime.fromisoformat(asst.get("timestamp", "").replace("Z", "+00:00")).timestamp() * 1000)
        except Exception: pass
    for d in reversed(msgs):
        t = next((x.get("text") for x in reversed(_blocks(d)) if x.get("type") == "text" and (x.get("text") or "").strip()), None)
        if d["type"] == "assistant" and t:
            info["lastSaid"], info["lastFull"] = " ".join(t.split())[:200], t.strip()[-1200:]; break
    answered = {x.get("tool_use_id") for d in msgs if d["type"] == "user" for x in _blocks(d) if x.get("type") == "tool_result"}
    tools = [x for d in msgs if d["type"] == "assistant" for x in _blocks(d) if x.get("type") == "tool_use"]
    isplan = lambda x: x.get("name") == "TodoWrite" or str(x.get("name", "")).endswith("update_plan")
    # plan/todo calls are bookkeeping: `doing` names the newest real tool call (an unanswered one is always the newest)
    act = next((x for x in reversed(tools) if not isplan(x) and not str(x.get("name", "")).endswith("wrap_up")), None)
    if act: info["doing"] = doing(act.get("name"), act.get("input"))
    plan = next((x for x in reversed(tools) if isplan(x)), None)
    if plan: info["step"] = plan_step(plan.get("name"), plan.get("input"))
    last = msgs[-1] if msgs else None
    if last and last["type"] == "assistant":
        pending = [x for x in _blocks(last) if x.get("type") == "tool_use" and x.get("id") not in answered]
        if pending:  # a tool call nobody answered: a permission prompt or a question card
            info["ask"] = "question" if pending[-1].get("name") in ("AskUserQuestion", "ExitPlanMode") else "approval"
        elif last["message"].get("stop_reason") in ("end_turn", "stop_sequence"):
            for d in reversed(msgs):  # this turn only: back to your last real message
                if d["type"] == "user" and any(x.get("type") == "text" for x in _blocks(d)): break
                for x in _blocks(d):
                    if x.get("type") == "tool_use" and str(x.get("name", "")).endswith("wrap_up") and (x.get("input") or {}).get("ask"):
                        info["ask"] = "question"
            if not info["ask"] and info["lastSaid"].endswith("?"): info["ask"] = "question"
    _tail[path] = (key, info)
    return info


def _local(ts):
    """ISO UTC timestamp from a log → local (YYYY-MM-DD, HH)."""
    try:
        lt = time.localtime(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
        return time.strftime("%Y-%m-%d", lt), lt.tm_hour
    except Exception:
        return None, None


def usage(path):
    """Tokens per local day and hour for one log, read incrementally (only new bytes each time).
    days[d] = total (in + out + cache writes); also out[d], reads[d]; hours[(d, h)] = total."""
    u = _usage.setdefault(path, {"off": 0, "days": {}, "out": {}, "reads": {}, "hours": {}, "last": None})
    try: size = os.path.getsize(path)
    except (OSError, TypeError): return u
    if size == u.get("size"): return u  # nothing appended since the last read: no open, no read
    u["size"] = size
    if size < u["off"]: u.update(off=0, days={}, out={}, reads={}, hours={}, last=None)  # file was rewritten
    with open(path, "rb") as f:
        f.seek(u["off"])
        chunk = f.read()
    end = chunk.rfind(b"\n") + 1
    u["off"] += end
    for line in chunk[:end].decode("utf8", "replace").splitlines():
        if '"usage"' not in line or '"type":"assistant"' not in line: continue
        try: d = json.loads(line)
        except Exception: continue
        m = d.get("message", {})
        if m.get("id") == u["last"]: continue  # one reply is logged once per content block
        u["last"] = m.get("id")
        us = m.get("usage") or {}
        n = us.get("input_tokens", 0) + us.get("output_tokens", 0) + us.get("cache_creation_input_tokens", 0)
        day, hour = _local(d.get("timestamp") or "")
        if not day: continue
        u["days"][day] = u["days"].get(day, 0) + n
        u["out"][day] = u["out"].get(day, 0) + us.get("output_tokens", 0)
        u["reads"][day] = u["reads"].get(day, 0) + us.get("cache_read_input_tokens", 0)
        u["hours"][(day, hour)] = u["hours"].get((day, hour), 0) + n
    return u


# ---------- live token rate per session (comet trails in the space view) ----------
_rate = {}  # key -> (t ms, total tokens, tokens/s)


def rate(key, total, t):
    """Tokens/s since the last sample >=5s ago; rebuilds in between reuse it, so POST rebuilds don't spike it."""
    p = _rate.get(key)
    if not p or total < p[1]: _rate[key] = (t, total, 0.0); return 0.0
    if t - p[0] < 5000: return p[2]
    r = (total - p[1]) * 1000 / (t - p[0])
    _rate[key] = (t, total, r)
    return r


# ---------- state ----------
DESK_CONFIG = next((c for d in DESK_DIRS for c in [os.path.join(d, "claude_desktop_config.json")] if os.path.isfile(c)),
                   os.path.join(DESK_DIRS[0], "claude_desktop_config.json"))


def norm(name): return re.sub(r"[^a-z0-9]", "", name.lower())


def sidebar():
    """Claude app sidebar groups -> ({group_id: name}, {local session id: group_id})."""
    try:
        scopes = cached(DESK_CONFIG, read_json)["preferences"]["epitaxyPrefs"]["dframe-group-scopes"]
    except Exception:
        return {}, {}
    groups, assign = {}, {}
    for sc in scopes.values():
        for g in sc.get("groups", []):
            if g.get("mode", "code") == "code" and g.get("id") and g.get("name"): groups[g["id"]] = g["name"]
        for k, v in sc.get("assignments", {}).items():
            if k.startswith("code:"): assign[k[5:]] = v
    return groups, assign


_NOUSE = {"days": {}, "out": {}, "reads": {}, "hours": {}}


def build_state(light=False):
    """light=True (cold start only): everything except token counts, so the first paint doesn't wait ~10s on reading every log."""
    if DEMO: return demo_state()
    t = now()
    U = (lambda f: _NOUSE) if light else usage
    ss = sessions()
    groups, gassign = sidebar()
    data = load()
    # a repo folder whose name matches a sidebar group ("my-app" ~ "my app") folds into that group
    gkey = {norm(n): "group:" + i for i, n in groups.items()}
    alias = lambda k: gkey.get(norm(os.path.basename(k)), k) if k and os.path.isabs(k) else k
    for s in ss:
        g = gassign.get(s["id"])
        # your pick in the console > Claude sidebar group > the repo it ran in
        s["project"] = data.get("assign", {}).get(s["id"]) or ("group:" + g if g in groups else None) or alias(s["repo"])

    with lock:
        data = load()
        tasks, have = data["tasks"], {x.get("sessionId") for x in data["tasks"]}
        by_id = {s["id"]: s for s in ss}
        changed = False
        # every new Claude session is queued; Haiku decides if it's a real task and writes its title (taskify)
        seen_s = set(data.get("seenSessions", []))
        for s in sorted(ss, key=lambda s: s["created"]):
            if s["created"] >= data["installedAt"] and s["id"] not in have and s["id"] not in seen_s and s["project"] and not s["archived"]:
                data.setdefault("seenSessions", []).append(s["id"])
                changed = True
                if s["title"].endswith("(fork)"): continue  # a fork continues its parent's work, not a new task
                data.setdefault("pending", []).append({"sessionId": s["id"], "project": s["project"], "title": s["title"], "file": s.get("file")})
        for x in tasks:
            s = by_id.get(x.get("sessionId"))
            if s and s["archived"] and x["lane"] != "done":  # archiving the session in Claude closes its task
                x["lane"], x["doneAt"], changed = "done", t, True
            if s and x["title"] in ("Untitled session", "Terminal session") and s["title"] != x["title"]:
                x["title"], changed = s["title"], True
            if x.get("project") and alias(x["project"]) != x["project"]:
                x["project"], changed = alias(x["project"]), True
        live_t = [x for x in tasks if not x.get("deletedAt") or x["deletedAt"] > t - D]  # soft deletes purge after 24h
        if len(live_t) != len(tasks): data["tasks"], changed = live_t, True
        if changed: save(data)

    # projects: every sidebar group, plus anything with a session in 30 days or a goal / task attached
    keys = {"group:" + i for i in groups}
    keys |= {s["project"] for s in ss if s["project"] and not s["archived"] and s["last"] > t - 30 * D}
    keys |= set(data["projects"]) | {x["project"] for x in data["tasks"] if x.get("project") and x["lane"] != "done" and not x.get("deletedAt")}
    projects, names, hidden = [], {}, []
    for k in keys:
        meta = data["projects"].get(k, {})
        mine = [s for s in ss if s["project"] == k and not s["archived"]]
        if k.startswith("group:"):
            if k[6:] not in groups: continue
            name = groups[k[6:]]
            repos = [s["repo"] for s in mine if s["repo"]]
            folder = next((r for r in {s["repo"] for s in ss if s["repo"]} if alias(r) == k), None) or \
                (max(set(repos), key=repos.count) if repos else None)
        elif k.startswith("name:"):
            name, folder = k[5:], None
        else:
            if not os.path.isdir(k): continue
            name, folder = os.path.basename(k), k
        if meta.get("hidden"):
            hidden.append({"path": k, "name": name}); continue
        names[k] = name
        info = repo_info(folder) if folder else {"git": False, "dirty": 0, "branch": "", "lastCommit": meta.get("added", 0)}
        last = max([s["last"] for s in mine] + [info["lastCommit"]])
        live_n = sum(s["live"] for s in mine)
        status = ("active" if live_n or last > t - 2 * D else "stalled" if last < t - 7 * D else "quiet")
        mt = [x for x in data["tasks"] if x.get("project") == k and not x.get("deletedAt")]
        projects.append({
            "path": k, "name": name, "folder": folder, "group": k.startswith("group:"), "last": last, "status": status,
            "live": live_n, "sessions": len(mine), "goal": meta.get("goal", ""),
            "openTasks": sum(x["lane"] != "done" for x in mt), "doneTasks": sum(x["lane"] == "done" for x in mt),
            "docs": docs(folder) if folder else [], **info,
        })
    projects.sort(key=lambda p: -p["last"])

    view, viewed, cleared = [], data.get("viewedAt", {}), data.get("clearedAt", {})
    today = time.strftime("%Y-%m-%d")
    for s in ss:
        if s["archived"]: continue
        age = t - s["last"]
        dirty = repo_info(s["repo"])["dirty"] if s["repo"] else 0
        ti = tail_info(s.get("file")) if age < 14 * D else {}
        ask = ti.get("ask") if s["live"] and s["status"] != "working" else None
        if s["live"] and s["status"] == "waiting" and not ask: ask = "approval"  # the CLI itself says it's blocked on you
        said = ti.get("lastAt") or s["last"]
        seen = max(viewed.get(s["id"], 0), cleared.get(s["id"], 0))
        if ask and cleared.get(s["id"], 0) >= said: ask = None  # `clear`ed: quiet until the transcript grows again
        sent = _sent.get(s["id"])
        s = {**s, "lastSaid": ti.get("lastSaid", ""), "ask": ask, "lastAt": said,
             "lastFull": ti.get("lastFull", ""), "doing": ti.get("doing", ""), "step": ti.get("step"),
             "sentNote": {"text": sent[0], "at": sent[1]} if sent and sent[1] > said else None,  # until Claude speaks again
             "tokensToday": U(s["file"])["days"].get(today, 0) if s.get("file") and age < 2 * D else 0,
             "tokenRate": round(rate(s["file"], sum(usage(s["file"])["days"].values()), t), 1) if s.get("file") and s["live"] and not light else 0}
        # one place for chat state: waiting (approval / asked you) · ready · working · recent · stale (= left behind)
        if s["live"] and ask: grp = "waiting"
        elif s["live"] and s["status"] == "working": grp = "working"
        elif s["live"] and said > seen and t - said < 2 * H: grp = "ready"  # ponytail: 2h expiry covers chats opened outside Orbit
        elif s["live"] or age < 2 * D: grp = "recent"
        elif age < 14 * D and dirty: grp = "stale"
        else: continue
        view.append({**s, "group": grp, "dirty": dirty, "projectName": names.get(s["project"], "")})
    # the one row order: waiting (approval, then asked you; oldest first) → ready (oldest) → working / recent / stale (newest)
    rank = {"waiting": 0, "ready": 1, "working": 2, "recent": 3, "stale": 4}
    view.sort(key=lambda s: (rank[s["group"]], s["ask"] != "approval",
                             s["lastAt"] if s["group"] in ("waiting", "ready") else -s["last"]))
    waiting_p = {s["project"] for s in view if s["group"] == "waiting"}
    for p in projects:  # project card amber reads the same state, so `clear` turns it off too
        if p["path"] in waiting_p: p["status"] = "waiting"
    # ponytail: stale = latest session per project only; older ones are a count, not rows
    keep, older, nrecent = [], {}, 0
    for s in view:
        if s["group"] == "recent":  # Home shows 12, `show more` up to 30
            nrecent += 1
            if nrecent > 30: continue
        if s["group"] == "stale":
            if s["project"] in older: older[s["project"]] += 1; continue
            older[s["project"]] = 0
        keep.append(s)
    for s in keep:
        if s["group"] == "stale": s["older"] = older[s["project"]]
    hidden.sort(key=lambda h: h["name"].lower())
    # review: last 7 days
    days = [time.strftime("%Y-%m-%d", time.localtime((t - i * D) / 1000)) for i in range(6, -1, -1)]
    day_of = lambda ms: time.strftime("%Y-%m-%d", time.localtime(ms / 1000)) if ms else ""
    week = [{"day": d, "done": sum(day_of(x.get("doneAt")) == d for x in data["tasks"]),
             "added": sum(day_of(x.get("created")) == d for x in data["tasks"])} for d in days]
    tokens, tok7, spark = {}, {}, {}
    for s in ss:
        if s.get("file") and s["last"] > t - 8 * D:
            ud = U(s["file"])["days"]
            n = sum(v for d, v in ud.items() if d >= days[0])
            if n: tokens[names.get(s["project"]) or "No project"] = tokens.get(names.get(s["project"]) or "No project", 0) + n
            if n and s["project"]:
                tok7[s["project"]] = tok7.get(s["project"], 0) + n
                sp = spark.setdefault(s["project"], [0] * 7)
                for i, d in enumerate(days): sp[i] += ud.get(d, 0)
    for p in projects:
        p["tokens7"] = tok7.get(p["path"], 0)  # planet size in the space view
        p["spark"] = spark.get(p["path"], [0] * 7)  # rail sparkline: tokens per local day, oldest → today
    # token chart: every session log touched in the last 15 days, by local day and today's hours
    d14 = [time.strftime("%Y-%m-%d", time.localtime((t - i * D) / 1000)) for i in range(13, -1, -1)]
    tok = {"days": [{"day": d, "total": 0, "out": 0, "reads": 0} for d in d14], "hours": [0] * 24}
    idx = {d: i for i, d in enumerate(d14)}
    allt = {"total": 0, "reads": 0, "sessions": 0, "since": None}
    for f in glob.glob(CLI_GLOB):
        u = U(f)  # every log, so the all-time card is complete; incremental after the first read
        if u["days"]:
            allt["total"] += sum(u["days"].values()); allt["reads"] += sum(u["reads"].values()); allt["sessions"] += 1
            first = min(u["days"]); allt["since"] = min(allt["since"] or first, first)
        for d, n in u["days"].items():
            if d in idx:
                row = tok["days"][idx[d]]
                row["total"] += n; row["out"] += u["out"].get(d, 0); row["reads"] += u["reads"].get(d, 0)
        for (d, h), n in u["hours"].items():
            if d == d14[-1]: tok["hours"][h] += n
    tok["all"] = allt
    review = {"suggest": data.get("suggest", []), "slackSync": data.get("slackSync"), "tokensChart": tok, "week": week, "tokens": sorted(tokens.items(), key=lambda kv: -kv[1])[:12], "verify": data.get("verify", []),
              "dayNote": data.get("dayNote") if (data.get("dayNote") or {}).get("date") == days[-1] else None}
    ui = int(max(os.path.getmtime(os.path.join(HERE, f)) for f in ("index.html", "space.html")))  # pages reload when either changes
    return {"now": t, "ui": ui, "tasks": [x for x in data["tasks"] if not x.get("deletedAt")], "projects": projects, "hidden": hidden,
            "sessions": keep, "taskLinks": data.get("taskLinks", {}), "review": review, "banner": _banner["last"], "focus": _banner["focus"],
            **env_info(data)}


def env_info(data):
    """What the page needs to explain itself: demo tag, Claude Code missing, CLI missing, opt-in settings."""
    desk = any(os.path.isdir(os.path.join(d, "claude-code-sessions")) for d in DESK_DIRS)
    return {"demo": DEMO, "claude": {"found": DEMO or os.path.isdir(CLAUDE_DIR) or desk, "cli": DEMO or bool(CLAUDE_BIN)},
            "settings": {k: bool(data.get("settings", {}).get(k)) for k in ("slack", "onboarded")}}


# ---------- demo mode: fictional projects / chats / tasks; reads nothing from ~/.claude, writes only to DATA_DIR (a temp dir) ----------
DEMO_PROJECTS = [  # name, goal, branch, uncommitted
    ("atlas-api", "Ship v2 billing endpoints", "feat/idempotency", 4), ("pixel-shop", "Open the storefront beta to 200 testers", "main", 2),
    ("notes-cli", "Release 1.0 on Homebrew", "release/1.0", 0), ("ml-playground", "Beat the baseline on the sentiment set", "exp/lr-sweep", 3),
    ("docs-site", "Publish the API reference", "main", 1), ("weather-bot", "Stop missing alerts on API timeouts", "fix/retries", 0),
    ("dotfiles", "", "main", 0), ("infra-terraform", "Cut storage costs 30%", "main", 5)]
# project, title, cycle of states (w=working, a=needs approval, q=asked you, r=ready, i=live and seen, e=ended, s=stale), doing lines, last said
DEMO_SESSIONS = [
    ("atlas-api", "Add idempotency keys to POST /charges", "wawr", ["Editing charges.py", "Running: pytest tests/test_charges.py -q", "Reading idempotency.py", "Searching: Idempotency-Key"],
     "Keys are stored for 24h and replays return the cached response. Run the migration on staging now?"),
    ("pixel-shop", "Fix cart total rounding on discounts", "rwqw", ["Editing cart.ts", "Running: npm test -- cart", "Reading discounts.ts"],
     "Found it: discounts were rounded per line instead of on the total. Should I also round tax on the total?"),
    ("notes-cli", "Write the Homebrew formula and release workflow", "wwr", ["Editing release.yml", "Running: brew audit --strict notes", "Editing notes.rb"],
     "Formula passes brew audit; the release workflow builds universal binaries and opens the tap PR."),
    ("ml-playground", "Tune the learning-rate schedule for the sentiment model", "awwi", ["Running: python train.py --lr 3e-4 --sched cosine", "Reading runs/summary.csv", "Editing config.yaml"],
     "Cosine with warmup beats step decay by 1.8 points F1. Next sweep takes ~40 min on the GPU box."),
    ("atlas-api", "Move the rate limiter to Redis", "rww", ["Editing limiter.py", "Running: docker compose up -d redis", "Running: pytest -k limiter"],
     "The limiter now uses a sliding window in Redis; load test holds 2k req/s with p99 under 12 ms."),
    ("docs-site", "Generate the API reference from the OpenAPI spec", "wqwr", ["Running: npx redocly build-docs openapi.yaml", "Editing sidebar.js", "Reading openapi.yaml"],
     "The spec has 14 endpoints without descriptions. Want me to draft them from the handler docstrings?"),
    ("weather-bot", "Retry the forecast API with backoff on timeouts", "wri", ["Editing client.go", "Running: go test ./...", "Reading alerts.go"],
     "Retries use jittered backoff (3 tries, max 8s) and a timeout alert fires only after the last one fails."),
    ("pixel-shop", "Verify Stripe webhook signatures", "awrw", ["Running: stripe listen --forward-to localhost:3000/hooks", "Editing webhooks.ts", "Running: npm test -- webhooks"],
     "Unsigned or replayed events now get a 400 and a log line. Tested with the Stripe CLI."),
    ("dotfiles", "Cut zsh startup time", "e", [], "Startup went from 640 ms to 95 ms by lazy-loading nvm and compinit."),
    ("infra-terraform", "Plan S3 lifecycle rules for old logs", "e", [], "Plan moves logs older than 30 days to Glacier: about 1.2 TB, roughly a third of the bill."),
    ("ml-playground", "Try a distilled model for faster inference", "s", [], "Distilled model is 3x faster at -0.6 F1. Left the benchmark notebook half-done."),
    ("notes-cli", "Experiment: fuzzy search across notes", "s", [], "Fuzzy search works but indexing is slow on 10k notes; parked."),
]
DEMO_TASKS = [  # title, project, lane, area, due in days (None = no due), session index or None
    ("Run the charges migration on staging", "atlas-api", "now", "work", 0, 0), ("Decide on tax rounding for discounted carts", "pixel-shop", "now", "work", 0, 1),
    ("Review the Homebrew tap PR", "notes-cli", "now", "work", 1, 2), ("Write load-test notes for the Redis limiter", "atlas-api", "next", "work", 2, 4),
    ("Draft descriptions for 14 undocumented endpoints", "docs-site", "next", "work", 3, 5), ("Add the webhook secret to the staging env", "pixel-shop", "next", "work", None, 7),
    ("Queue the 40-minute LR sweep overnight", "ml-playground", "next", "work", None, 3), ("Invite the first 50 beta testers", "pixel-shop", "next", "work", 5, None),
    ("Tag notes-cli v1.0.0 and write release notes", "notes-cli", "next", "work", 4, None), ("Add a status-page link to bot alerts", "weather-bot", "next", "work", None, 6),
    ("Apply the S3 lifecycle plan", "infra-terraform", "next", "work", 6, 9), ("Read the attention-is-all-you-need follow-up papers", None, "later", "skills", None, None),
    ("Finish the distilled-model benchmark notebook", "ml-playground", "later", "work", None, 10), ("Speed up fuzzy-search indexing", "notes-cli", "later", "work", None, 11),
    ("Book the dentist", None, "later", "life", None, None),
    ("Fix flaky test in test_refunds.py", "atlas-api", "done", "work", 0, None), ("Lazy-load nvm in .zshrc", "dotfiles", "done", "life", 0, 8),
    ("Add a dark-mode toggle to the docs site", "docs-site", "done", "work", 0, None), ("Pin Python to 3.12 in CI", "ml-playground", "done", "work", -1, None),
    ("Write the retry policy ADR", "weather-bot", "done", "work", -2, None), ("Rotate the staging API keys", "atlas-api", "done", "work", -3, None),
    ("Ship cart page skeleton loaders", "pixel-shop", "done", "work", -4, None), ("Set up Terraform remote state", "infra-terraform", "done", "work", -5, None),
]
DEMO_PERIOD = 75_000  # ms per drift step: statuses move about once a minute, so screenshots / videos look alive


def demo_seed():
    """A fresh data.json in the temp dir: tasks (with task↔chat links), goals, two numbers to verify."""
    t, rnd = now(), random.Random(7)
    midnight = int(time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1)) * 1000)
    tasks, links = [], {}
    for i, (title, proj, lane, area, due, si) in enumerate(DEMO_TASKS):
        x = {"id": f"dt{i:02d}", "title": title, "lane": lane, "area": area, "project": proj and "name:" + proj,
             "created": midnight - rnd.randint(1, 6) * D + rnd.randint(8, 18) * H}
        if lane == "done": x["doneAt"] = midnight + (due or 0) * D + rnd.randint(9, 11) * H if due else t - rnd.randint(20, 120) * 60_000
        elif due is not None: x["due"] = time.strftime("%Y-%m-%d", time.localtime((t + due * D) / 1000))
        if si is not None:
            x["sessionId"] = f"demo-{si:02d}"
            links.setdefault(x["id"], []).append(x["sessionId"])
        tasks.append(x)
    save({"installedAt": t - 14 * D, "tasks": tasks, "taskLinks": links,
          "projects": {"name:" + n: {"goal": g} for n, g, _, _ in DEMO_PROJECTS if g},
          "verify": [{"id": "dv1", "claim": "p99 latency 12 ms at 2k req/s", "source": "k6 run, Redis limiter branch", "check": "", "status": "open", "created": t - 3 * H},
                     {"id": "dv2", "claim": "Glacier move saves ~33% of the S3 bill", "source": "terraform plan + last invoice", "check": "", "status": "open", "created": t - 26 * H}]})


def demo_sessions(t, data):
    n = t // DEMO_PERIOD  # one shared clock; the 2*i phase keeps a mix of waiting / ready / working at every step
    cleared, viewed, out = data.get("clearedAt", {}), data.get("viewedAt", {}), []
    for i, (proj, title, cyc, doings, said) in enumerate(DEMO_SESSIONS):
        sid = f"demo-{i:02d}"
        k = cyc[(n + 2 * i) % len(cyc)]
        since = n * DEMO_PERIOD - i * 7000  # when this state began (staggered a little so the "ago" labels differ)
        last = since if k in "wariq" else t - (5 + i) * H if k == "e" else t - (3 + i % 4) * D
        ask = {"a": "approval", "q": "question"}.get(k)
        if ask and cleared.get(sid, 0) >= since: ask = None
        grp = ("waiting" if ask else "working" if k == "w" else "ready" if k == "r" and max(viewed.get(sid, 0), cleared.get(sid, 0)) < since
               else "stale" if k == "s" else "recent")
        doing = doings[(t // 20_000 + i) % len(doings)] if doings else ""
        sent = _sent.get(sid)
        out.append({
            "id": sid, "title": title, "cwd": f"~/code/{proj}", "created": t - (i + 1) * 2 * H, "last": max(last, t - 60_000) if k == "w" else last,
            "archived": False, "live": k in "wariq", "status": "working" if k == "w" else "idle" if k in "riq" else "waiting" if k == "a" else "ended",
            "kind": "cli", "cli": sid, "file": None, "peer": True, "repo": f"~/code/{proj}", "project": "name:" + proj, "projectName": proj,
            "lastSaid": said, "lastFull": said,
            "ask": ask, "lastAt": since if k in "wariq" else last, "doing": doing if k in "wa" else "",
            "step": {"n": 2 + n % 3, "of": 5, "text": doing} if k == "w" else None,
            "sentNote": {"text": sent[0], "at": sent[1]} if sent and sent[1] > since else None,
            "tokensToday": 0 if k == "s" else int((40_000 + i * 9_000) * (1 + (t % D) / D)),
            "tokenRate": round(30 + (i * 17 + t // 5000) % 90, 1) if k == "w" else 0,
            "group": grp, "dirty": next(d for nm, _, _, d in DEMO_PROJECTS if nm == proj) if k == "s" else 0})
        if k == "s": out[-1]["older"] = 0
    rank = {"waiting": 0, "ready": 1, "working": 2, "recent": 3, "stale": 4}
    out.sort(key=lambda s: (rank[s["group"]], s["ask"] != "approval", s["lastAt"] if s["group"] in ("waiting", "ready") else -s["last"]))
    return out


def demo_state():
    """Same shape as build_state(), all fictional. Tasks / goals / clears are real edits on the temp data.json."""
    t, data = now(), load()
    ss = demo_sessions(t, data)
    days = [time.strftime("%Y-%m-%d", time.localtime((t - i * D) / 1000)) for i in range(13, -1, -1)]
    hour = time.localtime(t / 1000).tm_hour
    meta, projects, hidden, tok7 = data.get("projects", {}), [], [], []
    for j, (name, _, branch, dirty) in enumerate(DEMO_PROJECTS):
        k, rnd = "name:" + name, random.Random(name)
        if meta.get(k, {}).get("hidden"): hidden.append({"path": k, "name": name}); continue
        mine = [s for s in ss if s["project"] == k]
        spark = [rnd.randint(20, 400) * 1000 * (j < 6) for _ in range(6)] + [sum(s["tokensToday"] for s in mine)]
        mt = [x for x in data["tasks"] if x.get("project") == k and not x.get("deletedAt")]
        live_n = sum(s["live"] for s in mine)
        last = max([s["last"] for s in mine] + [t - (j + 1) * D])
        projects.append({"path": k, "name": name, "folder": f"~/code/{name}", "group": False, "last": last,
                         "status": "waiting" if any(s["group"] == "waiting" for s in mine) else "active" if live_n or last > t - 2 * D else "quiet",
                         "live": live_n, "sessions": len(mine), "goal": meta.get(k, {}).get("goal", ""),
                         "openTasks": sum(x["lane"] != "done" for x in mt), "doneTasks": sum(x["lane"] == "done" for x in mt),
                         "docs": [{"name": d, "path": f"~/code/{name}/{d}", "mtime": t - (j + 2) * H} for d in ("README.md", "docs/PLAN.md")],
                         "git": True, "dirty": dirty, "branch": branch, "lastCommit": t - (j + 1) * 3 * H, "tokens7": sum(spark), "spark": spark})
        tok7.append((name, sum(spark)))
    projects.sort(key=lambda p: -p["last"])
    rnd = random.Random(days[-1])
    today_hours = [0] * 24
    for h in range(hour + 1): today_hours[h] = 0 if h < 8 else rnd.randint(40, 180) * 1000
    today_hours[hour] = int(today_hours[hour] * (time.localtime(t / 1000).tm_min + 1) / 60) + sum(s["tokensToday"] for s in ss) // 50
    rows = [{"day": d, "total": (n := sum(today_hours) if i == 13 else random.Random(d).randint(600, 1900) * 1000), "out": n // 9,
             "reads": n * 11} for i, d in enumerate(days)]
    day_of = lambda ms: time.strftime("%Y-%m-%d", time.localtime(ms / 1000)) if ms else ""
    tasks = [x for x in data["tasks"] if not x.get("deletedAt")]
    week = [{"day": d, "done": sum(day_of(x.get("doneAt")) == d for x in tasks), "added": sum(day_of(x.get("created")) == d for x in tasks)} for d in days[-7:]]
    alltot = sum(r["total"] for r in rows) * 6
    review = {"suggest": [], "slackSync": None, "verify": data.get("verify", []), "week": week, "tokens": sorted(tok7, key=lambda kv: -kv[1]),
              "tokensChart": {"days": rows, "hours": today_hours, "all": {"total": alltot, "reads": alltot * 11, "sessions": 214, "since": days[0]}},
              "dayNote": data.get("dayNote") if (data.get("dayNote") or {}).get("date") == days[-1] else None}
    ui = int(max(os.path.getmtime(os.path.join(HERE, f)) for f in ("index.html", "space.html")))
    return {"now": t, "ui": ui, "tasks": tasks, "projects": projects, "hidden": hidden, "sessions": ss, "taskLinks": data.get("taskLinks", {}),
            "review": review, "banner": _banner["last"], "focus": _banner["focus"], **env_info(data)}


def demo_route(path, b):
    """Actions that would touch Claude, Slack, the clipboard or Terminal: accepted and faked. None = handle normally."""
    if path == "/api/open-session" or path == "/api/open-doc":
        if b.get("id"):
            with lock: data = load(); data.setdefault("viewedAt", {})[str(b["id"])] = now(); save(data)
        return {"ok": True}
    if path == "/api/session-send":
        text = str(b.get("text") or "").strip()
        if not text: raise ValueError("Type a message first")
        _sent[str(b.get("id"))] = (text[:200], now())
        return {"delivered": "peer", "note": "Demo: pretend-sent. Nothing left this machine."}
    if path == "/api/dump":
        lines = [l.strip(" -•*\t") for l in str(b.get("text", "")).splitlines() if l.strip(" -•*\t")][:20]
        with lock:
            data = load()
            data["tasks"] += [{"id": uuid.uuid4().hex[:10], "title": l[:140], "lane": "next", "area": "work", "project": b.get("project"), "created": now()} for l in lines]
            save(data)
        return {"added": len(lines)}
    if path == "/api/plan-day":
        with lock:
            data = load()
            nxt = [x for x in data["tasks"] if x["lane"] in ("now", "next") and not x.get("deletedAt")]
            pick = {x["id"] for x in sorted(nxt, key=lambda x: (x.get("due") or "9999", x["lane"] != "now"))[:3]}
            for x in data["tasks"]:
                if x["id"] in pick: x["lane"], x["snoozeUntil"] = "now", 0
                elif x["lane"] == "now": x["lane"] = "next"
            data["dayNote"] = {"date": time.strftime("%Y-%m-%d"), "text": "Demo plan: due-soonest first. Clear the approval waiting in atlas-api before you start."}
            save(data)
        return {"picked": len(pick)}
    if path == "/api/small-step":
        step = "Open the file and write one failing test for it."
        with lock:
            data = load()
            for x in data["tasks"]:
                if x["id"] == b.get("id"): x["step"] = step
            save(data)
        return {"step": step}
    if path == "/api/brief":
        return {"text": "Demo brief: on track, 4 uncommitted files on a feature branch.\nRisk: the migration hasn't run on staging yet.\n"
                        "Docs are a week behind the code.\nTwo chats are waiting on you.\nNext: approve the staging migration."}
    if path == "/api/doc-tasks": return {"added": 0}
    if path == "/api/session-to-project": return {"project": b.get("project"), "added": 0}
    if path == "/api/slack-ingest": raise ValueError("Slack is off in demo mode")
    if path == "/api/project" and str(b.get("path", "")).strip().startswith(("/", "~")): raise ValueError("Demo mode: add a project by name")
    return None


# ---------- usage log (local file, ids hashed, never titles or chat text) ----------
def hid(x): return hashlib.sha1(str(x).encode()).hexdigest()[:12] if x else None


def ulog(action, surface="server", via="auto", **extra):
    line = json.dumps({"ts": now(), "action": action, "surface": surface, "via": via, **extra})
    with lock:
        os.makedirs(os.path.dirname(USAGE_LOG), exist_ok=True)
        with open(USAGE_LOG, "a", encoding="utf-8") as f: f.write(line + "\n")


LOG_SURFACES = ("icon", "menu", "dropdown", "home", "board", "drawer", "projects", "review", "palette", "space", "pill")
REGIONS = ("rail", "header", "tasks", "chats", "recent", "drawer", "sheet", "focus", "dropdown")
KINDS = ("waiting", "ready", "working", "recent", "stale", "now", "next", "later", "done")
VIEWS = ("home", "board", "review", "projects", "mini")
PASSIVE = ("view_time", "session", "scroll_depth", "hover_dwell")
_known = {"m": None, "v": set()}


def known_targets():
    """Every data-log="…" name written in index.html: the only names a `target` may carry (so never a title)."""
    f = os.path.join(HERE, "index.html")
    m = os.path.getmtime(f)
    if _known["m"] != m: _known.update(m=m, v=set(re.findall(r'data-log="([a-z][a-z0-9.]{0,31})"', open(f, encoding="utf8").read())))
    return _known["v"]


def clean_log(b):
    """POST /api/log body → the one line we keep. Every field whitelisted and type-checked; unknown fields dropped."""
    a = str(b.get("action", ""))
    if not re.fullmatch(r"[a-z_]{1,24}(:[A-Za-z0-9/?]{1,12})?", a): raise ValueError("bad action")
    out = {"action": a, "surface": b.get("surface") if b.get("surface") in LOG_SURFACES else "other",
           "via": b.get("via") if b.get("via") in ("click", "key", "hotkey", "banner", "drag", "auto") else "other"}
    if b.get("id"): out["id"] = hid(b["id"])
    t = b.get("target")  # a data-log name, a view, or ds.<dataset key> (the old fallback); anything else (a title) is dropped
    if isinstance(t, str) and (t in known_targets() or t in VIEWS or re.fullmatch(r"ds\.[a-z0-9]{1,12}", t)): out["target"] = t
    for k, ok in (("region", REGIONS), ("kind", KINDS), ("lens", ("all", "project"))):
        if b.get(k) in ok: out[k] = b[k]
    for k, hi in (("gx", 9), ("gy", 9), ("dur", 86_400_000), ("max", 100), ("actions", 100_000)):
        v = b.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= hi: out[k] = int(v)
    return out


def usage_report(path=USAGE_LOG, days=7, t=None):
    """usage.jsonl → the numbers behind `--usage-report`, /api/usage and Review's "How you use Orbit".
    Old lines without the new fields still count where they can (old clicks: target = their dataset key)."""
    t = t or now()
    since = t - days * D
    ev = []
    try:
        with open(path, encoding="utf8", errors="replace") as f:
            for line in f:
                try: e = json.loads(line)
                except Exception: continue
                if isinstance(e, dict) and isinstance(e.get("ts"), (int, float)) and isinstance(e.get("action"), str) and e["ts"] >= since: ev.append(e)
    except FileNotFoundError:
        pass
    ev.sort(key=lambda e: e["ts"])
    day = lambda ms: time.strftime("%Y-%m-%d", time.localtime(ms / 1000))
    num = lambda e, k: e.get(k) if isinstance(e.get(k), (int, float)) and not isinstance(e.get(k), bool) else None
    # visits: each dropdown open (Swift logs `summon`) + each window visit (a `session` from the full page)
    summ = [e for e in ev if e["action"] == "summon"]
    sess = [e for e in ev if e["action"] == "session" and num(e, "dur") is not None]
    win = [e for e in sess if e.get("surface") != "dropdown"]
    per = {day(t - i * D): 0 for i in range(days - 1, -1, -1)}
    for e in summ + win: per[day(e["ts"])] = per.get(day(e["ts"]), 0) + 1
    durs = sorted(e["dur"] for e in sess)
    med = None if not durs else durs[len(durs) // 2] if len(durs) % 2 else (durs[len(durs) // 2 - 1] + durs[len(durs) // 2]) // 2
    visits = {"total": len(summ) + len(win), "per_day": [{"day": d, "n": n} for d, n in sorted(per.items())],
              "median_ms": med, "zero_share": round(sum(e.get("actions") == 0 for e in sess) / len(sess), 3) if sess else None,
              "window": len(win), "dropdown": sum(e.get("via") != "hotkey" for e in summ), "hotkey": sum(e.get("via") == "hotkey" for e in summ),
              "sessions": len(sess)}
    # targets: every click (a keyboard Enter on a row is a click with via=key)
    clicks = [e for e in ev if e["action"].startswith("click:")]
    tgt = lambda e: e.get("target") if isinstance(e.get("target"), str) else e["action"][6:]
    cnt = {}
    for e in clicks:
        c = cnt.setdefault(tgt(e), {"target": tgt(e), "n": 0, "mouse": 0, "key": 0})
        c["n"] += 1; c["mouse"] += e.get("via") == "click"; c["key"] += e.get("via") == "key"
    targets = sorted(cnt.values(), key=lambda c: (-c["n"], c["target"]))
    for c in targets: c["share"] = round(c["n"] / len(clicks), 3)
    rare = sorted(({"target": k, "n": cnt.get(k, {}).get("n", 0)} for k in known_targets() if cnt.get(k, {}).get("n", 0) <= 2), key=lambda r: (r["n"], r["target"]))
    vt = {}
    for e in ev:
        if e["action"] == "view_time" and num(e, "dur") is not None and isinstance(e.get("target"), str):
            v = vt.setdefault(e["target"], {"view": e["target"], "ms": 0, "n": 0}); v["ms"] += e["dur"]; v["n"] += 1
    sw = {}
    for e in clicks:
        to = tgt(e)[4:] if tgt(e).startswith("nav.") else None
        if to and e.get("surface") in VIEWS and e["surface"] != to: sw[(e["surface"], to)] = sw.get((e["surface"], to), 0) + 1
    regions, grid = {}, [[0] * 10 for _ in range(10)]
    for e in clicks:
        if e.get("region") in REGIONS: regions[e["region"]] = regions.get(e["region"], 0) + 1
        gx, gy = num(e, "gx"), num(e, "gy")
        if gx is not None and gy is not None and 0 <= gx <= 9 and 0 <= gy <= 9: grid[int(gy)][int(gx)] += 1
    looked = {}
    for e in ev:
        if e["action"] == "hover_dwell" and isinstance(e.get("target"), str) and e["target"] not in cnt:
            h = looked.setdefault(e["target"], {"target": e["target"], "n": 0, "ms": 0}); h["n"] += 1; h["ms"] += num(e, "dur") or 0
    # first action after opening: the first click / key / chat open after a dropdown summon or inside a window visit (10 min max)
    users = [e for e in ev if (e["action"].startswith(("click:", "key:")) or e["action"] in ("open_chat", "add", "done"))
             and e.get("surface") not in ("icon", "menu", "server")]
    starts = [(e["ts"], e["ts"] + 600_000, True) for e in summ] + [(e["ts"] - e["dur"], e["ts"], False) for e in win]
    first = {}
    for a, b, dd in sorted(starts):
        x = next((u for u in users if a < u["ts"] <= b and (u.get("surface") == "dropdown") == dd), None)
        if x:
            k = tgt(x) if x["action"].startswith("click:") else x["action"]
            first[k] = first.get(k, 0) + 1
    return {"days": days, "since": since, "events": len(ev), "visits": visits, "clicks": len(clicks),
            "targets": targets, "rare": rare,
            "views": sorted(vt.values(), key=lambda v: -v["ms"]),
            "switches": [{"from": a, "to": b, "n": n} for (a, b), n in sorted(sw.items(), key=lambda kv: -kv[1])],
            "regions": dict(sorted(regions.items(), key=lambda kv: -kv[1])), "grid": grid,
            "looked": sorted(looked.values(), key=lambda h: -h["ms"]),
            "first": [{"what": k, "n": n} for k, n in sorted(first.items(), key=lambda kv: -kv[1])][:10]}


def usage_text(r):
    """--usage-report: the same numbers as Review's panel, as plain text."""
    v, ms = r["visits"], lambda x: "-" if x is None else f"{x / 60000:.1f}m" if x >= 60000 else f"{x / 1000:.0f}s"
    L = [f"Orbit usage, last {r['days']} days: {r['events']} events, {r['clicks']} clicks",
         f"Visits: {v['total']} (window {v['window']}, dropdown {v['dropdown']}, hotkey {v['hotkey']}) · median {ms(v['median_ms'])}"
         f" · zero-action {'-' if v['zero_share'] is None else str(round(v['zero_share'] * 100)) + '%'} of {v['sessions']} timed visits",
         "  per day: " + "  ".join(f"{d['day'][5:]} {d['n']}" for d in v["per_day"]), "", "Top targets (count · share · mouse/key):"]
    L += [f"  {c['target']:<22}{c['n']:>5}  {c['share'] * 100:5.1f}%  {c['mouse']}/{c['key']}" for c in r["targets"][:15]] or ["  -"]
    L += ["", "Rarely used (<= 2): " + (", ".join(f"{x['target']}({x['n']})" for x in r["rare"]) or "-"), "", "Time per view:"]
    L += [f"  {x['view']:<10}{ms(x['ms']):>8}  {x['n']} visits" for x in r["views"]] or ["  -"]
    L += ["View switches: " + (", ".join(f"{x['from']}->{x['to']} {x['n']}" for x in r["switches"][:10]) or "-")]
    L += ["", "Clicks per region: " + (", ".join(f"{k} {n}" for k, n in r["regions"].items()) or "-"), "Click grid (rows = top to bottom of the window):"]
    L += ["  " + " ".join(f"{n:>3}" for n in row) for row in r["grid"]]
    L += ["", "Looked at, not clicked: " + (", ".join(f"{h['target']} {h['n']}x" for h in r["looked"]) or "-")]
    L += ["First action after opening: " + (", ".join(f"{f['what']} {f['n']}" for f in r["first"]) or "-")]
    return "\n".join(L)


# ---------- approval banners: only `needs approval`, after 60s, collapsed; Swift shows them if the toggle is on ----------
_banner = {"since": {}, "fired": set(), "last": None, "seq": 0, "focus": False}


def banners(st):
    """Called every warm loop. Every would-be banner is logged (the phase-1 shadow check reads it)."""
    t, b = now(), _banner
    appr = {s["id"]: s for s in st["sessions"] if s["group"] == "waiting" and s["ask"] == "approval"}
    for sid in list(b["since"]):
        if sid not in appr:  # approval resolved (approved in Claude, cleared, or session ended)
            ulog("approval_end", id=hid(sid), dur=t - b["since"].pop(sid), bannered=sid in b["fired"])
            b["fired"].discard(sid)
    for sid in appr: b["since"].setdefault(sid, t)
    due = [appr[sid] for sid, at in b["since"].items() if t - at >= 60_000 and sid not in b["fired"]]
    if not due: return
    b["fired"] |= {s["id"] for s in due}
    ulog("banner_due", n=len(due), ids=[hid(s["id"]) for s in due], silent=b["focus"])
    if b["focus"]: return  # focus mode: silent, no exceptions
    b["seq"] += 1
    one = due[0]
    b["last"] = {"seq": b["seq"], "n": len(due), "id": one["id"] if len(due) == 1 else None,
                 "title": one["title"] if len(due) == 1 else f"{len(due)} chats need approval",
                 "body": "Needs approval: …" + (one["lastSaid"] or "")[-120:] if len(due) == 1 else "Open Orbit to see them"}


def banner_report(path=USAGE_LOG):
    """Shadow check: a banner is a false approval if it was cleared without being opened within 10 min,
    or the approval vanished within 60s of the banner (without being opened)."""
    try: ev = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
    except FileNotFoundError: ev = []
    out = []
    for e in ev:
        if e["action"] != "banner_due": continue
        for i in e["ids"]:
            win = [x for x in ev if x.get("id") == i and e["ts"] <= x["ts"] <= e["ts"] + 600_000]
            opened = any(x["action"] == "open_chat" for x in win)
            cleared = any(x["action"] == "clear" for x in win)
            vanished = any(x["action"] == "approval_end" and x["ts"] - e["ts"] < 60_000 for x in win)
            out.append({"ts": e["ts"], "opened": opened, "false": not opened and (cleared or vanished)})
    return {"banners": len(out), "false": sum(x["false"] for x in out), "opened": sum(x["opened"] for x in out)}


# state is rebuilt in the background (5s while a page polls, else 15s, and only when a watched file moved or 60s passed),
# so the UI never waits on git or file scans. _state is swapped whole: readers never see a half-written one.
_state = {"v": None, "body": b"", "tag": "", "fp": None, "at": 0, "light": True}
_build = threading.Lock()  # one build at a time: the POST thread and the warm loop share the parse / usage caches
_ready = threading.Event()  # set once the first (light) state exists
_wake = threading.Event()  # any POST wakes the warm loop right away
_web = {"at": 0}  # last time a page (not the Swift app) fetched /api/state


def fingerprint():
    """Cheap change check: how many watched files + the newest mtime, plus who is live (a process can exit without
    touching its file). Same value = same state, bar the clock (rebuilt at least every 60s for that)."""
    if DEMO: return now() // 5000  # demo drifts with the clock: a new state every 5s, ~/.claude never looked at
    fs = desk_files() + glob.glob(LIVE_GLOB) + glob.glob(CLI_GLOB) + [DATA, DESK_CONFIG] + [os.path.join(HERE, f) for f in ("index.html", "space.html")]
    m = 0
    for f in fs:
        try: m = max(m, os.stat(f).st_mtime_ns)
        except OSError: pass
    return len(fs), m, json.dumps(live_map(), sort_keys=True)


def publish(st=None, fp=None, light=None):
    """Swap in a state (or re-stamp the current one's banner / focus) with its JSON body and ETag (the body minus `now`)."""
    global _state
    cur = _state
    st = {**(st or cur["v"]), "banner": _banner["last"], "focus": _banner["focus"]}
    tag = '"' + hashlib.sha1(json.dumps({**st, "now": 0}).encode()).hexdigest()[:16] + '"'
    _state = {"v": st, "body": json.dumps(st).encode(), "tag": tag, "fp": cur["fp"] if fp is None else fp,
              "at": cur["at"] if fp is None else time.time(), "light": cur["light"] if light is None else light}
    _ready.set()


def rebuild(light=False, fp=None):
    with _build:
        fp = fp or fingerprint()  # taken before the build: a change during it shows up as a new fingerprint next loop
        publish(build_state(light), fp, light)


def state(fresh=False):
    if not fresh and _state["v"] is None: _ready.wait(30)  # cold start: the light build lands in ~1-2s
    if fresh and _state["light"] and _state["v"] is not None:
        publish(build_state(True), light=True)  # the full build is still running: don't wait ~10s on it (light skips the shared usage cache, so no lock)
    elif fresh or _state["v"] is None: rebuild(light=_state["v"] is None)
    return _state["v"]


TASKIFY_SCHEMA = {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
    "type": "object", "required": ["id", "keep", "title"], "properties": {
        "id": {"type": "string"}, "keep": {"type": "boolean"}, "title": {"type": "string"}}}}}}


def taskify():
    """Turn queued sessions and too-short typed tasks into clear action titles (Haiku). Returns True if it did work."""
    with lock:
        data = load()
        pend = data.get("pending", [])[:12]
        raw = [x for x in data["tasks"] if x.get("raw") and x["lane"] != "done"][:12]
    if not pend and not raw: return False
    if not CLAUDE_BIN:  # no Haiku: every queued session becomes a task under its own title; typed tasks stay as typed
        return _taskify_apply(pend, {x["sessionId"]: {"keep": True, "title": x["title"]} for x in pend})
    st = _state["v"] or {"projects": [], "sessions": []}
    pname = {p["path"]: p["name"] for p in st["projects"]}
    lines = []
    for x in pend:
        lines.append(f'[{x["sessionId"]}] SESSION in project "{pname.get(x["project"], x["project"])}". Title: {x["title"]}. '
                     f'First message: {(first_prompt(x["file"]) if x.get("file") else "") or "-"}')
    for x in raw:
        if x.get("project"):
            recent = [s["title"] for s in st["sessions"] if s["project"] == x["project"]][:6]
            lines.append(f'[{x["id"]}] TYPED by me: "{x["title"]}" in project "{pname.get(x["project"], x["project"])}". '
                         f'Recent work there: {"; ".join(recent) or "-"}')
        else:  # no project given: don't let Haiku guess one
            lines.append(f'[{x["id"]}] TYPED by me: "{x["title"]}".')
    out = claude_json(
        "You keep my to-do list clean. For each item write a clear task title: verb first, specific (what + which thing), max 12 words, "
        "using only the facts given (don't invent details). "
        "SESSION items are Claude chats I started: keep=false if it's a greeting, test, quick question, or not a piece of work I'd track "
        "(e.g. 'hi', 'test', 'what is X'); else keep=true. TYPED items: always keep=true; expand terse text into a clear task using the "
        "project and recent work (e.g. 'ship' in a project whose recent work is the leaderboard UI → 'Ship the leaderboard UI'); "
        "a TYPED item with no project given: never name, guess or mention a project.\n\n"
        + "\n".join(lines), TASKIFY_SCHEMA, model="haiku")
    return _taskify_apply(pend, {str(i["id"]): i for i in out["items"]})


def _taskify_apply(pend, res):
    with lock:
        data = load()
        done_ids = {x["sessionId"] for x in pend}
        for x in pend:
            r = res.get(x["sessionId"])
            if r and r["keep"] and r["title"].strip():
                data["tasks"].append({"id": uuid.uuid4().hex[:10], "title": r["title"].strip()[:140], "lane": "next", "area": "work",
                                      "project": x["project"], "sessionId": x["sessionId"], "created": now()})
        data["pending"] = [x for x in data.get("pending", []) if x["sessionId"] not in done_ids]
        for x in data["tasks"]:
            r = res.get(x["id"])
            if x.get("raw") and r:
                if r["title"].strip(): x["typed"], x["title"] = x["title"], r["title"].strip()[:140]
                x.pop("raw", None)
            elif x.get("raw") and not CLAUDE_BIN: x.pop("raw", None)
        save(data)
    return True


def _warm():
    try: rebuild(light=True)  # cold start: a page in ~1-2s; token counts follow with the full build below
    except Exception: pass
    while True:
        try:
            fp = fingerprint()
            if _state["light"] or fp != _state["fp"] or time.time() - _state["at"] >= 60: rebuild(fp=fp)
            banners(_state["v"])
            if (_state["v"]["banner"], _state["v"]["focus"]) != (_banner["last"], _banner["focus"]): publish()
        except Exception: pass
        try:
            if taskify(): rebuild()
        except Exception: pass  # ponytail: retried next loop; add a backoff if Haiku errors start looping
        _wake.wait(5 if time.time() - _web["at"] < 30 else 15)  # a page open: 5s; only the Swift app (polls every 15s): 15s
        _wake.clear()


# ---------- actions ----------
NO_CLI = "Needs the `claude` CLI (Claude Code) on your PATH. Install it, then restart Orbit."


def claude_p(prompt, cwd=HERE, timeout=120, model=None):
    if not CLAUDE_BIN: raise RuntimeError(NO_CLI)
    # no-session-persistence: the console's own calls must not show up as sessions (and then as tasks)
    r = subprocess.run([CLAUDE_BIN, "-p", "--no-session-persistence", *(["--model", model] if model else []), prompt], capture_output=True, text=True, timeout=timeout, cwd=cwd)
    if r.returncode != 0: raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "claude -p failed")
    return r.stdout.strip()


def claude_json(prompt, schema, model=None, timeout=150):
    """claude -p with an enforced JSON schema: your hooks / CLAUDE.md style rules can't turn the answer into prose."""
    if not CLAUDE_BIN: raise RuntimeError(NO_CLI)
    r = subprocess.run([CLAUDE_BIN, "-p", "--no-session-persistence", "--output-format", "json", "--json-schema", json.dumps(schema),
                        *(["--model", model] if model else []), prompt], capture_output=True, text=True, timeout=timeout, cwd=HERE)
    try: out = json.loads(r.stdout)
    except Exception: raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "claude -p failed")
    if out.get("is_error") or "structured_output" not in out: raise RuntimeError(str(out.get("result", "claude -p failed"))[:300])
    return out["structured_output"]


SLACK_SCHEMA = {"type": "object", "required": ["tasks"], "properties": {"tasks": {"type": "array", "items": {
    "type": "object", "required": ["ts", "title", "kind", "who", "due", "confidence"], "properties": {
        "ts": {"type": "string"}, "title": {"type": "string"}, "kind": {"type": "string", "enum": ["ask", "promise"]},
        "who": {"type": "string"}, "due": {"type": ["string", "null"]}, "confidence": {"type": "number"}}}}}}


def dump(text, project=None):
    """Long / multi-line add-box text → tasks. The project comes from the page (selection, drawer or a named tag); Claude never picks one."""
    out = claude_p(
        "Split this brain dump into separate, short, action-first tasks. "
        "For each pick area: work | skills | life, and lane: now (urgent today, at most 3) | next (this week) | later. "
        f"Today is {time.strftime('%A %Y-%m-%d')}. If a task has a deadline, set due to YYYY-MM-DD, else null. "
        'Reply with ONLY a JSON array like [{"title":"...","area":"work","lane":"next","due":null}].\n\n'
        "Brain dump:\n" + text)
    m = re.search(r"\[.*\]", out, re.S)
    if not m: raise RuntimeError("Claude didn't return a task list. Try again.")
    items = []
    for x in json.loads(m.group()):
        if not isinstance(x, dict) or not str(x.get("title", "")).strip(): continue
        items.append({"id": uuid.uuid4().hex[:10], "title": str(x["title"]).strip()[:140],
                      "area": x.get("area") if x.get("area") in ("work", "skills", "life") else "work",
                      "lane": x.get("lane") if x.get("lane") in ("now", "next", "later") else "next",
                      "project": project, "created": now(),
                      "due": x["due"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(x.get("due"))) else None})
    return items


# ---------- Slack: a Claude app routine fetches messages, Haiku here decides what is a real task ----------
SLACK_RULES = """You turn Slack messages into a to-do list for ME ({me}). Be strict: a useless task is worse than a missed one.

Make a task ONLY when one of these is clearly true:
- ask: someone asks ME (by name, @mention, or in a DM to me) to do, send, review, decide, fix or reply with something, and the thread does not show it already done.
- promise: I wrote that I will do something ("I'll send", "will check", "let me get back", "by EOD/tomorrow"), and I haven't marked it done.

Never make a task for: FYIs, announcements, status updates, bot or automated alerts, thanks/acks/emoji, questions already answered in the thread,
asks aimed at someone else or at the whole channel without naming me, things already done ("done", "sent", "shared", "merged"), vague chatter, or anything I asked of others.

One task per thread: if several messages in a thread are about the same thing, return a single task for it.
Title: start with a verb, be specific: what + for whom + which thing (e.g. "Send Alex the Q3 signup numbers cross-check"). Max 12 words. No "follow up on message".
due: YYYY-MM-DD only if a date or day is stated (today is {today}); else null.
confidence: 0-1, how sure you are this is a real, still-open task for me. Merge duplicates of the same ask into one.
Skip anything already on my list: {existing}

Return {{"tasks": [...]}} with ts copied exactly from the [brackets]; an empty list if nothing qualifies.

Messages (oldest first; "thread" shows earlier replies for context):
{msgs}"""


def slack_ingest(b):
    """b = {"me": "...", "messages": [{ts, channel, from, text, permalink, thread}]} from the routine. Opt-in (Review → Settings)."""
    with lock:
        data = load()
        if not data.get("settings", {}).get("slack"): raise ValueError("Slack → tasks is off. Turn it on in Review → Settings.")
        seen = set(data.get("slackSeen", []))
        existing = [x["title"] for x in data["tasks"] if x["lane"] != "done"] + [x["title"] for x in data.get("suggest", [])]
    msgs = [m for m in (b.get("messages") or []) if isinstance(m, dict) and str(m.get("ts")) not in seen and str(m.get("text", "")).strip()]
    made, inbox = 0, 0
    for i in range(0, len(msgs), 40):  # ponytail: 40 per Haiku call keeps prompts small
        chunk = msgs[i:i + 40]
        lines = "\n".join(f'[{m["ts"]}] #{m.get("channel", "?")} {m.get("from", "?")}: {" ".join(str(m["text"]).split())[:700]}'
                          + (f'\n   thread: {" ".join(str(m["thread"]).split())[:600]}' if m.get("thread") else "") for m in chunk)
        found = claude_json(SLACK_RULES.format(me=b.get("me") or "me", today=time.strftime("%A %Y-%m-%d"),
                                               existing="; ".join(existing[-80:]) or "-", msgs=lines), SLACK_SCHEMA, model="haiku")["tasks"]
        by_ts = {str(x["ts"]): x for x in chunk}
        with lock:
            data = load()
            for f in found:
                if not isinstance(f, dict) or not str(f.get("title", "")).strip(): continue
                src = by_ts.get(str(f.get("ts")), {})
                conf = float(f.get("confidence") or 0)
                item = {"id": uuid.uuid4().hex[:10], "title": str(f["title"]).strip()[:140], "area": "work", "lane": "next",
                        "project": None, "created": now(), "source": "slack", "kind": f.get("kind"), "who": str(f.get("who") or src.get("from") or "")[:60],
                        "link": src.get("permalink"), "channel": src.get("channel"), "confidence": round(conf, 2),
                        "due": f["due"] if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(f.get("due"))) else None}
                if item["title"].lower() in {e.lower() for e in existing}: continue
                sure = conf >= 0.75 or (item["kind"] == "promise" and conf >= 0.6)  # my own promises are real tasks
                if sure: data["tasks"].append(item); made += 1                   # straight onto the list
                elif conf >= 0.5: data.setdefault("suggest", []).append(item); inbox += 1  # maybe: you decide
                existing.append(item["title"])
            data["slackSeen"] = (data.get("slackSeen", []) + [str(x["ts"]) for x in chunk])[-3000:]
            save(data)
    with lock:
        data = load()
        data["slackSync"] = {"at": now(), "read": len(msgs), "tasks": made, "inbox": inbox}
        save(data)
    return data["slackSync"]


def doc_tasks(path, project):
    text = open(path, encoding="utf8", errors="replace").read()[:15000]
    out = claude_p("This is a plan or notes document. List the open, not-yet-done items as short action-first tasks "
                   "(skip anything marked done, ticked [x] or described as finished). Max 10. "
                   'Reply with ONLY a JSON array of strings.\n\n' + text)
    m = re.search(r"\[.*\]", out, re.S)
    if not m: raise RuntimeError("Claude didn't return tasks. Try again.")
    return [str(x).strip()[:140] for x in json.loads(m.group()) if str(x).strip()][:10]


def plan_day(st):
    open_t = [x for x in st["tasks"] if x["lane"] != "done" and (x.get("snoozeUntil") or 0) <= now()]
    lines = "\n".join(f'{x["id"]} | {x["lane"]} | {x["title"]} | due {x.get("due") or "-"} | {x.get("project") or x["area"]}' for x in open_t[:60])
    waiting = "\n".join(f'- {s["title"]} ({s.get("projectName") or "-"})' for s in st["sessions"] if s["group"] == "waiting")
    stale = "\n".join(f'- {s["title"]} ({s["dirty"]} uncommitted)' for s in st["sessions"] if s["group"] == "stale")
    out = claude_p(
        f"Today is {time.strftime('%A %d %b')}. Pick the 3 tasks I should do today (overdue and due-soon first, then what unblocks others). "
        "Write a 2-3 line plain note: why these 3, and which waiting/stale Claude session to clear first. "
        'Reply with ONLY JSON: {"now":["<task id>",...],"note":"..."}\n\n'
        f"Tasks (id | lane | title | due | project):\n{lines}\n\nSessions waiting on me:\n{waiting or '-'}\n\nStale sessions:\n{stale or '-'}")
    m = re.search(r"\{.*\}", out, re.S)
    if not m: raise RuntimeError("Claude didn't return a plan. Try again.")
    return json.loads(m.group())


def brief(p):
    readme = next((d for d in p["docs"] if d["name"].lower() == "readme.md"), None)
    head = open(readme["path"], encoding="utf-8", errors="replace").read()[:3000] if readme else "(no README)"
    log = git(p["folder"], "log", "-15", "--format=%cr | %s") if p["folder"] else "(no folder on this Mac)"
    data = load()
    tasks = [x["title"] for x in data["tasks"] if x.get("project") == p["path"] and x["lane"] != "done"]
    return claude_p(
        f"Project: {p['name']}. Goal: {p['goal'] or 'not set'}.\n"
        f"Uncommitted files: {p['dirty']}. Branch: {p['branch']}.\n"
        f"Docs: {', '.join(d['name'] for d in p['docs'][:15])}\n"
        f"Recent commits:\n{log}\n\nOpen tasks: {tasks}\n\nREADME (start):\n{head}\n\n"
        "In 5 short plain lines: where this project stands, what's risky, and the single next step. No headings.")


def chat_text(cli, limit=12000):
    """The readable back-and-forth of a session (no tool calls), newest kept."""
    f = next(iter(glob.glob(os.path.join(HOME, ".claude/projects/*", cli + ".jsonl"))), None)
    if not f: return ""
    out = []
    with open(f, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"type":"user"' not in line and '"type":"assistant"' not in line: continue
            try: d = json.loads(line)
            except Exception: continue
            c = d.get("message", {}).get("content")
            if isinstance(c, list): c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
            if isinstance(c, str) and c.strip() and not c.lstrip().startswith("<"):
                out.append(("You: " if d["type"] == "user" else "Claude: ") + " ".join(c.split())[:1500])
    return "\n".join(out)[-limit:]


def session_to_project(sid, key, st):
    s = next((x for x in sessions() if x["id"] == sid), None)
    if not s: raise ValueError("Session not found")
    proj = next((p for p in st["projects"] if p["path"] == key), None) if key else None
    chat = chat_text(s["cli"])
    if not chat: raise ValueError("Couldn't read this chat's history on this Mac")
    out = claude_p(
        "Read this Claude Code chat and describe the project it belongs to. "
        + (f'The project is "{proj["name"]}" (goal: {proj["goal"] or "not set"}). ' if proj else "Name the project in 1-3 words. ")
        + "Give a one-sentence goal and up to 4 open, concrete next tasks (short, action-first) that the chat leaves unfinished. "
        'Reply with ONLY JSON: {"name":"...","goal":"...","tasks":["..."]}\n\n'
        f"Chat title: {s['title']}\n\n{chat}", timeout=150)
    m = re.search(r"\{.*\}", out, re.S)
    if not m: raise RuntimeError("Claude didn't return a project. Try again.")
    j = json.loads(m.group())
    if not key:  # new project, unless the name matches one you already have
        name = str(j.get("name") or s["title"])[:60].strip()
        key = next((p["path"] for p in st["projects"] if norm(p["name"]) == norm(name)), "name:" + name)
    with lock:
        data = load()
        data.setdefault("assign", {})[sid] = key
        meta = data["projects"].setdefault(key, {})
        meta.pop("hidden", None)
        meta.setdefault("added", now())
        if not meta.get("goal") and j.get("goal"): meta["goal"] = str(j["goal"])[:200]
        have = {x["title"].lower() for x in data["tasks"] if x.get("project") == key}
        new = [str(x).strip()[:140] for x in (j.get("tasks") or [])[:4] if str(x).strip() and str(x).strip().lower() not in have]
        for title in new:
            data["tasks"].append({"id": uuid.uuid4().hex[:10], "title": title, "lane": "next", "area": "work",
                                  "project": key, "sessionId": None, "created": now()})
        # the session's own auto-task follows it to the project
        for x in data["tasks"]:
            if x.get("sessionId") == sid: x["project"] = key
        save(data)
    return {"project": key, "added": len(new)}


# ---------- reply to a session from Orbit ----------
_sent = {}  # session id -> (text, ms) of the last Orbit send; ponytail: in memory, a server restart forgets the "You →" line
SOCK_RE = re.compile(r"/(private/)?tmp/cc-socks(-\d+)?/\d+\.sock")


def peer_send(s, text):
    """Protocol 1 over the session's own inbox socket (how `claude` sessions message each other):
    an auth line with the inbox's peerToken from ~/.claude/sessions/<pid>.<sha256(sock)>.key, then one user line.
    The receiving Claude sees it as a note from another session, not as you typing."""
    for f in glob.glob(LIVE_GLOB):
        try: d = json.load(open(f, encoding="utf-8"))
        except Exception: continue
        if s["id"] not in (d.get("sessionId"), d.get("hostSessionId")) and s["cli"] != d.get("sessionId"): continue
        try:
            if not pid_alive(d["pid"]): continue  # an old file for this session whose process is gone
        except Exception: continue
        sock = d.get("messagingSocketPath") or ""
        if not SOCK_RE.fullmatch(sock): raise RuntimeError("no inbox socket")
        key = os.path.join(os.path.dirname(f), f'{int(d["pid"])}.{hashlib.sha256(sock.encode()).hexdigest()}.key')
        tok = json.load(open(key, encoding="utf-8"))["peerToken"]
        with socket.socket(socket.AF_UNIX) as c:
            c.settimeout(3); c.connect(sock)
            # session_id: the inbox drops the line if this pid now belongs to another session
            c.sendall((json.dumps({"type": "auth", "token": tok}) + "\n" + json.dumps({
                "type": "user", "session_id": d["sessionId"], "from": "orbit", "msg_id": uuid.uuid4().hex,
                "message": {"role": "user", "content": text}}) + "\n").encode())
        return
    raise RuntimeError("session not live")


def session_send(sid, text):
    """POST /api/session-send: only a session in the current state, only the text typed in its box."""
    s = next((x for x in state()["sessions"] if x["id"] == sid), None)
    if not s: raise ValueError("Session not found")
    text = str(text or "").strip()
    if not text: raise ValueError("Type a message first")
    if len(text) > 4000: raise ValueError("Too long: 4,000 characters max")
    mode, note = "clipboard", ("Copied. Press Ctrl+V then Enter in Claude." if WIN else "Copied. Press ⌘V then Enter in Claude.")
    if s["live"]:
        try:
            peer_send(s, text)
            mode, note = "peer", "Sent as a note from Orbit. If that chat skips permission prompts, Claude holds it until you press Deliver there."
        except Exception:
            pass  # falls back to clipboard + open
    if mode == "clipboard":
        # ponytail: `claude --resume -p` for ended chats is unverified in the desktop app, so they get the fallback too
        copy_text(text)
        open_session(s)
    _sent[sid] = (text[:200], now())
    ulog("send", "home", "click", id=hid(sid), mode=mode)
    return {"delivered": mode, "note": note}


def task_link(b):
    """POST /api/tasklink {task, session, remove?}: pin a chat to a task (focus mode). Max 5 per task, oldest dropped."""
    tid, sid = b.get("task"), b.get("session")
    if not isinstance(tid, str) or not isinstance(sid, str) or not tid or not sid or len(sid) > 100: raise ValueError("task and session required")
    with lock:
        data = load()
        if not any(x["id"] == tid for x in data["tasks"]): raise ValueError("Unknown task")
        links = data.setdefault("taskLinks", {})
        xs = [x for x in links.get(tid, []) if x != sid]
        if not b.get("remove"): xs = (xs + [sid])[-5:]
        if xs: links[tid] = xs
        else: links.pop(tid, None)
        save(data)
    return {"ok": True, "links": xs}


def new_chat(b):
    """POST /api/new-chat {task?, project?}: a fresh Claude Code chat in the project's folder, the task as its first message.
    The chat gets a known id (--session-id), so the task's ↗ opens it and focus mode lists it."""
    st = state()
    t = next((x for x in st["tasks"] if x["id"] == b.get("task")), None) if b.get("task") else None
    key = (t or {}).get("project") or b.get("project")
    p = next((p for p in st["projects"] if p["path"] == key), None)
    folder = p["folder"] if p and p.get("folder") and os.path.isdir(p["folder"]) else HOME
    prompt = ""
    if t:
        prompt = t["title"] + (" — notes: " + t["step"] if t.get("step") else "")
    elif b.get("text"):
        prompt = str(b["text"])
    prompt = re.sub(r"\s+", " ", prompt).strip()[:2000]
    sid = str(uuid.uuid4())
    if not DEMO:
        launch_claude(folder, ["--session-id", sid] + ([prompt] if prompt else []))
    if t:
        with lock:
            data = load()
            x = next((x for x in data["tasks"] if x["id"] == t["id"]), None)
            if x and not x.get("sessionId"): x["sessionId"] = sid
            links = data.setdefault("taskLinks", {})
            links[t["id"]] = (links.get(t["id"], []) + [sid])[-5:]
            save(data)
    ulog("newchat", "home", "click", task=bool(t))
    return {"ok": True, "id": sid, "folder": folder}


def launch_claude(cwd, args):
    """`claude <args>` in a new terminal window in cwd. Args never pass through a shell unquoted."""
    if WIN:
        exe = shutil.which("claude")
        if not exe: raise ValueError("Claude Code isn't installed: install it, then try again")
        if exe.lower().endswith(".exe"):  # native install: no cmd.exe parsing at all
            subprocess.Popen([exe] + args, cwd=cwd, creationflags=0x00000010)  # CREATE_NEW_CONSOLE
            return
        # npm's claude.cmd: hand the args over in env vars expanded after cmd has parsed the line (delayed expansion),
        # so & | < > in a task title stay text. Quotes and ! would still end the quoting, so they're swapped out.
        env, refs = dict(os.environ), []
        for i, a in enumerate(args):
            env[f"ORBIT_ARG{i}"] = a.replace('"', "'").replace("!", ".").replace("%", " percent")
            refs.append(f'"!ORBIT_ARG{i}!"')
        subprocess.Popen(f'cmd /v:on /k claude {" ".join(refs)}', cwd=cwd, env=env, creationflags=0x00000010)
        return
    cmd = f"cd {shlex.quote(cwd)} && claude {' '.join(shlex.quote(a) for a in args)}"
    esc = cmd.replace("\\", "\\\\").replace('"', '\\"')
    subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script "{esc}"',
                    "-e", 'tell application "Terminal" to activate'], check=True)


def open_session(s):
    if s["kind"] == "app":
        if not re.fullmatch(r"local_[A-Za-z0-9-]{1,64}", s["id"]): raise ValueError("bad id")
        open_thing(f"claude://code/continue?session={s['id']}&source=desktop_action")
    else:
        if not re.fullmatch(r"[0-9a-f-]{36}", s["id"]): raise ValueError("bad id")
        if WIN:  # a new console window in the chat's folder
            cwd = s["cwd"] if s["cwd"] and os.path.isdir(s["cwd"]) else HOME
            subprocess.Popen(["cmd", "/k", "claude", "--resume", s["id"]], cwd=cwd, creationflags=0x00000010)  # CREATE_NEW_CONSOLE
            return
        cmd = f"cd {shlex.quote(s['cwd'] or HOME)} && claude --resume {s['id']}"
        esc = cmd.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script "{esc}"',
                        "-e", 'tell application "Terminal" to activate'], check=True)


# ---------- http ----------
class App(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, body, ctype="application/json", etag=None):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if etag: self.send_header("ETag", etag)
        if code == 304: return self.end_headers()  # no body on a 304
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.split("?")[0] in ("/", "/index.html"):  # /?space = the solar-system view (desktop, screensaver)
            page = "space.html" if re.search(r"[?&]space\b", self.path) else "index.html"
            return self.send(200, open(os.path.join(HERE, page), "rb").read(), "text/html; charset=utf-8")
        if self.path.startswith("/vendor/"):  # vendored front-end code (hairline); realpath check keeps ../ inside vendor/
            root = os.path.realpath(os.path.join(HERE, "vendor"))
            f = os.path.realpath(os.path.join(root, self.path.split("?")[0][len("/vendor/"):]))
            if f.startswith(root + os.sep) and os.path.isfile(f):
                ctype = {".js": "text/javascript; charset=utf-8"}.get(os.path.splitext(f)[1], "text/plain; charset=utf-8")
                return self.send(200, open(f, "rb").read(), ctype)
            return self.send(404, {"error": "not found"})
        if self.path.split("?")[0] == "/api/usage":  # GET, aggregated: the Review panel and `--usage-report` read the same thing
            q = parse_qs(urlsplit(self.path).query)
            try: days = max(1, min(90, int(q.get("days", ["7"])[0])))
            except ValueError: days = 7
            return self.send(200, usage_report(days=days))
        if self.path == "/api/state":
            if "Mozilla" in (self.headers.get("User-Agent") or ""): _web["at"] = time.time()  # a page, not the Swift app's URLSession
            state()
            cur = _state  # one snapshot: body and tag always match
            if self.headers.get("If-None-Match") == cur["tag"]: return self.send(304, b"", etag=cur["tag"])
            return self.send(200, cur["body"], etag=cur["tag"])
        if self.path == "/api/slack-cursor":  # where the Slack routine should start reading
            last = (load().get("slackSync") or {}).get("at") or now() - 2 * D
            return self.send(200, {"since": time.strftime("%Y-%m-%d", time.localtime(last / 1000 - 86400)), "sinceMs": last})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        # custom header = browsers on other sites can't post here without a CORS preflight we never answer
        if self.headers.get("X-Console") != "1": return self.send(403, {"error": "forbidden"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            out = self.route(self.path, body)
            if self.path not in ("/api/log", "/api/focus"): state(fresh=True)  # so the UI's next read already shows the change
            _wake.set()  # focus / banner re-stamp, or anything the fresh build raced with
            return self.send(200, out)
        except subprocess.TimeoutExpired:
            self.send(504, {"error": "Claude took too long. Try a shorter dump."})
        except Exception as e:
            self.send(400, {"error": str(e)})

    def route(self, path, b):
        if DEMO and (out := demo_route(path, b)) is not None: return out
        if path == "/api/log":  # whitelisted fields only (clean_log) → one line in usage.jsonl
            e = clean_log(b)
            ulog(e.pop("action"), e.pop("surface"), e.pop("via"), **e)
            return {"ok": True}
        if path == "/api/focus":  # focus mode on/off: banners stay silent while it's on
            _banner["focus"] = bool(b.get("on"))
            return {"ok": True}
        if path == "/api/clear":  # `clear` a waiting/ready chat; undo=True puts it back
            with lock:
                data = load()
                c = data.setdefault("clearedAt", {})
                if b.get("undo"): c.pop(str(b.get("id")), None)
                else: c[str(b.get("id"))] = now()
                save(data)
            return {"ok": True}
        if path == "/api/task":  # create or update
            with lock:
                data = load()
                x = next((t for t in data["tasks"] if t["id"] == b.get("id")), None)
                if b.get("delete"):  # soft: Undo can restore it; purged after 24h (build_state)
                    if x: x["deletedAt"] = now()
                elif x:
                    if b.get("restore"): x.pop("deletedAt", None)
                    was_done = x["lane"] == "done"
                    for k in ("title", "lane", "area", "project", "due", "repeat", "homeLane", "snoozeUntil", "step"):
                        if k in b: x[k] = b[k]
                    if was_done and x["lane"] != "done":  # un-done (Undo): drop doneAt and the repeat copy it spawned
                        data["tasks"] = [t for t in data["tasks"] if t.get("repeatOf") != x["id"] or t["created"] < x.get("doneAt", 0)]
                        x.pop("doneAt", None)
                    if "focusAdd" in b: x["focusMin"] = x.get("focusMin", 0) + int(b["focusAdd"])
                    if b.get("lane") == "done":
                        x["doneAt"] = now()
                        if x.get("repeat") in ("daily", "weekly"):  # repeating: next copy waits until tomorrow / next week
                            nxt = time.localtime(time.time() + (86400 if x["repeat"] == "daily" else 7 * 86400))
                            wake = int(time.mktime((nxt.tm_year, nxt.tm_mon, nxt.tm_mday, 6, 0, 0, 0, 0, -1)) * 1000)
                            data["tasks"].append({**{k: v for k, v in x.items() if k not in ("doneAt", "sessionId", "focusMin", "step")},
                                                  "id": uuid.uuid4().hex[:10], "lane": x.get("homeLane", "now"), "created": now(), "snoozeUntil": wake, "repeatOf": x["id"]})
                else:
                    if not str(b.get("title", "")).strip(): raise ValueError("Task needs a title")
                    title = b["title"].strip()[:140]
                    data["tasks"].append({"id": uuid.uuid4().hex[:10], "title": title,
                                          "lane": b.get("lane", "next"), "area": b.get("area", "work"),
                                          "project": b.get("project"), "created": now(),
                                          **({"raw": True} if len(title.split()) < 4 else {})})  # terse → Haiku writes it out
                save(data)
            return {"ok": True}
        if path == "/api/goal":
            with lock:
                data = load()
                data["projects"].setdefault(b["path"], {})["goal"] = str(b.get("goal", ""))[:200]
                save(data)
            return {"ok": True}
        if path == "/api/project":  # add by folder path or plain name; hide=True removes the card
            raw = str(b.get("path", "")).strip()
            if not raw: raise ValueError("Type a folder path or a project name")
            with lock:
                data = load()
                if "hide" in b:
                    data["projects"].setdefault(raw, {})["hidden"] = bool(b["hide"])
                else:
                    if raw.startswith("~") or os.path.isabs(raw):
                        key = os.path.abspath(os.path.expanduser(raw)).rstrip("/\\") or os.path.abspath(raw)
                        if not os.path.isdir(key): raise ValueError(f"Folder not found: {raw}")
                        key = repo_root(key) or key
                    else:  # a name: reuse the matching project (e.g. a sidebar group) if there is one
                        key = next((p["path"] for p in state()["projects"] if norm(p["name"]) == norm(raw)), "name:" + raw[:60])
                    m = data["projects"].setdefault(key, {})
                    m.pop("hidden", None)
                    m["added"] = now()
                save(data)
            return {"ok": True}
        if path == "/api/slack-ingest":
            return slack_ingest(b)
        if path == "/api/settings":  # opt-in switches; only known keys, only booleans
            with lock:
                data = load()
                st = data.setdefault("settings", {})
                for k in ("slack", "onboarded"):  # onboarded: the first-run intro + tour was seen or skipped
                    if k in b: st[k] = bool(b[k])
                save(data)
            return {"ok": True}
        if path == "/api/suggest":  # accept or dismiss a maybe-task from Slack
            with lock:
                data = load()
                x = next((x for x in data.get("suggest", []) if x["id"] == b.get("id")), None)
                if not x: raise ValueError("Already handled")
                data["suggest"] = [y for y in data["suggest"] if y["id"] != x["id"]]
                if b.get("accept"): data["tasks"].append({**x, "created": now()})
                save(data)
            return {"ok": True}
        if path == "/api/doc-tasks":
            st = state()
            p = next((p for p in st["projects"] if any(d["path"] == b.get("path") for d in p["docs"])), None)
            if not p: raise ValueError("Unknown doc")
            titles = doc_tasks(b["path"], p["path"])
            with lock:
                data = load()
                have = {x["title"].lower() for x in data["tasks"] if x.get("project") == p["path"]}
                new = [x for x in titles if x.lower() not in have]
                data["tasks"] += [{"id": uuid.uuid4().hex[:10], "title": x, "lane": "next", "area": "work", "project": p["path"],
                                   "created": now()} for x in new]
                save(data)
            return {"added": len(new)}
        if path == "/api/plan-day":
            plan = plan_day(state())
            with lock:
                data = load()
                pick = [i for i in plan.get("now", []) if any(x["id"] == i for x in data["tasks"])][:3]
                for x in data["tasks"]:
                    if x["id"] in pick: x["lane"], x["snoozeUntil"] = "now", 0
                    elif x["lane"] == "now": x["lane"] = "next"
                data["dayNote"] = {"date": time.strftime("%Y-%m-%d"), "text": str(plan.get("note", ""))[:600]}
                save(data)
            return {"picked": len(pick)}
        if path == "/api/small-step":
            x = next((x for x in load()["tasks"] if x["id"] == b.get("id")), None)
            if not x: raise ValueError("Task not found")
            step = claude_p(f'Task: "{x["title"]}". Give the single first step I can do in 10 minutes to get started. '
                            "One short sentence, starting with a verb. No preamble.", timeout=60)[:200]
            with lock:
                data = load()
                for t in data["tasks"]:
                    if t["id"] == x["id"]: t["step"] = step
                save(data)
            return {"step": step}
        if path == "/api/verify":  # numbers to double-check before they go to anyone
            with lock:
                data = load()
                q = data.setdefault("verify", [])
                v = next((v for v in q if v["id"] == b.get("id")), None)
                if b.get("delete"): data["verify"] = [v for v in q if v["id"] != b.get("id")]
                elif v:
                    for k in ("claim", "source", "check", "status"):
                        if k in b: v[k] = str(b[k])[:400]
                else:
                    if not str(b.get("claim", "")).strip(): raise ValueError("Write the number or claim to verify")
                    q.insert(0, {"id": uuid.uuid4().hex[:10], "claim": str(b["claim"]).strip()[:400],
                                 "source": str(b.get("source", "")).strip()[:400], "check": "", "status": "open", "created": now()})
                save(data)
            return {"ok": True}
        if path == "/api/session-to-project":
            return session_to_project(str(b.get("id", "")), b.get("project"), state())
        if path == "/api/dump":
            proj = b.get("project") if any(p["path"] == b.get("project") for p in state()["projects"]) else None
            items = dump(str(b.get("text", ""))[:4000], proj)
            with lock:
                data = load(); data["tasks"] += items; save(data)
            return {"added": len(items)}
        if path == "/api/brief":
            p = next((p for p in state()["projects"] if p["path"] == b.get("path")), None)
            if not p: raise ValueError("Unknown project")
            return {"text": brief(p)}
        if path == "/api/open-session":
            s = next((s for s in sessions() if s["id"] == b.get("id")), None)
            if not s: raise ValueError("Session not found")
            open_session(s)
            with lock:  # opened through Orbit = seen: drops out of Ready
                data = load(); data.setdefault("viewedAt", {})[s["id"]] = now(); save(data)
            return {"ok": True}
        if path == "/api/tasklink":
            return task_link(b)
        if path == "/api/new-chat":
            return new_chat(b)
        if path == "/api/session-send":
            return session_send(b.get("id"), b.get("text"))
        if path == "/api/open-doc":
            ok = any(d["path"] == b.get("path") for p in state()["projects"] for d in p["docs"])
            if not ok: raise ValueError("Unknown doc")
            open_thing(b["path"])
            return {"ok": True}
        raise ValueError("Unknown action")


if __name__ == "__main__":
    if "--usage-report" in sys.argv:
        i = sys.argv.index("--days") + 1 if "--days" in sys.argv else 0
        print(usage_text(usage_report(days=max(1, int(sys.argv[i])) if i else 7))); sys.exit(0)
    if "--banner-report" in sys.argv:  # phase-1 shadow check: ≤1 false approval in a day → banners on by default
        print(json.dumps(banner_report())); sys.exit(0)
    if DEMO and not os.path.exists(DATA): demo_seed()
    if "--check" in sys.argv:
        st = build_state()
        groups = {}
        for s in st["sessions"]: groups[s["group"]] = groups.get(s["group"], 0) + 1
        assert all(k in st for k in ("tasks", "projects", "sessions"))
        assert all(s["group"] in ("waiting", "ready", "working", "recent", "stale") for s in st["sessions"])
        assert rate("k", 100, 0) == 0 and rate("k", 900, 3000) == 0 and rate("k", 1100, 10_000) == 100 and rate("k", 1100, 12_000) == 100
        import tempfile  # shadow-check maths: one banner cleared unopened (false), one opened (fine)
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            for e in ({"ts": 0, "action": "banner_due", "ids": ["a", "b"]}, {"ts": 5, "action": "clear", "id": "a"},
                      {"ts": 9, "action": "open_chat", "id": "b"}, {"ts": 700_000, "action": "open_chat", "id": "a"}):
                f.write(json.dumps(e) + "\n")
        assert banner_report(f.name) == {"banners": 2, "false": 1, "opened": 1}, banner_report(f.name)
        os.remove(f.name)
        # usage log: whitelist drops titles / unknown fields; aggregator maths on a tiny fixture
        e = clean_log({"action": "click:open", "surface": "home", "via": "click", "target": "Fix the login bug", "title": "secret",
                       "region": "chats", "kind": "waiting", "gx": 3, "gy": 12, "lens": "my-app", "dur": True, "id": "abc"})
        assert e == {"action": "click:open", "surface": "home", "via": "click", "id": hid("abc"), "region": "chats", "kind": "waiting", "gx": 3}, e
        assert clean_log({"action": "click:v", "target": "nav.board"})["target"] == "nav.board" and "nav.board" in known_targets()
        assert clean_log({"action": "view_time", "target": "home", "dur": 5000.7, "via": "auto"}) == {"action": "view_time", "surface": "other", "via": "auto", "target": "home", "dur": 5000}
        try: clean_log({"action": "Fix the bug"}); assert False
        except ValueError: pass
        T = 10 * D
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            for e in ({"ts": T - 9 * D, "action": "click:v"}, {"ts": T - 100, "action": "summon", "surface": "icon", "via": "hotkey"},
                      {"ts": T - 90, "action": "click:open", "surface": "dropdown", "via": "click", "target": "chat.row", "gx": 2, "gy": 3, "region": "dropdown"},
                      {"ts": T - 80, "action": "click:v", "surface": "home", "via": "key", "target": "nav.board", "region": "rail"},
                      {"ts": T - 70, "action": "view_time", "target": "home", "dur": 4000}, {"ts": T - 60, "action": "hover_dwell", "target": "planday", "dur": 2000},
                      {"ts": T - 50, "action": "session", "surface": "home", "dur": 1000, "actions": 0},
                      {"ts": T - 40, "action": "session", "surface": "home", "dur": 3000, "actions": 2}):
                f.write(json.dumps(e) + "\n")
            f.write("not json\n")
        r = usage_report(f.name, 7, T)
        os.remove(f.name)
        assert r["events"] == 7 and r["clicks"] == 2 and r["visits"]["total"] == 3 and r["visits"]["hotkey"] == 1 and r["visits"]["window"] == 2, r["visits"]
        assert r["visits"]["median_ms"] == 2000 and r["visits"]["zero_share"] == 0.5
        assert [c["target"] for c in r["targets"]] == ["chat.row", "nav.board"] and r["targets"][1]["key"] == 1
        assert r["grid"][3][2] == 1 and r["regions"] == {"dropdown": 1, "rail": 1} and r["switches"] == [{"from": "home", "to": "board", "n": 1}]
        assert r["looked"] == [{"target": "planday", "n": 1, "ms": 2000}] and r["first"] == [{"what": "nav.board", "n": 2}, {"what": "chat.row", "n": 1}]
        assert r["views"] == [{"view": "home", "ms": 4000, "n": 1}] and any(x["target"] == "planday" for x in r["rare"])
        assert usage_report("/nonexistent/usage.jsonl")["visits"]["total"] == 0
        assert doing("Bash", {"command": "python   reconcile.py --dry " + "x" * 80}) == "Running: python reconcile.py --dry " + "x" * 34
        assert doing("Edit", {"file_path": "/a/b/compose-gen.py"}) == "Editing compose-gen.py"
        assert doing("Read", {"file_path": "/a/README.md"}) == "Reading README.md"
        assert doing("Grep", {"pattern": "def  main"}) == "Searching: def main"
        assert doing("mcp__slack__send", None) == "Calling send" and doing("Weird", "x") == "Calling Weird"
        assert plan_step("TodoWrite", {"todos": [{"content": "a", "status": "completed"}, {"content": "b", "status": "in_progress"}, {}]}) == {"n": 2, "of": 3, "text": "b"}
        assert plan_step("mcp__ccd_turn__update_plan", {"items": [{"content": "a", "status": "pending"}]}) is None
        assert all(len(p["spark"]) == 7 and sum(p["spark"]) == p["tokens7"] for p in st["projects"]), "spark ≠ 7-day tokens"
        assert isinstance(st["taskLinks"], dict)
        # parse cache: same file = cached object; a rewrite (size / mtime moved) = re-read
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f: json.dump({"a": 1}, f)
        a = cached(f.name, read_json)
        assert cached(f.name, read_json) is a
        with open(f.name, "w") as g: json.dump({"a": 22}, g)
        assert cached(f.name, read_json) == {"a": 22}
        os.remove(f.name)
        # ETag ignores `now`, changes with content; fingerprint is stable when nothing moved
        publish({**st, "now": 1}, fingerprint(), False); t1 = _state["tag"]
        publish({**st, "now": 2}); assert _state["tag"] == t1 and json.loads(_state["body"])["now"] == 2
        publish({**st, "tasks": []}); assert _state["tag"] != t1 or not st["tasks"]
        real = DATA  # tasklink on a temp data file: add, dedupe, cap 5, remove, unknown task
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f: json.dump({"installedAt": 0, "tasks": [{"id": "t1", "lane": "now"}]}, f)
        DATA = f.name
        try:
            for i in range(7): task_link({"task": "t1", "session": f"s{i}"})
            assert task_link({"task": "t1", "session": "s3"})["links"] == ["s2", "s4", "s5", "s6", "s3"]
            assert task_link({"task": "t1", "session": "s4", "remove": True})["links"] == ["s2", "s5", "s6", "s3"] and load()["taskLinks"]["t1"][0] == "s2"
            for x in ("s2", "s5", "s6", "s3"): task_link({"task": "t1", "session": x, "remove": True})
            assert "t1" not in load()["taskLinks"]
            try: task_link({"task": "nope", "session": "s1"}); assert False
            except ValueError: pass
        finally: os.remove(f.name); DATA = real
        print(f"projects={len(st['projects'])} sessions={groups} tasks={len(st['tasks'])}")
        print("projects:", ", ".join(f"{p['name']}({p['status']})" for p in st["projects"][:10]))
        sys.exit(0)
    print(f"Orbit → http://127.0.0.1:{PORT}" + ("  (demo data)" if DEMO else ""))
    if not DEMO and not os.path.isdir(CLAUDE_DIR): print("Claude Code not found (no ~/.claude yet). Orbit will pick it up once you run Claude Code. Try --demo meanwhile.")
    if not CLAUDE_BIN: print("`claude` CLI not on PATH: AI titles, plan my day and briefs are off; tasks keep the titles you type.")
    threading.Thread(target=_warm, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", PORT), App).serve_forever()
