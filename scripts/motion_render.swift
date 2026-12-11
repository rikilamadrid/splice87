// Native motion-graphics renderer for the SPLICE87 skill. macOS frameworks only, nothing to install.
//
// Renders a JSON spec (the editable source of the graphic) to a PNG sequence with alpha and/or a
// ProRes 4444 movie with alpha, ready to import into Premiere as a replaceable asset.
//
//   swift motion_render.swift SPEC.json [--png DIR] [--mov FILE.mov [--replace]] [--size WxH] [--still FRAME]
//                                       [--cues FILE.json] [--manifest FILE.json] [--check] [--strict]
//   (for repeated renders compile once:  swiftc -O -o motion_render motion_render.swift)
//
// --mov refuses a path where anything already exists: give each revision a new file name (Premiere
// keeps showing a cached render of a file replaced in place). --replace overrides that for an earlier
// render of this graphic; the new movie is written beside it and swapped in only when complete.
// No output (--mov, --png, --still, --cues, --manifest) may be inside a folder whose name contains
// "footage": originals are read-only.
// --cues FILE   writes a timed event list for sound design (schema: references/motion-vocabulary.md).
// --manifest F  writes what the render used: layers, routes (actual or symbolic), assets, fonts, warnings.
// --check       prints every text glyph box that leaves title-safe (90% of the frame, or "safe" in the spec)
//               per layer and frame range, at the rendered --size. --strict exits 2 on any violation.
//
// Spec: {"size":[1920,1080], "fps":30, "frames":90, "background":null, "layers":[ ... ],
//        "camera":{"animate":{"x","y","zoom","rot"},"handheld":{"amp","freq","seed"},"step":n},
//        "motionBlur":{"samples":n,"shutter":0.5}, "safe":0.9}
// Positions are fractions of the frame (0,0 = top left). Sizes and offsets are pixels at a 1080-pixel
// short side and scale with the output, so one spec renders at 16:9, 9:16 and 1:1 (--size).
// Layer types:  text  (text | lines, font, size, tracking, color, position, align, stagger, staggerBy, mask,
//                      leading, maxWidth, case, box, cursor; animate chars, boxReveal)
//               line  (from, to, width, color)
//               rect  (rect:[x,y,w,h], color, radius, stroke, strokeWidth, skew, revealFrom)
//               image (image, rect:[x,y,w,h])
//               path  (points, morph target frames, smooth, width, color, cap, dash, arrow, wobble, boil; animate draw, start)
//               ellipse (rect, stroke, width, fill, startAngle, cw, overshoot, wobble, boil; animate draw)
//               photo (image, rect, fit, focus, border, borderColor, shadow, caption; animate cardX/cardY/cardScale/rot;
//                      moving footage: frames "dir/%05d.jpg" (1-based sequence), frameStart (the render frame showing frame 1),
//                      frameCount; before frameStart the first frame shows, after the last frame it holds. The sequence
//                      steps with the integer render frame, never the camera "step", so footage plays in real time)
//               texture (kind: paper | grain | vignette | image; color, amount, size, softness)
//               geo   (geojson, view:[lon,lat,zoom], fill, stroke, highlight:[names], highlightColor, route:[[lon,lat]...],
//                      curve, routeColor, width, dash, markers:[{at,label,sub,f,align}], labelFont, labelSize;
//                      projection equirect|ortho, sphere, graticule, raster, routes, areaLabels (each: at, text, f, dur, size, tracking, color, font, and out/outDur = frame it starts to fade and its length);
//                      highlightGlow, routeGlow, rasterAdjust; animate cx, cy, zoom (camera), draw/draw2.. (routes 0..1), hi, borderDraw, rasterOpacity, opacity;
//                      highlightDouble {offset, width, blur, opacity, color}: a thin feathered companion line inside each highlighted
//                      border (archival double stroke), skipped on regions too small to carry it)
// "billboard": true on a text or geo layer keeps its type upright while the camera rolls ("rot"): a text layer's
//   position still follows the camera, and a geo layer's marker labels and areaLabels turn back about their anchors.
// "animate": {"dissolve": [0..1]} eats any layer away through a fixed noise texture (textured dissolve exit; 0 = whole,
//   1 = gone); "dissolveScale" (px at 1080, default 7) sizes the grain, "dissolveSoft" (0.02..0.5, default 0.12) its edge.
// Every layer: id, opacity, rotation (animate "rot"), blend (normal|multiply|screen|overlay|softLight),
//   z (camera depth, default 1; 0 = fixed overlay; textures default 0), sfx {event, cue, gain, on},
//   effects {glow, blur, shadow}, pitch (perspective tilt, with tiltShift and haze; also spec-level "pitch").
// "animate": {"opacity"|"fade"|"x"|"y"|"scale"|"reveal"|"draw"|"tracking"|...: [{"f":0,"v":0},{"f":18,"v":1,"ease":"outCubic"}]}
// On staggered text, "opacity", "x" and "y" are delayed per glyph, so an exit written with them finishes late:
// stagger x glyph count frames after its last key. Use "fade" (whole layer, not staggered) for plain exits.
// Choreographed text exits use "exitX", "exitY" (pixels, added) and "exitOpacity" (multiplied): they are delayed by
// "exitStagger" frames per unit of "exitBy" (glyph|word|line, default staggerBy) in "exitOrder" (forward|reverse|
// center|edges), independently of the entrance stagger, so an exit can be written to finish on its last key.
// Eases: linear inCubic outCubic inOutCubic outQuart outExpo outBack, or "bezier(x1,y1,x2,y2)".
// "stagger": frames of delay per glyph. "mask": true clips text to its resting box, so a y offset reveals it.
// Each layer is drawn between save and restore, with text position and matrix reset afterwards, so nothing
// (clip, alpha, blend, shadow, dash, transform, text position) leaks into the next layer.
import Foundation
import CoreGraphics
import CoreText
import ImageIO
import AVFoundation
import Accelerate
import UniformTypeIdentifiers

struct Key: Decodable { let f: Double; let v: Double; let ease: String? }
struct MorphKey: Decodable { let f: Int; let points: [[Double]]; let ease: String? }
struct Shadow: Decodable { let blur: Double?; let offset: [Double]?; let opacity: Double?; let color: String? }
struct Box: Decodable { let color: String?; let padding: [Double]?; let radius: Double?; let revealFrom: String? }
struct Sfx: Decodable { let event: String?; let cue: String?; let gain: Double?; let on: String? }
struct Route: Decodable { let points: [[Double]]; let color: String?; let dash: [Double]?; let curve: Double?; let width: Double?; let drawKey: String?; let kind: String? }
struct AreaLabel: Decodable { let at: [Double]; let text: String; let f: Double?; let dur: Double?; let size: Double?; let tracking: Double?; let color: String?; let font: String?; let out: Double?; let outDur: Double? }
struct Raster: Decodable { let image: String; let bounds: [Double]; let opacity: Double? }
struct Graticule: Decodable { let step: Double?; let color: String?; let width: Double?; let over: Bool? }
struct Sphere: Decodable { let fill: String?; let stroke: String?; let width: Double? }
struct Glow: Decodable { let color: String?; let radius: Double?; let intensity: Double?; let core: Double?; let coreColor: String? }
struct DoubleStroke: Decodable { let offset: Double?; let width: Double?; let blur: Double?; let opacity: Double?; let color: String? }
struct Effects: Decodable { let glow: Glow?; let blur: Double?; let shadow: Shadow? }
struct TiltShift: Decodable { let focus: Double?; let width: Double?; let maxBlur: Double? }
struct Haze: Decodable { let color: String?; let amount: Double?; let reach: Double? }
struct RasterAdjust: Decodable { let saturation: Double?; let brightness: Double?; let contrast: Double?; let tint: String? }
// "pitch": 40 (degrees) or {"deg", "animate": [keys], "distance", "tiltShift", "haze"}
struct PitchSpec: Decodable {
    let deg: Double; let keys: [Key]?; let distance: Double?; let tiltShift: TiltShift?; let haze: Haze?
    init(deg: Double) { self.deg = deg; keys = nil; distance = nil; tiltShift = nil; haze = nil }
    enum CodingKeys: String, CodingKey { case deg, animate, distance, tiltShift, haze }
    init(from d: Decoder) throws {
        if let v = try? d.singleValueContainer().decode(Double.self) { deg = v; keys = nil; distance = nil; tiltShift = nil; haze = nil; return }
        let c = try d.container(keyedBy: CodingKeys.self)
        deg = try c.decodeIfPresent(Double.self, forKey: .deg) ?? 0; keys = try c.decodeIfPresent([Key].self, forKey: .animate)
        distance = try c.decodeIfPresent(Double.self, forKey: .distance); tiltShift = try c.decodeIfPresent(TiltShift.self, forKey: .tiltShift)
        haze = try c.decodeIfPresent(Haze.self, forKey: .haze)
    }
}
struct Handheld: Decodable { let amp: Double?; let freq: Double?; let seed: Double?; let rotAmp: Double? }
struct Camera: Decodable { let animate: [String: [Key]]?; let handheld: Handheld?; let step: Int? }
struct MotionBlur: Decodable { let samples: Int?; let shutter: Double? }
struct Marker: Decodable { let at: [Double]; let label: String?; let sub: String?; let f: Double?; let align: String? }
struct Layer: Decodable {
    let type: String
    // common
    let id: String?; let opacity: Double?; let rotation: Double?; let blend: String?; let z: Double?; let sfx: Sfx?; let seed: Double?
    let animate: [String: [Key]]?
    // text
    let text: String?; let lines: [String]?; let leading: Double?; let font: String?; let size: Double?; let tracking: Double?
    let color: String?; let position: [Double]?; let align: String?
    let stagger: Double?; let staggerBy: String?; let mask: Bool?; let maxWidth: Double?; let box: Box?
    let `case`: String?; let cursor: String?; let cursorBlink: Double?
    let exitStagger: Double?; let exitBy: String?; let exitOrder: String?
    // line, rect, image
    let from: [Double]?; let to: [Double]?; let width: Double?
    let rect: [Double]?; let image: String?
    let radius: Double?; let stroke: String?; let strokeWidth: Double?; let skew: Double?; let revealFrom: String?
    // path, ellipse
    let points: [[Double]]?; let morph: [MorphKey]?; let smooth: Bool?; let cap: String?
    let arrow: String?; let arrowSize: Double?; let arrowStyle: String?
    let wobble: Double?; let wobbleWave: Double?; let boil: Double?
    let fill: String?; let startAngle: Double?; let cw: Bool?; let overshoot: Double?; let drift: Double?
    // photo
    let fit: String?; let focus: [Double]?; let border: Double?; let borderColor: String?; let borderBottom: Double?; let shadow: Shadow?
    let caption: String?; let captionFont: String?; let captionSize: Double?; let captionColor: String?; let captionAlign: String?
    let frames: String?; let frameStart: Int?; let frameCount: Int?
    // texture
    let kind: String?; let amount: Double?; let softness: Double?; let mode: String?; let tileScale: Double?
    // geo layer (maps): GeoJSON land/countries, an equirectangular or orthographic camera, travel routes and markers
    let geojson: String?; let view: [Double]?
    let highlight: [String]?; let highlightColor: String?; let highlightStroke: String?; let highlightWidth: Double?
    let route: [[Double]]?; let curve: Double?; let routeColor: String?; let dash: [Double]?
    let markers: [Marker]?; let labelFont: String?; let labelSize: Double?
    let projection: String?; let sphere: Sphere?; let graticule: Graticule?; let raster: Raster?
    let routes: [Route]?; let areaLabels: [AreaLabel]?
    let highlightGlow: Glow?; let routeGlow: Glow?; let rasterAdjust: RasterAdjust?; let highlightDouble: DoubleStroke?
    // upright type under a camera roll; textured dissolve
    let billboard: Bool?; let dissolveScale: Double?; let dissolveSoft: Double?
    // effects and perspective (any layer)
    let effects: Effects?; let pitch: PitchSpec?
    // smallest legible size for this layer, in pixels at a 1080 short side (--check warns, --strict fails); default 30 for text
    let minSize: Double?
}
struct Spec: Decodable {
    let size: [Int]; let fps: Double; let frames: Int; let background: String?; let layers: [Layer]
    let camera: Camera?; let motionBlur: MotionBlur?; let safe: Double?; let step: Int?; let pitch: PitchSpec?
}

func fail(_ m: String) -> Never { FileHandle.standardError.write((m + "\n").data(using: .utf8)!); exit(1) }
var warnings: [String] = [], warnedKeys = Set<String>()
func warn(_ m: String, once key: String? = nil) {
    if let k = key { if warnedKeys.contains(k) { return }; warnedKeys.insert(k) }
    warnings.append(m); FileHandle.standardError.write(("warning: " + m + "\n").data(using: .utf8)!)
}

// ---- easing ----
func bezier(_ x1: Double, _ y1: Double, _ x2: Double, _ y2: Double, _ x: Double) -> Double {
    func c(_ t: Double, _ a: Double, _ b: Double) -> Double { 3 * a * t * (1 - t) * (1 - t) + 3 * b * t * t * (1 - t) + t * t * t }
    var lo = 0.0, hi = 1.0, t = x
    for _ in 0..<24 { let v = c(t, x1, x2); if v < x { lo = t } else { hi = t }; t = (lo + hi) / 2 }
    return c(t, y1, y2)
}
func ease(_ name: String?, _ t: Double) -> Double {
    switch name ?? "linear" {
    case "linear": return t
    case "inCubic": return t * t * t
    case "outCubic": return 1 - pow(1 - t, 3)
    case "inOutCubic": return t < 0.5 ? 4 * t * t * t : 1 - pow(-2 * t + 2, 3) / 2
    case "outQuart": return 1 - pow(1 - t, 4)
    case "outExpo": return t >= 1 ? 1 : 1 - pow(2, -10 * t)
    case "outBack": let c1 = 1.70158, c3 = c1 + 1; return 1 + c3 * pow(t - 1, 3) + c1 * pow(t - 1, 2)
    case let s where s.hasPrefix("bezier("):
        let n = s.dropFirst(7).dropLast().split(separator: ",").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
        if n.count == 4 { return bezier(n[0], n[1], n[2], n[3], t) }
        fail("bad ease: \(s)")
    default: fail("unknown ease: \(name!)")
    }
}
func value(_ anim: [String: [Key]]?, _ prop: String, _ frame: Double, _ dflt: Double) -> Double {
    guard let keys = anim?[prop], !keys.isEmpty else { return dflt }
    if frame <= keys[0].f { return keys[0].v }
    for i in 1..<keys.count where frame <= keys[i].f {
        let a = keys[i - 1], b = keys[i]
        let t = b.f > a.f ? (frame - a.f) / (b.f - a.f) : 1
        return a.v + (b.v - a.v) * ease(b.ease, t)
    }
    return keys[keys.count - 1].v
}
func value(_ layer: Layer, _ prop: String, _ frame: Double, _ dflt: Double) -> Double { value(layer.animate, prop, frame, dflt) }

// ---- colour ----
var colorCache: [String: [Double]] = [:]
func rgba(_ hex: String?) -> [Double] {
    let key = hex ?? "#FFFFFF"
    if let c = colorCache[key] { return c }
    var s = key; if s.hasPrefix("#") { s.removeFirst() }
    guard s.count == 6 || s.count == 8, let v = UInt64(s, radix: 16) else { fail("bad colour: \(hex ?? "")") }
    let hasA = s.count == 8
    let r = Double((v >> (hasA ? 24 : 16)) & 255) / 255, g = Double((v >> (hasA ? 16 : 8)) & 255) / 255
    let b = Double((v >> (hasA ? 8 : 0)) & 255) / 255, a = hasA ? Double(v & 255) / 255 : 1
    colorCache[key] = [r, g, b, a]
    return [r, g, b, a]
}
let sRGB = CGColorSpace(name: CGColorSpace.sRGB)!
func color(_ hex: String?, alpha: Double = 1) -> CGColor {
    let c = rgba(hex)
    return CGColor(colorSpace: sRGB, components: [c[0], c[1], c[2], c[3] * alpha])!
}
func lerpColor(_ a: String?, _ b: String?, _ t: Double) -> CGColor {
    if t <= 0 { return color(a) }
    if t >= 1 { return color(b) }
    let x = rgba(a), y = rgba(b)
    return CGColor(colorSpace: sRGB, components: (0..<4).map { x[$0] + (y[$0] - x[$0]) * t })!
}

// ---- noise (deterministic: the same seed and coordinate always give the same value) ----
struct RNG {
    var s: UInt64
    init(_ seed: UInt64) { s = seed &* 0x9E3779B97F4A7C15 &+ 0x1234567 }
    mutating func next() -> UInt64 {
        s = s &+ 0x9E3779B97F4A7C15
        var z = s; z = (z ^ (z >> 30)) &* 0xBF58476D1CE4E5B9; z = (z ^ (z >> 27)) &* 0x94D049BB133111EB
        return z ^ (z >> 31)
    }
    mutating func unit() -> Double { Double(next() >> 11) / 9007199254740992.0 }
}
func hashU(_ a: UInt64, _ b: Int64) -> Double { var r = RNG(a &* 31 &+ UInt64(bitPattern: b) &* 0x85EBCA6B); return r.unit() }
func vnoise(_ seed: UInt64, _ x: Double) -> Double {          // smooth value noise in [-1, 1]
    let i = floor(x), f = x - i, u = f * f * f * (f * (f * 6 - 15) + 10)
    let a = hashU(seed, Int64(i)), b = hashU(seed, Int64(i) + 1)
    return (a + (b - a) * u) * 2 - 1
}
func fbm(_ seed: UInt64, _ x: Double) -> Double { (vnoise(seed, x) + 0.5 * vnoise(seed &+ 77, x * 2.3)) / 1.5 }

