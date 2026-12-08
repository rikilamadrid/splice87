// photos_kit: read-only PhotoKit access for SPLICE 87, the ONE Photos helper (swift_tools.py compiles and caches it;
// photos_lib.py wraps it for photos_verify.py, photos_import.py and media_catalog.py).
//
//   photos_kit status                                   authorization as JSON; never prompts
//   photos_kit index --out FILE [--progress-every N]    JSON array of original resources; no network
//   photos_kit hash --id ID --size BYTES [--timeout S]  streams ONE resource into SHA-256; writes no file
//   photos_kit export --id ID --size BYTES --out DIR [--name NAME] [--timeout S]
//                                                       writes ONE original resource (network allowed) to DIR/NAME
//
// index rows: {id, name, type, size, local, date, media, dur}. size and local come from undocumented resource keys
// ("fileSize", "locallyAvailable"): null means unknown. Only original resource types are listed (photo, video,
// fullSizePhoto, fullSizeVideo, alternatePhoto); edits are never compared.
// hash prints "<sha256> <bytes>" and exits 0 ok; 1 error (network, iCloud unavailable, cancelled, throttled,
// timeout: retry later, never a mismatch); 2 asset or resource of that size not found; 3 no Photos access;
// 64 usage error. Subcommands are dispatched by name; none writes inside a .photoslibrary package.
// export (media_catalog.py fetch) writes a hidden temporary name in DIR with PHAssetResourceManager.writeData, checks
// the byte count, makes the file read-only (0444) and publishes it exclusively under NAME (default: the resource's
// original file name) with an exclusive rename, which needs no hard-link support. Prints "<path> <bytes>". Same exit codes as
// hash; 64 also for a destination inside a .photoslibrary package or a NAME with a path separator. An existing NAME
// is never replaced or accepted (exit 1, also when it appears during the download): media_catalog.py verifies an
// existing copy by SHA-256 (`hash`) before adopting it.
// The output of index contains personal identifiers: keep it private, never commit it.
//
// Authorization is only ever read (PHPhotoLibrary.authorizationStatus(for: .readWrite)), never requested:
// a request would show a dialog that a non-interactive agent cannot answer.
import CryptoKit
import Darwin
import Foundation
import Photos

let ORIGINAL_TYPES: Set<PHAssetResourceType> = [.photo, .video, .fullSizePhoto, .fullSizeVideo, .alternatePhoto]

func fail(_ message: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(code)
}

func usage() -> Never {
    fail("usage: photos_kit status | index --out FILE [--progress-every N] | hash --id ID --size BYTES [--timeout SECONDS]"
         + " | export --id ID --size BYTES --out DIR [--name NAME] [--timeout SECONDS]", 64)
}

func option(_ args: [String], _ name: String) -> String? {
    guard let i = args.firstIndex(of: name) else { return nil }
    guard i + 1 < args.count else { usage() }
    return args[i + 1]
}

func statusName(_ s: PHAuthorizationStatus) -> String {
    switch s {
    case .notDetermined: return "not-determined"
    case .restricted: return "restricted"
    case .denied: return "denied"
    case .authorized: return "authorized"
    case .limited: return "limited"
    @unknown default: return "unknown"
    }
}

func requireAccess() -> PHAuthorizationStatus {
    let s = PHPhotoLibrary.authorizationStatus(for: .readWrite)
    guard s == .authorized || s == .limited else {
        fail("no Photos access (status \(s.rawValue) \(statusName(s))): grant it in System Settings > Privacy & Security > Photos", 3)
    }
    return s
}

func number(_ r: PHAssetResource, _ key: String) -> NSNumber? {
    // undocumented keys: responds(to:) guards against an exception if Apple removes them
    guard r.responds(to: NSSelectorFromString(key)) else { return nil }
    return r.value(forKey: key) as? NSNumber
}

func size(_ r: PHAssetResource) -> Int64? {
    guard let n = number(r, "fileSize") else { return nil }
    let v = n.int64Value
    return v > 0 ? v : nil
}

func status() {
    let s = PHPhotoLibrary.authorizationStatus(for: .readWrite)
    let doc: [String: Any] = ["status": s.rawValue, "name": statusName(s),
                              "access": s == .authorized || s == .limited, "limited": s == .limited]
    guard let data = try? JSONSerialization.data(withJSONObject: doc, options: [.sortedKeys]) else { fail("cannot encode status", 1) }
    print(String(data: data, encoding: .utf8) ?? "{}")
}

