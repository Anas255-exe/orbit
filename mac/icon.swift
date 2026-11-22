// Draws the Orbit app icon (1024px PNG): green core, tilted ring, one moon = a live session.
// Usage: swift mac/icon.swift out.png
import AppKit

let S: CGFloat = 1024
let out = CommandLine.arguments.dropFirst().first ?? "icon.png"
let green = NSColor(red: 0.50, green: 0.93, blue: 0.39, alpha: 1)  // #7fee64, the UI accent

let img = NSImage(size: NSSize(width: S, height: S), flipped: false) { _ in
    let ctx = NSGraphicsContext.current!.cgContext

    // macOS icon tile: 824px squircle on a 1024 canvas
    let tile = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 186, yRadius: 186)
    ctx.saveGState()
    tile.addClip()
    NSGradient(colors: [NSColor(red: 0.13, green: 0.15, blue: 0.13, alpha: 1), NSColor(red: 0.04, green: 0.05, blue: 0.04, alpha: 1)])!
        .draw(in: tile, angle: -90)
    // faint stars, fixed positions so every build looks the same
    var seed: UInt64 = 7
    func rnd() -> CGFloat { seed = seed &* 6364136223846793005 &+ 1442695040888963407; return CGFloat(seed >> 33) / CGFloat(1 << 31) }
    for _ in 0..<46 {
        let r = 1.5 + rnd() * 3.5
        NSColor(white: 1, alpha: 0.10 + rnd() * 0.30).setFill()
        NSBezierPath(ovalIn: NSRect(x: 120 + rnd() * 784, y: 120 + rnd() * 784, width: r, height: r)).fill()
    }
    // soft green haze behind the planet
    NSGradient(colors: [green.withAlphaComponent(0.28), green.withAlphaComponent(0)])!
        .draw(fromCenter: NSPoint(x: 512, y: 512), radius: 0, toCenter: NSPoint(x: 512, y: 512), radius: 380, options: [])
    ctx.restoreGState()

    let a: CGFloat = 330, b: CGFloat = 112, tilt: CGFloat = -0.36  // ring radii, ~-20°
    func ring(front: Bool) {
        ctx.saveGState()
        ctx.translateBy(x: 512, y: 512)
        ctx.rotate(by: tilt)
        if front { ctx.clip(to: CGRect(x: -600, y: -600, width: 1200, height: 600)) }
        let p = NSBezierPath(ovalIn: NSRect(x: -a, y: -b, width: 2 * a, height: 2 * b))
        p.lineWidth = 24
        (front ? green : green.withAlphaComponent(0.30)).setStroke()
        if front { ctx.setShadow(offset: .zero, blur: 18, color: green.withAlphaComponent(0.6).cgColor) }
        p.stroke()
        ctx.restoreGState()
    }

    ring(front: false)

    // the core: lit from top-left
    ctx.saveGState()
    ctx.setShadow(offset: .zero, blur: 90, color: green.withAlphaComponent(0.65).cgColor)
    let core = NSBezierPath(ovalIn: NSRect(x: 512 - 158, y: 512 - 158, width: 316, height: 316))
    green.setFill(); core.fill()
    ctx.restoreGState()
    ctx.saveGState()
    core.addClip()
    NSGradient(colors: [NSColor(red: 0.86, green: 1, blue: 0.80, alpha: 1), green, NSColor(red: 0.16, green: 0.45, blue: 0.12, alpha: 1)],
               atLocations: [0, 0.45, 1], colorSpace: .sRGB)!
        .draw(fromCenter: NSPoint(x: 450, y: 590), radius: 0, toCenter: NSPoint(x: 512, y: 512), radius: 200, options: [.drawsBeforeStartingLocation, .drawsAfterEndingLocation])
    ctx.restoreGState()

    ring(front: true)

    // the moon riding the front of the ring
    ctx.saveGState()
    ctx.translateBy(x: 512, y: 512)
    ctx.rotate(by: tilt)
    let t: CGFloat = -0.95
    let m = NSPoint(x: a * cos(t), y: b * sin(t))
    ctx.setShadow(offset: .zero, blur: 30, color: NSColor.white.withAlphaComponent(0.9).cgColor)
    NSColor(red: 0.93, green: 1, blue: 0.90, alpha: 1).setFill()
    NSBezierPath(ovalIn: NSRect(x: m.x - 32, y: m.y - 32, width: 64, height: 64)).fill()
    ctx.restoreGState()
    return true
}

let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: out))
print("wrote \(out)")
