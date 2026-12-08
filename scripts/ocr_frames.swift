// On-screen text from still frames with macOS Vision (SPLICE87 skill). No dependencies.
// Usage: swift ocr_frames.swift FRAME.jpg [FRAME.jpg ...]   -> JSON on stdout
// Runs locally; nothing leaves the machine. Used by reference_fingerprint.py --ocr.
import Foundation
import Vision
import ImageIO

func zone(_ box: CGRect) -> String {
    // Vision's origin is bottom-left; midY near 0 is the bottom of the frame.
    let v = box.midY < 0.33 ? "lower" : (box.midY > 0.67 ? "upper" : "middle")
    let h = box.midX < 0.33 ? "left" : (box.midX > 0.67 ? "right" : "centre")
    return "\(v) \(h)"
}

var results: [[String: Any]] = []
for path in CommandLine.arguments.dropFirst() {
    var items: [[String: Any]] = []
    let url = URL(fileURLWithPath: path)
    if let src = CGImageSourceCreateWithURL(url as CFURL, nil),
       let image = CGImageSourceCreateImageAtIndex(src, 0, nil) {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false   // titles are often not English
        try? VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        for obs in request.results ?? [] {
            guard let top = obs.topCandidates(1).first, top.confidence >= 0.5 else { continue }
            items.append([
                "string": top.string,
                "confidence": (Double(top.confidence) * 100).rounded() / 100,
                "zone": zone(obs.boundingBox),
                "height_pct": (Double(obs.boundingBox.height) * 1000).rounded() / 10,
                "x_pct": (Double(obs.boundingBox.minX) * 1000).rounded() / 10,
                "y_from_top_pct": (Double(1 - obs.boundingBox.maxY) * 1000).rounded() / 10,
            ])
        }
    }
    results.append(["file": url.lastPathComponent, "text": items])
}
let data = try JSONSerialization.data(withJSONObject: results, options: [.sortedKeys])
print(String(data: data, encoding: .utf8)!)
