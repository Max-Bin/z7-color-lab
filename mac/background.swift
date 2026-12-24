// Draws the disk image's background: an arrow from the app to the Applications folder.
import Cocoa

let folder = URL(fileURLWithPath: CommandLine.arguments[1])
for scale in [1, 2] {
    let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 640 * scale, pixelsHigh: 420 * scale, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    bitmap.size = NSSize(width: 640, height: 420)
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
    let cg = NSGraphicsContext.current!.cgContext
    let shade = CGGradient(colorsSpace: CGColorSpaceCreateDeviceGray(), colors: [CGColor(gray: 0.97, alpha: 1), CGColor(gray: 0.86, alpha: 1)] as CFArray, locations: nil)!
    cg.drawLinearGradient(shade, start: CGPoint(x: 0, y: 420), end: .zero, options: [])
    cg.setStrokeColor(CGColor(gray: 0.35, alpha: 1)); cg.setLineWidth(5); cg.setLineCap(.round); cg.setLineJoin(.round)
    cg.move(to: CGPoint(x: 278, y: 230)); cg.addLine(to: CGPoint(x: 360, y: 230))
    cg.move(to: CGPoint(x: 340, y: 250)); cg.addLine(to: CGPoint(x: 361, y: 230)); cg.addLine(to: CGPoint(x: 340, y: 210)); cg.strokePath()
    try! bitmap.representation(using: .png, properties: [:])!.write(to: folder.appendingPathComponent(scale == 1 ? "background.png" : "background@2x.png"))
}
