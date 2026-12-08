// Subject matte and cut-out of one still image, for SPLICE87 (scripts/subject_mask.py drives it).
// On-device Apple Vision only: no network, no model download, nothing beyond what ships with macOS.
//
//   swiftc -O subject_mask.swift -o subject_mask      (subject_mask.py compiles and caches it via swift_tools.py)
//   subject_mask IMAGE OUT_DIR [--person] [--max-edge 2560]
//
// Writes into OUT_DIR, all at the same pixel size, upright (EXIF orientation applied), so they register exactly:
//   photo.jpg   the image as analysed          matte.png  8-bit grey subject matte (white = subject)
//   cutout.png  RGBA: the photograph with the matte as alpha
// and prints one JSON report on stdout:
//   {"source": "vision-instance" | "vision-person", "w", "h", "coverage", "bbox": [x, y, w, h], "edge_ratio",
//    "instances", "faces": [[x, y, w, h, q]...], "fallback_reason"?}
// coverage: share of pixels with matte >= 0.5; bbox: their extent; edge_ratio: soft pixels (0.06 < matte < 0.94) per
// subject pixel (fine hair, fur and motion blur raise it). Boxes are fractions, origin top-left.
// Mask source: VNGenerateForegroundInstanceMaskRequest (macOS 14+, every foreground instance); when it is
// unavailable or fails, VNGeneratePersonSegmentationRequest (people only). --person forces the person route.
// Exit 0 ok; 2 refused (no subject found), with {"refused": reason, "after_error"?: true} on stdout; 1 usage or I/O error.
import Foundation
import Vision
import CoreGraphics
import CoreVideo
import ImageIO
import UniformTypeIdentifiers

func fail(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(1) }
func emit(_ o: [String: Any]) {
    guard let d = try? JSONSerialization.data(withJSONObject: o, options: [.sortedKeys]) else { fail("cannot encode report") }
    FileHandle.standardOutput.write(d); print("")
}
var afterError = false     // a refusal reached after the instance mask failed may be transient: not cached
func refuse(_ why: String) -> Never { emit(afterError ? ["refused": why, "after_error": true] : ["refused": why]); exit(2) }
func r4(_ x: Double) -> Double { (x * 10000).rounded() / 10000 }

let args = CommandLine.arguments
guard args.count >= 3 else { fail("usage: subject_mask IMAGE OUT_DIR [--person] [--max-edge 2560]") }
let forcePerson = args.contains("--person")
var maxEdge = 2560
if let i = args.firstIndex(of: "--max-edge"), i + 1 < args.count, let v = Int(args[i + 1]), v >= 64 { maxEdge = v }
let outDir = URL(fileURLWithPath: args[2], isDirectory: true)
try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

// ---- the upright image, long edge capped (never upscaled)
guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, nil) else { fail("cannot read image: \(args[1])") }
let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any] ?? [:]
let pw = (props[kCGImagePropertyPixelWidth] as? Int) ?? 0, ph = (props[kCGImagePropertyPixelHeight] as? Int) ?? 0
guard pw > 0, ph > 0 else { fail("cannot read image size: \(args[1])") }
let opts: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true, kCGImageSourceCreateThumbnailWithTransform: true,
                             kCGImageSourceThumbnailMaxPixelSize: min(maxEdge, max(pw, ph)), kCGImageSourceShouldCacheImmediately: true]
guard let img = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { fail("cannot decode image: \(args[1])") }
let W = img.width, H = img.height, N = W * H

// IEEE half float from its bits, by hand: Swift's Float16 is unavailable on Intel Macs
func halfToFloat(_ h: UInt16) -> Float {
    let sign: Float = (h & 0x8000) != 0 ? -1 : 1, e = Int((h >> 10) & 0x1F), f = Float(h & 0x3FF)
    if e == 0 { return sign * f * powf(2, -24) }
    if e == 31 { return f == 0 ? sign * .infinity : .nan }
    return sign * (1 + f / 1024) * powf(2, Float(e - 15))
}

// ---- read a one-component pixel buffer into [Float] at W x H (bilinear when its size differs)
func readMask(_ pb: CVPixelBuffer) -> [Float] {
    CVPixelBufferLockBaseAddress(pb, .readOnly); defer { CVPixelBufferUnlockBaseAddress(pb, .readOnly) }
    let mw = CVPixelBufferGetWidth(pb), mh = CVPixelBufferGetHeight(pb), row = CVPixelBufferGetBytesPerRow(pb)
    guard let base = CVPixelBufferGetBaseAddress(pb) else { fail("empty mask buffer") }
    let fmt = CVPixelBufferGetPixelFormatType(pb)
    var m = [Float](repeating: 0, count: mw * mh)
    for y in 0..<mh {
        let p = base.advanced(by: y * row)
        for x in 0..<mw {
            switch fmt {
            case kCVPixelFormatType_OneComponent32Float: m[y * mw + x] = p.assumingMemoryBound(to: Float.self)[x]
            case kCVPixelFormatType_OneComponent8: m[y * mw + x] = Float(p.assumingMemoryBound(to: UInt8.self)[x]) / 255
            case kCVPixelFormatType_OneComponent16Half: m[y * mw + x] = halfToFloat(p.assumingMemoryBound(to: UInt16.self)[x])
            default: fail("unexpected mask pixel format \(fmt)")
            }
        }
    }
    if mw == W && mh == H { return m }
    var out = [Float](repeating: 0, count: N)
    for y in 0..<H {
        let fy = max(0, min(Double(mh - 1), (Double(y) + 0.5) * Double(mh) / Double(H) - 0.5))
        let y0 = Int(fy), y1 = min(mh - 1, y0 + 1), ty = Float(fy - Double(y0))
        for x in 0..<W {
            let fx = max(0, min(Double(mw - 1), (Double(x) + 0.5) * Double(mw) / Double(W) - 0.5))
            let x0 = Int(fx), x1 = min(mw - 1, x0 + 1), tx = Float(fx - Double(x0))
            let a = m[y0 * mw + x0] * (1 - tx) + m[y0 * mw + x1] * tx, b = m[y1 * mw + x0] * (1 - tx) + m[y1 * mw + x1] * tx
            out[y * W + x] = a * (1 - ty) + b * ty
        }
    }
    return out
}