// ---- arguments ----
var args = Array(CommandLine.arguments.dropFirst())
// --measure FILE.json: [{text, font, size, tracking, case?}] -> JSON [{width, height, ascent, descent}] from CoreText, in the sizes given
// (pixels at whatever scale the caller uses); width has no kern after the last glyph, as in the text layer. No spec is read.
if args.first == "--measure" {
    guard args.count > 1, let data = try? Data(contentsOf: URL(fileURLWithPath: args[1])), let items = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
        fail("usage: motion_render --measure FILE.json  (a list of {text, font, size, tracking, case})")
    }
    var out: [[String: Double]] = []
    for it in items {
        var txt = it["text"] as? String ?? ""
        if (it["case"] as? String) == "upper" { txt = txt.uppercased() }
        let size = (it["size"] as? Double) ?? 60, tracking = (it["tracking"] as? Double) ?? 0
        let font = CTFontCreateWithName((it["font"] as? String ?? "Helvetica Neue") as CFString, size, nil)
        let attr = NSAttributedString(string: txt, attributes: [NSAttributedString.Key(kCTFontAttributeName as String): font, NSAttributedString.Key(kCTKernAttributeName as String): tracking])
        var a: CGFloat = 0, d: CGFloat = 0, l: CGFloat = 0
        let w = Double(CTLineGetTypographicBounds(CTLineCreateWithAttributedString(attr), &a, &d, &l)) - (txt.isEmpty ? 0 : tracking)
        out.append(["width": w, "height": Double(a + d), "ascent": Double(a), "descent": Double(d)])
    }
    let enc = try! JSONSerialization.data(withJSONObject: out, options: [])
    FileHandle.standardOutput.write(enc); print(""); exit(0)
}
guard let specPath = args.first, !specPath.hasPrefix("--") else { fail("usage: motion_render.swift SPEC.json [--png DIR] [--mov FILE [--replace]] [--size WxH] [--still FRAME] [--cues FILE] [--manifest FILE] [--check] [--strict]") }
func opt(_ name: String) -> String? { if let i = args.firstIndex(of: name), i + 1 < args.count { return args[i + 1] }; return nil }
let replace = args.contains("--replace")
let strictMode = args.contains("--strict"), checkMode = args.contains("--check") || strictMode
// Original media is read-only: refuse any output inside a footage folder, judged on the absolute path
// with symlinks resolved (a link from elsewhere into the footage folder is refused too).
func resolved(_ url: URL) -> URL {
    // realpath of the nearest existing ancestor, with the not-yet-existing tail appended
    var u = url, tail: [String] = []
    while !FileManager.default.fileExists(atPath: u.path) && u.path != "/" { tail.insert(u.lastPathComponent, at: 0); u = u.deletingLastPathComponent() }
    guard let r = realpath(u.path, nil) else { return url }
    defer { free(r) }
    return tail.reduce(URL(fileURLWithPath: String(cString: r))) { $0.appendingPathComponent($1) }
}
func refuseFootage(_ path: String, _ what: String) {
    let url = URL(fileURLWithPath: path).standardizedFileURL
    for u in [url, resolved(url)] {
        if u.pathComponents.contains(where: { $0.lowercased().contains("footage") }) {
            fail("refused: \(what) \(u.path) is inside a footage folder; originals are read-only. Render into the project's graphics/ folder.")
        }
    }
}
for (flag, what) in [("--mov", "movie"), ("--png", "PNG folder"), ("--cues", "cue sheet"), ("--manifest", "manifest")] { if let p = opt(flag) { refuseFootage(p, what) } }
if opt("--still") != nil { refuseFootage(opt("--png") ?? FileManager.default.currentDirectoryPath, "still") }
let spec: Spec
do { spec = try JSONDecoder().decode(Spec.self, from: Data(contentsOf: URL(fileURLWithPath: specPath))) } catch { fail("cannot read spec: \(error)") }
var W = spec.size[0], H = spec.size[1]
if let s = opt("--size") { let p = s.lowercased().split(separator: "x").compactMap { Int($0) }; if p.count == 2 { W = p[0]; H = p[1] } else { fail("bad --size") } }
let unit = Double(min(W, H)) / 1080.0          // pixel sizes in the spec are for a 1080 short side
let specDir = URL(fileURLWithPath: specPath).deletingLastPathComponent()
let bitmapInfo = CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue  // BGRA
var images: [String: CGImage] = [:]
var baseFrame = 0          // the integer frame being rendered (motion-blur sub-frames share it; grain seeds from it)
let fW = Double(W), fH = Double(H)

func makeContext(_ w: Int, _ h: Int) -> CGContext {
    guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4, space: sRGB, bitmapInfo: bitmapInfo) else { fail("cannot create context") }
    ctx.setShouldAntialias(true); ctx.setAllowsFontSmoothing(false)   // grayscale antialiasing only: no colour fringes on alpha
    return ctx
}
func assetURL(_ name: String) -> URL { name.hasPrefix("/") ? URL(fileURLWithPath: name) : specDir.appendingPathComponent(name) }
// Decoded upright at full size: a phone JPEG stored sideways carries an EXIF orientation that
// CGImageSourceCreateImageAtIndex ignores (native build 2026-12-11). Same pattern as subject_mask.swift.
func decodeOriented(_ url: URL) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
    let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any] ?? [:]
    let pw = (props[kCGImagePropertyPixelWidth] as? Int) ?? 0, ph = (props[kCGImagePropertyPixelHeight] as? Int) ?? 0
    guard pw > 0, ph > 0 else { return CGImageSourceCreateImageAtIndex(src, 0, [kCGImageSourceShouldCacheImmediately: true] as CFDictionary) }
    let opts: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                                 kCGImageSourceThumbnailMaxPixelSize: max(pw, ph), kCGImageSourceShouldCacheImmediately: true]
    return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
}
func loadImage(_ name: String) -> CGImage {
    if let i = images[name] { return i }
    let url = assetURL(name)
    guard let img = decodeOriented(url) else { fail("cannot read image: \(url.path)") }
    images[name] = img
    return img
}
func imageFromBGRA(_ buf: [UInt8], _ w: Int, _ h: Int) -> CGImage {
    guard let prov = CGDataProvider(data: Data(buf) as CFData),
          let img = CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: w * 4, space: sRGB,
                            bitmapInfo: CGBitmapInfo(rawValue: bitmapInfo), provider: prov, decode: nil, shouldInterpolate: true, intent: .defaultIntent) else { fail("cannot build image") }
    return img
}

// ---- common layer helpers ----
func label(_ l: Layer, _ i: Int) -> String { l.id.map { "\"\($0)\"" } ?? "#\(i)" }
func opacityOf(_ l: Layer, _ frame: Double) -> Double { value(l, "opacity", frame, l.opacity ?? 1) }
func rotOf(_ l: Layer, _ frame: Double) -> Double { value(l, "rot", frame, l.rotation ?? 0) }
func rotateAbout(_ ctx: CGContext, _ deg: Double, _ c: CGPoint) {        // positive = clockwise on screen
    if deg == 0 { return }
    ctx.translateBy(x: c.x, y: c.y); ctx.rotate(by: -deg * .pi / 180); ctx.translateBy(x: -c.x, y: -c.y)
}
func rotationMatrix(_ deg: Double, _ c: CGPoint) -> CGAffineTransform {
    CGAffineTransform(translationX: -c.x, y: -c.y).concatenating(CGAffineTransform(rotationAngle: -deg * .pi / 180)).concatenating(CGAffineTransform(translationX: c.x, y: c.y))
}
func zOf(_ l: Layer) -> Double { l.z ?? (l.type == "texture" ? 0 : 1) }
func blendMode(_ name: String?) -> CGBlendMode {
    switch name ?? "normal" {
    case "normal": return .normal
    case "multiply": return .multiply
    case "screen": return .screen
    case "overlay": return .overlay
    case "softLight": return .softLight
    default: fail("unknown blend: \(name!) (normal, multiply, screen, overlay, softLight)")
    }
}
func stepped(_ frame: Double) -> Double {
    if let st = spec.camera?.step ?? spec.step, st > 1 { return (frame / Double(st)).rounded(.down) * Double(st) }
    return frame
}
// Camera: x, y (px at 1080, screen coordinates: the camera moves right / down, so the picture moves left / up), zoom about the frame centre,
// rot (degrees, camera rolls clockwise so the picture turns counter-clockwise). Scaled by the layer's z.
func cameraTransform(_ z: Double, _ frame: Double, roll: Bool = true) -> CGAffineTransform {
    guard let cam = spec.camera, z != 0 else { return .identity }
    let f = stepped(frame)
    var x = value(cam.animate, "x", f, 0), y = value(cam.animate, "y", f, 0)
    let zoom = value(cam.animate, "zoom", f, 1)
    var rot = value(cam.animate, "rot", f, 0)
    if let h = cam.handheld {
        let t = f / spec.fps * (h.freq ?? 1.5), amp = h.amp ?? 4, seed = UInt64(abs(h.seed ?? 1))
        x += amp * fbm(seed &* 3 &+ 1, t); y += amp * fbm(seed &* 5 &+ 2, t + 100)
        rot += (h.rotAmp ?? 0) * fbm(seed &* 7 &+ 3, t + 200)
    }
    let zl = 1 + (zoom - 1) * z
    if !roll { rot = 0 }
    if x == 0 && y == 0 && zl == 1 && rot == 0 { return .identity }
    let c = CGPoint(x: fW / 2, y: fH / 2)
    return CGAffineTransform(translationX: -c.x, y: -c.y).concatenating(CGAffineTransform(scaleX: zl, y: zl))
        .concatenating(CGAffineTransform(rotationAngle: rot * z * .pi / 180))
        .concatenating(CGAffineTransform(translationX: c.x - x * unit * z, y: c.y + y * unit * z))
}

// ---- text ----
struct TLine { let line: CTLine; let width: Double; let x0: Double; let baseline: Double }
struct GlyphInfo { let font: CTFont; let glyph: CGGlyph; let px: Double; let py: Double; let line: Int; let word: Int; let ch: Int }
struct TLayout { var lines: [TLine]; var glyphs: [GlyphInfo]; var box: CGRect; var size: Double; var ascent: Double; var descent: Double; var font: CTFont; var fitted: Bool }

func layoutText(_ l: Layer, _ i: Int, _ frame: Double) -> TLayout {
    var strings = l.lines ?? [l.text ?? ""]
    if l.`case` == "upper" { strings = strings.map { $0.uppercased() } }
    let baseSize = (l.size ?? 64) * unit, baseTracking = value(l, "tracking", frame, l.tracking ?? 0) * unit
    func build(_ size: Double) -> TLayout {
        let font = CTFontCreateWithName((l.font ?? "Helvetica Neue") as CFString, size, nil)
        let tracking = baseTracking * (size / baseSize)
        var built: [(CTLine, Double, String)] = []
        var ascent: CGFloat = 0, descent: CGFloat = 0, leading: CGFloat = 0
        for s in strings {
            let attr = NSAttributedString(string: s, attributes: [
                NSAttributedString.Key(kCTFontAttributeName as String): font,
                NSAttributedString.Key(kCTKernAttributeName as String): tracking])
            let line = CTLineCreateWithAttributedString(attr)
            let width = Double(CTLineGetTypographicBounds(line, &ascent, &descent, &leading)) - tracking  // no kern after the last glyph
            built.append((line, width, s))
        }
        let pos = l.position ?? [0.5, 0.5]
        let n = Double(built.count), lead = (l.leading ?? 1.2) * size
        let first = fH * (1 - pos[1]) - (Double(ascent) - Double(descent)) / 2 + (n - 1) * lead / 2   // vertical centre on the cap/x band
        var lines: [TLine] = [], glyphs: [GlyphInfo] = [], box = CGRect.null
        var ch = 0, word = 0
        for (k, b) in built.enumerated() {
            var x0 = pos[0] * fW
            switch l.align ?? "center" { case "left": break; case "right": x0 -= b.1; default: x0 -= b.1 / 2 }
            let baseline = first - Double(k) * lead
            lines.append(TLine(line: b.0, width: b.1, x0: x0, baseline: baseline))
            box = box.union(CGRect(x: x0, y: baseline - Double(descent), width: b.1, height: Double(ascent + descent)))
            // word number per UTF-16 offset
            var wordAt: [Int] = [], inWord = false
            for u in b.2.utf16 {
                let sp = CharacterSet.whitespacesAndNewlines.contains(Unicode.Scalar(u) ?? " ")
                if sp { if inWord { word += 1; inWord = false }; wordAt.append(word) } else { inWord = true; wordAt.append(word) }
            }
            if inWord { word += 1 }
            for run in CTLineGetGlyphRuns(b.0) as! [CTRun] {
                let cnt = CTRunGetGlyphCount(run)
                var gl = [CGGlyph](repeating: 0, count: cnt), pts = [CGPoint](repeating: .zero, count: cnt), idx = [CFIndex](repeating: 0, count: cnt)
                CTRunGetGlyphs(run, CFRange(location: 0, length: cnt), &gl)
                CTRunGetPositions(run, CFRange(location: 0, length: cnt), &pts)
                CTRunGetStringIndices(run, CFRange(location: 0, length: cnt), &idx)
                let rf = (CTRunGetAttributes(run) as NSDictionary)[kCTFontAttributeName as String] as! CTFont
                for g in 0..<cnt {
                    let w = idx[g] < wordAt.count ? wordAt[idx[g]] : word
                    glyphs.append(GlyphInfo(font: rf, glyph: gl[g], px: x0 + Double(pts[g].x), py: baseline + Double(pts[g].y), line: k, word: w, ch: ch))
                    ch += 1
                }
            }
        }
        return TLayout(lines: lines, glyphs: glyphs, box: box, size: size, ascent: Double(ascent), descent: Double(descent), font: font, fitted: false)
    }
    var lay = build(baseSize)
    if let mw = l.maxWidth, mw > 0 {
        let maxPx = mw * fW
        for _ in 0..<4 where lay.box.width > maxPx + 0.5 { lay = build(lay.size * maxPx / lay.box.width * 0.998); lay.fitted = true }
        if lay.fitted { warn("text layer \(label(l, i)) scaled to \(Int((lay.size / baseSize * 100).rounded()))% of its size to fit maxWidth \(mw)", once: "fit\(i)") }
    }
    return lay
}
// Glyphs to draw this frame, with their positions and alpha (one source for drawing and the safe-area check).
func visibleGlyphs(_ l: Layer, _ lay: TLayout, _ frame: Double) -> [(GlyphInfo, CGPoint, Double)] {
    let shown = value(l, "chars", frame, 1e9), by = l.staggerBy ?? "glyph", st = l.stagger ?? 0
    let xBy = l.exitBy ?? by, xSt = l.exitStagger ?? 0
    func unitIndex(_ g: GlyphInfo, _ b: String) -> Int { b == "word" ? g.word : b == "line" ? g.line : g.ch }
    let xLast = Double(lay.glyphs.map { unitIndex($0, xBy) }.max() ?? 0)
    func exitRank(_ i: Double) -> Double {
        switch l.exitOrder ?? "forward" {
        case "reverse": return xLast - i
        case "center": return abs(i - xLast / 2).rounded(.down)
        case "edges": return (xLast / 2).rounded(.down) - abs(i - xLast / 2).rounded(.down)
        case "forward": return i
        default: fail("unknown exitOrder: \(l.exitOrder!) (forward, reverse, center, edges)")
        }
    }
    var out: [(GlyphInfo, CGPoint, Double)] = []
    for g in lay.glyphs {
        if Double(g.ch) + 1 > shown + 1e-9 { continue }
        let index = Double(unitIndex(g, by))
        let local = frame - index * st
        let xLocal = frame - exitRank(Double(unitIndex(g, xBy))) * xSt
        let alpha = value(l, "opacity", local, l.opacity ?? 1) * value(l, "fade", frame, 1)   // "fade" is never staggered
            * value(l, "exitOpacity", xLocal, 1)
        if alpha > 0.001 {
            out.append((g, CGPoint(x: g.px + (value(l, "x", local, 0) + value(l, "exitX", xLocal, 0)) * unit,
                                   y: g.py - (value(l, "y", local, 0) + value(l, "exitY", xLocal, 0)) * unit), alpha))
        }
    }
    return out
}
func roundedRectPath(_ r: CGRect, _ radius: Double) -> CGPath {
    let rr = max(0, min(radius, min(r.width, r.height) / 2))
    return rr > 0 ? CGPath(roundedRect: r, cornerWidth: rr, cornerHeight: rr, transform: nil) : CGPath(rect: r, transform: nil)
}
func revealRect(_ r: CGRect, _ t: Double, _ from: String?) -> CGRect {
    switch from ?? "left" {
    case "right": return CGRect(x: r.maxX - r.width * t, y: r.minY, width: r.width * t, height: r.height)
    case "top": return CGRect(x: r.minX, y: r.maxY - r.height * t, width: r.width, height: r.height * t)
    case "bottom": return CGRect(x: r.minX, y: r.minY, width: r.width, height: r.height * t)
    case "center": return CGRect(x: r.midX - r.width * t / 2, y: r.minY, width: r.width * t, height: r.height)
    case "left": return CGRect(x: r.minX, y: r.minY, width: r.width * t, height: r.height)
    default: fail("unknown revealFrom: \(from!) (left, right, top, bottom, center)")
    }
}
func plateRect(_ l: Layer, _ lay: TLayout) -> CGRect? {
    guard let b = l.box else { return nil }
    let p = b.padding ?? [16, 8]
    return lay.box.insetBy(dx: -p[0] * unit, dy: -p[1] * unit)
}
func textMatrix(_ l: Layer, _ frame: Double, _ lay: TLayout) -> CGAffineTransform {
    let c = CGPoint(x: lay.box.midX, y: lay.box.midY), s = value(l, "scale", frame, 1)
    var t = CGAffineTransform.identity
    if s != 1 { t = CGAffineTransform(translationX: -c.x, y: -c.y).concatenating(CGAffineTransform(scaleX: s, y: s)).concatenating(CGAffineTransform(translationX: c.x, y: c.y)) }
    let r = rotOf(l, frame)
    if r != 0 { t = t.concatenating(rotationMatrix(r, c)) }
    return t
}

