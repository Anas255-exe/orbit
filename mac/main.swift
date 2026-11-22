// Orbit for Mac: menu bar dropdown + full window, both showing the console UI.
// The app starts server.py itself, so there's no Terminal window and no browser tab.
// Build: ./mac/build.sh   (→ ./build/Orbit.app; add --install to copy it to ~/Applications)
import AppKit
import Carbon.HIToolbox
import IOKit.pwr_mgt
import UserNotifications
import WebKit

// a free localhost port, passed to server.py as ORBIT_PORT. Last launch's port is reused while it's free,
// so the pages keep their origin (and their saved view / lens) across launches.
func portFree(_ p: UInt16) -> UInt16? {
    let fd = socket(AF_INET, SOCK_STREAM, 0); guard fd >= 0 else { return nil }
    defer { close(fd) }
    var a = sockaddr_in(); a.sin_family = sa_family_t(AF_INET); a.sin_port = p.bigEndian; a.sin_addr.s_addr = inet_addr("127.0.0.1")
    var len = socklen_t(MemoryLayout<sockaddr_in>.size)
    let ok = withUnsafeMutablePointer(to: &a) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, len) == 0 && getsockname(fd, $0, &len) == 0 } }
    return ok ? UInt16(bigEndian: a.sin_port) : nil
}
let port: UInt16 = {
    let last = UInt16(clamping: UserDefaults.standard.integer(forKey: "port"))
    let p = (last > 0 ? portFree(last) : nil) ?? portFree(0) ?? 4321
    UserDefaults.standard.set(Int(p), forKey: "port")
    return p
}()
let base = URL(string: "http://127.0.0.1:\(port)/")!
let miniURL = URL(string: "http://127.0.0.1:\(port)/?mini")!
// server.py, index.html, space.html and vendor/ ship inside the app's Resources; the server runs from there
let consoleDir = Bundle.main.resourcePath ?? ""

// menu bar mark: tilted ring around a planet; the moon is the status light.
// idle = template (macOS tints it); ready = green moon; waiting = amber moon; server down = red "!" for the moon.
enum Moon { case idle, ready, waiting, down }
let amber = NSColor(red: 0.94, green: 0.71, blue: 0.30, alpha: 1), green = NSColor(red: 0.50, green: 0.93, blue: 0.39, alpha: 1)

func orbitMark(_ moon: Moon = .idle) -> NSImage {
    let img = NSImage(size: NSSize(width: 18, height: 18), flipped: false) { _ in
        let ctx = NSGraphicsContext.current!.cgContext
        (moon == .idle ? NSColor.black : NSColor.labelColor).set()  // labelColor follows the menu bar's light/dark
        if moon == .down {
            let bang = NSAttributedString(string: "!", attributes: [.font: NSFont.boldSystemFont(ofSize: 10), .foregroundColor: NSColor.systemRed])
            bang.draw(at: NSPoint(x: 13.5, y: 0))
        }
        ctx.translateBy(x: 9, y: 9)
        ctx.rotate(by: -0.38)
        let ring = NSBezierPath(ovalIn: NSRect(x: -8.2, y: -3.1, width: 16.4, height: 6.2))
        ring.lineWidth = 1.4
        ring.stroke()
        NSBezierPath(ovalIn: NSRect(x: -3.6, y: -3.6, width: 7.2, height: 7.2)).fill()
        if moon == .down { return true }
        if moon != .idle { (moon == .waiting ? amber : green).set() }
        NSBezierPath(ovalIn: NSRect(x: 5.0, y: -3.8, width: 3.2, height: 3.2)).fill()  // the moon
        return true
    }
    img.isTemplate = moon == .idle
    img.accessibilityDescription = "Orbit"
    return img
}

// fire-and-forget POST to the local server (usage log, open chat)
func post(_ path: String, _ body: [String: Any]) {
    var req = URLRequest(url: base.appendingPathComponent(path))
    req.httpMethod = "POST"
    req.setValue("1", forHTTPHeaderField: "X-Console")
    req.setValue("application/json", forHTTPHeaderField: "Content-Type")
    req.httpBody = try? JSONSerialization.data(withJSONObject: body)
    URLSession.shared.dataTask(with: req).resume()
}
func ulog(_ action: String, _ surface: String, _ via: String, id: String? = nil) {
    var b: [String: Any] = ["action": action, "surface": surface, "via": via]
    if let id = id { b["id"] = id }
    post("api/log", b)
}

