import AppKit

/// One copy of 环流 at a time (by bundle id; the bare debug binary has none).
@MainActor
enum SingleInstance {
    static func others() -> [NSRunningApplication] {
        guard let id = Bundle.main.bundleIdentifier else { return [] }
        let me = ProcessInfo.processInfo.processIdentifier
        return NSRunningApplication.runningApplications(withBundleIdentifier: id)
            .filter { $0.processIdentifier != me && !$0.isTerminated }
    }

    /// Calls `proceed` when no other copy runs. A relaunch (`--relaunch`,
    /// after the engine's `restart`) first waits up to 10 s for the old copy
    /// to finish quitting; otherwise a second copy quits at once.
    static func ensure(waitForOthers: Bool, proceed: @escaping () -> Void) {
        if others().isEmpty {
            proceed()
            return
        }
        guard waitForOthers else {
            Log.info("another copy of 环流 is running; quitting")
            terminateApp()
            return
        }
        let deadline = Date().addingTimeInterval(10)
        func poll() {
            if others().isEmpty {
                proceed()
            } else if Date() > deadline {
                Log.info("the previous copy of 环流 did not quit; quitting")
                terminateApp()
            } else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                    MainActor.assumeIsolated { poll() }
                }
            }
        }
        poll()
    }

    /// Relaunches the app one second after it quits.
    static func relaunchAfterQuit() {
        let bundle = Bundle.main.bundleURL
        let command: String
        if bundle.pathExtension == "app" {
            command = "sleep 1; /usr/bin/open -n \(shellQuote(bundle.path)) --args --relaunch"
        } else if let exe = Bundle.main.executableURL {
            // Development: the bare binary, with the same environment.
            command = "sleep 1; \(shellQuote(exe.path)) --relaunch >/dev/null 2>&1 &"
        } else {
            return
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/sh")
        process.arguments = ["-c", command]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            Log.info("relaunch failed: \(error.localizedDescription)")
        }
    }

    private static func shellQuote(_ s: String) -> String {
        "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}
