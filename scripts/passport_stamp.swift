import AppKit
import CoreGraphics
import CoreText
import ImageIO
import UniformTypeIdentifiers

struct Stamp: Decodable {
    let park: String
    let designation: String
    let visit: String?
    let ink: String
    let paper: String
    let landscapePaths: [[[Double]]]
}

func color(_ hex: String, _ a: CGFloat = 1) -> CGColor {
    let rgb = UInt64(hex.dropFirst(), radix: 16)!
    return CGColor(red: Double(rgb >> 16) / 255,
                   green: Double((rgb >> 8) & 255) / 255,
                   blue: Double(rgb & 255) / 255, alpha: a)
}

let args = CommandLine.arguments
guard args.count == 3 else { fatalError("passport_stamp.swift INPUT.json OUTPUT.png") }
let data = try Data(contentsOf: URL(fileURLWithPath: args[1]))
let stamp = try JSONDecoder().decode(Stamp.self, from: data)
guard !stamp.park.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
      !stamp.designation.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
      [stamp.ink, stamp.paper].allSatisfy({ $0.range(of: "^#[0-9A-Fa-f]{6}$", options: .regularExpression) != nil }),
      !stamp.landscapePaths.isEmpty,
      stamp.landscapePaths.allSatisfy({ line in
          line.count >= 2 && line.allSatisfy({ $0.count == 2 && $0.allSatisfy({ $0.isFinite }) })
      }) else {
    fatalError("Provide a name, designation, two hex colours, and landscape polylines of x/y pairs.")
}
let ctx = CGContext(data: nil, width: 1104, height: 640, bitsPerComponent: 8,
                    bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!,
                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
ctx.scaleBy(x: 2, y: 2)
let ink = color(stamp.ink)
let paper = color(stamp.paper, 0.96)
let frame = CGPath(roundedRect: CGRect(x: 12, y: 12, width: 528, height: 296),
                   cornerWidth: 24, cornerHeight: 24, transform: nil)
ctx.addPath(frame)
ctx.setFillColor(paper)
ctx.fillPath()
ctx.addPath(frame)
ctx.setStrokeColor(ink)
ctx.setLineWidth(4)
ctx.strokePath()
let inset = CGPath(roundedRect: CGRect(x: 24, y: 24, width: 504, height: 272),
                   cornerWidth: 17, cornerHeight: 17, transform: nil)
ctx.addPath(inset)
ctx.setLineWidth(1.3)
ctx.strokePath()
ctx.setLineJoin(.round)
ctx.setLineCap(.round)
for (index, line) in stamp.landscapePaths.enumerated() {
    guard let start = line.first else { continue }
    ctx.move(to: CGPoint(x: start[0], y: 320 - start[1]))
    for xy in line.dropFirst() { ctx.addLine(to: CGPoint(x: xy[0], y: 320 - xy[1])) }
    ctx.setLineWidth(index < 5 ? 2.8 : 1.4)
    ctx.strokePath()
}

func text(_ value: String, _ font: String, _ size: CGFloat, _ y: CGFloat, _ tracking: CGFloat) {
    func makeLine(_ pointSize: CGFloat) -> CTLine {
        let attrs: [NSAttributedString.Key: Any] = [
            .font: NSFont(name: font, size: pointSize) ?? NSFont.systemFont(ofSize: pointSize),
            .foregroundColor: NSColor(cgColor: ink)!,
            .kern: tracking
        ]
        return CTLineCreateWithAttributedString(NSAttributedString(string: value, attributes: attrs))
    }
    var line = makeLine(size)
    var width = CTLineGetTypographicBounds(line, nil, nil, nil)
    var pointSize = size
    while width > 450 && pointSize > 8 {
        pointSize -= 1
        line = makeLine(pointSize)
        width = CTLineGetTypographicBounds(line, nil, nil, nil)
    }
    guard width <= 450 else { fatalError("Stamp label is too long to fit.") }
    ctx.textMatrix = .identity
    ctx.textPosition = CGPoint(x: (552 - width) / 2, y: y)
    CTLineDraw(line, ctx)
}

text(stamp.designation, "AvenirNext-DemiBold", 17, 269, 4)
text(stamp.park, "Baskerville", stamp.park.count > 16 ? 37 : 56, 214, 3)
if let visit = stamp.visit { text(visit, "AvenirNext-DemiBold", 18, 59, 3.2) }
ctx.setLineWidth(1.4)
for x in [154.0, 398.0] {
    ctx.move(to: CGPoint(x: x - 24, y: 65))
    ctx.addLine(to: CGPoint(x: x + 24, y: 65))
}
ctx.strokePath()

let url = URL(fileURLWithPath: args[2]).standardizedFileURL.resolvingSymlinksInPath()
guard !FileManager.default.fileExists(atPath: url.path),
      !url.pathComponents.contains(where: { $0.lowercased().hasSuffix(".photoslibrary") }) else {
    fatalError("Use a new output file outside the Photos library.")
}
let png = NSMutableData()
let dest = CGImageDestinationCreateWithData(png, UTType.png.identifier as CFString, 1, nil)!
CGImageDestinationAddImage(dest, ctx.makeImage()!, nil)
guard CGImageDestinationFinalize(dest) else { fatalError("Could not encode stamp.") }
try (png as Data).write(to: url, options: .withoutOverwriting)
