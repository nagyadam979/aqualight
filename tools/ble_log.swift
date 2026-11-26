// Passive AquaLight logger: listens to BLE advertisements and records the
// status packet (src/ble_broadcast.h). It never connects, pairs or writes, so
// it cannot disturb the lamps or hold their single connection slot.
//
//   swiftc -O tools/ble_log.swift -o /tmp/ble_log
//   /tmp/ble_log [--output diagnostics/ble-log.jsonl] [--every 60]
//   /tmp/ble_log --decode ffff01...   (decode one manufacturer-data hex string, no Bluetooth)
//
// One JSON object per line. A line is written when something other than the
// uptime and sample age changed, at least every --every seconds as a heartbeat,
// and with "gapSec" when a lamp was not heard for more than 30 s (it does not
// advertise while a phone is connected, or if it is off or out of range).
// "resetSuspected" means the uptime counter went backwards (wrap is excluded).
import Foundation
import CoreBluetooth

private let serviceID = CBUUID(string: "a9f00001-7e2a-4d76-9c43-819d9b3b6a10")
private let companyID: UInt16 = 0xFFFF
private let payloadSize = 12

struct Failure: Error { let message: String; init(_ m: String) { message = m } }

struct Status: Equatable {
    var clockValid: Bool, sensorOk: Bool, pwmOk: Bool, storageOk: Bool
    var mode: String
    var uptimeSec: Int
    var temperature: Decimal?, humidity: Decimal?  // Decimal: exact 0.01 steps in the JSON, no 20.719999…
    var warm: Int, cool: Int
    var sensorAgeSec: Int?
    var chipTemperature: Int?  // ESP32-C3 die temperature, whole °C

    // Everything except the two counters that change on every packet.
    func sameState(as other: Status) -> Bool {
        var a = self, b = other
        a.uptimeSec = 0; b.uptimeSec = 0; a.sensorAgeSec = nil; b.sensorAgeSec = nil
        a.chipTemperature = nil; b.chipTemperature = nil  // Drifts constantly; kept in each logged line.
        return a == b
    }
    var json: [String: Any] {
        var result: [String: Any] = [
            "clockValid": clockValid, "sensorOk": sensorOk, "pwmOk": pwmOk, "storageOk": storageOk,
            "mode": mode, "uptimeSec": uptimeSec, "warm": warm, "cool": cool,
            "temperature": temperature.map { NSDecimalNumber(decimal: $0) as Any } ?? NSNull(),
            "humidity": humidity.map { NSDecimalNumber(decimal: $0) as Any } ?? NSNull(),
            "sensorAgeSec": sensorAgeSec.map { $0 as Any } ?? NSNull(),
            "chipTemperature": chipTemperature.map { $0 as Any } ?? NSNull(),
        ]
        result["format"] = 1
        return result
    }
}

/// `data` is the CoreBluetooth manufacturer data: company ID (LE) then the payload.
func decode(_ data: Data) -> Status? {
    let b = [UInt8](data)
    guard b.count == 2 + payloadSize, UInt16(b[0]) | UInt16(b[1]) << 8 == companyID, b[2] == 1 else { return nil }
    let p = Array(b[2...])
    let flags = p[1]
    let modes = ["off", "manual", "auto", "unknown"]
    let t = Int16(bitPattern: UInt16(p[4]) | UInt16(p[5]) << 8)
    let h = UInt16(p[6]) | UInt16(p[7]) << 8
    guard p[8] <= 100, p[9] <= 100 else { return nil }
    return Status(
        clockValid: flags & 1 != 0, sensorOk: flags & 2 != 0, pwmOk: flags & 4 != 0, storageOk: flags & 8 != 0,
        mode: modes[Int(flags >> 4) & 3],
        uptimeSec: Int(UInt16(p[2]) | UInt16(p[3]) << 8),
        temperature: t == Int16.min ? nil : Decimal(Int(t)) / 100,
        humidity: h == 0xFFFF ? nil : Decimal(Int(h)) / 100,
        warm: Int(p[8]), cool: Int(p[9]),
        sensorAgeSec: p[10] == 255 ? nil : Int(p[10]),
        chipTemperature: p[11] == 255 ? nil : Int(p[11]) - 40)
}

func hexData(_ text: String) -> Data? {
    let chars = Array(text.lowercased())
    guard chars.count % 2 == 0 else { return nil }
    var out = Data()
    for i in stride(from: 0, to: chars.count, by: 2) {
        guard let byte = UInt8(String(chars[i...i+1]), radix: 16) else { return nil }
        out.append(byte)
    }
    return out
}

func line(_ object: [String: Any]) -> String {
    let data = try! JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
    return String(data: data, encoding: .utf8)!
}

