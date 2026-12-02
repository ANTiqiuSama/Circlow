import Foundation

/// Reads `\n`-terminated JSON objects from a file descriptor on a
/// background thread until end of file.
final class LineReader: @unchecked Sendable {
    private let fd: Int32
    private let onJSON: @Sendable (JSON) -> Void
    private let queue = DispatchQueue(label: "circlow.engine.stdout", qos: .userInitiated)
    private var retained: AnyObject?

    init(fileDescriptor: Int32, onJSON: @escaping @Sendable (JSON) -> Void) {
        self.fd = fileDescriptor
        self.onJSON = onJSON
    }

    /// Keeps an object (the pipe's FileHandle) alive while reading.
    func retain(_ object: AnyObject) {
        retained = object
    }

    func start() {
        queue.async { [self] in
            self.run()
        }
    }

    private func run() {
        var buffer = Data()
        var chunk = [UInt8](repeating: 0, count: 64 * 1024)
        while true {
            let count = chunk.withUnsafeMutableBytes { read(fd, $0.baseAddress, $0.count) }
            if count < 0 {
                if errno == EINTR { continue }
                break
            }
            if count == 0 { break }
            buffer.append(contentsOf: chunk[0..<count])
            while let newline = buffer.firstIndex(of: 0x0A) {
                let line = buffer[buffer.startIndex..<newline]
                buffer.removeSubrange(buffer.startIndex...newline)
                handle(Data(line))
            }
        }
        if !buffer.isEmpty { handle(buffer) }
        retained = nil
    }

    private func handle(_ line: Data) {
        guard line.contains(where: { $0 != 0x20 && $0 != 0x0D && $0 != 0x09 }) else { return }
        if let json = JSON.parse(line), json.isObject {
            onJSON(json)
        } else {
            let text = String(decoding: line.prefix(200), as: UTF8.self)
            Log.debug("ignored non-JSON line from engine: \(text)")
        }
    }
}