func refuseLibrary(_ path: String) {
    if URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().pathComponents
        .contains(where: { $0.lowercased().hasSuffix(".photoslibrary") }) {
        fail("REFUSING: \(path) is inside a Photos library package", 64)
    }
}

func index(_ args: [String]) {
    guard let out = option(args, "--out") else { usage() }
    let every = Int(option(args, "--progress-every") ?? "1000") ?? 1000
    refuseLibrary(out)
    _ = requireAccess()
    var rows: [[String: Any]] = []
    var assets = 0
    let fetched = PHAsset.fetchAssets(with: PHFetchOptions())
    let total = fetched.count
    fetched.enumerateObjects { a, _, _ in
        assets += 1
        for r in PHAssetResource.assetResources(for: a) where ORIGINAL_TYPES.contains(r.type) {
            var row: [String: Any] = ["id": a.localIdentifier, "name": r.originalFilename, "type": r.type.rawValue,
                                      "media": a.mediaType.rawValue, "dur": a.duration]
            row["size"] = size(r).map { NSNumber(value: $0) } ?? NSNull()
            row["local"] = number(r, "locallyAvailable").map { NSNumber(value: $0.boolValue) } ?? NSNull()
            row["date"] = a.creationDate.map { NSNumber(value: $0.timeIntervalSince1970) } ?? NSNull()
            rows.append(row)
        }
        if every > 0 && assets % every == 0 {
            FileHandle.standardError.write("progress assets=\(assets)/\(total) resources=\(rows.count)\n".data(using: .utf8)!)
        }
    }
    FileHandle.standardError.write("progress assets=\(assets)/\(total) resources=\(rows.count) done\n".data(using: .utf8)!)
    guard let data = try? JSONSerialization.data(withJSONObject: rows) else { fail("cannot encode the index", 1) }
    let url = URL(fileURLWithPath: out)
    let tmp = url.deletingLastPathComponent().appendingPathComponent(".\(url.lastPathComponent).\(getpid()).tmp")
    do {
        try data.write(to: tmp, options: [.atomic])
        _ = try? FileManager.default.removeItem(at: url)
        try FileManager.default.moveItem(at: tmp, to: url)
    } catch {
        _ = try? FileManager.default.removeItem(at: tmp)
        fail("cannot write \(out): \(error.localizedDescription)", 1)
    }
}

final class Digest: @unchecked Sendable {
    private let lock = NSLock()
    private var h = SHA256()
    private(set) var bytes: Int64 = 0
    var error: Error?
    func add(_ d: Data) { lock.lock(); h.update(data: d); bytes += Int64(d.count); lock.unlock() }
    func hex() -> String { lock.lock(); defer { lock.unlock() }; return h.finalize().map { String(format: "%02x", $0) }.joined() }
}

func hash(_ args: [String]) {
    guard let id = option(args, "--id"), let want = Int64(option(args, "--size") ?? ""), want > 0 else { usage() }
    let timeout = Double(option(args, "--timeout") ?? "0") ?? 0
    _ = requireAccess()
    guard let a = PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil).firstObject else { fail("asset not found", 2) }
    guard let r = PHAssetResource.assetResources(for: a).first(where: { ORIGINAL_TYPES.contains($0.type) && size($0) == want })
    else { fail("no original resource of that size", 2) }
    let o = PHAssetResourceRequestOptions()
    o.isNetworkAccessAllowed = true
    let d = Digest()
    let sem = DispatchSemaphore(value: 0)
    let req = PHAssetResourceManager.default().requestData(for: r, options: o, dataReceivedHandler: { d.add($0) },
                                                           completionHandler: { d.error = $0; sem.signal() })
    if timeout > 0 {
        if sem.wait(timeout: .now() + timeout) == .timedOut {
            PHAssetResourceManager.default().cancelDataRequest(req)
            fail("error: timed out after \(Int(timeout)) s (\(d.bytes) bytes received)", 1)
        }
    } else {
        sem.wait()
    }
    if let e = d.error { fail("error: \(e.localizedDescription)", 1) }
    if d.bytes != want { fail("error: received \(d.bytes) bytes, expected \(want)", 1) }
    print(d.hex(), d.bytes)
}

