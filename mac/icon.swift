// Draws the app icon: a color chart, before on the left and after on the right.
import Cocoa

let folder = URL(fileURLWithPath: CommandLine.arguments[1])
let colors: [[(Double, Double, Double)]] = [
    [(0.36, 0.24, 0.18), (0.80, 0.56, 0.46), (0.96, 0.60, 0.10), (0.20, 0.50, 0.86)],
    [(0.28, 0.40, 0.52), (0.40, 0.50, 0.22), (0.92, 0.28, 0.24), (0.18, 0.70, 0.46)],
    [(0.52, 0.46, 0.66), (0.44, 0.72, 0.64), (0.62, 0.24, 0.62), (0.98, 0.80, 0.12)],
    [(0.84, 0.84, 0.84), (0.60, 0.60, 0.60), (0.10, 0.62, 0.74), (0.16, 0.26, 0.60)],
]

func draw(_ size: Int) -> Data {
    let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    let context = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = context
    let cg = context.cgContext
    cg.scaleBy(x: CGFloat(size) / 1024, y: CGFloat(size) / 1024)
    let body = CGPath(roundedRect: CGRect(x: 100, y: 100, width: 824, height: 824), cornerWidth: 186, cornerHeight: 186, transform: nil)
    cg.saveGState()
    cg.setShadow(offset: CGSize(width: 0, height: -10), blur: 24, color: CGColor(gray: 0, alpha: 0.35))
    cg.addPath(body); cg.setFillColor(CGColor(gray: 0.13, alpha: 1)); cg.fillPath()
    cg.restoreGState()
    cg.addPath(body); cg.clip()
    let shade = CGGradient(colorsSpace: CGColorSpaceCreateDeviceGray(), colors: [CGColor(gray: 0.24, alpha: 1), CGColor(gray: 0.10, alpha: 1)] as CFArray, locations: nil)!
    cg.drawLinearGradient(shade, start: CGPoint(x: 0, y: 924), end: CGPoint(x: 0, y: 100), options: [])
    let patch: CGFloat = 132, gap: CGFloat = 20, left: CGFloat = 512 - 2 * patch - 1.5 * gap, top: CGFloat = 778
    for (row, line) in colors.enumerated() {
        for (column, color) in line.enumerated() {
            let gray = 0.3 * color.0 + 0.59 * color.1 + 0.11 * color.2, keep = column < 2 ? 0.22 : 1.0
            let mix = { (value: Double) in CGFloat(gray + (value - gray) * keep) }
            let box = CGRect(x: left + CGFloat(column) * (patch + gap), y: top - patch - CGFloat(row) * (patch + gap), width: patch, height: patch)
            cg.addPath(CGPath(roundedRect: box, cornerWidth: 22, cornerHeight: 22, transform: nil))
            cg.setFillColor(CGColor(red: mix(color.0), green: mix(color.1), blue: mix(color.2), alpha: 1)); cg.fillPath()
        }
    }
    cg.setFillColor(CGColor(gray: 1, alpha: 1))
    cg.fill(CGRect(x: 507, y: 100, width: 10, height: 760))
    // The pointer from the app's strength ruler.
    cg.setFillColor(CGColor(red: 1, green: 0.882, blue: 0, alpha: 1))
    cg.move(to: CGPoint(x: 446, y: 924)); cg.addLine(to: CGPoint(x: 578, y: 924)); cg.addLine(to: CGPoint(x: 578, y: 866))
    cg.addLine(to: CGPoint(x: 512, y: 796)); cg.addLine(to: CGPoint(x: 446, y: 866)); cg.closePath(); cg.fillPath()
    return bitmap.representation(using: .png, properties: [:])!
}

for points in [16, 32, 128, 256, 512] {
    try! draw(points).write(to: folder.appendingPathComponent("icon_\(points)x\(points).png"))
    try! draw(points * 2).write(to: folder.appendingPathComponent("icon_\(points)x\(points)@2x.png"))
}