func drawText(_ l: Layer, _ i: Int, _ ctx: CGContext, _ frame: Double) {
    let lay = layoutText(l, i, frame), box = lay.box, size = lay.size
    let scale = value(l, "scale", frame, 1)
    ctx.saveGState()
    ctx.textPosition = .zero; ctx.textMatrix = .identity     // never inherit another layer's text position
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: box.midX, y: box.midY))
    if scale != 1 { ctx.translateBy(x: box.midX, y: box.midY); ctx.scaleBy(x: scale, y: scale); ctx.translateBy(x: -box.midX, y: -box.midY) }
    if let b = l.box, let pr = plateRect(l, lay) {
        let t = value(l, "boxReveal", frame, 1)
        let a = value(l, "fade", frame, 1) * value(l, "opacity", frame, l.opacity ?? 1)
        if t > 0 && a > 0.001 {
            ctx.saveGState(); ctx.clip(to: revealRect(pr, t, b.revealFrom).insetBy(dx: t >= 1 ? -2 : 0, dy: t >= 1 ? -2 : 0))
            ctx.addPath(roundedRectPath(pr, (b.radius ?? 0) * unit)); ctx.setFillColor(color(b.color ?? "#000000", alpha: a)); ctx.fillPath()
            ctx.restoreGState()
        }
    }
    if l.mask == true { ctx.clip(to: box.insetBy(dx: -2, dy: -1)) }
    let reveal = value(l, "reveal", frame, 1)
    if reveal < 1 { ctx.clip(to: CGRect(x: box.minX - 2, y: box.minY - size, width: (box.width + 4) * reveal, height: box.height + 2 * size)) }
    for (g, p0, alpha) in visibleGlyphs(l, lay, frame) {
        ctx.setFillColor(color(l.color, alpha: alpha))
        var p = p0, gl = g.glyph
        CTFontDrawGlyphs(g.font, &gl, &p, 1, ctx)
    }
    if let cur = l.cursor, !cur.isEmpty {
        let shown = Int(min(value(l, "chars", frame, 1e9), Double(lay.glyphs.count)).rounded(.down))
        let blink = l.cursorBlink ?? 0
        if blink <= 0 || Int((frame / blink).rounded(.down)) % 2 == 0, let firstLine = lay.lines.first, let lastLine = lay.lines.last {
            var x = firstLine.x0, y = firstLine.baseline
            if shown < lay.glyphs.count { x = lay.glyphs[shown].px; y = lay.glyphs[shown].py } else if let lg = lay.glyphs.last { _ = lg; x = lastLine.x0 + lastLine.width; y = lastLine.baseline }
            let attr = NSAttributedString(string: cur, attributes: [NSAttributedString.Key(kCTFontAttributeName as String): lay.font,
                NSAttributedString.Key(kCTForegroundColorAttributeName as String): color(l.color, alpha: value(l, "fade", frame, 1) * value(l, "opacity", frame, l.opacity ?? 1))])
            ctx.textPosition = CGPoint(x: x, y: y); CTLineDraw(CTLineCreateWithAttributedString(attr), ctx)
        }
    }
    ctx.restoreGState()
    ctx.textPosition = .zero; ctx.textMatrix = .identity
}

func drawLine(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    guard let a = l.from, let b = l.to else { fail("line needs from and to") }
    let d = value(l, "draw", frame, 1), alpha = opacityOf(l, frame)
    if d <= 0 || alpha <= 0 { return }
    let ax = a[0] * fW, ay = fH * (1 - a[1]), bx = b[0] * fW, by = fH * (1 - b[1])
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: (ax + bx) / 2, y: (ay + by) / 2))
    ctx.setStrokeColor(color(l.color, alpha: alpha)); ctx.setLineWidth((l.width ?? 2) * unit); ctx.setLineCap(.butt)
    ctx.move(to: CGPoint(x: ax + value(l, "x", frame, 0) * unit, y: ay - value(l, "y", frame, 0) * unit))
    ctx.addLine(to: CGPoint(x: ax + (bx - ax) * d + value(l, "x", frame, 0) * unit, y: ay + (by - ay) * d - value(l, "y", frame, 0) * unit))
    ctx.strokePath()
}

func layerRect(_ l: Layer, _ frame: Double, scaled: Bool = true, shifted: Bool = true) -> CGRect {
    guard let r = l.rect, r.count == 4 else { fail("\(l.type) needs rect:[x,y,w,h]") }
    let s = scaled ? value(l, "scale", frame, 1) : 1
    let w = r[2] * fW * s, h = r[3] * fH * s
    let cx = (r[0] + r[2] / 2) * fW + (shifted ? value(l, "x", frame, 0) * unit : 0)
    let cy = fH * (1 - (r[1] + r[3] / 2)) - (shifted ? value(l, "y", frame, 0) * unit : 0)
    return CGRect(x: cx - w / 2, y: cy - h / 2, width: w, height: h)
}

func drawRect(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    let alpha = opacityOf(l, frame), reveal = value(l, "reveal", frame, 1)
    if alpha <= 0 || reveal <= 0 { return }
    let base = layerRect(l, frame)
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: base.midX, y: base.midY))
    if l.radius == nil && l.stroke == nil && l.skew == nil && (l.revealFrom ?? "left") == "left" {
        var r = base; r.size.width *= reveal
        ctx.setFillColor(color(l.color, alpha: alpha)); ctx.fill(r)
        return
    }
    if let sk = l.skew, sk != 0 {      // shear about the centre: a highlighter sweep leaning like italics
        ctx.translateBy(x: base.midX, y: base.midY); ctx.concatenate(CGAffineTransform(a: 1, b: 0, c: tan(sk * .pi / 180), d: 1, tx: 0, ty: 0)); ctx.translateBy(x: -base.midX, y: -base.midY)
    }
    let path = roundedRectPath(base, (l.radius ?? 0) * unit)
    if reveal < 1 { ctx.clip(to: revealRect(base, reveal, l.revealFrom)) }
    if l.color != nil || l.stroke == nil { ctx.addPath(path); ctx.setFillColor(color(l.color, alpha: alpha)); ctx.fillPath() }
    if let st = l.stroke {
        ctx.addPath(path); ctx.setStrokeColor(color(st, alpha: alpha)); ctx.setLineWidth((l.strokeWidth ?? 2) * unit); ctx.setLineJoin(.round); ctx.strokePath()
    }
}

func drawImage(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    guard let name = l.image else { fail("image layer needs image") }
    // The rect is a fixed window (x and y never move it); the picture fills it and moves or scales inside it (a slow
    // push or drift). The window used to be shifted by x/y as well, so a drift was applied twice.
    let img = loadImage(name), frameRect = layerRect(l, frame, scaled: false, shifted: false)
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: frameRect.midX, y: frameRect.midY))
    let s = max(frameRect.width / CGFloat(img.width), frameRect.height / CGFloat(img.height)) * value(l, "scale", frame, 1)
    let w = CGFloat(img.width) * s, h = CGFloat(img.height) * s
    ctx.saveGState(); ctx.clip(to: frameRect); ctx.setAlpha(opacityOf(l, frame)); ctx.interpolationQuality = .high
    ctx.draw(img, in: CGRect(x: frameRect.midX - w / 2 + value(l, "x", frame, 0) * unit, y: frameRect.midY - h / 2 - value(l, "y", frame, 0) * unit, width: w, height: h))
    ctx.restoreGState()
}

// ---- paths, ellipses ----
func polyLengths(_ p: [CGPoint]) -> [Double] {
    var c = [0.0]; c.reserveCapacity(p.count)
    for k in 1..<max(p.count, 1) { c.append(c[k - 1] + Double(hypot(p[k].x - p[k - 1].x, p[k].y - p[k - 1].y))) }
    return c
}
func resample(_ p: [CGPoint], _ step: Double) -> [CGPoint] {       // uniform spacing along the arc, both ends kept
    let cum = polyLengths(p), total = cum.last ?? 0
    if total < 1e-6 { return p }
    let st = max(step, total / 6000)
    var out = [p[0]], j = 1, s = st
    while s < total {
        while j < p.count - 1 && cum[j] < s { j += 1 }
        let t = (s - cum[j - 1]) / max(cum[j] - cum[j - 1], 1e-9)
        out.append(CGPoint(x: p[j - 1].x + (p[j].x - p[j - 1].x) * t, y: p[j - 1].y + (p[j].y - p[j - 1].y) * t))
        s += st
    }
    out.append(p[p.count - 1])
    return out
}
func catmullRom(_ p: [CGPoint]) -> [CGPoint] {
    var out: [CGPoint] = []
    for k in 0..<(p.count - 1) {
        let p0 = k > 0 ? p[k - 1] : p[k], p1 = p[k], p2 = p[k + 1], p3 = k + 2 < p.count ? p[k + 2] : p[k + 1]
        for s in 0..<24 {
            let t = CGFloat(s) / 24, t2 = t * t, t3 = t2 * t
            func c(_ a: CGFloat, _ b: CGFloat, _ cc: CGFloat, _ d: CGFloat) -> CGFloat { 0.5 * ((2 * b) + (-a + cc) * t + (2 * a - 5 * b + 4 * cc - d) * t2 + (-a + 3 * b - 3 * cc + d) * t3) }
            out.append(CGPoint(x: c(p0.x, p1.x, p2.x, p3.x), y: c(p0.y, p1.y, p2.y, p3.y)))
        }
    }
    out.append(p[p.count - 1])
    return out
}
func wobbleSeed(_ l: Layer, _ frame: Double) -> UInt64 {
    var s = UInt64(abs(l.seed ?? 0)) &* 1_000_003 &+ 17
    if let b = l.boil, b > 0 { s = s &+ UInt64(max(0, (frame / b).rounded(.down))) &* 7919 }
    return s
}
func pointAt(_ p: [CGPoint], _ cum: [Double], _ s: Double) -> CGPoint {
    if s <= 0 { return p[0] }
    var lo = 0, hi = p.count - 1
    while hi - lo > 1 { let m = (lo + hi) / 2; if cum[m] < s { lo = m } else { hi = m } }
    let t = (s - cum[lo]) / max(cum[hi] - cum[lo], 1e-9)
    return CGPoint(x: p[lo].x + (p[hi].x - p[lo].x) * t, y: p[lo].y + (p[hi].y - p[lo].y) * t)
}
func trimmed(_ p: [CGPoint], _ cum: [Double], _ s0: Double, _ s1: Double) -> [CGPoint] {
    var out = [pointAt(p, cum, s0)]
    for k in 0..<p.count where cum[k] > s0 && cum[k] < s1 { out.append(p[k]) }
    out.append(pointAt(p, cum, s1))
    return out
}
func capOf(_ s: String?) -> CGLineCap {
    switch s ?? "round" { case "butt": return .butt; case "square": return .square; case "round": return .round
    default: fail("unknown cap: \(s!) (butt, round, square)") }
}
func strokePoly(_ ctx: CGContext, _ pts: [CGPoint], phase: Double = 0) {
    guard pts.count > 1 else { return }
    ctx.move(to: pts[0]); for q in pts.dropFirst() { ctx.addLine(to: q) }
    ctx.strokePath()
}
func wobbled(_ p: [CGPoint], _ amp: Double, _ wave: Double, _ seed: UInt64) -> [CGPoint] {
    if amp <= 0 || p.count < 3 { return p }
    let cum = polyLengths(p)
    return p.enumerated().map { k, q in
        let a = p[max(k - 1, 0)], b = p[min(k + 1, p.count - 1)]
        let dx = b.x - a.x, dy = b.y - a.y, len = max(hypot(dx, dy), 1e-9)
        let n = amp * fbm(seed, cum[k] / wave)
        return CGPoint(x: q.x - dy / len * n, y: q.y + dx / len * n)
    }
}

func morphPoints(_ points: [[Double]], _ keys: [MorphKey], _ frame: Double) -> [[Double]] {
    if frame <= 0 { return points }
    var before = points, begin = 0.0
    for key in keys {
        let end = Double(key.f)
        if frame == end { return key.points }
        if frame < end {
            let t = ease(key.ease, (frame - begin) / (end - begin))
            return zip(before, key.points).map { a, b in
                [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
            }
        }
        before = key.points
        begin = end
    }
    return before
}

func drawPath(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    let alpha = opacityOf(l, frame)
    guard let pr = l.points, pr.count >= 2, pr.allSatisfy({ $0.count >= 2 }) else { fail("path needs points:[[x,y],...] (at least 2)") }
    let draw = min(1, max(0, value(l, "draw", frame, 1))), start = min(1, max(0, value(l, "start", frame, 0)))
    if alpha <= 0 || draw - start <= 0 { return }
    let points = l.morph.map { morphPoints(pr, $0, frame) } ?? pr
    var base = points.map { CGPoint(x: $0[0] * fW, y: fH * (1 - $0[1])) }
    let centre = CGPoint(x: (base.map { $0.x }.min()! + base.map { $0.x }.max()!) / 2, y: (base.map { $0.y }.min()! + base.map { $0.y }.max()!) / 2)
    if l.smooth == true && base.count >= 3 { base = catmullRom(base) }
    var pts = resample(base, max(1.5, 3 * unit))
    pts = wobbled(pts, (l.wobble ?? 0) * unit, (l.wobbleWave ?? 28) * unit, wobbleSeed(l, frame))
    let cum = polyLengths(pts), total = cum.last ?? 0
    let s0 = start * total, s1 = draw * total
    if s1 - s0 < 0.25 { return }
    ctx.translateBy(x: value(l, "x", frame, 0) * unit, y: -value(l, "y", frame, 0) * unit)
    rotateAbout(ctx, rotOf(l, frame), centre)
    let w = (l.width ?? 4) * unit, col = color(l.color, alpha: alpha)
    let mode = l.arrow ?? "", atEnd = mode == "end" || mode == "both", atStart = mode == "start" || mode == "both"
    if !mode.isEmpty && !atEnd && !atStart { fail("unknown arrow: \(mode) (end, start, both)") }
    let hs = (l.arrowSize ?? max(18, (l.width ?? 4) * 4.5)) * unit, open = (l.arrowStyle ?? "filled") == "open"
    let short = (!open ? hs * 0.7 : 0)
    let a0 = s0 + (atStart ? short : 0), a1 = s1 - (atEnd ? short : 0)
    ctx.setStrokeColor(col); ctx.setLineWidth(w); ctx.setLineCap(capOf(l.cap)); ctx.setLineJoin(.round)
    if let d = l.dash, !d.isEmpty { ctx.setLineDash(phase: CGFloat(a0), lengths: d.map { CGFloat($0 * unit) }) }
    if a1 - a0 > 0.25 { strokePoly(ctx, trimmed(pts, cum, a0, a1)) }
    ctx.setLineDash(phase: 0, lengths: [])
    func head(_ tip: CGPoint, _ toward: CGPoint) {
        let dx = tip.x - toward.x, dy = tip.y - toward.y, len = max(hypot(dx, dy), 1e-9), d = CGPoint(x: dx / len, y: dy / len)
        if open {
            for sgn in [-1.0, 1.0] {
                let ang = sgn * 0.5, c = cos(ang), s = sin(ang)
                let bx = -(d.x * c - d.y * s) * hs, by = -(d.x * s + d.y * c) * hs
                ctx.move(to: tip); ctx.addLine(to: CGPoint(x: tip.x + bx, y: tip.y + by)); ctx.strokePath()
            }
        } else {
            let bc = CGPoint(x: tip.x - d.x * hs, y: tip.y - d.y * hs), hw = hs * 0.42
            ctx.move(to: tip); ctx.addLine(to: CGPoint(x: bc.x - d.y * hw, y: bc.y + d.x * hw)); ctx.addLine(to: CGPoint(x: bc.x + d.y * hw, y: bc.y - d.x * hw)); ctx.closePath()
            ctx.setFillColor(col); ctx.fillPath()
        }
    }
    if atEnd { head(pointAt(pts, cum, s1), pointAt(pts, cum, max(s0, s1 - hs * 1.5))) }
    if atStart { head(pointAt(pts, cum, s0), pointAt(pts, cum, min(s1, s0 + hs * 1.5))) }
}

func drawEllipse(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    let alpha = opacityOf(l, frame), draw = min(1, max(0, value(l, "draw", frame, 1)))
    let r = layerRect(l, frame)
    if alpha <= 0 { return }
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: r.midX, y: r.midY))
    if let f = l.fill { ctx.setFillColor(color(f, alpha: alpha)); ctx.fillEllipse(in: r) }
    guard let st = l.stroke, draw > 0 else { return }
    let over = max(0, l.overshoot ?? 0), drift = l.drift ?? (over > 0 ? 0.06 : 0)
    let turns = (1 + over) * draw, sweep = turns * 2 * .pi, full = (1 + over) * 2 * .pi
    let a0 = Double.pi / 2 - (l.startAngle ?? 0) * .pi / 180, dir = (l.cw ?? true) ? -1.0 : 1.0
    let n = max(8, Int((turns * 180).rounded(.up))), rx = Double(r.width) / 2, ry = Double(r.height) / 2
    var pts: [CGPoint] = []
    for k in 0...n {
        let u = sweep * Double(k) / Double(n), rs = 1 + drift * (u / full), th = a0 + dir * u
        pts.append(CGPoint(x: Double(r.midX) + rx * rs * cos(th), y: Double(r.midY) + ry * rs * sin(th)))
    }
    pts = wobbled(pts, (l.wobble ?? 0) * unit, (l.wobbleWave ?? 28) * unit, wobbleSeed(l, frame))
    ctx.setStrokeColor(color(st, alpha: alpha)); ctx.setLineWidth((l.width ?? 4) * unit); ctx.setLineCap(capOf(l.cap)); ctx.setLineJoin(.round)
    strokePoly(ctx, pts)
}

