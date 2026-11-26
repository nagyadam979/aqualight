import Foundation
import CoreBluetooth
import Darwin

private let serviceID = CBUUID(string: "a9f00001-7e2a-4d76-9c43-819d9b3b6a10")
private let rxID = CBUUID(string: "a9f00002-7e2a-4d76-9c43-819d9b3b6a10")
private let txID = CBUUID(string: "a9f00003-7e2a-4d76-9c43-819d9b3b6a10")
private let infoID = CBUUID(string: "a9f00004-7e2a-4d76-9c43-819d9b3b6a10")
private let header = 10

struct Options {
    let channels: Int
    let samples: Int
    let interval: Int
    let outputs: [String]?
    init() throws {
        let a = Array(CommandLine.arguments.dropFirst())
        var ch: Int?, out: String?, count = 1, delay = 5, i = 0
        while i < a.count {
            guard i + 1 < a.count else { throw Failure("Argumentum hiányzik.") }
            switch a[i] {
            case "--channels": guard ch == nil, let n = Int(a[i+1]), n == 1 || n == 2 else { throw Failure("A --channels értéke 1 vagy 2 legyen.") }; ch = n
            case "--output": guard out == nil else { throw Failure("A --output csak egyszer adható meg.") }; out = a[i+1]
            case "--samples": guard let n = Int(a[i+1]), (1...60).contains(n) else { throw Failure("A --samples értéke 1 és 60 közé essen.") }; count = n
            case "--interval": guard let n = Int(a[i+1]), (1...60).contains(n) else { throw Failure("A --interval értéke 1 és 60 közé essen.") }; delay = n
            default: throw Failure("Használat: ble_status --channels 1|2 [--samples N] [--interval S] [--output diagnostics/fájl.json]")
            }
            i += 2
        }
        guard let c = ch else { throw Failure("Kötelező: --channels 1 vagy 2.") }
        channels = c; samples = count; interval = delay
        if let out {
            let base = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true).appendingPathComponent("diagnostics", isDirectory: true).standardizedFileURL
            let candidate = URL(fileURLWithPath: out, relativeTo: URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)).standardizedFileURL
            guard candidate.deletingLastPathComponent().path == base.path, candidate.lastPathComponent != "." else {
                throw Failure("Az --output a repository diagnostics/ könyvtárának közvetlen fájlja legyen.")
            }
            let ext = candidate.pathExtension.isEmpty ? "json" : candidate.pathExtension
            let stem = candidate.deletingPathExtension().path
            let paths = (1...count).map { n in n == 1 ? candidate.path : "\(stem)-\(String(format: "%03d", n)).\(ext)" }
            for path in paths where FileManager.default.fileExists(atPath: path) { throw Failure("A tervezett --output fájl már létezik; felülírás nem engedélyezett.") }
            outputs = paths
        } else { outputs = nil }
    }
}
struct Failure: Error { let message: String; init(_ m: String) { message = m } }

final class Runner: NSObject, CBCentralManagerDelegate, CBPeripheralDelegate {
    let options: Options
    var central: CBCentralManager!
    var peripheral: CBPeripheral?
    var rx: CBCharacteristic?, tx: CBCharacteristic?, info: CBCharacteristic?
    var maxFrame = 0, maxRequest = 0
    var sentFrames = 0, acknowledgedFrames = 0, receivedFrames = 0, receivedBytes = 0
    var requestSentFrames = 0, requestReceivedFrames = 0, requestReceivedBytes = 0
    var response = Data(), responseTotal = 0
    var maxResponse = 0
    let started = ProcessInfo.processInfo.systemUptime
    var requestTimer: Timer?
    var phase = "Bluetooth inicializálása"
    var finished = false
    var disconnectReason = "sikeres lekérés után bontva"
    var requestWriteDone = false
    var setupComplete = false
    var sample = 0, requestID = 0
    let requestedName: String

