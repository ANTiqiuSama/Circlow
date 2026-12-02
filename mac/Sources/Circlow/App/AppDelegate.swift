import AppKit

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    private var controller: AppController?
    private var terminating = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        MainMenu.install()
        let relaunched = CommandLine.arguments.contains("--relaunch")
        SingleInstance.ensure(waitForOthers: relaunched) { [weak self] in
            guard let self, !self.terminating else { return }
            let controller = AppController()
            self.controller = controller
            controller.start()
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !terminating else { return .terminateLater }
        terminating = true
        guard let controller else { return .terminateNow }
        let waits = controller.shutdown {
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return waits ? .terminateLater : .terminateNow
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        controller?.reopen()
        return false
    }

    func applicationSupportsSecureRestorableState(_ app: NSApplication) -> Bool {
        true
    }
}

/// Quits the app. `NSApp.terminate` runs from a run-loop source, never from
/// a GCD main-queue block (engine messages, timers and main-actor tasks all
/// arrive as such blocks): a `.terminateLater` reply spins a nested run
/// loop, and GCD does not drain the main queue re-entrantly while one of its
/// blocks is still running, so the engine's exit and the shutdown timers
/// would never be seen.
func terminateApp() {
    RunLoop.main.perform(inModes: [.common]) {
        MainActor.assumeIsolated { NSApp.terminate(nil) }
    }
    CFRunLoopWakeUp(CFRunLoopGetMain())
}