// ---- photo ----
func drawCaption(_ text: String, _ l: Layer, _ ctx: CGContext, strip: CGRect, maxWidth: Double) {
    var size = (l.captionSize ?? 28) * unit
    func make(_ s: Double) -> (CTLine, Double, Double, Double) {
        let font = CTFontCreateWithName((l.captionFont ?? "Helvetica Neue") as CFString, s, nil)
        let line = CTLineCreateWithAttributedString(NSAttributedString(string: text, attributes: [
            NSAttributedString.Key(kCTFontAttributeName as String): font,
            NSAttributedString.Key(kCTForegroundColorAttributeName as String): color(l.captionColor ?? "#222222")]))
        var a: CGFloat = 0, d: CGFloat = 0, g: CGFloat = 0
        let w = Double(CTLineGetTypographicBounds(line, &a, &d, &g))
        return (line, w, Double(a), Double(d))
    }
    var m = make(size)
    if m.1 > maxWidth { size *= maxWidth / m.1 * 0.998; m = make(size) }
    var x = strip.midX - m.1 / 2
    switch l.captionAlign ?? "center" { case "left": x = strip.minX; case "right": x = strip.maxX - m.1; default: break }
    ctx.textPosition = CGPoint(x: x, y: strip.midY - (m.2 - m.3) / 2); CTLineDraw(m.0, ctx)
}
// Moving footage in a photo slot: one decoded frame per render frame, never cached (a clip is many images).
var footageFrame: [String: (Int, CGImage)] = [:]
func footageImage(_ l: Layer) -> CGImage? {
    guard let pat = l.frames, let n = l.frameCount, n > 0 else { return nil }
    let idx = min(max(baseFrame - (l.frameStart ?? 0), 0), n - 1) + 1
    if let (k, img) = footageFrame[pat], k == idx { return img }
    let url = assetURL(String(format: pat, idx))
    guard let img = decodeOriented(url) else { fail("cannot read footage frame: \(url.path)") }
    footageFrame[pat] = (idx, img)
    return img
}
func drawPhoto(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    guard let name = l.image else { fail("photo layer needs image") }
    guard let r = l.rect, r.count == 4 else { fail("photo needs rect:[x,y,w,h]") }
    let alpha = opacityOf(l, frame); if alpha <= 0 { return }
    let img = footageImage(l) ?? loadImage(name)
    let card = CGRect(x: r[0] * fW, y: fH * (1 - r[1] - r[3]), width: r[2] * fW, height: r[3] * fH)
    let bw = (l.border ?? 0) * unit
    let bottom = (l.borderBottom ?? ((l.border ?? 0) + (l.caption != nil ? (l.captionSize ?? 28) * 1.9 : 0))) * unit
    let win = CGRect(x: card.minX + bw, y: card.minY + bottom, width: max(1, card.width - 2 * bw), height: max(1, card.height - bw - bottom))
    let c = CGPoint(x: card.midX, y: card.midY), cs = value(l, "cardScale", frame, 1)
    ctx.translateBy(x: value(l, "cardX", frame, 0) * unit, y: -value(l, "cardY", frame, 0) * unit)
    rotateAbout(ctx, rotOf(l, frame), c)
    if cs != 1 { ctx.translateBy(x: c.x, y: c.y); ctx.scaleBy(x: cs, y: cs); ctx.translateBy(x: -c.x, y: -c.y) }
    ctx.setAlpha(alpha); ctx.beginTransparencyLayer(auxiliaryInfo: nil)
    ctx.saveGState()
    if let sh = l.shadow {
        let o = sh.offset ?? [0, 8]
        ctx.setShadow(offset: CGSize(width: (o.count > 0 ? o[0] : 0) * unit, height: -(o.count > 1 ? o[1] : 8) * unit), blur: (sh.blur ?? 24) * unit, color: color(sh.color ?? "#000000", alpha: sh.opacity ?? 0.35))
    }
    ctx.setFillColor(color(l.borderColor ?? "#FFFFFF")); ctx.fill(card)
    ctx.restoreGState()
    // image inside the window: cover or contain, the focus point kept in view, then the inner push / drift
    let fx = (l.focus?.count ?? 0) > 1 ? l.focus![0] : 0.5, fy = (l.focus?.count ?? 0) > 1 ? l.focus![1] : 0.5
    let contain = (l.fit ?? "cover") == "contain"
    if !contain && (l.fit ?? "cover") != "cover" { fail("unknown fit: \(l.fit!) (cover, contain)") }
    let sx = win.width / CGFloat(img.width), sy = win.height / CGFloat(img.height)
    let s = (contain ? min(sx, sy) : max(sx, sy)) * value(l, "scale", frame, 1)
    let iw = CGFloat(img.width) * s, ih = CGFloat(img.height) * s
    let top = win.maxY - (win.height - ih) * CGFloat(fy)
    ctx.saveGState(); ctx.clip(to: win); ctx.interpolationQuality = .high
    ctx.draw(img, in: CGRect(x: win.minX + (win.width - iw) * CGFloat(fx) + value(l, "x", frame, 0) * unit, y: top - ih - value(l, "y", frame, 0) * unit, width: iw, height: ih))
    ctx.restoreGState()
    if let cap = l.caption, bottom > bw {
        drawCaption(cap, l, ctx, strip: CGRect(x: win.minX, y: card.minY, width: win.width, height: win.minY - card.minY), maxWidth: win.width)
    }
    ctx.endTransparencyLayer()
}

// ---- textures ----
var texCache: [String: CGImage] = [:]
func paperImage(_ l: Layer) -> CGImage {
    let seed = UInt64(abs(l.seed ?? 1)), amount = l.amount ?? 0.5
    let key = "paper|\(W)|\(H)|\(seed)|\(l.color ?? "")|\(amount)"
    if let i = texCache[key] { return i }
    let ctx = makeContext(W, H)
    ctx.setFillColor(color(l.color ?? "#EFE6D2")); ctx.fill(CGRect(x: 0, y: 0, width: W, height: H))
    var rng = RNG(seed)
    func blotches(_ cell: Double, _ strength: Double) {         // low-frequency mottling: smooth random light and dark
        let gw = max(2, Int((fW / cell).rounded(.up))), gh = max(2, Int((fH / cell).rounded(.up)))
        var buf = [UInt8](repeating: 0, count: gw * gh * 4)
        for p in 0..<(gw * gh) {
            let n = rng.unit() * 2 - 1, a = abs(n) * strength, v = n > 0 ? a : 0
            buf[p * 4] = UInt8(255 * v); buf[p * 4 + 1] = UInt8(255 * v); buf[p * 4 + 2] = UInt8(255 * v); buf[p * 4 + 3] = UInt8(255 * a)
        }
        ctx.saveGState(); ctx.interpolationQuality = .high
        ctx.draw(imageFromBGRA(buf, gw, gh), in: CGRect(x: 0, y: 0, width: W, height: H)); ctx.restoreGState()
    }
    blotches(110 * unit, amount * 0.22); blotches(34 * unit, amount * 0.10)
    // fibres: short curved hairs, light and dark
    ctx.saveGState(); ctx.setLineCap(.round)
    for _ in 0..<max(40, Int(fW * fH / 2600)) {
        let x = rng.unit() * fW, y = rng.unit() * fH, ang = rng.unit() * 2 * .pi, len = (6 + rng.unit() * 26) * unit, bend = (rng.unit() - 0.5) * len * 0.6
        let light = rng.unit() > 0.5
        ctx.setStrokeColor(light ? CGColor(srgbRed: 1, green: 1, blue: 1, alpha: amount * 0.30) : CGColor(srgbRed: 0.25, green: 0.18, blue: 0.1, alpha: amount * 0.20))
        ctx.setLineWidth(max(0.4, (0.4 + rng.unit() * 0.7) * unit))
        let e = CGPoint(x: x + cos(ang) * len, y: y + sin(ang) * len)
        ctx.move(to: CGPoint(x: x, y: y)); ctx.addQuadCurve(to: e, control: CGPoint(x: (x + e.x) / 2 - sin(ang) * bend, y: (y + e.y) / 2 + cos(ang) * bend)); ctx.strokePath()
    }
    ctx.restoreGState()
    // fine grain at full resolution
    var fine = [UInt8](repeating: 0, count: W * H * 4)
    for p in 0..<(W * H) {
        let n = rng.unit() * 2 - 1, a = abs(n) * amount * 0.14, v = n > 0 ? a : 0
        fine[p * 4] = UInt8(255 * v); fine[p * 4 + 1] = UInt8(255 * v); fine[p * 4 + 2] = UInt8(255 * v); fine[p * 4 + 3] = UInt8(255 * a)
    }
    ctx.draw(imageFromBGRA(fine, W, H), in: CGRect(x: 0, y: 0, width: W, height: H))
    let px = ctx.data!.assumingMemoryBound(to: UInt8.self)      // compositing many faint layers can round alpha to 254: paper is opaque
    for j in 0..<(W * H) { px[j * 4 + 3] = 255 }
    guard let img = ctx.makeImage() else { fail("cannot build paper texture") }
    texCache[key] = img
    return img
}
func grainImage(_ l: Layer) -> CGImage {
    let cell = max(1.0, (l.size ?? 1.5) * unit), gw = max(1, Int((fW / cell).rounded(.up))), gh = max(1, Int((fH / cell).rounded(.up)))
    var rng = RNG(UInt64(abs(l.seed ?? 0)) &* 1_000_003 &+ UInt64(baseFrame) &* 7919 &+ 5)
    let plain = (l.blend ?? "normal") == "normal"
    if plain {      // signed grain: white and black specks whose alpha is the noise
        var buf = [UInt8](repeating: 0, count: gw * gh * 4)
        for p in 0..<(gw * gh) {
            let n = (rng.unit() + rng.unit()) - 1, a = min(1, abs(n) * 1.4), v = n > 0 ? a : 0
            buf[p * 4] = UInt8(255 * v); buf[p * 4 + 1] = UInt8(255 * v); buf[p * 4 + 2] = UInt8(255 * v); buf[p * 4 + 3] = UInt8(255 * a)
        }
        return imageFromBGRA(buf, gw, gh)
    }
    var gray = [UInt8](repeating: 128, count: gw * gh)      // mid-grey noise: neutral under overlay, softLight, multiply, screen
    for p in 0..<(gw * gh) { let n = (rng.unit() + rng.unit()) - 1; gray[p] = UInt8(max(0, min(255, 128 + n * 127))) }
    guard let prov = CGDataProvider(data: Data(gray) as CFData),
          let img = CGImage(width: gw, height: gh, bitsPerComponent: 8, bitsPerPixel: 8, bytesPerRow: gw, space: CGColorSpaceCreateDeviceGray(), bitmapInfo: CGBitmapInfo(rawValue: 0), provider: prov, decode: nil, shouldInterpolate: false, intent: .defaultIntent) else { fail("cannot build grain") }
    return img
}
func drawTexture(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    let alpha = opacityOf(l, frame); if alpha <= 0 { return }
    let full = CGRect(x: 0, y: 0, width: W, height: H)
    switch l.kind ?? "" {
    case "paper":
        ctx.setAlpha(alpha); ctx.draw(paperImage(l), in: full)
    case "grain":
        ctx.setAlpha(alpha * (l.amount ?? 0.35)); ctx.interpolationQuality = .none; ctx.draw(grainImage(l), in: full)
    case "vignette":
        let amount = l.amount ?? 0.5, soft = min(1, max(0.01, l.softness ?? 0.6)), outer = Double(hypot(fW, fH)) / 2 * 0.9
        let stops: [CGFloat] = [0, 0.5, 1], c = rgba(l.color ?? "#000000")
        let comps: [CGFloat] = [c[0], c[1], c[2], 0, c[0], c[1], c[2], amount * 0.25 * alpha, c[0], c[1], c[2], amount * alpha]
        guard let g = CGGradient(colorSpace: sRGB, colorComponents: comps, locations: stops, count: 3) else { fail("cannot build vignette") }
        ctx.drawRadialGradient(g, startCenter: CGPoint(x: fW / 2, y: fH / 2), startRadius: outer * (1 - soft) * 0.9, endCenter: CGPoint(x: fW / 2, y: fH / 2), endRadius: outer, options: [.drawsAfterEndLocation])
    case "image":
        guard let name = l.image else { fail("texture kind image needs image") }
        let img = loadImage(name); ctx.setAlpha(alpha); ctx.interpolationQuality = .high
        if (l.mode ?? "tile") == "stretch" { ctx.draw(img, in: full) }
        else { let ts = (l.tileScale ?? 1) * unit; ctx.draw(img, in: CGRect(x: 0, y: 0, width: Double(img.width) * ts, height: Double(img.height) * ts), byTiling: true) }
    default: fail("texture needs kind: paper, grain, vignette or image")
    }
}

