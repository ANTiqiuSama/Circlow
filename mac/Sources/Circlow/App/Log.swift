import Foundation

/// Lines on stderr. `CIRCLOW_DEBUG=1` adds one line per engine message.
enum Log {
    static let debugEnabled = ProcessInfo.processInfo.environment["CIRCLOW_DEBUG"] == "1"

    static func info(_ message: String) {
        write("[circlow] \(message)")
    }

    static func debug(_ message: @autoclosure () -> String) {
        guard debugEnabled else { return }
        write("[circlow] \(message())")
    }

    private static func write(_ line: String) {
        FileHandle.standardError.write(Data((line + "\n").utf8))
    }
}
