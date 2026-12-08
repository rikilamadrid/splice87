// Label and similarity analysis of still frames for SPLICE87's visual search (scripts/visual_search.py).
// On-device Apple Vision only: no network, no model download, nothing beyond what ships with macOS.
//
//   swiftc -O visual_index.swift -o visual_index      (visual_search.py compiles and caches it via swift_tools.py)
//   visual_index labels                                 print the classifier's label vocabulary as a JSON list
//   visual_index analyze LIST OUT_JSONL [--ocr] [--faces] [--min-conf 0.01] [--top 40]
//        LIST lines: "KEY<TAB>IMAGE_PATH<TAB>THUMB_OUT"   (THUMB_OUT empty: no thumbnail is written)
//
// One JSON line per image: {"key","w","h","labels":[[identifier,confidence],...],"fp":base64 float32 LE,
// "fp_n":N,"faces":n|null,"text":[...]|null} or {"key","error"}. Labels come from VNClassifyImageRequest (Apple's
// fixed taxonomy of about 1300 identifiers, hierarchical: a "boat" frame also scores its ancestors); "fp" is
// VNGenerateImageFeaturePrintRequest's vector (compare with Euclidean distance). THUMB_OUT receives a JPEG of at
// most 512 px, upright (EXIF orientation applied), for photographs that have no keyframe thumbnail yet.
import Foundation
import Vision
import ImageIO
import UniformTypeIdentifiers

func fail(_ s: String) -> Never { FileHandle.standardError.write((s + "\n").data(using: .utf8)!); exit(1) }

let a = CommandLine.arguments
guard a.count >= 2 else { fail("usage: visual_index labels | visual_index analyze LIST OUT_JSONL [--ocr] [--faces]") }

if a[1] == "labels" {
    let ids = (try? VNClassifyImageRequest().supportedIdentifiers()) ?? []
    let d = try JSONSerialization.data(withJSONObject: ids.sorted())
    FileHandle.standardOutput.write(d)
    print("")
    exit(0)
}
guard a[1] == "analyze", a.count >= 4 else { fail("usage: visual_index analyze LIST OUT_JSONL [--ocr] [--faces]") }
let ocr = a.contains("--ocr"), faces = a.contains("--faces")
func opt(_ name: String, _ dflt: Double) -> Double {
    if let i = a.firstIndex(of: name), i + 1 < a.count, let v = Double(a[i + 1]) { return v }
    return dflt
}
let minConf = Float(opt("--min-conf", 0.01)), top = Int(opt("--top", 40))

/// Decoded upright image of at most `maxPx` on its long side (ImageIO thumbnailing applies the EXIF orientation).
func load(_ path: String, maxPx: Int) -> CGImage? {
    guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil) else { return nil }
    let o: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                              kCGImageSourceCreateThumbnailWithTransform: true,
                              kCGImageSourceThumbnailMaxPixelSize: maxPx]
    return CGImageSourceCreateThumbnailAtIndex(src, 0, o as CFDictionary)
}

func writeJPEG(_ img: CGImage, _ path: String) -> Bool {
    guard let d = CGImageDestinationCreateWithURL(URL(fileURLWithPath: path) as CFURL, UTType.jpeg.identifier as CFString, 1, nil)
    else { return false }
    CGImageDestinationAddImage(d, img, [kCGImageDestinationLossyCompressionQuality: 0.8] as CFDictionary)
    return CGImageDestinationFinalize(d)
}

FileManager.default.createFile(atPath: a[3], contents: nil)
guard let out = FileHandle(forWritingAtPath: a[3]) else { fail("cannot write \(a[3])") }
func emit(_ rec: [String: Any]) {
    if let d = try? JSONSerialization.data(withJSONObject: rec) { out.write(d); out.write("\n".data(using: .utf8)!) }
}

for line in try String(contentsOfFile: a[2], encoding: .utf8).split(separator: "\n") {
    let p = line.split(separator: "\t", omittingEmptySubsequences: false).map(String.init)
    guard p.count >= 2 else { continue }
    autoreleasepool {
        guard let img = load(p[1], maxPx: 1024) else { emit(["key": p[0], "error": "unreadable image"]); return }
        if p.count >= 3, !p[2].isEmpty, let th = load(p[1], maxPx: 512) { _ = writeJPEG(th, p[2]) }
        let cls = VNClassifyImageRequest(), fpr = VNGenerateImageFeaturePrintRequest()
        let face = VNDetectFaceRectanglesRequest(), txt = VNRecognizeTextRequest()
        txt.recognitionLevel = .accurate
        var reqs: [VNRequest] = [cls, fpr]
        if faces { reqs.append(face) }
        if ocr { reqs.append(txt) }
        do { try VNImageRequestHandler(cgImage: img, options: [:]).perform(reqs) }
        catch { emit(["key": p[0], "error": "vision: \(error.localizedDescription)"]); return }
        let labels = (cls.results ?? []).filter { $0.confidence >= minConf }
            .sorted { $0.confidence > $1.confidence }.prefix(top)
            .map { [$0.identifier, Double(($0.confidence * 10000).rounded() / 10000)] as [Any] }
        var rec: [String: Any] = ["key": p[0], "w": img.width, "h": img.height, "labels": labels,
                                  "faces": faces ? (face.results?.count ?? 0) as Any : NSNull(),
                                  "text": ocr ? (txt.results ?? []).compactMap { $0.topCandidates(1).first?.string } as Any : NSNull()]
        if let fp = fpr.results?.first {
            var floats = [Float]()
            fp.data.withUnsafeBytes { raw in
                if fp.elementType == .double {
                    floats = raw.bindMemory(to: Double.self).prefix(fp.elementCount).map { Float($0) }
                } else {
                    floats = Array(raw.bindMemory(to: Float.self).prefix(fp.elementCount))
                }
            }
            rec["fp"] = floats.withUnsafeBufferPointer { Data(buffer: $0) }.base64EncodedString()
            rec["fp_n"] = floats.count
        }
        emit(rec)
    }
}