// ---- geo (maps) ----
// view: [centre longitude, centre latitude, zoom]; zoom = frame heights per 100 degrees of latitude (1 = 100 degrees
// fill the frame height). Animate "cx", "cy", "zoom" to move the camera, "draw" (0..1) to trace the route,
// "opacity" for the whole layer. Projection: equirectangular scaled by cos(latitude of the view centre),
// so a regional view keeps its shapes; "ortho" is a globe centred on cx/cy (far hemisphere culled, zoom scales the radius,
// 1 = 90% of the frame height). Routes are arcs between consecutive [lon, lat] points ("curve" lifts them,
// 0 = straight; great circles on a globe); the route is drawn by its projected length, so constant speed on screen.
// markers appear when the route reaches them (or at their own frame "f"): a dot, a ring that settles, a label.
var geoCache: [String: [[[CGPoint]]]] = [:]     // file -> features -> rings -> lon/lat points
var geoNames: [String: [String]] = [:]
func loadGeo(_ name: String) -> [[[CGPoint]]] {
    if let g = geoCache[name] { return g }
    let url = assetURL(name)
    guard let data = try? Data(contentsOf: url), let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let feats = root["features"] as? [[String: Any]] else { fail("cannot read geojson: \(url.path)") }
    var out: [[[CGPoint]]] = [], names: [String] = []
    func ring(_ a: Any) -> [CGPoint] { (a as? [[Double]] ?? []).map { CGPoint(x: $0[0], y: $0[1]) } }
    for f in feats {
        let g = f["geometry"] as? [String: Any] ?? [:], props = f["properties"] as? [String: Any] ?? [:]
        var rings: [[CGPoint]] = []
        if g["type"] as? String == "Polygon" { for r in g["coordinates"] as? [Any] ?? [] { rings.append(ring(r)) } }
        if g["type"] as? String == "MultiPolygon" { for p in g["coordinates"] as? [Any] ?? [] { for r in p as? [Any] ?? [] { rings.append(ring(r)) } } }
        out.append(rings)
        names.append(((props["ADMIN"] ?? props["NAME"] ?? props["name"] ?? props["admin"]) as? String) ?? "")
    }
    geoCache[name] = out; geoNames[name] = names
    return out
}
struct GeoView {
    let ortho: Bool; let cx: Double, cy: Double, zoom: Double, ppd: Double, k: Double, R: Double
    let sinc: Double, cosc: Double
    init(_ l: Layer, _ frame: Double) {
        let v = l.view ?? [0, 0, 1]
        ortho = (l.projection ?? "equirect") == "ortho"
        cx = value(l, "cx", frame, v[0]); cy = value(l, "cy", frame, v[1]); zoom = value(l, "zoom", frame, v.count > 2 ? v[2] : 1)
        ppd = fH * zoom / 100.0; k = cos(cy * .pi / 180); R = fH * 0.45 * zoom
        sinc = sin(cy * .pi / 180); cosc = cos(cy * .pi / 180)
    }
    // equirectangular: points in CG coordinates (y up); the long way round the antimeridian is never taken
    func pt(_ lon: Double, _ lat: Double) -> CGPoint {
        var dl = lon - cx; if dl > 180 { dl -= 360 } else if dl < -180 { dl += 360 }
        return CGPoint(x: fW / 2 + dl * k * ppd, y: fH / 2 + (lat - cy) * ppd)
    }
    // orthographic: unit-sphere vector in screen space (x right, y up, z towards the viewer)
    func vec(_ lon: Double, _ lat: Double) -> (x: Double, y: Double, z: Double) {
        let la = lat * .pi / 180, dl = (lon - cx) * .pi / 180
        return (cos(la) * sin(dl), cosc * sin(la) - sinc * cos(la) * cos(dl), sinc * sin(la) + cosc * cos(la) * cos(dl))
    }
    func scr(_ v: (x: Double, y: Double, z: Double)) -> CGPoint { CGPoint(x: fW / 2 + R * v.x, y: fH / 2 + R * v.y) }
    func limb(_ v: (x: Double, y: Double, z: Double)) -> CGPoint {
        let n = hypot(v.x, v.y); return n < 1e-9 ? CGPoint(x: fW / 2 + R, y: fH / 2) : CGPoint(x: fW / 2 + R * v.x / n, y: fH / 2 + R * v.y / n)
    }
    func project(_ lon: Double, _ lat: Double) -> (CGPoint, Bool) {
        if !ortho { return (pt(lon, lat), true) }
        let v = vec(lon, lat); return (scr(v), v.z >= 0)
    }
}
func crossing(_ a: (x: Double, y: Double, z: Double), _ b: (x: Double, y: Double, z: Double)) -> (x: Double, y: Double, z: Double) {
    let t = a.z / (a.z - b.z)
    return (a.x + (b.x - a.x) * t, a.y + (b.y - a.y) * t, 0)
}
// A ring on the globe: fill points (far vertices pushed to the limb) and the visible runs (for strokes).
func orthoRing(_ ring: [CGPoint], _ v: GeoView) -> (fill: [CGPoint], runs: [[CGPoint]], closed: Bool) {
    let vs = ring.map { v.vec(Double($0.x), Double($0.y)) }
    guard let h = vs.firstIndex(where: { $0.z < 0 }) else { let p = vs.map { v.scr($0) }; return (p, [p], true) }
    if !vs.contains(where: { $0.z >= 0 }) { return ([], [], false) }      // wholly on the far side
    let rot = Array(vs[h...] + vs[..<h]), n = rot.count
    var fill: [CGPoint] = [], runs: [[CGPoint]] = [], run: [CGPoint] = []
    for i in 0..<n {
        let a = rot[i], b = rot[(i + 1) % n]
        if a.z >= 0 { let p = v.scr(a); run.append(p); fill.append(p) } else { fill.append(v.limb(a)) }
        if (a.z >= 0) != (b.z >= 0) {
            let c = crossing(a, b), p = v.scr(c); fill.append(p)
            if a.z >= 0 { run.append(p); runs.append(run); run = [] } else { run = [p] }
        }
    }
    if !run.isEmpty && run.count > 1 { runs.append(run) }
    return (fill, runs.filter { $0.count > 1 }, false)
}
func arcPoints(_ a: CGPoint, _ b: CGPoint, _ curve: Double, _ n: Int = 48) -> [CGPoint] {
    let mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, dx = b.x - a.x, dy = b.y - a.y
    let c = CGPoint(x: mx - dy * curve, y: my + dx * curve)          // control point lifted to the left of travel
    return (0...n).map { i in let t = CGFloat(i) / CGFloat(n)
        return CGPoint(x: (1 - t) * (1 - t) * a.x + 2 * (1 - t) * t * c.x + t * t * b.x,
                       y: (1 - t) * (1 - t) * a.y + 2 * (1 - t) * t * c.y + t * t * b.y) }
}
func greatCircle(_ a: [Double], _ b: [Double], _ v: GeoView, _ n: Int = 64) -> [(CGPoint, Bool)] {
    func unitVec(_ p: [Double]) -> (Double, Double, Double) { let la = p[1] * .pi / 180, lo = p[0] * .pi / 180; return (cos(la) * cos(lo), cos(la) * sin(lo), sin(la)) }
    let u = unitVec(a), w = unitVec(b)
    let dot = max(-1, min(1, u.0 * w.0 + u.1 * w.1 + u.2 * w.2)), om = acos(dot), so = max(sin(om), 1e-9)
    return (0...n).map { i in
        let t = Double(i) / Double(n), s1 = om < 1e-9 ? 1 - t : sin((1 - t) * om) / so, s2 = om < 1e-9 ? t : sin(t * om) / so
        let x = s1 * u.0 + s2 * w.0, y = s1 * u.1 + s2 * w.1, z = s1 * u.2 + s2 * w.2
        return v.project(atan2(y, x) * 180 / .pi, atan2(z, hypot(x, y)) * 180 / .pi)
    }
}
func routeKey(_ r: Route?, _ k: Int) -> String { r?.drawKey ?? (k == 0 ? "draw" : "draw\(k + 1)") }
struct RouteSpec { let points: [[Double]]; let color: String?; let dash: [Double]?; let curve: Double; let width: Double; let key: String; let kind: String }
func routeSpecs(_ l: Layer) -> [RouteSpec] {
    var out: [RouteSpec] = []
    if let rs = l.routes {
        for (k, r) in rs.enumerated() {
            let kind = r.kind ?? "actual"
            if kind != "actual" && kind != "symbolic" { fail("route kind must be actual or symbolic, got \(kind)") }
            out.append(RouteSpec(points: r.points, color: r.color, dash: r.dash ?? (kind == "symbolic" ? [10, 8] : l.dash), curve: r.curve ?? l.curve ?? 0.18, width: r.width ?? l.width ?? 3, key: routeKey(r, k), kind: kind))
        }
    } else if let r = l.route, r.count > 1 {
        out.append(RouteSpec(points: r, color: nil, dash: l.dash, curve: l.curve ?? 0.18, width: l.width ?? 3, key: "draw", kind: "actual"))
    }
    return out
}
func drawRoute(_ rs: RouteSpec, _ l: Layer, _ v: GeoView, _ ctx: CGContext, _ frame: Double, override: CGColor? = nil) {
    guard rs.points.count > 1 else { return }
    var segs: [[(CGPoint, Bool)]] = [], lengths: [Double] = []
    for i in 1..<rs.points.count {
        let a = rs.points[i - 1], b = rs.points[i]
        let pts: [(CGPoint, Bool)] = v.ortho ? greatCircle(a, b, v) : arcPoints(v.pt(a[0], a[1]), v.pt(b[0], b[1]), rs.curve).map { ($0, true) }
        segs.append(pts)
        var len = 0.0
        for j in 1..<pts.count where pts[j].1 && pts[j - 1].1 { len += Double(hypot(pts[j].0.x - pts[j - 1].0.x, pts[j].0.y - pts[j - 1].0.y)) }
        lengths.append(len)
    }
    let total = max(lengths.reduce(0, +), 1), want = value(l, rs.key, frame, 1) * total
    let col = override ?? color(rs.color ?? l.routeColor ?? l.color)
    ctx.setStrokeColor(col); ctx.setLineWidth(rs.width * unit); ctx.setLineCap(.round)
    if let d = rs.dash { ctx.setLineDash(phase: 0, lengths: d.map { CGFloat($0 * unit) }) }
    var done = 0.0, head: CGPoint? = nil
    for pts in segs {
        if done >= want { break }
        var pen = false
        for j in 1..<pts.count {
            if !(pts[j].1 && pts[j - 1].1) { pen = false; continue }
            let a = pts[j - 1].0, b = pts[j].0
            let step = Double(hypot(b.x - a.x, b.y - a.y))
            if !pen { ctx.move(to: a); pen = true }
            if done + step >= want {
                let t = (want - done) / max(step, 1e-6)
                head = CGPoint(x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t)
                ctx.addLine(to: head!); done = want; break
            }
            ctx.addLine(to: b); done += step
        }
        ctx.strokePath()
    }
    ctx.setLineDash(phase: 0, lengths: [])
    if let h = head {   // the travelling head: a small solid dot
        ctx.setFillColor(col); ctx.fillEllipse(in: CGRect(x: h.x - 4 * unit, y: h.y - 4 * unit, width: 8 * unit, height: 8 * unit))
    }
}
func drawGraticule(_ g: Graticule, _ v: GeoView, _ ctx: CGContext) {
    let step = max(1, g.step ?? 15)
    ctx.setStrokeColor(color(g.color ?? "#FFFFFF33")); ctx.setLineWidth((g.width ?? 1) * unit); ctx.setLineCap(.butt)
    func run(_ lonlat: [(Double, Double)]) {
        var cur: [CGPoint] = []
        for (lo, la) in lonlat {
            let (p, vis) = v.project(lo, la)
            if vis { cur.append(p) } else { strokePoly(ctx, cur); cur = [] }
        }
        strokePoly(ctx, cur)
    }
    var lon = -180.0
    while lon <= 180 {
        if v.ortho { run(stride(from: -90.0, through: 90.0, by: 3.0).map { (lon, $0) }) }
        else {
            var dl = lon - v.cx; while dl > 180 { dl -= 360 }; while dl < -180 { dl += 360 }
            let x = fW / 2 + dl * v.k * v.ppd
            if x > -2 && x < fW + 2 { ctx.move(to: CGPoint(x: x, y: fH / 2 + (-90 - v.cy) * v.ppd)); ctx.addLine(to: CGPoint(x: x, y: fH / 2 + (90 - v.cy) * v.ppd)); ctx.strokePath() }
        }
        lon += step
    }
    var lat = -90.0 + step
    while lat < 90 {
        if v.ortho { run(stride(from: -180.0, through: 180.0, by: 3.0).map { ($0, lat) }) }
        else {
            let y = fH / 2 + (lat - v.cy) * v.ppd
            if y > -2 && y < fH + 2 { ctx.move(to: CGPoint(x: fW / 2 + (-180) * v.k * v.ppd + (fW / 2 - fW / 2), y: y)); ctx.addLine(to: CGPoint(x: fW / 2 + 180 * v.k * v.ppd, y: y)); ctx.strokePath() }
        }
        lat += step
    }
}
func drawText1(_ txt: String, _ fontName: String?, _ size: Double, _ tracking: Double, _ col: CGColor, centre: CGPoint, _ ctx: CGContext) {
    let font = CTFontCreateWithName((fontName ?? "Helvetica Neue") as CFString, size, nil)
    let line = CTLineCreateWithAttributedString(NSAttributedString(string: txt, attributes: [
        NSAttributedString.Key(kCTFontAttributeName as String): font, NSAttributedString.Key(kCTKernAttributeName as String): tracking,
        NSAttributedString.Key(kCTForegroundColorAttributeName as String): col]))
    var a: CGFloat = 0, d: CGFloat = 0, g: CGFloat = 0
    let w = Double(CTLineGetTypographicBounds(line, &a, &d, &g)) - tracking
    ctx.textPosition = CGPoint(x: centre.x - w / 2, y: centre.y - Double(a - d) / 2); CTLineDraw(line, ctx)
}

