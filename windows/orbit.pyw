"""Orbit for Windows: starts the local server if it isn't running, opens Orbit in its own app window, and stays
in the background (one copy) so Ctrl+Alt+O (or Ctrl+Alt+Shift+O if taken) brings Orbit to the front from anywhere.
    pythonw orbit.pyw               start (if needed) and open or focus the window
    pythonw orbit.pyw --background  start the server and the hotkey only (used by the sign-in shortcut)
Lives next to server.py, index.html, space.html and vendor/ (install.ps1 copies them together)."""
import ctypes, os, subprocess, sys, time, urllib.request, webbrowser
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("ORBIT_PORT") or 4321)
URL = f"http://127.0.0.1:{PORT}/"
LOG = os.path.join(os.environ.get("APPDATA") or HERE, "Orbit", "server.log")
user32, kernel32 = ctypes.windll.user32, ctypes.WinDLL("kernel32", use_last_error=True)


def up():
    try:
        with urllib.request.urlopen(URL, timeout=1.5) as r: return b"orbit" in r.read(4096).lower()
    except Exception: return False


def start_server():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "ab") as log:
        subprocess.Popen([sys.executable, os.path.join(HERE, "server.py")], cwd=HERE, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         creationflags=0x00000008 | 0x00000200 | 0x08000000)  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    for _ in range(40):
        if up(): return True
        time.sleep(.25)
    return False


def ensure_server():
    if up() or start_server(): return True
    user32.MessageBoxW(None, f"Orbit's server did not start. See {LOG}", "Orbit", 0x10)
    return False


def find_window():
    """The open Orbit app window, if any (its title is "Orbit", or "Orbit · Space" in the space view)."""
    found = []
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        buf = ctypes.create_unicode_buffer(256); user32.GetWindowTextW(h, buf, 256)
        if user32.IsWindowVisible(h) and (buf.value == "Orbit" or buf.value.startswith("Orbit · ")): found.append(h); return False
        return True
    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def show():
    h = find_window()
    if h:
        if user32.IsIconic(h): user32.ShowWindow(h, 9)  # SW_RESTORE
        user32.SetForegroundWindow(h); return
    # Edge (on every Windows 10/11) or Chrome in app mode: a plain window with no tabs or address bar
    for rel in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for base in filter(None, (os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"))):
            exe = os.path.join(base, rel)
            if os.path.isfile(exe):
                subprocess.Popen([exe, f"--app={URL}", "--window-size=1280,820"]); return
    webbrowser.open(URL)


HOTKEY_FILE = os.path.join(os.path.dirname(LOG), "hotkey.txt")
# MOD_ALT 1 · MOD_CONTROL 2 · MOD_SHIFT 4 · MOD_NOREPEAT 0x4000. Ctrl+Alt+Space is the Claude app's quick entry, so not that.
HOTKEYS = [("Ctrl+Alt+O", 0x2 | 0x1, ord("O")), ("Ctrl+Alt+Shift+O", 0x2 | 0x1 | 0x4, ord("O"))]


def hotkey_loop():
    """A global shortcut from anywhere: bring Orbit to the front (and restart the server if it stopped).
    Takes the first free one and writes its name to hotkey.txt, so the installer can tell you which it is."""
    name = next((n for n, mods, vk in HOTKEYS if user32.RegisterHotKey(None, 1, mods | 0x4000, vk)), None)
    try:
        with open(HOTKEY_FILE, "w", encoding="utf-8") as f: f.write(name or "")
    except OSError: pass
    if not name: return
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312 and ensure_server(): show()  # WM_HOTKEY


if __name__ == "__main__":
    if not ensure_server(): sys.exit(1)
    if "--background" not in sys.argv: show()
    # one copy stays resident for the hotkey; later launches just open or focus the window and exit
    kernel32.CreateMutexW(None, False, "Local\\OrbitHotkey")
    if ctypes.get_last_error() != 183: hotkey_loop()  # 183 = ERROR_ALREADY_EXISTS