// global hotkey via Carbon RegisterEventHotKey: needs no Accessibility permission
struct Hotkey { let name: String; let label: String; let code: UInt32; let mods: UInt32 }
let hotkeys = [Hotkey(name: "ctrlOptSpace", label: "⌃⌥Space", code: UInt32(kVK_Space), mods: UInt32(controlKey | optionKey)),
               Hotkey(name: "optCmdO", label: "⌥⌘O", code: UInt32(kVK_ANSI_O), mods: UInt32(optionKey | cmdKey))]
var hotkeyRef: EventHotKeyRef?
var lastHotkey = Date.distantPast

// borderless windows can't take keys by default; the screensaver needs them to dismiss on any key
final class KeyWindow: NSWindow { override var canBecomeKey: Bool { true } }

// the notch pill's content: click anywhere on it to open that chat
final class PillView: NSView {
    var onClick: (() -> Void)?
    override func mouseDown(with e: NSEvent) { onClick?() }
    override func acceptsFirstMouse(for e: NSEvent?) -> Bool { true }
}

final class App: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, UNUserNotificationCenterDelegate, WKScriptMessageHandler {
    var status: NSStatusItem!
    var prevApp: NSRunningApplication?  // frontmost before the dropdown opened; Esc / toggle / Enter-add goes back to it
    var moon = Moon.idle
    var waiting: [[String: Any]] = []  // Waiting chats, server order (approval first, oldest first)
    var bannerSeq = -1  // last banner seen; -1 = not polled yet, so old banners never replay at launch
    var bannersOn: Bool {
        get { UserDefaults.standard.bool(forKey: "approvalBanners") }  // default off (phase-1 shadow check)
        set { UserDefaults.standard.set(newValue, forKey: "approvalBanners") }
    }
    var popover: NSPopover!
    var miniWeb: WKWebView!
    var window: NSWindow?
    var fullWeb: WKWebView?
    var server: Process?