// ---- large rasters: decoded once, a half-size pyramid built on demand, only the visible crop drawn per frame ----
var rasterRaw: [String: [CGImage]] = [:], rasterAdj: [String: [Int: CGImage]] = [:]
func adjustKey(_ a: RasterAdjust?) -> String { a.map { "\($0.saturation ?? 1)|\($0.brightness ?? 0)|\($0.contrast ?? 1)|\($0.tint ?? "")" } ?? "" }
func adjustImage(_ img: CGImage, _ a: RasterAdjust) -> CGImage {     // saturation, brightness, contrast about mid-grey, then a multiplying tint (assumes an opaque raster)
    let ctx = makeContext(img.width, img.height)
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: img.width, height: img.height))
    let sat = a.saturation ?? 1, br = a.brightness ?? 0, con = a.contrast ?? 1, t = a.tint.map { rgba($0) } ?? [1, 1, 1, 1]
    var m = [Float](repeating: 0, count: 9)
    let lum: [Double] = [0.2126, 0.7152, 0.0722]
    for o in 0..<3 { for i in 0..<3 { m[o * 3 + i] = Float(t[o] * con * (lum[i] * (1 - sat) + (o == i ? sat : 0))) } }
    let bias = (0..<3).map { Float(t[$0] * (0.5 - 0.5 * con + br) * 255) }
    let px = ctx.data!.assumingMemoryBound(to: UInt8.self), w = img.width, h = img.height
    DispatchQueue.concurrentPerform(iterations: h) { y in
        let row = px + y * w * 4
        for x in 0..<w {
            let q = row + x * 4, bl = Float(q[0]), g = Float(q[1]), r = Float(q[2])
            let o0 = m[0] * r + m[1] * g + m[2] * bl + bias[0], o1 = m[3] * r + m[4] * g + m[5] * bl + bias[1], o2 = m[6] * r + m[7] * g + m[8] * bl + bias[2]
            q[2] = UInt8(max(0, min(255, o0.rounded()))); q[1] = UInt8(max(0, min(255, o1.rounded()))); q[0] = UInt8(max(0, min(255, o2.rounded())))
        }
    }
    return ctx.makeImage()!
}
func rasterLevel(_ name: String, _ img: CGImage, _ adj: RasterAdjust?, _ k: Int) -> CGImage {
    var raw = rasterRaw[name] ?? [img]
    while raw.count <= k {
        let p = raw[raw.count - 1], c = makeContext(max(1, p.width / 2), max(1, p.height / 2))
        c.interpolationQuality = .high; c.draw(p, in: CGRect(x: 0, y: 0, width: c.width, height: c.height))
        raw.append(c.makeImage()!)
    }
    rasterRaw[name] = raw
    guard let a = adj else { return raw[k] }
    let key = name + "|" + adjustKey(a)
    if let c = rasterAdj[key]?[k] { return c }
    let out = adjustImage(raw[k], a)
    rasterAdj[key, default: [:]][k] = out
    return out
}
func drawRaster(_ name: String, _ img: CGImage, _ adj: RasterAdjust?, _ rr: CGRect, _ ctx: CGContext, _ alpha: Double) {
    // under a camera or layer roll the frame's corners come from outside the upright frame: cover its circumscribed square
    let m = ctx.ctm, rolled = abs(m.b) > 1e-9 || abs(m.c) > 1e-9, d = hypot(fW, fH)
    let need = rolled ? CGRect(x: (fW - d) / 2 - 2, y: (fH - d) / 2 - 2, width: d + 4, height: d + 4) : CGRect(x: -2, y: -2, width: fW + 4, height: fH + 4)
    let vis = rr.intersection(need)
    if vis.isNull || vis.width < 0.5 || vis.height < 0.5 { return }
    let ratio = rr.width / Double(img.width)
    var k = 0; while k < 10 && ratio * Double(1 << (k + 1)) <= 1.0 && img.width >> (k + 1) >= 16 { k += 1 }
    let lv = rasterLevel(name, img, adj, k), lw = Double(lv.width), lh = Double(lv.height)
    // visible part of the raster in level pixels (top-left origin), rounded outwards; the destination follows the rounding
    let cx0 = floor((vis.minX - rr.minX) / rr.width * lw), cx1 = ceil((vis.maxX - rr.minX) / rr.width * lw)
    let cy0 = floor((rr.maxY - vis.maxY) / rr.height * lh), cy1 = ceil((rr.maxY - vis.minY) / rr.height * lh)
    let crop = CGRect(x: max(0, cx0), y: max(0, cy0), width: min(lw, cx1) - max(0, cx0), height: min(lh, cy1) - max(0, cy0))
    guard crop.width > 0, crop.height > 0, let part = lv.cropping(to: crop) else { return }
    let dest = CGRect(x: rr.minX + crop.minX / lw * rr.width, y: rr.maxY - crop.maxY / lh * rr.height, width: crop.width / lw * rr.width, height: crop.height / lh * rr.height)
    ctx.saveGState(); ctx.clip(to: rr); ctx.setAlpha(CGFloat(alpha)); ctx.interpolationQuality = .high
    ctx.draw(part, in: dest); ctx.restoreGState()
}
func drawGeo(_ l: Layer, _ ctx: CGContext, _ frame: Double) {
    let alpha = opacityOf(l, frame); if alpha <= 0.001 { return }
    let v = GeoView(l, frame)
    rotateAbout(ctx, rotOf(l, frame), CGPoint(x: fW / 2, y: fH / 2))
    ctx.saveGState(); ctx.setAlpha(alpha)
    if v.ortho, let sp = l.sphere {
        let r = CGRect(x: fW / 2 - v.R, y: fH / 2 - v.R, width: 2 * v.R, height: 2 * v.R)
        if let f = sp.fill { ctx.setFillColor(color(f)); ctx.fillEllipse(in: r) }
        if let s = sp.stroke { ctx.setStrokeColor(color(s)); ctx.setLineWidth((sp.width ?? 1.5) * unit); ctx.strokeEllipse(in: r) }
    }
    if let ra = l.raster {
        let b = ra.bounds, img = loadImage(ra.image)
        if v.ortho { warn("raster is equirect only; ignored under ortho", once: "rasterOrtho") }
        else {
            var dl = (b[0] + b[2]) / 2 - v.cx; while dl > 180 { dl -= 360 }; while dl < -180 { dl += 360 }
            let hw = (b[2] - b[0]) / 2, x0 = fW / 2 + (dl - hw) * v.k * v.ppd, x1 = fW / 2 + (dl + hw) * v.k * v.ppd
            let yN = fH / 2 + (b[3] - v.cy) * v.ppd, yS = fH / 2 + (b[1] - v.cy) * v.ppd
            let rr = CGRect(x: x0, y: yS, width: x1 - x0, height: yN - yS)
            let ro = min(1, max(0, value(l, "rasterOpacity", frame, ra.opacity ?? 1)))
            if ro > 0.001 { drawRaster(ra.image, img, l.rasterAdjust, rr, ctx, alpha * ro) }
        }
    }
    if let g = l.graticule, g.over != true { drawGraticule(g, v, ctx) }
    var doubles: [(CGPath, CGPath)] = []      // highlighted regions (fill, outline) for the companion line
    if let gj = l.geojson {
        let feats = loadGeo(gj), names = geoNames[gj] ?? [], hi = Set(l.highlight ?? [])
        let hiT = value(l, "hi", frame, 1), bd = l.animate?["borderDraw"] != nil ? min(1, max(0, value(l, "borderDraw", frame, 1))) : nil
        let hiAll = CGMutablePath(), twoPass = l.highlightGlow != nil
        for pass in 0..<(twoPass ? 2 : 1) {
          if pass == 1, let g = l.highlightGlow {      // the glow sits over the basemap and under the highlighted countries
            glowPass(ctx, g) { c in c.addPath(hiAll); c.setFillColor(color(g.color ?? l.highlightColor ?? l.fill)); c.fillPath()
                c.addPath(hiAll); c.setStrokeColor(color(g.color ?? l.highlightColor ?? l.fill)); c.setLineWidth(3 * unit); c.strokePath() }
          }
          for (i, rings) in feats.enumerated() {
            let path = CGMutablePath(), strokePath = CGMutablePath()
            var outlines: [[CGPoint]] = []
            for r in rings where r.count > 2 {
                if v.ortho {
                    let o = orthoRing(r, v)
                    if o.fill.count > 2 { path.addLines(between: o.fill); path.closeSubpath() }
                    for run in o.runs { strokePath.addLines(between: run); if o.closed { strokePath.closeSubpath() }; outlines.append(o.closed ? run + [run[0]] : run) }
                    continue
                }
                // skip rings that wrap round the antimeridian in this view (long jumps)
                let pts = r.map { v.pt($0.x, $0.y) }
                var ok = true
                for j in 1..<pts.count where abs(pts[j].x - pts[j - 1].x) > fW * 0.8 { ok = false; break }
                if !ok { continue }
                path.addLines(between: pts); path.closeSubpath(); strokePath.addLines(between: pts); strokePath.closeSubpath(); outlines.append(pts + [pts[0]])
            }
            let isHi = hi.contains(names[i])
            if isHi && twoPass { hiAll.addPath(path) }
            if isHi && l.highlightDouble != nil && (pass == 1 || !twoPass) { doubles.append((path, strokePath)) }
            if twoPass && (pass == 0) == isHi { continue }
            ctx.addPath(path); ctx.setFillColor(isHi ? lerpColor(l.fill, l.highlightColor ?? l.fill, hiT) : color(l.fill)); ctx.fillPath()
            if let st = l.stroke { ctx.addPath(strokePath); ctx.setStrokeColor(color(st)); ctx.setLineWidth(0.8 * unit); ctx.strokePath() }
            if isHi, let t = bd, t > 0 {      // trace the highlighted outline on, ring by ring, by length
                let total = outlines.map { polyLengths($0).last ?? 0 }.reduce(0, +), want = total * t
                ctx.setStrokeColor(color(l.highlightStroke ?? l.highlightColor ?? l.stroke)); ctx.setLineWidth((l.highlightWidth ?? 2.5) * unit); ctx.setLineJoin(.round); ctx.setLineCap(.round)
                var done = 0.0
                for o in outlines where done < want {
                    let cum = polyLengths(o), len = cum.last ?? 0
                    strokePoly(ctx, len <= want - done ? o : trimmed(o, cum, 0, want - done)); done += len
                }
            }
          }
        }
    }
    if let dbl = l.highlightDouble, !doubles.isEmpty { drawDoubleStroke(dbl, l, doubles, ctx, frame) }
    if let g = l.graticule, g.over == true { drawGraticule(g, v, ctx) }
    for rs in routeSpecs(l) {
        if let g = l.routeGlow { glowPass(ctx, g) { drawRoute(rs, l, v, $0, frame, override: color(g.color ?? rs.color ?? l.routeColor ?? l.color)) } }
        drawRoute(rs, l, v, ctx, frame)
    }
    if let ms = l.markers {
        let font = CTFontCreateWithName((l.labelFont ?? "Helvetica Neue") as CFString, (l.labelSize ?? 26) * unit, nil)
        let subFont = CTFontCreateWithName((l.labelFont ?? "Helvetica Neue") as CFString, (l.labelSize ?? 26) * 0.62 * unit, nil)
        for m in ms {
            let start = m.f ?? 0
            if frame < start { continue }
            let t = min(1, (frame - start) / 12), e = ease("outCubic", t)
            let (p, vis) = v.project(m.at[0], m.at[1]); if !vis { continue }
            ctx.setFillColor(color(l.routeColor ?? l.color, alpha: e)); let r = 6 * unit
            ctx.fillEllipse(in: CGRect(x: p.x - r, y: p.y - r, width: 2 * r, height: 2 * r))
            let ring = (6 + 22 * (1 - e)) * unit   // a ring that settles onto the dot
            ctx.setStrokeColor(color(l.routeColor ?? l.color, alpha: 0.7 * e)); ctx.setLineWidth(1.5 * unit)
            ctx.strokeEllipse(in: CGRect(x: p.x - ring - 4 * unit, y: p.y - ring - 4 * unit, width: 2 * (ring + 4 * unit), height: 2 * (ring + 4 * unit)))
            let right = (m.align ?? "right") == "right"
            for (k, (txt, f)) in [(m.label, font), (m.sub, subFont)].enumerated() {
                guard let txt = txt else { continue }
                let attr = NSAttributedString(string: txt, attributes: [NSAttributedString.Key(kCTFontAttributeName as String): f,
                    NSAttributedString.Key(kCTKernAttributeName as String): 2.0 * unit,
                    NSAttributedString.Key(kCTForegroundColorAttributeName as String): color(l.color, alpha: e)])
                let line = CTLineCreateWithAttributedString(attr)
                let w = CTLineGetTypographicBounds(line, nil, nil, nil)
                let dy = k == 0 ? 2 * unit : -((l.labelSize ?? 26) * 0.95) * unit
                ctx.saveGState()   // a soft ink halo keeps labels legible over light silhouettes
                uprightAbout(ctx, l, frame, p)
                ctx.textPosition = CGPoint(x: right ? p.x + 18 * unit + (1 - e) * 10 * unit : p.x - 18 * unit - w - (1 - e) * 10 * unit, y: p.y + dy)
                ctx.setShadow(offset: .zero, blur: 8 * unit, color: color(spec.background ?? "#000000", alpha: 0.95))
                CTLineDraw(line, ctx)
                ctx.restoreGState()
            }
        }
    }
    for a in l.areaLabels ?? [] {       // letter-spaced region names that fade in, tracking settling, and drift into place
        let t = min(1, max(0, (frame - (a.f ?? 0)) / max(1, a.dur ?? 24))); if t <= 0 { continue }
        let (p, vis) = v.project(a.at[0], a.at[1]); if !vis { continue }
        let e = ease("outCubic", t), tr = (a.tracking ?? 14) * unit * (1 + 0.35 * (1 - e))
        // optional exit: `out` is the frame it starts to fade, `outDur` the frames it takes (default 15)
        let fo = a.out.map { 1 - min(1, max(0, (frame - $0) / max(1, a.outDur ?? 15))) } ?? 1; if fo <= 0 { continue }
        ctx.saveGState(); uprightAbout(ctx, l, frame, p)
        drawText1(a.text, a.font ?? l.labelFont, (a.size ?? 30) * unit, tr, color(a.color ?? l.color, alpha: e * fo), centre: CGPoint(x: p.x, y: p.y + 10 * unit * (1 - e)), ctx)
        ctx.restoreGState()
    }
    ctx.restoreGState()
    // CTLineDraw moves the text position, which is not part of the graphics state: reset it so later text
    // layers (titles) are not offset by the last label drawn (the cause of missing and jumping titles).
    ctx.textPosition = .zero; ctx.textMatrix = .identity
}


// ---- image processing: deterministic CPU blur (vImage box passes), glow, perspective pitch, tilt-shift ----
func copyContext(_ src: CGContext) -> CGContext {
    let out = makeContext(src.width, src.height)
    memcpy(out.data!, src.data!, src.bytesPerRow * src.height)
    return out
}
// Gaussian-like blur: three box passes. radius is the standard deviation in pixels; transparent beyond the edges unless edge is true.
func boxBlur(_ src: CGContext, _ radius: Double, edge: Bool = false) -> CGContext {
    if radius < 0.3 { return copyContext(src) }
    let k = UInt32(max(1, Int(2 * radius + 1)) | 1)
    var a = copyContext(src), b = makeContext(src.width, src.height)
    let zero: [UInt8] = [0, 0, 0, 0]
    for _ in 0..<3 {
        var s = vImage_Buffer(data: a.data, height: vImagePixelCount(a.height), width: vImagePixelCount(a.width), rowBytes: a.bytesPerRow)
        var d = vImage_Buffer(data: b.data, height: vImagePixelCount(b.height), width: vImagePixelCount(b.width), rowBytes: b.bytesPerRow)
        _ = zero.withUnsafeBufferPointer { z in
            vImageBoxConvolve_ARGB8888(&s, &d, nil, 0, 0, k, k, z.baseAddress, vImage_Flags(edge ? kvImageEdgeExtend : kvImageBackgroundColorFill))
        }
        swap(&a, &b)
    }
    return a
}
func silhouette(_ img: CGImage, _ col: CGColor) -> CGContext {      // the image's alpha, filled with one colour
    let c = makeContext(img.width, img.height), r = CGRect(x: 0, y: 0, width: img.width, height: img.height)
    c.draw(img, in: r); c.setBlendMode(.sourceIn); c.setFillColor(col); c.fill(r)
    return c
}
func drawStrengthened(_ ctx: CGContext, _ img: CGImage, _ intensity: Double, _ rect: CGRect) {   // intensity above 1 repeats the draw
    var rem = intensity
    while rem > 0.001 { ctx.setAlpha(CGFloat(min(1, rem))); ctx.draw(img, in: rect); rem -= 1 }
}
func composeEffects(_ l: Layer, _ off: CGContext, _ frame: Double) -> CGContext {
    var cur = off
    let br = value(l, "blur", frame, l.effects?.blur ?? 0) * unit
    if br > 0.3 { cur = boxBlur(cur, br) }
    guard let fx = l.effects, fx.glow != nil || fx.shadow != nil else { return cur }
    let grp = makeContext(W, H), full = CGRect(x: 0, y: 0, width: W, height: H), img = cur.makeImage()!
    if let sh = fx.shadow {
        let o = sh.offset ?? [0, 8], b = boxBlur(silhouette(img, color(sh.color ?? "#000000")), (sh.blur ?? 16) * unit)
        grp.saveGState(); grp.setAlpha(CGFloat(sh.opacity ?? 0.4))
        grp.draw(b.makeImage()!, in: full.offsetBy(dx: (o.count > 0 ? o[0] : 0) * unit, dy: -(o.count > 1 ? o[1] : 8) * unit)); grp.restoreGState()
    }
    if let g = fx.glow {
        let b = boxBlur(silhouette(img, color(g.color ?? "#ffffff")), (g.radius ?? 16) * unit)
        grp.saveGState(); drawStrengthened(grp, b.makeImage()!, g.intensity ?? 1, full); grp.restoreGState()
    }
    grp.draw(img, in: full)
    if let g = fx.glow, let core = g.core, core > 0 {      // a brighter wash inside the shape, limited to the layer's own alpha
        let c = boxBlur(silhouette(img, color(g.coreColor ?? "#ffffff")), (g.radius ?? 16) * unit * 0.1)
        c.setBlendMode(.destinationIn); c.draw(img, in: full)
        grp.saveGState(); grp.setAlpha(CGFloat(min(1, core))); grp.draw(c.makeImage()!, in: full); grp.restoreGState()
    }
    return grp
}
// The archival double stroke: a thin line `offset` px inside each highlighted border, feathered by `blur` and drawn at
// `opacity` (it follows borderDraw, so it arrives as the trace completes). A region whose box is under 8 offsets on a
// side gets none: there the two lines would read as one thick smudge.
func drawDoubleStroke(_ d: DoubleStroke, _ l: Layer, _ regions: [(CGPath, CGPath)], _ ctx: CGContext, _ frame: Double) {
    let o = (d.offset ?? 4) * unit, w = max(0.3, (d.width ?? 1) * unit)
    let bd = l.animate?["borderDraw"] != nil ? min(1, max(0, value(l, "borderDraw", frame, 1))) : 1
    let op = (d.opacity ?? 0.5) * bd
    if op <= 0.001 { return }
    let off = makeContext(W, H); off.concatenate(ctx.ctm)
    var drawn = 0
    for (fill, outline) in regions {
        let b = fill.boundingBox
        if min(b.width, b.height) < 8 * o { continue }
        off.saveGState(); off.addPath(fill); off.clip()
        off.addPath(outline); off.setStrokeColor(color(d.color ?? l.highlightStroke ?? l.highlightColor ?? l.stroke)); off.setLineJoin(.round)
        off.setLineWidth(2 * (o + w / 2)); off.strokePath()
        if o > w / 2 { off.setBlendMode(.clear); off.addPath(outline); off.setLineWidth(2 * (o - w / 2)); off.strokePath() }
        off.restoreGState(); drawn += 1
    }
    if drawn == 0 { return }
    let img = ((d.blur ?? 2) > 0 ? boxBlur(off, (d.blur ?? 2) * unit) : off).makeImage()!
    ctx.saveGState(); ctx.concatenate(ctx.ctm.inverted()); ctx.setAlpha(CGFloat(op))
    ctx.draw(img, in: CGRect(x: 0, y: 0, width: W, height: H)); ctx.restoreGState()
}
// A glow behind whatever draw() paints (in the current layer space), used by geo highlightGlow and routeGlow.
func glowPass(_ ctx: CGContext, _ g: Glow, _ draw: (CGContext) -> Void) {
    let off = makeContext(W, H); off.concatenate(ctx.ctm); draw(off)
    let b = boxBlur(off, (g.radius ?? 16) * unit)
    ctx.saveGState(); ctx.concatenate(ctx.ctm.inverted())
    drawStrengthened(ctx, b.makeImage()!, g.intensity ?? 1, CGRect(x: 0, y: 0, width: W, height: H))
    ctx.restoreGState()
}
// Perspective tilt about the horizontal axis through the frame centre: the top recedes (narrower), the bottom stays on the frame.
func applyPitch(_ src: CGContext, _ deg: Double, _ ps: PitchSpec) -> CGContext {
    var res = src
    if deg != 0 {
        let th = deg * .pi / 180, s = sin(th), c = cos(th), D = fH * (ps.distance ?? 1.5), img = src.makeImage()!
        func Yof(_ y: Double) -> Double { y * c * D / (D + y * s) }
        let k = (fH / 2) / abs(Yof(-fH / 2)), out = makeContext(W, H)
        out.interpolationQuality = .high
        func srcY(_ Y: Double) -> Double { Y * D / (c * D - Y * s) }
        for r in 0..<H {
            let Y = (Double(r) + 0.5 - fH / 2) / k
            if Y > Yof(fH / 2) { continue }
            let y = srcY(Y), scale = D / (D + y * s) * k
            let y0 = srcY((Double(r) - fH / 2) / k) + fH / 2, y1 = srcY((Double(r) + 1 - fH / 2) / k) + fH / 2
            let lo = max(0, min(y0, y1)), hi = min(fH, max(y0, y1))
            if hi <= lo { continue }
            guard let band = img.cropping(to: CGRect(x: 0, y: fH - hi, width: fW, height: max(1, hi - lo))) else { continue }
            out.draw(band, in: CGRect(x: fW / 2 - fW * scale / 2, y: Double(r), width: fW * scale, height: 1))
        }
        res = out
    }
    if let ts = ps.tiltShift {
        let maxB = (ts.maxBlur ?? 12) * unit, focus = ts.focus ?? 0.65, width = ts.width ?? 0.25
        var levels = [res]; for i in 1...3 { levels.append(boxBlur(res, maxB * Double(i) / 3, edge: false)) }
        let imgs = levels.map { $0.makeImage()! }, out = makeContext(W, H), band = 4
        var y = 0
        while y < H {
            let h = min(band, H - y), f = 1 - (Double(y) + Double(h) / 2) / fH
            let d = max(0, abs(f - focus) - width / 2) / 0.35, t = min(1, d), amt = t * t * (3 - 2 * t), lv = amt * 3
            let lo = min(3, Int(lv)), frac = lv - Double(lo)
            out.saveGState(); out.clip(to: CGRect(x: 0, y: y, width: W, height: h))
            out.setAlpha(CGFloat(1 - frac)); out.draw(imgs[lo], in: CGRect(x: 0, y: 0, width: W, height: H))
            if frac > 0.001 && lo < 3 { out.setBlendMode(.plusLighter); out.setAlpha(CGFloat(frac)); out.draw(imgs[lo + 1], in: CGRect(x: 0, y: 0, width: W, height: H)) }
            out.restoreGState(); y += h
        }
        res = out
    }
    if let hz = ps.haze, let amount = hz.amount, amount > 0 {
        let c = rgba(hz.color ?? "#cfd8e0"), reach = hz.reach ?? 0.6
        let comps: [CGFloat] = [c[0], c[1], c[2], amount, c[0], c[1], c[2], 0]
        if let g = CGGradient(colorSpace: sRGB, colorComponents: comps, locations: [0, 1], count: 2) {
            res = res === src ? copyContext(res) : res
            res.saveGState(); res.setBlendMode(.sourceAtop)
            res.drawLinearGradient(g, start: CGPoint(x: 0, y: fH), end: CGPoint(x: 0, y: fH * (1 - reach)), options: [.drawsAfterEndLocation])
            res.restoreGState()
        }
    }
    return res
}
func pitchDegrees(_ ps: PitchSpec, _ anim: [String: [Key]]?, _ frame: Double) -> Double {
    if let ks = anim?["pitch"], !ks.isEmpty { return value(anim, "pitch", frame, ps.deg) }
    if let ks = ps.keys { return value(["p": ks], "p", frame, ps.deg) }
    return ps.deg
}