    init(_ options: Options) {
        self.options = options
        requestedName = options.channels == 2 ? "AquaTerrarium" : "Aqua szalag"
        super.init()
        central = CBCentralManager(delegate: self, queue: .main,
            options: [CBCentralManagerOptionShowPowerAlertKey: false])
        Timer.scheduledTimer(withTimeInterval: 45, repeats: false) { [weak self] _ in
            guard let self, !self.finished, !self.setupComplete else { return }
            self.fail("A keresés vagy kapcsolódás 45 másodperc alatt nem fejeződött be.")
        }
    }
    func log(_ s: String) { FileHandle.standardError.write(Data((s + "\n").utf8)) }
    func transition(_ next: String) { phase = next; log("Fázis: \(next)") }
    func errorDetail(_ error: Error?) -> String {
        guard let error else { return "nincs további ok" }
        let e = error as NSError
        return "\(e.domain) code \(e.code): \(e.localizedDescription)"
    }
    func fail(_ message: String) {
        guard !finished else { return }; finished = true
        exitCode = 1
        requestTimer?.invalidate()
        central?.stopScan()
        disconnectReason = "sikertelen próba után saját bontás"
        log("Hiba: \(message)")
        log("Átvitel: \(sentFrames) elküldött, \(acknowledgedFrames) GATT ACK, \(receivedFrames) fogadott keret; \(receivedBytes) bájt.")
        if let p = peripheral {
            central.cancelPeripheralConnection(p)
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { exit(1) }
        } else { exit(1) }
    }
    func centralManagerDidUpdateState(_ c: CBCentralManager) {
        guard !finished else { return }
        switch c.state {
        // Discover by the exact device name below. A damaged advertisement can
        // omit the service UUID; service discovery and protected INFO still
        // validate the target before any application request is sent.
        case .poweredOn: transition("scan"); c.scanForPeripherals(withServices: nil, options: [CBCentralManagerScanOptionAllowDuplicatesKey: false])
        case .unauthorized: fail("A macOS nem engedélyezi a Bluetooth-hozzáférést az alkalmazásnak.")
        case .poweredOff: fail("A Mac Bluetooth rádiója ki van kapcsolva.")
        case .unsupported: fail("Ez a Mac nem támogatja a CoreBluetooth használatát.")
        case .resetting: break
        case .unknown: break // 45 s watchdog bounds this state.
        @unknown default: fail("Ismeretlen Bluetooth-állapot.")
        }
    }
    func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral, advertisementData: [String: Any], rssi: NSNumber) {
        guard !finished, phase == "scan" else { return }
        let name = (advertisementData[CBAdvertisementDataLocalNameKey] as? String) ?? p.name ?? ""
        guard name.localizedCaseInsensitiveCompare(requestedName) == .orderedSame else { return }
        transition("found: \(requestedName)"); transition("connect"); c.stopScan(); peripheral = p; p.delegate = self; c.connect(p, options: nil)
    }
    func centralManager(_ c: CBCentralManager, didConnect p: CBPeripheral) {
        guard !finished else { c.cancelPeripheralConnection(p); return }
        transition("connected"); transition("service discovery"); p.discoverServices([serviceID])
    }
    func centralManager(_ c: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) { fail("BLE-kapcsolódás nem sikerült: \(errorDetail(error)).") }
    func centralManager(_ c: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) {
        if finished {
            if let error { disconnectReason = errorDetail(error) }
            if exitCode == 0 { printSummary() }
            else { log("Bontás: \(disconnectReason); eltelt idő \(String(format: "%.2f", ProcessInfo.processInfo.systemUptime - started)) s; \(sentFrames) küldött és \(receivedFrames) fogadott keret; \(receivedBytes) válaszbyte.") }
            exit(exitCode)
        } else { fail("Kapcsolat váratlanul megszakadt: \(errorDetail(error)).") }
    }
    var exitCode: Int32 = 0
    func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        guard !finished else { return }
        if let error { fail("Service-felderítés sikertelen: \(errorDetail(error))"); return }
        guard let s = p.services?.first(where: { $0.uuid == serviceID }) else { fail("A kiválasztott eszközön nincs AquaLight service."); return }
        p.discoverCharacteristics([rxID, txID, infoID], for: s)
    }
    func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
        guard !finished else { return }
        if let error { fail("BLE karakterisztikák felderítése sikertelen: \(errorDetail(error))"); return }
        guard let cs = s.characteristics, let r = cs.first(where: {$0.uuid == rxID}), let t = cs.first(where: {$0.uuid == txID}), let inf = cs.first(where: {$0.uuid == infoID}) else { fail("Hiányzik egy szükséges AquaLight karakterisztika."); return }
        rx = r; tx = t; info = inf; transition("INFO before notify"); p.readValue(for: inf)
    }
    func peripheral(_ p: CBPeripheral, didUpdateNotificationStateFor ch: CBCharacteristic, error: Error?) {
        guard ch.uuid == txID, !finished else { return }
        if let error { fail("TX értesítések feliratkozása sikertelen: \(errorDetail(error))"); return }
        if !ch.isNotifying && phase == "TX notify reset" {
            transition("TX notify after reset")
            p.setNotifyValue(true, for: ch)
            return
        }
        guard ch.isNotifying else { fail("TX értesítések nem aktiválódtak."); return }
        setupComplete = true; beginRequest()
    }
    func peripheral(_ p: CBPeripheral, didUpdateValueFor ch: CBCharacteristic, error: Error?) {
        guard !finished else { return }
        if let error { fail("BLE olvasási hiba (védett INFO esetén ellenőrizd a macOS párosítási folyamatát): \(errorDetail(error))"); return }
        guard let data = ch.value else { fail("Üres BLE-adat érkezett."); return }
        if ch.uuid == infoID { handleInfo(data); return }
        if ch.uuid == txID { handleFrame(data) }
    }
    func handleInfo(_ data: Data) {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let proto = obj["protocol"] as? Int, proto == 2, (obj["auth"] as? String) == "hmac-sha256",
              let mf = obj["maxFrame"] as? Int, (20...180).contains(mf),
              let req = obj["requestLimit"] as? Int, (1...2048).contains(req),
              let resp = obj["responseLimit"] as? Int, (1...6144).contains(resp),
              let ch = obj["channels"] as? Int, ch == options.channels,
              let version = obj["version"] as? String, !version.isEmpty, version.count <= 64 else {
            fail("Az INFO-protokoll hibás, nem támogatott vagy a kért csatornaszám eltér."); return
        }
        maxFrame = mf; maxRequest = req; maxResponse = resp
        log("INFO: \(ch) csatorna, verzió \(version), maxFrame \(mf).")
        // Reconnects can report notifications enabled while delivering no frames.
        // Authenticate first, then establish a fresh subscription before any GET.
        transition("TX notify reset")
        if let p = peripheral, let tx { p.setNotifyValue(false, for: tx) }
    }
    func beginRequest() {
        guard !finished else { return }
        sample += 1; requestID = sample
        response = Data(); responseTotal = 0; requestReceivedBytes = 0; requestReceivedFrames = 0; requestSentFrames = 0; requestWriteDone = false
        transition("GET /api/state sample \(sample)/\(options.samples)")
        requestTimer?.invalidate()
        requestTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: false) { [weak self] _ in self?.fail("A GET /api/state tranzakció túllépte a 60 másodperces határidőt.") }
        let body: [String: String] = ["method":"GET", "path":"/api/state", "form":""]
        // Protocol 2: reads need no key. The 64-character MAC field is all zeros (unsigned).
        guard let json = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys]) else { fail("Az állapotkérés nem készült el."); return }
        let payload = Data(String(repeating: "0", count: 64).utf8) + json
        guard payload.count <= maxRequest, payload.count <= 2048 else { fail("Az állapotkérés mérete érvénytelen."); return }
        send(payload)
    }
    func send(_ payload: Data) {
        guard let p = peripheral, let rx else { fail("Nincs aktív RX karakterisztika."); return }
        let chunkSize = maxFrame - header
        guard chunkSize > 0, payload.count <= 2048 else { fail("Érvénytelen keretméret."); return }
        var offset = 0
        func next() {
            guard !finished else { return }
            if offset == payload.count { requestWriteDone = true; maybeComplete(); return }
            let count = min(chunkSize, payload.count - offset)
            var d = Data([1, 1]); append16(requestID, to: &d); append16(offset, to: &d); append16(payload.count, to: &d); append16(count, to: &d)
            d.append(payload.subdata(in: offset..<(offset + count)))
            offset += count; sentFrames += 1; requestSentFrames += 1
            p.writeValue(d, for: rx, type: .withResponse)
        }
        writeContinuation = { next() }; next()
    }
    var writeContinuation: (() -> Void)?
    func peripheral(_ p: CBPeripheral, didWriteValueFor ch: CBCharacteristic, error: Error?) {
        guard ch.uuid == rxID, !finished else { return }
        if let error { fail("ACK-olt BLE-írás nem sikerült: \(errorDetail(error))"); return }
        acknowledgedFrames += 1
        log("GATT ACK: minta \(sample), összesen \(acknowledgedFrames) keret.")
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.005) { [weak self] in self?.writeContinuation?() }
    }
    func handleFrame(_ d: Data) {
        guard d.count >= header else { fail("Hiányos BLE-válaszkeret."); return }
        if read16(d, 2) != requestID { return }
        guard d.count <= maxFrame, d[0] == 1, d[1] == 2 else { fail("Hibás BLE-válaszkeret."); return }
        let id = read16(d, 2), off = read16(d, 4), total = read16(d, 6), count = read16(d, 8)
        guard id == requestID, count > 0, d.count == header + count, total > 0, total <= maxResponse,
              off == requestReceivedBytes, off <= total, count <= total - off,
              responseTotal == 0 || responseTotal == total else { fail("A válaszkeret hossza, ID-je vagy offsetje érvénytelen."); return }
        if responseTotal == 0 { responseTotal = total }
        if requestReceivedFrames == 0 { log("Első válaszkeret: minta \(sample), teljes válaszméret \(total) bájt.") }
        response.append(d.subdata(in: header..<d.count)); requestReceivedBytes += count; receivedBytes += count; receivedFrames += 1; requestReceivedFrames += 1
        if requestReceivedBytes == responseTotal { maybeComplete() }
    }
    func maybeComplete() {
        guard requestWriteDone, responseTotal > 0, requestReceivedBytes == responseTotal, !finished else { return }
        guard let obj = try? JSONSerialization.jsonObject(with: response) as? [String: Any],
              let status = obj["status"] as? Int, (100...599).contains(status),
              let body = obj["body"] as? [String: Any] else { fail("Az API-válasz JSON vagy státuszmezője hibás."); return }
        do { if let paths = options.outputs { try savePrivate(response, path: paths[sample - 1]) } }
        catch { fail("A diagnosztikai fájl mentése nem sikerült: \(error.localizedDescription)"); return }
        guard (200..<300).contains(status), (body["ok"] as? Bool) != false else { fail("Az API GET /api/state hibát jelzett: HTTP \(status)."); return }
        requestTimer?.invalidate()
        log("Minta \(sample): \(requestSentFrames) küldött / \(requestReceivedFrames) fogadott keret, \(requestReceivedBytes) válaszbyte.")
        if sample < options.samples {
            transition("wait \(options.interval)s before next sample")
            DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(options.interval)) { [weak self] in self?.beginRequest() }
        } else {
            exitCode = 0; finished = true; transition("disconnect"); central.cancelPeripheralConnection(peripheral!)
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                self.disconnectReason = "bontás kérve, callback nem érkezett"
                self.printSummary(); exit(0)
            }
        }
    }
    func printSummary() {
        guard !summaryPrinted else { return }; summaryPrinted = true
        let elapsed = ProcessInfo.processInfo.systemUptime - started
        print("Sikeres: \(options.samples) GET /api/state minta, \(options.channels) csatorna; összidő \(String(format: "%.2f", elapsed)) s; \(sentFrames) küldött és \(receivedFrames) fogadott keret; \(receivedBytes) válaszbyte; bontás: \(disconnectReason).")
    }
    var summaryPrinted = false
}

