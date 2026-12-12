// Draws AppIcon.iconset for Podx in the style of Apple's Podcasts icon, drawn from scratch
// (no Apple artwork or SF Symbols, which may not be used in app icons): a purple
// gradient squircle with a white broadcast figure - a microphone head and stem inside
// two open rings - and a small transcript page in the lower right, since Podx turns
// podcast episodes into text.
//
//   swiftc -O makeicon.swift -o build/makeicon && build/makeicon build/AppIcon.iconset
import Cocoa

let out = CommandLine.arguments[1]
try? FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)

func color(_ hex: UInt32, _ alpha: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
}

func draw(size s: CGFloat) {
    // Apple's grid: the tile is 824/1024 of the canvas, corner radius ~185/1024.
    let tile = NSRect(x: s * 100 / 1024, y: s * 100 / 1024, width: s * 824 / 1024, height: s * 824 / 1024)
    let w = tile.width
    let radius = s * 185 / 1024
    let shape = NSBezierPath(roundedRect: tile, xRadius: radius, yRadius: radius)

    // Soft drop shadow under the tile.
    NSGraphicsContext.saveGraphicsState()
    let shadow = NSShadow()
    shadow.shadowColor = NSColor.black.withAlphaComponent(0.25)
    shadow.shadowBlurRadius = s * 0.025
    shadow.shadowOffset = NSSize(width: 0, height: -s * 0.012)
    shadow.set()
    color(0x8A2BD6).setFill()
    shape.fill()
    NSGraphicsContext.restoreGraphicsState()

    // Podcasts purple: bright magenta-violet at the top to deep purple at the bottom.
    NSGradient(colors: [color(0xF06BFF), color(0xB43FEA), color(0x7A24C9)],
               atLocations: [0, 0.5, 1], colorSpace: .sRGB)!.draw(in: shape, angle: -90)

    // The broadcast figure, a little above centre to leave room for the page.
    let c = NSPoint(x: tile.midX - w * 0.04, y: tile.minY + w * 0.56)
    NSColor.white.setStroke()
    NSColor.white.setFill()
    for (r, lineWidth) in [(w * 0.205, w * 0.052), (w * 0.325, w * 0.052)] {
        let ring = NSBezierPath()
        // Open at the bottom, like a signal radiating up and out.
        ring.appendArc(withCenter: c, radius: r, startAngle: -48, endAngle: 228)
        ring.lineWidth = lineWidth
        ring.lineCapStyle = .round
        ring.stroke()
    }
    let head = w * 0.088
    NSBezierPath(ovalIn: NSRect(x: c.x - head, y: c.y - head, width: head * 2, height: head * 2)).fill()
    // The stem: a capsule that narrows towards the bottom.
    let top = c.y - head * 1.35, bottom = c.y - w * 0.40
    let topHalf = w * 0.052, bottomHalf = w * 0.036
    let stem = NSBezierPath()
    stem.move(to: NSPoint(x: c.x - topHalf, y: top))
    stem.line(to: NSPoint(x: c.x - bottomHalf, y: bottom))
    stem.appendArc(withCenter: NSPoint(x: c.x, y: bottom), radius: bottomHalf, startAngle: 180, endAngle: 360)
    stem.line(to: NSPoint(x: c.x + topHalf, y: top))
    stem.appendArc(withCenter: NSPoint(x: c.x, y: top), radius: topHalf, startAngle: 0, endAngle: 180)
    stem.close()
    stem.fill()

    // The transcript page in the lower right, cut out of the figure by a purple outline.
    let page = NSRect(x: tile.minX + w * 0.585, y: tile.minY + w * 0.085, width: w * 0.30, height: w * 0.36)
    let pr = w * 0.05
    let outline = NSBezierPath(roundedRect: page.insetBy(dx: -w * 0.03, dy: -w * 0.03), xRadius: pr * 1.4, yRadius: pr * 1.4)
    color(0x8C2DD8).setFill()
    outline.fill()
    NSGraphicsContext.saveGraphicsState()
    let pageShadow = NSShadow()
    pageShadow.shadowColor = color(0x3A0A6E, 0.35)
    pageShadow.shadowBlurRadius = s * 0.02
    pageShadow.shadowOffset = NSSize(width: 0, height: -s * 0.008)
    pageShadow.set()
    NSColor.white.setFill()
    NSBezierPath(roundedRect: page, xRadius: pr, yRadius: pr).fill()
    NSGraphicsContext.restoreGraphicsState()
    let lineHeight = page.height * 0.085
    let left = page.minX + page.width * 0.17
    let full = page.width * 0.66
    for (i, length) in [1.0, 0.86, 1.0, 0.6].enumerated() {
        let y = page.maxY - page.height * 0.24 - CGFloat(i) * page.height * 0.18
        let line = NSBezierPath(roundedRect: NSRect(x: left, y: y, width: full * CGFloat(length), height: lineHeight),
                                xRadius: lineHeight / 2, yRadius: lineHeight / 2)
        color(0x9A33DC, i == 0 ? 1 : 0.6).setFill()
        line.fill()
    }
}

for (px, name) in [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"), (128, "128x128"),
                   (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"), (512, "512x512"), (1024, "512x512@2x")] {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    draw(size: CGFloat(px))
    NSGraphicsContext.restoreGraphicsState()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: "\(out)/icon_\(name).png"))
}