struct Options {
    var output: URL?
    var every = 60.0
    init() throws {
        let a = Array(CommandLine.arguments.dropFirst())
        var i = 0
        while i < a.count {
            guard i + 1 < a.count else { throw Failure("Argumentum hiányzik.") }
            switch a[i] {
            case "--output":
                let cwd = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
                let base = cwd.appendingPathComponent("diagnostics", isDirectory: true).standardizedFileURL
                let candidate = URL(fileURLWithPath: a[i+1], relativeTo: cwd).standardizedFileURL
                guard candidate.deletingLastPathComponent().path == base.path else {
                    throw Failure("Az --output a repository diagnostics/ könyvtárának közvetlen fájlja legyen.")
                }
                output = candidate
            case "--every":
                guard let n = Double(a[i+1]), n >= 5, n <= 3600 else { throw Failure("A --every értéke 5 és 3600 másodperc közé essen.") }
                every = n
            default: throw Failure("Használat: ble_log [--output diagnostics/fájl.jsonl] [--every MP] | --decode HEX")
            }
            i += 2
        }
    }
}

final class Logger: NSObject, CBCentralManagerDelegate {
    struct Seen { var status: Status; var heardAt: Date; var loggedAt: Date }
    let options: Options
    var central: CBCentralManager!
    var seen: [UUID: Seen] = [:]
    var handle: FileHandle?
    let stamp: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime]; f.timeZone = .current; return f
    }()

    init(options: Options) throws {
        self.options = options
        super.init()
        if let url = options.output {
            if !FileManager.default.fileExists(atPath: url.path) {
                guard FileManager.default.createFile(atPath: url.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
                    throw Failure("A naplófájl nem hozható létre.")
                }
            }
            handle = try FileHandle(forWritingTo: url)
            try handle?.seekToEnd()
        }
        central = CBCentralManager(delegate: self, queue: nil)
    }

    func emit(_ object: [String: Any]) {
        let text = line(object) + "\n"
        FileHandle.standardOutput.write(Data(text.utf8))
        handle?.write(Data(text.utf8))
    }

    func centralManagerDidUpdateState(_ central: CBCentralManager) {
        switch central.state {
        case .poweredOn:
            central.scanForPeripherals(withServices: [serviceID], options: [CBCentralManagerScanOptionAllowDuplicatesKey: true])
            FileHandle.standardError.write(Data("Figyelés indul; megszakítás: Ctrl+C.\n".utf8))
        case .unauthorized: fail("A Bluetooth-hozzáférés nincs engedélyezve a terminálnak (Rendszerbeállítások → Adatvédelem).")
        case .poweredOff: fail("A Bluetooth ki van kapcsolva.")
        case .unsupported: fail("Ez a gép nem támogatja a Bluetooth LE-t.")
        default: break
        }
    }

    func fail(_ message: String) {
        FileHandle.standardError.write(Data((message + "\n").utf8)); exit(2)
    }

    func centralManager(_ central: CBCentralManager, didDiscover peripheral: CBPeripheral,
                        advertisementData: [String: Any], rssi RSSI: NSNumber) {
        guard let manufacturer = advertisementData[CBAdvertisementDataManufacturerDataKey] as? Data,
              let status = decode(manufacturer) else { return }
        let now = Date()
        let name = (advertisementData[CBAdvertisementDataLocalNameKey] as? String) ?? peripheral.name ?? "?"
        let id = peripheral.identifier
        var object: [String: Any] = ["t": stamp.string(from: now), "device": name, "rssi": RSSI.intValue, "status": status.json]
        if let previous = seen[id] {
            let gap = now.timeIntervalSince(previous.heardAt)
            let changed = !status.sameState(as: previous.status)
            let heartbeat = now.timeIntervalSince(previous.loggedAt) >= options.every
            let wrapped = previous.status.uptimeSec > 65536 - 120 && status.uptimeSec < 120
            let reset = status.uptimeSec < previous.status.uptimeSec && !wrapped
            seen[id] = Seen(status: status, heardAt: now, loggedAt: (changed || heartbeat || gap > 30 || reset) ? now : previous.loggedAt)
            guard changed || heartbeat || gap > 30 || reset else { return }
            if gap > 30 { object["gapSec"] = Int(gap.rounded()) }
            if reset { object["resetSuspected"] = true }
        } else {
            seen[id] = Seen(status: status, heardAt: now, loggedAt: now)
            object["first"] = true
        }
        emit(object)
    }
}

do {
    let args = Array(CommandLine.arguments.dropFirst())
    if args.count == 2, args[0] == "--decode" {
        guard let data = hexData(args[1]), let status = decode(data) else { throw Failure("Érvénytelen csomag.") }
        print(line(status.json)); exit(0)
    }
    let logger = try Logger(options: try Options())
    signal(SIGINT, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
    source.setEventHandler { logger.handle?.closeFile(); exit(0) }
    source.resume()
    RunLoop.main.run()
} catch let error as Failure {
    FileHandle.standardError.write(Data((error.message + "\n").utf8)); exit(2)
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8)); exit(2)
}