final class Outcome: @unchecked Sendable {
    var error: Error?
}

func export(_ args: [String]) {
    guard let id = option(args, "--id"), let want = Int64(option(args, "--size") ?? ""), want > 0,
          let outDir = option(args, "--out") else { usage() }
    let timeout = Double(option(args, "--timeout") ?? "0") ?? 0
    refuseLibrary(outDir)
    if let n = option(args, "--name"), n.isEmpty || n.contains("/") || n.hasPrefix(".") {
        fail("REFUSING: --name must be a plain file name", 64)
    }
    _ = requireAccess()
    guard let a = PHAsset.fetchAssets(withLocalIdentifiers: [id], options: nil).firstObject else { fail("asset not found", 2) }
    guard let r = PHAssetResource.assetResources(for: a).first(where: { ORIGINAL_TYPES.contains($0.type) && size($0) == want })
    else { fail("no original resource of that size", 2) }
    let name = option(args, "--name") ?? r.originalFilename
    let fm = FileManager.default
    let dir = URL(fileURLWithPath: outDir)
    let expectedDevice = option(args, "--out-device")
    let expectedInode = option(args, "--out-inode")
    func verifyDirectory() {
        var current = stat()
        guard lstat(dir.path, &current) == 0,
              (current.st_mode & S_IFMT) == S_IFDIR,
              expectedDevice == String(current.st_dev), expectedInode == String(current.st_ino) else {
            fail("error: the export directory disappeared or changed; reconnect the working volume", 1)
        }
    }
    if expectedDevice != nil || expectedInode != nil {
        verifyDirectory()
    } else {
        do { try fm.createDirectory(at: dir, withIntermediateDirectories: true) } catch {
            fail("error: cannot create \(outDir): \(error.localizedDescription)", 1)
        }
    }
    let final = dir.appendingPathComponent(name)
    var st = stat()
    if lstat(final.path, &st) == 0 {                    // checked again by the exclusive rename below
        fail("error: \(final.path) exists; not overwritten (verify it by hash before adopting it)", 1)
    }
    let tmp = dir.appendingPathComponent(".\(name).\(getpid()).part")
    _ = try? fm.removeItem(at: tmp)
    let o = PHAssetResourceRequestOptions()
    o.isNetworkAccessAllowed = true                     // iCloud-only originals are downloaded by Photos
    let done = Outcome()
    let sem = DispatchSemaphore(value: 0)
    PHAssetResourceManager.default().writeData(for: r, toFile: tmp, options: o) { done.error = $0; sem.signal() }
    if timeout > 0 && sem.wait(timeout: .now() + timeout) == .timedOut {
        _ = try? fm.removeItem(at: tmp)
        fail("error: timed out after \(Int(timeout)) s", 1)
    } else if timeout <= 0 {
        sem.wait()
    }
    if let e = done.error { _ = try? fm.removeItem(at: tmp); fail("error: \(e.localizedDescription)", 1) }
    if expectedDevice != nil { verifyDirectory() }
    let got = ((try? fm.attributesOfItem(atPath: tmp.path))?[.size] as? NSNumber)?.int64Value ?? -1
    if got != want { _ = try? fm.removeItem(at: tmp); fail("error: wrote \(got) bytes, expected \(want)", 1) }
    if chmod(tmp.path, 0o444) != 0 {
        let e = errno; _ = unlink(tmp.path)
        fail("error: cannot make \(tmp.path) read-only: \(String(cString: strerror(e)))", 1)
    }
    // Both names are on the same volume. An exclusive rename also works without hard links.
    if renamex_np(tmp.path, final.path, UInt32(RENAME_EXCL)) != 0 {
        let e = errno; _ = unlink(tmp.path)
        fail(e == EEXIST ? "error: \(final.path) exists; not overwritten"
                         : "error: cannot publish \(final.path): \(String(cString: strerror(e)))", 1)
    }
    print(final.path, want)
}

let args = Array(CommandLine.arguments.dropFirst())
guard let command = args.first else { usage() }
switch command {
case "status": status()
case "index": index(args)
case "hash": hash(args)
case "export": export(args)
default: usage()
}
exit(0)