private func append16(_ n: Int, to d: inout Data) { d.append(UInt8(n & 255)); d.append(UInt8((n >> 8) & 255)) }
private func read16(_ d: Data, _ i: Int) -> Int { Int(d[i]) | (Int(d[i+1]) << 8) }
private func savePrivate(_ data: Data, path: String) throws {
    let candidate = URL(fileURLWithPath: path).standardizedFileURL
    let base = candidate.deletingLastPathComponent()
    try FileManager.default.createDirectory(at: base, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    var st = stat()
    guard lstat(base.path, &st) == 0, (st.st_mode & S_IFMT) == S_IFDIR, st.st_uid == geteuid() else {
        throw Failure("A diagnostics könyvtár nem biztonságos.")
    }
    guard chmod(base.path, 0o700) == 0 else { throw Failure("A diagnostics könyvtár jogosultsága nem állítható privátra.") }
    let fd = open(candidate.path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)
    guard fd >= 0 else { throw Failure("A célfájl már létezik vagy nem hozható létre kizárólagos, 0600 jogosultsággal.") }
    defer { close(fd) }
    try data.withUnsafeBytes { raw in
        var offset = 0
        while offset < raw.count {
            let n = write(fd, raw.baseAddress!.advanced(by: offset), raw.count - offset)
            if n <= 0 { throw Failure("Írási hiba.") }; offset += n
        }
    }
}

 do {
    let opts = try Options()
    let runner = Runner(opts)
    RunLoop.main.run()
    _ = runner
} catch let e as Failure { fputs("Hiba: \(e.message)\n", stderr); exit(2) }
