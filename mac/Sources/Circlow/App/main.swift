import AppKit

// Writing to the engine after it died must fail with EPIPE, not kill the app.
signal(SIGPIPE, SIG_IGN)

// `Circlow --smoke` (CI): AppKit can make a status item here; no engine, no windows.
if CommandLine.arguments.contains("--smoke") {
    MainActor.assumeIsolated {
        NSApplication.shared.setActivationPolicy(.accessory)
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let ok = item.button != nil
        NSStatusBar.system.removeStatusItem(item)
        print(ok ? "SwiftUI menu bar smoke passed" : "SwiftUI menu bar smoke failed: no status item button")
        exit(ok ? 0 : 1)
    }
}

// No system blue anywhere: this app's menus, selections and any system
// control use the graphite accent (its own defaults domain; read by AppKit
// when the application starts).
UserDefaults.standard.set(-1, forKey: "AppleAccentColor")
UserDefaults.standard.set("0.847059 0.847059 0.862745 Graphite", forKey: "AppleHighlightColor")

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(.accessory)
    // NSApplication keeps only a weak reference to its delegate.
    withExtendedLifetime(delegate) {
        app.run()
    }
}