let handler = VNImageRequestHandler(cgImage: img, options: [:])
var mask: [Float]? = nil, source = "", instances = 0, fallbackReason: String? = nil

if !forcePerson {
    if #available(macOS 14.0, *) {
        let req = VNGenerateForegroundInstanceMaskRequest()
        do {
            try handler.perform([req])
            guard let obs = req.results?.first, !obs.allInstances.isEmpty else { refuse("no subject found: Vision found no foreground instance") }
            mask = readMask(try obs.generateScaledMaskForImage(forInstances: obs.allInstances, from: handler))
            source = "vision-instance"; instances = obs.allInstances.count
        } catch {
            fallbackReason = "foreground instance mask failed: \(error.localizedDescription)"
        }
    } else {
        fallbackReason = "foreground instance masks need macOS 14"
    }
}
if mask == nil {
    afterError = !forcePerson
    let req = VNGeneratePersonSegmentationRequest()
    req.qualityLevel = .accurate
    req.outputPixelFormat = kCVPixelFormatType_OneComponent8
    do { try handler.perform([req]) } catch { fail("person segmentation failed: \(error.localizedDescription)") }
    guard let pb = req.results?.first?.pixelBuffer else { refuse("no subject found: person segmentation returned no mask") }
    mask = readMask(pb); source = "vision-person"; instances = 1
}
let m = mask!

// ---- measurements
var solid = 0, soft = 0, minX = W, minY = H, maxX = -1, maxY = -1
for y in 0..<H {
    for x in 0..<W {
        let v = m[y * W + x]
        if v >= 0.5 { solid += 1; minX = min(minX, x); maxX = max(maxX, x); minY = min(minY, y); maxY = max(maxY, y) }
        if v > 0.06 && v < 0.94 { soft += 1 }
    }
}
if solid == 0 { refuse("no subject found: the \(source) mask is empty") }

// ---- faces (evidence of where faces are, never of who)
let fr = VNDetectFaceRectanglesRequest()
try? handler.perform([fr])
let faces = (fr.results ?? []).map { o -> [Double] in
    let b = o.boundingBox
    return [r4(Double(b.minX)), r4(Double(1 - b.maxY)), r4(Double(b.width)), r4(Double(b.height)), r4(Double(o.confidence))]
}

// ---- outputs: photo.jpg, matte.png, cutout.png
func write(_ image: CGImage, _ name: String, _ type: UTType, _ props: [CFString: Any] = [:]) {
    let url = outDir.appendingPathComponent(name)
    guard let d = CGImageDestinationCreateWithURL(url as CFURL, type.identifier as CFString, 1, nil) else { fail("cannot write \(url.path)") }
    CGImageDestinationAddImage(d, image, props as CFDictionary)
    if !CGImageDestinationFinalize(d) { fail("cannot write \(url.path)") }
}
write(img, "photo.jpg", .jpeg, [kCGImageDestinationLossyCompressionQuality: 0.92])

var grey = [UInt8](repeating: 0, count: N)
for i in 0..<N { grey[i] = UInt8(max(0, min(255, (m[i] * 255).rounded()))) }
guard let gctx = CGContext(data: &grey, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W, space: CGColorSpaceCreateDeviceGray(),
                           bitmapInfo: CGImageAlphaInfo.none.rawValue), let gimg = gctx.makeImage() else { fail("cannot build matte") }
write(gimg, "matte.png", .png)

let srgb = CGColorSpace(name: CGColorSpace.sRGB)!
var rgba = [UInt8](repeating: 0, count: N * 4)
guard let cctx = CGContext(data: &rgba, width: W, height: H, bitsPerComponent: 8, bytesPerRow: W * 4, space: srgb,
                           bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { fail("cannot build cut-out") }
cctx.draw(img, in: CGRect(x: 0, y: 0, width: W, height: H))
for i in 0..<N {                     // premultiplied: scale all four channels by the matte
    let a = max(0, min(1, m[i]))
    for c in 0..<4 { rgba[i * 4 + c] = UInt8((Float(rgba[i * 4 + c]) * a).rounded()) }
}
guard let cimg = cctx.makeImage() else { fail("cannot build cut-out") }
write(cimg, "cutout.png", .png)

var report: [String: Any] = [
    "source": source, "w": W, "h": H, "instances": instances, "faces": faces,
    "coverage": r4(Double(solid) / Double(N)), "edge_ratio": r4(Double(soft) / Double(solid)),
    "bbox": [r4(Double(minX) / Double(W)), r4(Double(minY) / Double(H)), r4(Double(maxX - minX + 1) / Double(W)), r4(Double(maxY - minY + 1) / Double(H))],
]
if let f = fallbackReason { report["fallback_reason"] = f }
emit(report)