// The camera roll a layer receives, in radians as CoreGraphics applies it (y up), handheld roll included.
func cameraRoll(_ z: Double, _ frame: Double) -> Double {
    guard spec.camera != nil, z != 0 else { return 0 }
    let full = cameraTransform(z, frame), flat = cameraTransform(z, frame, roll: false)
    return atan2(Double(full.b), Double(full.a)) - atan2(Double(flat.b), Double(flat.a))
}
// A billboard text layer follows the camera's position, zoom and roll with its anchor, but its glyphs stay upright.
func layerCamera(_ l: Layer, _ frame: Double) -> CGAffineTransform {
    let full = cameraTransform(zOf(l), frame)
    guard l.billboard == true, l.type == "text", full != .identity else { return full }
    let pos = l.position ?? [0.5, 0.5], a = CGPoint(x: pos[0] * fW, y: fH * (1 - pos[1]))
    let upright = cameraTransform(zOf(l), frame, roll: false), p1 = a.applying(full), p0 = a.applying(upright)
    return upright.concatenating(CGAffineTransform(translationX: p1.x - p0.x, y: p1.y - p0.y))
}
// Turn the current space back by the roll the layer received, about p, so a label drawn there reads upright.
func uprightAbout(_ ctx: CGContext, _ l: Layer, _ frame: Double, _ p: CGPoint) {
    guard l.billboard == true else { return }
    let r = cameraRoll(zOf(l), frame) - rotOf(l, frame) * .pi / 180
    if r == 0 { return }
    ctx.translateBy(x: p.x, y: p.y); ctx.rotate(by: -r); ctx.translateBy(x: -p.x, y: -p.y)
}

// ---- layer dispatch: every layer is isolated (camera, blend and all graphics state end with the layer) ----
func drawLayerBody(_ l: Layer, _ i: Int, _ ctx: CGContext, _ frame: Double) {
    ctx.saveGState()
    let cam = layerCamera(l, frame)
    if cam != .identity { ctx.concatenate(cam) }
    switch l.type {
    case "text": drawText(l, i, ctx, frame)
    case "line": drawLine(l, ctx, frame)
    case "rect": drawRect(l, ctx, frame)
    case "image": drawImage(l, ctx, frame)
    case "geo": drawGeo(l, ctx, frame)
    case "path": drawPath(l, ctx, frame)
    case "ellipse": drawEllipse(l, ctx, frame)
    case "photo": drawPhoto(l, ctx, frame)
    case "texture": drawTexture(l, ctx, frame)
    default: fail("unknown layer type: \(l.type)")
    }
    ctx.restoreGState()
    ctx.textPosition = .zero; ctx.textMatrix = .identity
}
func drawLayer(_ l: Layer, _ i: Int, _ ctx: CGContext, _ frame: Double) {
    let mode = blendMode(l.blend)
    let needsEffects = l.effects != nil || l.animate?["blur"] != nil
    let pitchSpec = l.pitch ?? (l.animate?["pitch"] != nil ? PitchSpec(deg: 0) : nil)
    let dissolve = l.animate?["dissolve"] != nil ? min(1, max(0, value(l, "dissolve", frame, 0))) : 0
    if dissolve >= 1 { return }
    if mode == .normal && !needsEffects && pitchSpec == nil && dissolve <= 0 { drawLayerBody(l, i, ctx, frame); return }
    // an effected, pitched or blended layer is drawn on its own transparent surface first, then composited as a group
    let off = makeContext(W, H)
    drawLayerBody(l, i, off, frame)
    var res = off
    if needsEffects { res = composeEffects(l, res, frame) }
    if let ps = pitchSpec { res = applyPitch(res, pitchDegrees(ps, l.animate, frame), ps) }
    if dissolve > 0 { applyDissolve(res, dissolve, l) }
    guard let img = res.makeImage() else { fail("cannot composite layer \(label(l, i))") }
    ctx.saveGState(); ctx.setBlendMode(mode); ctx.draw(img, in: CGRect(x: 0, y: 0, width: W, height: H)); ctx.restoreGState()
}
func render(_ t: Double, _ base: Int) -> CGContext {
    baseFrame = base
    let ctx = makeContext(W, H)
    if let bg = spec.background { ctx.setFillColor(color(bg)); ctx.fill(CGRect(x: 0, y: 0, width: W, height: H)) }
    for (i, l) in spec.layers.enumerated() { drawLayer(l, i, ctx, t) }
    if let ps = spec.pitch {      // the whole composited frame tilts; the background is laid down again behind it
        let tilted = applyPitch(ctx, pitchDegrees(ps, nil, t), ps), out = makeContext(W, H)
        if let bg = spec.background { out.setFillColor(color(bg)); out.fill(CGRect(x: 0, y: 0, width: W, height: H)) }
        out.draw(tilted.makeImage()!, in: CGRect(x: 0, y: 0, width: W, height: H))
        return out
    }
    return ctx
}
// Textured dissolve: a fixed two-octave value-noise field (seeded by the layer's seed, grain dissolveScale px at 1080)
// is compared with the animated threshold; a pixel keeps clamp((n - t') / soft) of its (premultiplied) value, where t'
// runs from -soft to 1 so 0 leaves the layer whole and 1 removes it. The field does not move: the remnants are the
// texture's own islands, which is what reads as paper or ink being eaten away rather than a fade.
var noiseFields: [String: [Float]] = [:]
func noiseField(_ seed: UInt64, _ cell: Double) -> [Float] {
    let key = "\(seed)|\(cell)|\(W)x\(H)"
    if let f = noiseFields[key] { return f }
    func lattice(_ x: Int, _ y: Int, _ s: UInt64) -> Float {
        var h = UInt64(bitPattern: Int64(x)) &* 0x9E3779B97F4A7C15 ^ UInt64(bitPattern: Int64(y)) &* 0xC2B2AE3D27D4EB4F ^ s &* 0x165667B19E3779F9
        h ^= h >> 29; h = h &* 0xBF58476D1CE4E5B9; h ^= h >> 32
        return Float(h & 0xFFFFFF) / Float(0xFFFFFF)
    }
    func vnoise(_ x: Double, _ y: Double, _ s: UInt64) -> Float {
        let xi = Int(floor(x)), yi = Int(floor(y)); var fx = Float(x - floor(x)), fy = Float(y - floor(y))
        fx = fx * fx * (3 - 2 * fx); fy = fy * fy * (3 - 2 * fy)
        let a = lattice(xi, yi, s), b = lattice(xi + 1, yi, s), c = lattice(xi, yi + 1, s), d = lattice(xi + 1, yi + 1, s)
        return (a + (b - a) * fx) * (1 - fy) + (c + (d - c) * fx) * fy
    }
    var out = [Float](repeating: 0, count: W * H)
    let c1 = max(1.0, cell), c2 = max(1.0, cell / 2.7)
    for y in 0..<H { for x in 0..<W {
        out[y * W + x] = 0.68 * vnoise(Double(x) / c1, Double(y) / c1, seed) + 0.32 * vnoise(Double(x) / c2, Double(y) / c2, seed &+ 17)
    } }
    noiseFields[key] = out
    return out
}
func applyDissolve(_ ctx: CGContext, _ t: Double, _ l: Layer) {
    let soft = Float(min(0.5, max(0.02, l.dissolveSoft ?? 0.12)))
    let field = noiseField(UInt64(abs(l.seed ?? 7)), (l.dissolveScale ?? 7) * unit)
    let th = -soft + Float(t) * (1 + soft), bpr = ctx.bytesPerRow
    let p = ctx.data!.assumingMemoryBound(to: UInt8.self)
    for y in 0..<H {
        let row = p + y * bpr, fy = y * W
        for x in 0..<W {
            let o = x * 4; if row[o + 3] == 0 { continue }
            let m = min(1, max(0, (field[fy + x] - th) / soft))
            if m >= 1 { continue }
            for c in 0..<4 { row[o + c] = UInt8(Float(row[o + c]) * m) }
        }
    }
}
// Motion blur: average n sub-frames across the shutter (premultiplied, so alpha edges blur correctly).
func renderFrame(_ n: Int) -> CGContext {
    guard let mb = spec.motionBlur, let samples = mb.samples, samples > 1 else { return render(Double(n), n) }
    let shutter = mb.shutter ?? 0.5, count = W * H * 4
    var acc = [UInt32](repeating: 0, count: count)
    for s in 0..<samples {
        let c = render(Double(n) + shutter * ((Double(s) + 0.5) / Double(samples) - 0.5), n)
        let p = c.data!.assumingMemoryBound(to: UInt8.self)
        for j in 0..<count { acc[j] &+= UInt32(p[j]) }
    }
    let out = makeContext(W, H), q = out.data!.assumingMemoryBound(to: UInt8.self), half = UInt32(samples / 2), div = UInt32(samples)
    for j in 0..<count { q[j] = UInt8((acc[j] &+ half) / div) }
    return out
}

func writePNG(_ ctx: CGContext, _ url: URL) {
    guard let img = ctx.makeImage(), let dst = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil) else { fail("cannot write \(url.path)") }
    CGImageDestinationAddImage(dst, img, nil)
    if !CGImageDestinationFinalize(dst) { fail("cannot write \(url.path)") }
}

// ---- validation: bad input fails before any frame is rendered ----
func validateMorph(_ layer: Layer, _ who: String) {
    guard let keys = layer.morph else { return }
    guard layer.type == "path" else { fail("\(who): morph requires a path layer") }
    guard !keys.isEmpty else { fail("\(who): morph needs at least one target") }
    let points = layer.points ?? []
    let closed = points.first == points.last
    func valid(_ vertices: [[Double]]) -> Bool {
        vertices.allSatisfy { $0.count == 2 && $0.allSatisfy { $0.isFinite && (0...1).contains($0) } }
    }
    guard points.count >= (closed ? 4 : 2), valid(points) else {
        fail("\(who): morph needs normalized base points (at least two open or three vertices plus closure)")
    }
    let easings = ["linear", "inCubic", "outCubic", "inOutCubic"]
    var previous = 0
    for key in keys {
        guard key.f > previous && key.f < spec.frames else {
            fail("\(who): morph target frames must increase strictly inside 1..<frames")
        }
        guard key.points.count == points.count, valid(key.points) else {
            fail("\(who): morph targets must use the same number of normalized [x,y] points as the base")
        }
        guard (key.points.first == key.points.last) == closed else {
            fail("\(who): morph targets must preserve open or closed path topology")
        }
        guard easings.contains(key.ease ?? "linear") else {
            fail("\(who): morph ease must be linear, inCubic, outCubic or inOutCubic")
        }
        previous = key.f
    }
}

func validate() {
    let blends = ["normal", "multiply", "screen", "overlay", "softLight"]
    if spec.frames < 1 || spec.size.count != 2 { fail("spec needs size:[w,h] and frames >= 1") }
    func checkAnim(_ a: [String: [Key]]?) { for (_, keys) in a ?? [:] { for k in keys { _ = ease(k.ease, 0.5) } } }
    checkAnim(spec.camera?.animate)
    if let bg = spec.background { _ = rgba(bg) }
    for (i, l) in spec.layers.enumerated() {
        let who = "layer \(label(l, i)) (\(l.type))"
        if !blends.contains(l.blend ?? "normal") { fail("\(who): unknown blend \(l.blend!)") }
        checkAnim(l.animate)
        validateMorph(l, who)
        var cols: [String?] = [l.color, l.fill, l.stroke, l.highlightColor, l.highlightStroke, l.routeColor, l.borderColor, l.captionColor, l.box?.color, l.shadow?.color,
                               l.sphere?.fill, l.sphere?.stroke, l.graticule?.color, l.effects?.glow?.color, l.effects?.glow?.coreColor, l.effects?.shadow?.color,
                               l.highlightGlow?.color, l.routeGlow?.color, l.highlightDouble?.color, l.rasterAdjust?.tint, l.pitch?.haze?.color, spec.pitch?.haze?.color]
        for r in l.routes ?? [] { cols.append(r.color) }
        for a in l.areaLabels ?? [] { cols.append(a.color) }
        for c in cols { if let c = c { _ = rgba(c) } }
        switch l.type {
        case "text": if l.text == nil && l.lines == nil { fail("\(who) needs text or lines") }
            if let p = l.position, p.count < 2 { fail("\(who): position needs [x,y]") }
        case "line": if l.from == nil || l.to == nil { fail("\(who) needs from and to") }
        case "rect", "ellipse": if (l.rect?.count ?? 0) != 4 { fail("\(who) needs rect:[x,y,w,h]") }
        case "image", "photo":
            if (l.rect?.count ?? 0) != 4 { fail("\(who) needs rect:[x,y,w,h]") }
            guard let n = l.image else { fail("\(who) needs image") }
            _ = loadImage(n)
            if let pat = l.frames {
                guard l.type == "photo", let c = l.frameCount, c > 0 else { fail("\(who): frames needs a photo layer and frameCount > 0") }
                for k in [1, c] where !FileManager.default.fileExists(atPath: assetURL(String(format: pat, k)).path) {
                    fail("\(who): footage frame \(k) missing (\(pat))")
                }
            }
        case "path": if (l.points?.count ?? 0) < 2 || !(l.points ?? []).allSatisfy({ $0.count >= 2 }) { fail("\(who) needs points:[[x,y],...] (at least 2)") }
        case "texture":
            switch l.kind ?? "" {
            case "paper", "grain", "vignette": break
            case "image": guard let n = l.image else { fail("\(who) kind image needs image") }; _ = loadImage(n)
            default: fail("\(who) needs kind: paper, grain, vignette or image")
            }
        case "geo":
            if let g = l.geojson { _ = loadGeo(g) }
            if let r = l.raster { if r.bounds.count != 4 { fail("\(who): raster.bounds needs [west,south,east,north]") }; _ = loadImage(r.image) }
            if let p = l.projection, p != "equirect" && p != "ortho" { fail("\(who): projection must be equirect or ortho") }
            _ = routeSpecs(l)
        default: fail("unknown layer type: \(l.type)")
        }
    }
}
validate()

