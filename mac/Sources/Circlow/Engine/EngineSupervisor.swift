import Foundation

/// How to start the engine: the bundled `circlow-engine --engine`, or the
/// shell command in `CIRCLOW_ENGINE_CMD` (development).
struct EngineLaunch {
    let executable: URL
    let arguments: [String]

    static func resolve() -> EngineLaunch {
        let env = ProcessInfo.processInfo.environment
        if let command = env["CIRCLOW_ENGINE_CMD"], !command.trimmingCharacters(in: .whitespaces).isEmpty {
            return EngineLaunch(executable: URL(fileURLWithPath: "/bin/sh"), arguments: ["-c", command])
        }
        let binary = Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/circlow-engine")
        return EngineLaunch(executable: binary, arguments: ["--engine"])
    }

    var display: String { ([executable.path] + arguments).joined(separator: " ") }
}

/// Runs the engine as a child process: JSON lines in on stdin, out on
/// stdout. Restarts it with backoff when it exits unexpectedly.
@MainActor
final class EngineSupervisor {
    /// A decoded message from the engine (main thread).
    var onDisconnect: (TimeInterval) -> Void = { _ in }
    var onMessage: (JSON) -> Void = { _ in }
    /// The engine exited with code 3: another copy of 环流 is running.
    var onAnotherCopy: () -> Void = {}

    private let launch: EngineLaunch
    private let writeQueue = DispatchQueue(label: "circlow.engine.stdin")
    private var process: Process?
    private var stdin: FileHandle?
    private var reader: LineReader?
    private var generation = 0
    private var startedAt = Date.distantPast
    private var backoff: TimeInterval = 2
    private var restartWork: DispatchWorkItem?
    private var expectingExit = false
    private var stopCompletion: (() -> Void)?

    init(launch: EngineLaunch = .resolve()) {
        self.launch = launch
    }

    var isRunning: Bool { process?.isRunning ?? false }

    func start() {
        guard process == nil, !expectingExit else { return }
        restartWork = nil

        let child = Process()
        child.executableURL = launch.executable
        child.arguments = launch.arguments
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        child.environment = env

        let input = Pipe()
        let output = Pipe()
        child.standardInput = input
        child.standardOutput = output
        child.standardError = Self.stderrLog() ?? FileHandle.nullDevice

        generation += 1
        let gen = generation
        child.terminationHandler = { [weak self] proc in
            let status = proc.terminationStatus
            let reason = proc.terminationReason
            DispatchQueue.main.async {
                self?.didExit(generation: gen, status: status, reason: reason)
            }
        }

        do {
            try child.run()
        } catch {
            Log.info("engine failed to start (\(launch.display)): \(error.localizedDescription)")
            scheduleRestart()
            return
        }
        Log.debug("engine started pid=\(child.processIdentifier): \(launch.display)")

        process = child
        stdin = input.fileHandleForWriting
        startedAt = Date()

        let reader = LineReader(fileDescriptor: output.fileHandleForReading.fileDescriptor) { [weak self] json in
            DispatchQueue.main.async {
                guard let self, gen == self.generation, self.process != nil else { return }
                self.onMessage(json)
            }
        }
        // Keep the pipe's read end alive as long as the reader runs.
        reader.retain(output.fileHandleForReading)
        reader.start()
        self.reader = reader
    }

    /// Sends one command. Writes happen on a background queue so a stuck
    /// engine can never block the UI.
    func send(_ command: [String: Any]) {
        guard let handle = stdin else {
            Log.debug("drop \(command["cmd"] ?? "?") (engine not running)")
            return
        }
        guard JSONSerialization.isValidJSONObject(command),
              var data = try? JSONSerialization.data(withJSONObject: command, options: [.withoutEscapingSlashes]) else {
            // Payloads can include subscription keys. Log only the operation name.
            Log.info("could not encode command \(command["cmd"] as? String ?? "?")")
            return
        }
        data.append(0x0A)
        Log.debug("send \(command["cmd"] ?? "?")")
        writeQueue.async {
            do {
                try handle.write(contentsOf: data)
            } catch {
                // The engine went away; its exit is handled by terminationHandler.
            }
        }
    }

    /// The engine is about to end on purpose (quit); don't restart it.
    func expectExit() {
        expectingExit = true
        restartWork?.cancel()
        restartWork = nil
    }

    /// Closes the engine's stdin, waits up to 3 s for it to exit, then
    /// terminates it. Calls `completion` on the main thread.
    func stop(completion: @escaping () -> Void) {
        expectExit()
        guard let child = process, child.isRunning else {
            process = nil
            completion()
            return
        }
        stopCompletion = completion
        closeStdin()
        Log.debug("stopping engine: stdin closed, waiting up to 3 s")
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            guard let self, self.stopCompletion != nil else { return }
            if let child = self.process, child.isRunning {
                Log.info("engine did not exit in 3 s; terminating")
                child.terminate()
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
                guard let self, let done = self.stopCompletion else { return }
                if let child = self.process, child.isRunning {
                    kill(child.processIdentifier, SIGKILL)
                }
                self.stopCompletion = nil
                done()
            }
        }
    }

    // MARK: Private

    private func closeStdin() {
        guard let handle = stdin else { return }
        stdin = nil
        writeQueue.async { try? handle.close() }
    }

    private func didExit(generation gen: Int, status: Int32, reason: Process.TerminationReason) {
        guard gen == generation else { return }
        process = nil
        stdin = nil
        reader = nil
        Log.info("engine exited (\(reason == .exit ? "status" : "signal") \(status))")

        if let done = stopCompletion {
            stopCompletion = nil
            done()
            return
        }
        if expectingExit { return }
        if reason == .exit && status == 3 {
            Log.info("another copy of 环流 is running; quitting")
            onAnotherCopy()
            return
        }
        if Date().timeIntervalSince(startedAt) > 60 { backoff = 2 }
        scheduleRestart()
    }

    private func scheduleRestart() {
        guard !expectingExit else { return }
        let delay = backoff
        onDisconnect(delay)
        backoff = min(backoff * 2, 60)
        Log.info("restarting engine in \(Int(delay)) s")
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.start() }
        }
        restartWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// `~/Library/Application Support/Circlow/engine-stderr.log`, opened for
    /// appending (rotated past 4 MB).
    private static func stderrLog() -> FileHandle? {
        let fm = FileManager.default
        guard let support = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else { return nil }
        let dir = support.appendingPathComponent("Circlow", isDirectory: true)
        try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        let url = dir.appendingPathComponent("engine-stderr.log")
        if let size = (try? fm.attributesOfItem(atPath: url.path))?[.size] as? NSNumber, size.intValue > 4 << 20 {
            let old = dir.appendingPathComponent("engine-stderr.1.log")
            try? fm.removeItem(at: old)
            try? fm.moveItem(at: url, to: old)
        }
        let fd = open(url.path, O_WRONLY | O_APPEND | O_CREAT, 0o644)
        guard fd >= 0 else { return nil }
        return FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }
}
