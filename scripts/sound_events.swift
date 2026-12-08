// On-device sound-event timeline with Apple SoundAnalysis, for the SPLICE87 skill. macOS only; no network,
// no model download.
//
//   swiftc -O sound_events.swift -o sound_events      (action_events.py --analyse compiles and caches it)
//   sound_events LIST OUT_JSONL        LIST lines: "CLIP<TAB>/path/to/audio.wav"
//
// One JSON line per clip: {"clip", "events":[{"t":sec,"c":{label:confidence,...}}]} for 1.5 s windows with 50 %
// overlap, keeping the labels useful for editing: cheering, applause, crowd, shouting, laughter, clapping,
// whistles, ball bounces, speech, music. Labels describe sounds, never who made them.
import Foundation
import SoundAnalysis
import AVFoundation

let KEEP: Set<String> = ["cheering", "applause", "crowd", "laughter", "baby_laughter", "giggling", "belly_laugh",
                         "chuckle_chortle", "children_shouting", "shout", "yell", "screaming", "whoop", "basketball_bounce",
                         "whistle", "referee_whistle", "speech", "music", "singing", "clapping", "cheer", "chatter"]

final class Obs: NSObject, SNResultsObserving {
    var events: [[String: Any]] = []
    var error: Error?
    func request(_ request: SNRequest, didFailWithError error: Error) { self.error = error }
    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let r = result as? SNClassificationResult else { return }
        var c: [String: Double] = [:]
        for k in r.classifications where k.confidence >= 0.15 && KEEP.contains(k.identifier) {
            c[k.identifier] = (k.confidence * 1000).rounded() / 1000
        }
        if !c.isEmpty { events.append(["t": (r.timeRange.start.seconds * 100).rounded() / 100, "c": c]) }
    }
}

let a = CommandLine.arguments
guard a.count == 3 else { print("usage: sound_events LIST OUT_JSONL"); exit(1) }
let lines = try String(contentsOfFile: a[1], encoding: .utf8).split(separator: "\n")
FileManager.default.createFile(atPath: a[2], contents: nil)
let out = try FileHandle(forWritingTo: URL(fileURLWithPath: a[2]))
for line in lines {
    let p = line.split(separator: "\t"); guard p.count == 2 else { continue }
    let clip = String(p[0]), url = URL(fileURLWithPath: String(p[1]))
    do {
        let an = try SNAudioFileAnalyzer(url: url)
        let req = try SNClassifySoundRequest(classifierIdentifier: .version1)
        req.windowDuration = CMTime(seconds: 1.5, preferredTimescale: 48000)
        req.overlapFactor = 0.5
        let o = Obs(); try an.add(req, withObserver: o); an.analyze()
        if let error = o.error { throw error }
        let d = try JSONSerialization.data(withJSONObject: ["clip": clip, "events": o.events])
        out.write(d); out.write("\n".data(using: .utf8)!)
    } catch { FileHandle.standardError.write("\(clip): \(error)\n".data(using: .utf8)!) }
}
print("done")