// ---- safe-area check ----
func safeCheck() -> Int {
    let safe = spec.safe ?? 0.9
    let sr = CGRect(x: fW * (1 - safe) / 2, y: fH * (1 - safe) / 2, width: fW * safe, height: fH * safe)    // CG coordinates
    var total = 0
    // minimum legible sizes: a warning, a violation with --strict (pixels at a 1080 short side, after maxWidth fitting)
    func tooSmall(_ what: String, _ size: Double, _ minimum: Double) {
        if size + 0.01 >= minimum { return }
        if strictMode { total += 1 }
        print("\(strictMode ? "VIOLATION" : "WARNING") \(what): size \(String(format: "%.1f", size)) px at 1080 is below the \(Int(minimum)) px minimum for legibility on a phone")
    }
    print("title-safe check at \(W)x\(H): safe \(safe) -> x \(Int(sr.minX.rounded()))..\(Int(sr.maxX.rounded())), y \(Int((fH - sr.maxY).rounded()))..\(Int((fH - sr.minY).rounded()))")
    for (i, l) in spec.layers.enumerated() {
        if l.type == "photo", l.caption != nil { tooSmall("photo layer \(label(l, i)) caption", l.captionSize ?? 28, 30) }
        if l.type == "geo" {
            if l.markers?.contains(where: { $0.label != nil }) == true { tooSmall("geo layer \(label(l, i)) marker labels", l.labelSize ?? 26, l.minSize ?? 26) }
            for al in l.areaLabels ?? [] { tooSmall("geo layer \(label(l, i)) area label \"\(al.text)\"", al.size ?? 30, l.minSize ?? 26) }
        }
        if l.type == "text" { tooSmall("text layer \(label(l, i))", layoutText(l, i, 0).size / unit, l.minSize ?? 30) }
    }
    for (i, l) in spec.layers.enumerated() where l.type == "text" {
        var runStart: Int? = nil, worst = CGRect.null
        func flush(_ end: Int) {
            guard let s = runStart else { return }
            total += 1
            let lo = worst.minX - sr.minX, hi = sr.maxX - worst.maxX, bo = worst.minY - sr.minY, to = sr.maxY - worst.maxY
            var sides: [String] = []
            if lo < -0.5 { sides.append("left by \(Int((-lo).rounded())) px") }
            if hi < -0.5 { sides.append("right by \(Int((-hi).rounded())) px") }
            if to < -0.5 { sides.append("top by \(Int((-to).rounded())) px") }
            if bo < -0.5 { sides.append("bottom by \(Int((-bo).rounded())) px") }
            print("VIOLATION text layer \(label(l, i)) frames \(s)-\(end): glyph box x \(Int(worst.minX.rounded()))..\(Int(worst.maxX.rounded())), y \(Int((fH - worst.maxY).rounded()))..\(Int((fH - worst.minY).rounded())) outside title-safe (\(sides.joined(separator: ", ")))")
            runStart = nil; worst = .null
        }
        for f in 0..<spec.frames {
            let fr = Double(f), lay = layoutText(l, i, fr)
            let m = textMatrix(l, fr, lay).concatenating(layerCamera(l, fr))
            var bb = CGRect.null
            for (g, p, _) in visibleGlyphs(l, lay, fr) {
                var gl = g.glyph, r = CTFontGetBoundingRectsForGlyphs(g.font, .default, &gl, nil, 1)
                if r.isEmpty || r.width < 0.01 { continue }
                r = r.offsetBy(dx: p.x, dy: p.y)
                bb = bb.union(r.applying(m))
            }
            if let pr = plateRect(l, lay), value(l, "boxReveal", fr, 1) > 0, value(l, "fade", fr, 1) * opacityOf(l, fr) > 0.001 { bb = bb.union(pr.applying(m)) }
            let out = !bb.isNull && (bb.minX < sr.minX - 0.5 || bb.maxX > sr.maxX + 0.5 || bb.minY < sr.minY - 0.5 || bb.maxY > sr.maxY + 0.5)
            if out { if runStart == nil { runStart = f }; worst = worst.union(bb) } else { flush(f - 1) }
        }
        flush(spec.frames - 1)
    }
    print(total == 0 ? "title-safe check: ok" : "title-safe check: \(total) violation(s)")
    return total
}

// ---- cue sheet (the contract with sound-design tools; schema in references/motion-vocabulary.md) ----
func movingRuns(_ keys: [Key]?) -> [(start: Double, end: Double, up: Bool)] {
    guard let k = keys, k.count > 1 else { return [] }
    var runs: [(start: Double, end: Double, up: Bool)] = []
    for i in 1..<k.count where k[i].v != k[i - 1].v {
        if let last = runs.last, last.end == k[i - 1].f, (k[i].v > k[i - 1].v) == last.up { runs[runs.count - 1].end = k[i].f }
        else { runs.append((k[i - 1].f, k[i].f, k[i].v > k[i - 1].v)) }
    }
    return runs
}
func writeCues(_ path: String) {
    var events: [[String: Any]] = []
    func num(_ f: Double) -> Any { f == f.rounded() ? Int(f) as Any : (f * 1000).rounded() / 1000 as Any }
    func add(_ f: Double, _ l: Layer?, _ i: Int, _ type: String, _ event: String, _ extra: [String: Any] = [:]) {
        var e: [String: Any] = ["frame": num(f), "t": ((f / spec.fps) * 10000).rounded() / 10000, "index": i, "type": type, "event": event]
        e["layer"] = (l?.id as Any?) ?? NSNull()
        for (k, v) in extra { e[k] = v }
        if let s = l?.sfx, s.on == nil || s.on == event {
            var o: [String: Any] = [:]
            if let x = s.event { o["event"] = x }; if let x = s.cue { o["cue"] = x }; if let x = s.gain { o["gain"] = x }
            e["sfx"] = o
        }
        events.append(e)
    }
    func draws(_ keys: [Key]?, _ l: Layer, _ i: Int, _ extra: [String: Any]) {
        for r in movingRuns(keys) { add(r.start, l, i, l.type, "draw-start", extra); add(r.end, l, i, l.type, "draw-end", extra) }
    }
    for (i, l) in spec.layers.enumerated() {
        let a = l.animate
        switch l.type {
        case "path", "ellipse": draws(a?["draw"], l, i, [:])
        case "geo":
            for (k, r) in routeSpecs(l).enumerated() { draws(a?[r.key], l, i, ["route": k, "kind": r.kind]) }
            draws(a?["borderDraw"], l, i, ["what": "borderDraw"])
            for m in l.markers ?? [] { add(m.f ?? 0, l, i, "geo", "marker", m.label.map { ["label": $0] } ?? [:]) }
        default: break
        }
        if l.type == "text" || l.type == "rect" {
            for key in ["reveal", "boxReveal"] { for r in movingRuns(a?[key]) where r.up { add(r.start, l, i, l.type, "reveal-start", key == "boxReveal" ? ["what": "box"] : [:]) } }
        }
        if l.type == "photo" || l.type == "image" || l.type == "text" || l.type == "ellipse" || l.type == "rect" {
            var lands: [Double: [String]] = [:]
            for p in ["cardY", "cardScale", "y", "scale"] {
                guard let ks = a?[p], ks.count > 1 else { continue }
                var f = ks[ks.count - 1].f
                if l.type == "text" && (p == "y"), let st = l.stagger, st > 0 {
                    let lay = layoutText(l, i, 0), by = l.staggerBy ?? "glyph"
                    f += st * Double(by == "word" ? (lay.glyphs.last?.word ?? 0) : by == "line" ? max(0, lay.lines.count - 1) : max(0, lay.glyphs.count - 1))
                }
                lands[f, default: []].append(p)
            }
            for (f, ps) in lands { add(f, l, i, l.type, "land", ["props": ps.sorted()]) }
        }
        for p in ["opacity", "fade"] {
            guard let ks = a?[p], ks.count > 1 else { continue }
            for j in 1..<ks.count where ks[j].v <= 0 && ks[j - 1].v > 0 { add(ks[j].f, l, i, l.type, "exit"); break }
        }
    }
    var cam: [(Double, Double)] = []
    for p in ["x", "y", "zoom", "rot"] { for r in movingRuns(spec.camera?.animate?[p]) { cam.append((r.start, r.end)) } }
    var merged: [(Double, Double)] = []
    for c in cam.sorted(by: { $0.0 < $1.0 }) { if let last = merged.last, c.0 <= last.1 { merged[merged.count - 1].1 = max(last.1, c.1) } else { merged.append(c) } }
    for m in merged { add(m.0, nil, -1, "camera", "camera-move-start"); add(m.1, nil, -1, "camera", "camera-move-end") }
    events.sort { a, b in
        let fa = (a["frame"] as? NSNumber)?.doubleValue ?? 0, fb = (b["frame"] as? NSNumber)?.doubleValue ?? 0
        if fa != fb { return fa < fb }
        if (a["index"] as! Int) != (b["index"] as! Int) { return (a["index"] as! Int) < (b["index"] as! Int) }
        return (a["event"] as! String) < (b["event"] as! String)
    }
    let doc: [String: Any] = ["version": 1, "fps": spec.fps, "frames": spec.frames, "size": [W, H], "events": events]
    guard let data = try? JSONSerialization.data(withJSONObject: doc, options: [.prettyPrinted, .sortedKeys]) else { fail("cannot encode cue sheet") }
    do { try FileManager.default.createDirectory(at: URL(fileURLWithPath: path).deletingLastPathComponent(), withIntermediateDirectories: true); try data.write(to: URL(fileURLWithPath: path)) } catch { fail("cannot write \(path): \(error)") }
}
func writeManifest(_ path: String) {
    var layers: [[String: Any]] = []
    for (i, l) in spec.layers.enumerated() {
        var e: [String: Any] = ["index": i, "type": l.type, "layer": (l.id as Any?) ?? NSNull()]
        if l.type == "geo" { e["routes"] = routeSpecs(l).enumerated().map { ["index": $0.offset, "kind": $0.element.kind, "drawKey": $0.element.key, "points": $0.element.points.count] as [String: Any] } }
        if let img = l.image { e["asset"] = img }
        layers.append(e)
    }
    var fonts = Set<String>()
    for l in spec.layers { if l.type == "text" { fonts.insert(l.font ?? "Helvetica Neue") }; if let f = l.labelFont { fonts.insert(f) }; if let f = l.captionFont { fonts.insert(f) } }
    let doc: [String: Any] = ["version": 1, "size": [W, H], "fps": spec.fps, "frames": spec.frames, "layers": layers,
                              "assets": Array(Set(spec.layers.flatMap { [$0.image, $0.geojson, $0.raster?.image].compactMap { $0 } })).sorted(),
                              "fonts": fonts.sorted(), "warnings": warnings]
    guard let data = try? JSONSerialization.data(withJSONObject: doc, options: [.prettyPrinted, .sortedKeys]) else { fail("cannot encode manifest") }
    do { try FileManager.default.createDirectory(at: URL(fileURLWithPath: path).deletingLastPathComponent(), withIntermediateDirectories: true); try data.write(to: URL(fileURLWithPath: path)) } catch { fail("cannot write \(path): \(error)") }
}

// ---- outputs ----
for l in spec.layers where l.type == "text" {
    let f = CTFontCreateWithName((l.font ?? "Helvetica Neue") as CFString, 12, nil)
    let got = CTFontCopyPostScriptName(f) as String, family = CTFontCopyFamilyName(f) as String
    if let want = l.font, got != want, family != want, (CTFontCopyFullName(f) as String) != want {
        warn("font \"\(want)\" not found, using \"\(got)\"")
    }
}
if let p = opt("--cues") { writeCues(p) }
var violations = 0
if checkMode { violations = safeCheck() }
if let p = opt("--manifest") { writeManifest(p) }
if strictMode && violations > 0 { FileHandle.standardError.write("strict: \(violations) title-safe violation(s); nothing rendered\n".data(using: .utf8)!); exit(2) }

if let s = opt("--still"), let n = Int(s) {
    let out = URL(fileURLWithPath: opt("--png") ?? ".").appendingPathComponent(String(format: "still_%04d.png", n))
    try? FileManager.default.createDirectory(at: out.deletingLastPathComponent(), withIntermediateDirectories: true)
    writePNG(renderFrame(n), out); print(out.path); exit(0)
}
if opt("--png") == nil && opt("--mov") == nil && (opt("--cues") != nil || opt("--manifest") != nil || checkMode) { exit(0) }

var pngDir: URL? = nil
if let d = opt("--png") {
    pngDir = URL(fileURLWithPath: d); try? FileManager.default.createDirectory(at: pngDir!, withIntermediateDirectories: true)
    // Frames from an earlier, longer render would otherwise stay behind and be imported with the new ones.
    for f in (try? FileManager.default.contentsOfDirectory(atPath: d)) ?? [] where f.hasPrefix("frame_") && f.hasSuffix(".png") {
        try? FileManager.default.removeItem(at: pngDir!.appendingPathComponent(f))
    }
}
var writer: AVAssetWriter? = nil, input: AVAssetWriterInput? = nil, adaptor: AVAssetWriterInputPixelBufferAdaptor? = nil
var movFinal: URL? = nil, movTemp: URL? = nil   // the movie is written to movTemp and moved to movFinal when complete
if let m = opt("--mov") {
    guard m.lowercased().hasSuffix(".mov") else { fail("--mov needs a .mov path") }
    let url = URL(fileURLWithPath: m).standardizedFileURL
    // attributesOfItem does not follow a final symlink, so a link or a dangling link also counts as existing.
    if let attrs = try? FileManager.default.attributesOfItem(atPath: url.path) {
        if !replace { fail("refused: \(url.path) already exists. Use a new file name for each revision (e.g. _v03.mov), or pass --replace to overwrite an earlier render of this graphic.") }
        if (attrs[.type] as? FileAttributeType) != .typeRegular { fail("refused: \(url.path) exists and is not a regular file; --replace only replaces an earlier render") }
    }
    movFinal = url
    movTemp = url.deletingLastPathComponent().appendingPathComponent(".\(url.deletingPathExtension().lastPathComponent).rendering-\(getpid()).mov")
    try? FileManager.default.removeItem(at: movTemp!)                     // our own leftover name only
    do { writer = try AVAssetWriter(outputURL: movTemp!, fileType: .mov) } catch { fail("cannot create movie: \(error)") }
    input = AVAssetWriterInput(mediaType: .video, outputSettings: [
        AVVideoCodecKey: AVVideoCodecType.proRes4444, AVVideoWidthKey: W, AVVideoHeightKey: H,
        AVVideoColorPropertiesKey: [AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_709_2,
                                    AVVideoTransferFunctionKey: AVVideoTransferFunction_ITU_R_709_2,
                                    AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_709_2]])
    adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input!, sourcePixelBufferAttributes: [
        kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H])
    writer!.add(input!)
    guard writer!.startWriting() else { fail("cannot start movie: \(String(describing: writer!.error))") }
    writer!.startSession(atSourceTime: .zero)
}
if pngDir == nil && writer == nil { fail("nothing to do: pass --png DIR and/or --mov FILE (or --still N)") }

let timescale = Int32((spec.fps * 1000).rounded())
for n in 0..<spec.frames {
    let ctx = renderFrame(n)
    if let d = pngDir { writePNG(ctx, d.appendingPathComponent(String(format: "frame_%04d.png", n))) }
    if let a = adaptor, let i = input {
        var pb: CVPixelBuffer? = nil
        CVPixelBufferPoolCreatePixelBuffer(nil, a.pixelBufferPool!, &pb)
        guard let buf = pb else { fail("no pixel buffer") }
        CVPixelBufferLockBaseAddress(buf, [])
        var src = vImage_Buffer(data: ctx.data, height: vImagePixelCount(H), width: vImagePixelCount(W), rowBytes: ctx.bytesPerRow)
        var dst = vImage_Buffer(data: CVPixelBufferGetBaseAddress(buf), height: vImagePixelCount(H), width: vImagePixelCount(W), rowBytes: CVPixelBufferGetBytesPerRow(buf))
        vImageUnpremultiplyData_RGBA8888(&src, &dst, vImage_Flags(kvImageNoFlags))   // alpha is the last byte in BGRA too; the movie carries straight alpha
        CVPixelBufferUnlockBaseAddress(buf, [])
        CVBufferSetAttachment(buf, kCVImageBufferAlphaChannelModeKey, kCVImageBufferAlphaChannelMode_StraightAlpha, .shouldPropagate)
        while !i.isReadyForMoreMediaData {
            if writer!.status == .failed || writer!.status == .cancelled { fail("movie failed: \(String(describing: writer!.error))") }
            usleep(2000)
        }
        if !a.append(buf, withPresentationTime: CMTime(value: CMTimeValue(n) * 1000, timescale: timescale)) { fail("append failed: \(String(describing: writer!.error))") }
    }
}
if let w = writer, let i = input {
    i.markAsFinished()
    w.endSession(atSourceTime: CMTime(value: CMTimeValue(spec.frames) * 1000, timescale: timescale))
    let done = DispatchSemaphore(value: 0)
    w.finishWriting { done.signal() }
    done.wait()
    if w.status != .completed { try? FileManager.default.removeItem(at: movTemp!); fail("movie failed: \(String(describing: w.error))") }
    do {
        if FileManager.default.fileExists(atPath: movFinal!.path) {
            _ = try FileManager.default.replaceItemAt(movFinal!, withItemAt: movTemp!)   // only reached with --replace
        } else {
            try FileManager.default.moveItem(at: movTemp!, to: movFinal!)            // fails if a file appeared meanwhile
        }
    } catch { try? FileManager.default.removeItem(at: movTemp!); fail("cannot move the finished movie into place: \(error)") }
}
print("rendered \(spec.frames) frames at \(W)x\(H), \(spec.fps) fps" + (pngDir != nil ? " -> \(pngDir!.path)" : "") + (opt("--mov") != nil ? " -> \(opt("--mov")!)" : ""))