    func applicationDidFinishLaunching(_ n: Notification) {
        startServer()

        miniWeb = makeWeb()
        miniWeb.configuration.userContentController.add(self, name: "orbit")  // page → "close" messages
        miniWeb.load(URLRequest(url: miniURL))
        let vc = NSViewController()
        vc.view = miniWeb
        popover = NSPopover()
        popover.contentViewController = vc
        popover.contentSize = NSSize(width: 360, height: 600)
        popover.behavior = .transient  // closes when you click elsewhere
        popover.appearance = NSAppearance(named: .darkAqua)

        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        status.button?.image = orbitMark()
        status.button?.imagePosition = .imageLeft
        status.button?.font = NSFont(name: "GeistMono-Regular", size: 12) ?? NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .regular)
        status.button?.toolTip = "Orbit · ⌃⌥Space"
        status.button?.target = self
        status.button?.action = #selector(statusClicked)
        status.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])

        UNUserNotificationCenter.current().delegate = self
        installHotkey()
        if !UserDefaults.standard.bool(forKey: "launchTip") {  // first launch: one notification with the tip
            UserDefaults.standard.set(true, forKey: "launchTip")
            UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { ok, _ in
                guard ok else { return }
                let c = UNMutableNotificationContent()
                c.title = "Orbit"; c.body = "That's the shortcut. ⌃⌥Space from anywhere."
                UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: "tip", content: c, trigger: nil))
            }
        }
        // the icon polls on its own, whatever the page is doing
        Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.poll() }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.poll() }
        showDesk()
        Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in self?.checkIdle() }
        let ws = NSWorkspace.shared.notificationCenter, dn = DistributedNotificationCenter.default()
        ws.addObserver(forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main) { [weak self] _ in self?.asleep = true; self?.pauseDesk() }
        ws.addObserver(forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main) { [weak self] _ in self?.asleep = false; self?.pauseDesk() }
        dn.addObserver(forName: .init("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in self?.locked = true; self?.pauseDesk() }
        dn.addObserver(forName: .init("com.apple.screenIsUnlocked"), object: nil, queue: .main) { [weak self] _ in self?.locked = false; self?.pauseDesk() }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            if let d = self?.desk, let sc = NSScreen.main { d.setFrame(sc.frame, display: true) }
        }
    }

    // ---------- desktop: ?space behind every window, above the wallpaper, on all Spaces ----------
    var desk: NSWindow?
    var deskWeb: WKWebView?
    var deskClicks: Any?
    var asleep = false, locked = false
    var saver: NSWindow?  // the idle screensaver, when it is up
    var deskOn: Bool {
        get { UserDefaults.standard.bool(forKey: "desktop") }  // default off
        set { UserDefaults.standard.set(newValue, forKey: "desktop") }
    }

    @objc func toggleDesk() {
        deskOn.toggle()
        ulog(deskOn ? "desktop_on" : "desktop_off", "menu", "click")
        showDesk()
    }

    func showDesk() {
        if !deskOn {  // closing frees its web content process entirely
            desk?.orderOut(nil); desk = nil; deskWeb = nil
            if let c = deskClicks { NSEvent.removeMonitor(c); deskClicks = nil }
            return
        }
        guard desk == nil, let sc = NSScreen.main else { return }  // ponytail: main screen only; one window per screen if anyone asks
        let w = NSWindow(contentRect: sc.frame, styleMask: .borderless, backing: .buffered, defer: false)
        w.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) - 1)  // above the wallpaper, below desktop icons
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        w.ignoresMouseEvents = true  // Finder's desktop layer sits on top anyway; clicks are forwarded below
        w.backgroundColor = .black
        w.hasShadow = false
        w.isReleasedWhenClosed = false
        let web = WKWebView()
        web.load(URLRequest(url: URL(string: "\(base)?space&desk")!))
        w.contentView = web
        w.orderFront(nil)
        w.setFrame(sc.frame, display: true)  // macOS insets new windows from the edges; pin it to the full screen
        desk = w; deskWeb = web
        NotificationCenter.default.addObserver(forName: NSWindow.didChangeOcclusionStateNotification, object: w, queue: .main) { [weak self] _ in self?.pauseDesk() }
        // a click on bare desktop (no app window under the pointer) goes to the moon under it
        deskClicks = NSEvent.addGlobalMonitorForEvents(matching: .leftMouseDown) { [weak self] _ in self?.deskClick(NSEvent.mouseLocation) }
    }

    // ---------- idle screensaver: ?space&saver above everything after N idle minutes ----------
    var saverWeb: WKWebView?
    var saverPrev: NSRunningApplication?
    var saverMon: Any?
    var saverWatch: Timer?
    var saverOn: Bool {
        get { UserDefaults.standard.bool(forKey: "screensaver") }  // default off
        set { UserDefaults.standard.set(newValue, forKey: "screensaver") }
    }
    var saverMinutes: Double { let m = UserDefaults.standard.double(forKey: "screensaverMinutes"); return m > 0 ? m : 5 }
    func idleSeconds() -> Double { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: CGEventType(rawValue: ~0)!) }

    @objc func toggleSaver() {
        saverOn.toggle()
        ulog(saverOn ? "saver_enabled" : "saver_disabled", "menu", "click")
    }

    func checkIdle() {
        let lockedNow = (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool == true  // also covers launch-while-locked
        guard saverOn, saver == nil, !locked, !lockedNow, !asleep, idleSeconds() >= saverMinutes * 60, !somethingFullscreen() else { return }
        showSaver()
    }

    // ponytail: heuristic. A playing video / presentation usually holds a display-sleep assertion, and a
    // fullscreen app's window covers the whole screen, menu bar included. Apps that do neither slip through.
    func somethingFullscreen() -> Bool {
        var st: Unmanaged<CFDictionary>?
        if IOPMCopyAssertionsStatus(&st) == kIOReturnSuccess, let d = st?.takeRetainedValue() as? [String: Int],
           (d[kIOPMAssertPreventUserIdleDisplaySleep] ?? 0) > 0 { return true }
        guard let sc = NSScreen.main else { return false }
        let me = ProcessInfo.processInfo.processIdentifier
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
        return list.contains { w in
            guard (w[kCGWindowLayer as String] as? Int) == 0, (w[kCGWindowOwnerPID as String] as? Int32) != me,
                  let b = w[kCGWindowBounds as String] as? NSDictionary, let r = CGRect(dictionaryRepresentation: b) else { return false }
            return r.width >= sc.frame.width && r.height >= sc.frame.height
        }
    }

    func showSaver() {
        guard let sc = NSScreen.main else { return }
        let w = KeyWindow(contentRect: sc.frame, styleMask: .borderless, backing: .buffered, defer: false)
        w.level = .screenSaver
        w.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        w.backgroundColor = .black
        w.acceptsMouseMovedEvents = true
        w.isReleasedWhenClosed = false
        let web = WKWebView()
        web.load(URLRequest(url: URL(string: "\(base)?space&saver")!))
        w.contentView = web
        let front = NSWorkspace.shared.frontmostApplication
        saverPrev = front?.processIdentifier == ProcessInfo.processInfo.processIdentifier ? nil : front
        let calm = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        w.alphaValue = calm ? 1 : 0
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
        w.setFrame(sc.frame, display: true)
        if !calm { NSAnimationContext.runAnimationGroup { c in c.duration = 1.5; w.animator().alphaValue = 1 } }
        NSCursor.setHiddenUntilMouseMoves(true)
        saver = w; saverWeb = web
        pillQueue.removeAll(); if let p = pill { closePill(p) }  // never a pill over the screensaver
        ulog("saver_on", "icon", "other")
        pauseDesk()
        // any key / mouse dismisses at once: our own events via a local monitor, plus the HID idle clock as a backstop
        saverMon = NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .flagsChanged, .mouseMoved, .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel]) { [weak self] _ in
            self?.hideSaver(); return nil
        }
        var lastIdle = idleSeconds()
        saverWatch = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            guard let self = self else { return }
            let i = self.idleSeconds()
            if i < lastIdle { self.hideSaver() } else { lastIdle = i }
        }
    }

    func hideSaver() {
        guard let w = saver else { return }
        if let m = saverMon { NSEvent.removeMonitor(m); saverMon = nil }
        saverWatch?.invalidate(); saverWatch = nil
        w.orderOut(nil)
        saver = nil; saverWeb = nil
        saverPrev?.activate(); saverPrev = nil
        ulog("saver_off", "icon", "other")
        pauseDesk()
    }

    func pauseDesk() {
        guard let d = desk else { return }
        let p = asleep || locked || saver != nil || !d.occlusionState.contains(.visible)
        deskWeb?.evaluateJavaScript("window.spacePause && spacePause(\(p))", completionHandler: nil)
    }

    func deskClick(_ at: NSPoint) {
        guard let d = desk, let sc = NSScreen.main, d.occlusionState.contains(.visible) else { return }
        // CG window coords are top-left; is any normal app window (layer 0+) under the click?
        let y = sc.frame.maxY - at.y
        let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
        let covered = list.contains { w in
            guard (w[kCGWindowLayer as String] as? Int ?? -1) >= 0, let b = w[kCGWindowBounds as String] as? NSDictionary,
                  let r = CGRect(dictionaryRepresentation: b) else { return false }
            return r.contains(CGPoint(x: at.x, y: y))
        }
        if covered { return }
        deskWeb?.evaluateJavaScript("window.spaceClick && spaceClick(\(at.x - sc.frame.minX), \(y))", completionHandler: nil)
    }

    // ---------- hotkey ----------
    var hotkeyName: String {
        get { UserDefaults.standard.string(forKey: "hotkey") ?? "ctrlOptSpace" }
        set { UserDefaults.standard.set(newValue, forKey: "hotkey") }
    }

    func installHotkey() {
        if hotkeyRef == nil {  // handler once; the key itself can be re-registered
            var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
            InstallEventHandler(GetApplicationEventTarget(), { _, _, _ in
                // ponytail: 300ms gate drops key auto-repeat; Carbon has no isRepeat flag here
                if Date().timeIntervalSince(lastHotkey) > 0.3 { (NSApp.delegate as? App)?.summon(via: "hotkey") }
                lastHotkey = Date()
                return noErr
            }, 1, &spec, nil, nil)
        }
        if let r = hotkeyRef { UnregisterEventHotKey(r); hotkeyRef = nil }
        guard let want = hotkeys.first(where: { $0.name == hotkeyName }) else { return }  // "off"
        for h in [want] + hotkeys.filter({ $0.name != want.name }) {  // taken → fall back to the other preset
            var ref: EventHotKeyRef?
            if RegisterEventHotKey(h.code, h.mods, EventHotKeyID(signature: OSType(0x4F524254), id: 1), GetApplicationEventTarget(), 0, &ref) == noErr {
                hotkeyRef = ref
                if h.name != want.name { ulog("hotkey_fallback", "icon", "hotkey"); hotkeyName = h.name }
                status?.button?.toolTip = "Orbit · \(h.label)"
                return
            }
        }
        ulog("hotkey_fail", "icon", "hotkey")
    }

    @objc func pickHotkey(_ i: NSMenuItem) {
        hotkeyName = i.representedObject as? String ?? "off"
        ulog("hotkey_set", "menu", "click")
        installHotkey()
    }

    // one behaviour whether summoned or clicked
    func summon(via: String) {
        if popover.isShown { return dismiss(restore: true) }
        ulog("summon", "icon", via)
        let front = NSWorkspace.shared.frontmostApplication
        prevApp = front?.processIdentifier == ProcessInfo.processInfo.processIdentifier ? nil : front
        let first = via == "hotkey" && !UserDefaults.standard.bool(forKey: "hotkeyTip")
        if first { UserDefaults.standard.set(true, forKey: "hotkeyTip") }
        popover.show(relativeTo: status.button!.bounds, of: status.button!, preferredEdge: .minY)
        // over a fullscreen app: join its Space instead of switching to the desktop (activating first jumped Spaces)
        popover.contentViewController?.view.window?.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        NSApp.activate(ignoringOtherApps: true)  // so the first keypress lands in the dropdown
        popover.contentViewController?.view.window?.makeKey()
        popover.contentViewController?.view.window?.makeFirstResponder(miniWeb)
        // page stays loaded: show it instantly with what it has, then pull fresh numbers in place
        miniWeb.evaluateJavaScript("typeof onShow === 'function' && onShow(\(first))", completionHandler: nil)
    }

    func dismiss(restore: Bool) {
        if popover.isShown { popover.performClose(nil) }
        if restore { prevApp?.activate() }  // opening a chat never restores: Claude keeps focus on that chat
        prevApp = nil
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        guard let b = m.body as? [String: Any], let how = b["close"] as? String else { return }
        dismiss(restore: how == "restore")
    }

    // ---------- signal: count + moon from /api/state ----------
    func poll() {
        var req = URLRequest(url: base.appendingPathComponent("api/state"))
        req.timeoutInterval = 10
        URLSession.shared.dataTask(with: req) { d, r, _ in
            let st = (r as? HTTPURLResponse)?.statusCode == 200 ? d.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } : nil
            DispatchQueue.main.async { self.apply(st) }
        }.resume()
    }

    func apply(_ st: [String: Any]?) {
        let ss = st?["sessions"] as? [[String: Any]] ?? []
        waiting = ss.filter { $0["group"] as? String == "waiting" }
        let ready = ss.contains { $0["group"] as? String == "ready" }
        let m: Moon = st == nil ? .down : !waiting.isEmpty ? .waiting : ready ? .ready : .idle
        if m != moon, let b = status.button, !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            b.wantsLayer = true  // moon crossfades on a state change; never loops
            let fade = CATransition(); fade.duration = 0.3; fade.type = .fade
            b.layer?.add(fade, forKey: "moon")
        }
        if m != moon { status.button?.image = orbitMark(m); moon = m }
        status.button?.title = waiting.isEmpty ? "" : "\(waiting.count)"  // count = Waiting chats only; ready never gets a number
        // notch pill: a chat that just became ready or started needing approval (never on the first poll)
        var now: [String: String] = [:]
        for s in ss {
            guard let id = s["id"] as? String else { continue }
            if s["group"] as? String == "ready" { now[id] = "ready" }
            else if s["group"] as? String == "waiting", s["ask"] as? String == "approval" { now[id] = "needs approval" }
        }
        if let was = lastSignal, st?["focus"] as? Bool != true {
            for s in ss { if let id = s["id"] as? String, let w = now[id], was[id] != w { queuePill(s, w) } }
        }
        if st != nil { lastSignal = now }
        if let bn = st?["banner"] as? [String: Any], let seq = bn["seq"] as? Int {
            if bannerSeq >= 0 && seq > bannerSeq && bannersOn && st?["focus"] as? Bool != true { showBanner(bn) }
            bannerSeq = seq
        } else if st != nil && bannerSeq < 0 { bannerSeq = 0 }
    }

    // ---------- notch pill: drops from the top centre for ~4s, one at a time ----------
    var lastSignal: [String: String]?
    var pillQueue: [(id: String, text: String, ready: Bool)] = []
    var pill: NSWindow?
    var pillOn: Bool {
        get { UserDefaults.standard.bool(forKey: "pill") }  // default off
        set { UserDefaults.standard.set(newValue, forKey: "pill") }
    }

    @objc func togglePill() {
        pillOn.toggle()
        ulog(pillOn ? "pill_on" : "pill_off", "menu", "click")
    }

    func queuePill(_ s: [String: Any], _ word: String) {
        guard pillOn, saver == nil, let id = s["id"] as? String else { return }
        let name = (s["projectName"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? (s["title"] as? String ?? "Chat")
        pillQueue.removeAll { $0.id == id }
        pillQueue.append((id, "\(name) · \(word)", word == "ready"))
        if pill == nil { nextPill() }
    }

    func nextPill() {
        guard saver == nil, !pillQueue.isEmpty, let sc = NSScreen.main else { pillQueue.removeAll(); return }
        let p = pillQueue.removeFirst()
        let font = NSFont(name: "GeistMono-Regular", size: 12) ?? NSFont.monospacedSystemFont(ofSize: 12, weight: .regular)
        let label = NSTextField(labelWithString: p.text)
        label.font = font; label.textColor = NSColor(white: 0.9, alpha: 1); label.lineBreakMode = .byTruncatingTail
        let h: CGFloat = 30, w = min(420, label.intrinsicContentSize.width + 44)
        // under the notch on notched MacBooks, else just under the menu bar
        let top = sc.safeAreaInsets.top > 0 ? sc.safeAreaInsets.top : max(sc.frame.maxY - sc.visibleFrame.maxY, NSStatusBar.system.thickness)
        let shown = NSRect(x: sc.frame.midX - w / 2, y: sc.frame.maxY - top - h - 6, width: w, height: h)
        var hidden = shown; hidden.origin.y = sc.frame.maxY  // tucked above the top edge
        let v = PillView(frame: NSRect(x: 0, y: 0, width: w, height: h))
        v.wantsLayer = true; v.layer?.backgroundColor = NSColor.black.cgColor; v.layer?.cornerRadius = h / 2
        let dot = NSView(frame: NSRect(x: 14, y: (h - 8) / 2, width: 8, height: 8))
        dot.wantsLayer = true; dot.layer?.cornerRadius = 4; dot.layer?.backgroundColor = (p.ready ? green : amber).cgColor
        label.frame = NSRect(x: 30, y: (h - 16) / 2, width: w - 42, height: 16)
        v.addSubview(dot); v.addSubview(label)
        let win = NSWindow(contentRect: hidden, styleMask: .borderless, backing: .buffered, defer: false)
        win.level = NSWindow.Level(rawValue: NSWindow.Level.mainMenu.rawValue + 2)  // above the menu bar, so it drops out of it
        win.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        win.isOpaque = false; win.backgroundColor = .clear; win.hasShadow = true; win.isReleasedWhenClosed = false
        win.contentView = v
        v.onClick = { [weak self, weak win] in  // weak: the window owns this view, no cycle
            ulog("open_chat", "pill", "click", id: p.id)
            self?.openChat(p.id); if let win = win { self?.closePill(win) }
        }
        pill = win
        win.orderFrontRegardless()  // never steals focus
        let calm = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if calm { win.setFrame(shown, display: true) }
        else { NSAnimationContext.runAnimationGroup { c in c.duration = 0.25; c.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.8, 0.2, 1); win.animator().setFrame(shown, display: true) } }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4.25) { [weak self] in self?.closePill(win) }
    }

    func closePill(_ win: NSWindow) {
        guard pill === win else { return }
        pill = nil
        let calm = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        var up = win.frame; up.origin.y = (NSScreen.main?.frame.maxY ?? up.origin.y) + 2
        let done = { [weak self] in win.orderOut(nil); DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { if self?.pill == nil { self?.nextPill() } } }
        if calm { done() } else { NSAnimationContext.runAnimationGroup({ c in c.duration = 0.25; win.animator().setFrame(up, display: true) }, completionHandler: done) }
    }

    // ---------- approval banners (off by default; toggle in the right-click menu) ----------
    func showBanner(_ bn: [String: Any]) {
        let c = UNMutableNotificationContent()
        c.title = bn["title"] as? String ?? "Orbit"
        c.body = bn["body"] as? String ?? ""
        c.userInfo = ["id": bn["id"] as? String ?? ""]
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
        ulog("banner_shown", "icon", "banner", id: bn["id"] as? String)
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse, withCompletionHandler done: @escaping () -> Void) {
        let id = r.notification.request.content.userInfo["id"] as? String ?? ""
        ulog("banner_open", "icon", "banner", id: id.isEmpty ? nil : id)
        if id.isEmpty { DispatchQueue.main.async { self.summon(via: "banner") } } else { openChat(id) }
        done()
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification, withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        done([.banner])
    }

    func openChat(_ id: String) { post("api/open-session", ["id": id]) }

    @objc func menuOpenChat(_ i: NSMenuItem) {
        guard let id = i.representedObject as? String else { return }
        ulog("open_chat", "menu", "click", id: id)
        openChat(id)
    }

    @objc func toggleBanners() {
        bannersOn.toggle()
        ulog(bannersOn ? "banners_on" : "banners_off", "menu", "click")
        if bannersOn { UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { _, _ in } }
    }

    // ---------- server ----------
    func serverUp() -> Bool {
        var ok = false
        let sem = DispatchSemaphore(value: 0)
        var req = URLRequest(url: base.appendingPathComponent("api/state"))
        req.timeoutInterval = 1
        URLSession.shared.dataTask(with: req) { _, r, _ in ok = (r as? HTTPURLResponse)?.statusCode == 200; sem.signal() }.resume()
        sem.wait()
        return ok
    }

    func startServer() {
        if serverUp() { return }  // already up on this port (a restart raced the old process)
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = [consoleDir + "/server.py"]
        p.currentDirectoryURL = URL(fileURLWithPath: consoleDir)
        var env = ProcessInfo.processInfo.environment
        env["ORBIT_PORT"] = String(port)
        let home = NSHomeDirectory()
        env["PATH"] = "\(home)/.local/bin:\(home)/.local/node/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"  // claude + git
        p.environment = env
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        p.terminationHandler = { [weak self] _ in
            // ponytail: crash → restart after 3s; no backoff, add one if it ever loops
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { if self?.server != nil { self?.startServer() } }
        }
        try? p.run()
        server = p
    }

    func applicationWillTerminate(_ n: Notification) {
        let p = server
        server = nil  // stops the restart handler
        p?.terminate()
    }

    // ---------- web views ----------
    func makeWeb() -> WKWebView {
        let w = WKWebView()
        w.setValue(false, forKey: "drawsBackground")
        w.navigationDelegate = self
        w.uiDelegate = self
        return w
    }

    // "open ↗" in the dropdown opens the full window (?v=board lands on that view); other links go to the browser
    func webView(_ w: WKWebView, createWebViewWith c: WKWebViewConfiguration, for a: WKNavigationAction, windowFeatures f: WKWindowFeatures) -> WKWebView? {
        guard let u = a.request.url else { return nil }
        if u.host == "127.0.0.1" {
            let fresh = window == nil
            dismiss(restore: false); openWindow()
            if let v = URLComponents(url: u, resolvingAgainstBaseURL: false)?.queryItems?.first(where: { $0.name == "v" })?.value, v.allSatisfy({ $0.isLetter }) {
                if fresh { fullWeb?.load(URLRequest(url: URL(string: "\(base)?v=\(v)")!)) }
                else { fullWeb?.evaluateJavaScript("typeof go === 'function' && go('\(v)')", completionHandler: nil) }
            }
        } else { NSWorkspace.shared.open(u) }
        return nil
    }

    // server still starting: retry quietly
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 2) { w.reload() }
        if w.url == nil { DispatchQueue.main.asyncAfter(deadline: .now() + 2) { w.load(URLRequest(url: w === self.miniWeb ? miniURL : base)) } }
    }

    // ---------- menu bar ----------
    @objc func statusClicked() {
        if NSApp.currentEvent?.type == .rightMouseUp { return showMenu() }
        summon(via: "click")
    }

    func showMenu() {
        ulog("right_click", "icon", "click")
        let m = NSMenu()
        for s in waiting {  // right-click only opens chats; it never changes state (no Undo out here)
            let ask = s["ask"] as? String == "approval" ? "needs approval" : "asked you"
            let it = m.addItem(withTitle: "\(s["title"] as? String ?? "Chat") — \(ask)", action: #selector(menuOpenChat(_:)), keyEquivalent: "")
            it.target = self
            it.representedObject = s["id"] as? String
        }
        if !waiting.isEmpty { m.addItem(.separator()) }
        m.addItem(withTitle: "Open Orbit", action: #selector(openWindow), keyEquivalent: "o").target = self
        let di = m.addItem(withTitle: "Orbit on desktop", action: #selector(toggleDesk), keyEquivalent: "")
        di.target = self
        di.state = deskOn ? .on : .off
        let pi = m.addItem(withTitle: "Notch pill", action: #selector(togglePill), keyEquivalent: "")
        pi.target = self
        pi.state = pillOn ? .on : .off
        let si = m.addItem(withTitle: "Screensaver after \(Int(saverMinutes)) min idle", action: #selector(toggleSaver), keyEquivalent: "")
        si.target = self
        si.state = saverOn ? .on : .off
        let bi = m.addItem(withTitle: "Approval banners", action: #selector(toggleBanners), keyEquivalent: "")
        bi.target = self
        bi.state = bannersOn ? .on : .off
        let hk = NSMenu()
        for (name, label) in hotkeys.map({ ($0.name, $0.label) }) + [("off", "Off")] {
            let it = hk.addItem(withTitle: label, action: #selector(pickHotkey(_:)), keyEquivalent: "")
            it.target = self; it.representedObject = name; it.state = hotkeyName == name ? .on : .off
        }
        m.addItem(withTitle: "Hotkey", action: nil, keyEquivalent: "").submenu = hk
        m.addItem(withTitle: "Reload", action: #selector(reloadAll), keyEquivalent: "r").target = self
        m.addItem(withTitle: "Quit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        status.menu = m
        status.button?.performClick(nil)
        status.menu = nil  // keep left click for the dropdown
    }

    @objc func reloadAll() { miniWeb.reload(); fullWeb?.reload(); poll() }

    // ---------- full window ----------
    @objc func openWindow() {
        if window == nil {
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 780),
                             styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                             backing: .buffered, defer: false)
            w.title = "Orbit"
            w.titlebarAppearsTransparent = true
            w.titleVisibility = .hidden
            w.appearance = NSAppearance(named: .darkAqua)
            w.backgroundColor = NSColor(red: 0.078, green: 0.082, blue: 0.078, alpha: 1)  // page --bg
            w.isReleasedWhenClosed = false
            w.delegate = self
            w.setFrameAutosaveName("OrbitWindow")
            if !w.setFrameUsingName("OrbitWindow") { w.center() }
            let web = makeWeb()
            w.contentView = web
            web.load(URLRequest(url: base))
            window = w
            fullWeb = web
        }
        NSApp.setActivationPolicy(.regular)  // Dock icon + ⌘Tab while the window is open
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowWillClose(_ n: Notification) { NSApp.setActivationPolicy(.accessory) }

    // clicking the Dock icon / opening the app again shows the window
    func applicationShouldHandleReopen(_ s: NSApplication, hasVisibleWindows: Bool) -> Bool { openWindow(); return true }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate
app.setActivationPolicy(.accessory)  // menu bar only until you open the window
app.mainMenu = {
    // standard Edit menu so ⌘C / ⌘V / ⌘A work in text boxes
    let main = NSMenu(), appItem = NSMenuItem(), editItem = NSMenuItem()
    main.addItem(appItem); main.addItem(editItem)
    let appMenu = NSMenu()
    appMenu.addItem(withTitle: "Quit Orbit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    appItem.submenu = appMenu
    let edit = NSMenu(title: "Edit")
    edit.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
    edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
    edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
    edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
    edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
    editItem.submenu = edit
    return main
}()
app.run()
