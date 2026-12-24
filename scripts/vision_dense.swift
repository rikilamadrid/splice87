// Dense, timed person and face detections inside a source window, for the SPLICE87 skill.
// On-device Apple Vision; macOS only; no network, no model download.
//
//   swiftc -O vision_dense.swift -o vision_dense      (frame_track.py --detect compiles and caches it)
//   vision_dense LIST OUT_JSONL        LIST lines: "CLIP<TAB>PATH<TAB>T0<TAB>T1<TAB>FPS[<TAB>text]"
//   With `text` (picture_qa.py, finished exports) frames are read at up to 1920 px and each record also carries
//   "text": [{"s","c","box":[x,y,w,h]}...], the on-screen lines Vision recognised.
//
// One JSON line per sampled frame: {"clip","t","w","h","humans":[[x,y,w,h]...],"faces":[[x,y,w,h,q]...]}
// in DISPLAY orientation, normalised, origin TOP-LEFT (converted from Vision's bottom-left). Frames come from
// AVAssetImageGenerator with appliesPreferredTrackTransform, so rotated phone clips are upright.
// Boxes are evidence of people, never of who they are.
import Foundation
import AVFoundation
import Vision

func r4(_ x: CGFloat) -> Double { Double((x * 10000).rounded() / 10000) }

let a = CommandLine.arguments
guard a.count == 3 else { print("usage: vision_dense LIST OUT_JSONL"); exit(1) }
FileManager.default.createFile(atPath: a[2], contents: nil)
let out = try FileHandle(forWritingTo: URL(fileURLWithPath: a[2]))
for line in try String(contentsOfFile: a[1], encoding: .utf8).split(separator: "\n") {
    let p = line.split(separator: "\t").map(String.init)
    guard p.count >= 5, let t0 = Double(p[2]), let t1 = Double(p[3]), let fps = Double(p[4]), fps > 0 else { continue }
    let asset = AVURLAsset(url: URL(fileURLWithPath: p[1]))
    let gen = AVAssetImageGenerator(asset: asset)
    gen.appliesPreferredTrackTransform = true
    let wantText = p.count > 5 && p[5] == "text"
    gen.maximumSize = wantText ? CGSize(width: 1920, height: 1920) : CGSize(width: 960, height: 960)
    gen.requestedTimeToleranceBefore = CMTime(value: 1, timescale: 60)
    gen.requestedTimeToleranceAfter = CMTime(value: 1, timescale: 60)
    var t = t0
    while t <= t1 + 1e-6 {
        autoreleasepool {
            if let img = try? gen.copyCGImage(at: CMTime(seconds: t, preferredTimescale: 600), actualTime: nil) {
                let hr = VNDetectHumanRectanglesRequest(); hr.upperBodyOnly = false
                let fr = VNDetectFaceRectanglesRequest(); let fq = VNDetectFaceCaptureQualityRequest()
                let h = VNImageRequestHandler(cgImage: img, options: [:])
                var failed = false                   // a frame Vision could not read is not a frame without faces
                do { try h.perform([hr, fr]) } catch { failed = true }
                if let f = fr.results, !f.isEmpty { fq.inputFaceObservations = f; try? h.perform([fq]) }
                let humans = (hr.results ?? []).map { b -> [Double] in
                    let r = b.boundingBox; return [r4(r.minX), r4(1 - r.maxY), r4(r.width), r4(r.height)] }
                let faces = (fq.results ?? fr.results ?? []).map { b -> [Double] in
                    let r = b.boundingBox
                    return [r4(r.minX), r4(1 - r.maxY), r4(r.width), r4(r.height), Double(b.faceCaptureQuality ?? 0)] }
                var rec: [String: Any] = ["clip": p[0], "t": (t * 1000).rounded() / 1000, "w": img.width, "h": img.height,
                                          "humans": humans, "faces": faces]
                if wantText {
                    let tr = VNRecognizeTextRequest(); tr.recognitionLevel = .accurate; tr.usesLanguageCorrection = false
                    do { try h.perform([tr]) } catch { failed = true }
                    rec["text"] = (tr.results ?? []).compactMap { o -> [String: Any]? in
                        guard let top = o.topCandidates(1).first, top.confidence >= 0.4 else { return nil }
                        let r = o.boundingBox
                        return ["s": top.string, "c": Double(top.confidence),
                                "box": [r4(r.minX), r4(1 - r.maxY), r4(r.width), r4(r.height)]] }
                }
                if failed { rec["failed"] = true }
                if let d = try? JSONSerialization.data(withJSONObject: rec) { out.write(d); out.write("\n".data(using: .utf8)!) }
            }
        }
        t += 1.0 / fps
    }
}
print("done")
