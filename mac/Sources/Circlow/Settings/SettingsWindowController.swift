import AppKit
import SwiftUI

/// The settings window: a normal titled window hosting `SettingsRootView`.
/// It is created when opened and released when closed.
@MainActor
final class SettingsWindowController: NSObject, NSWindowDelegate {
    let nav = SettingsNav()
    private let store: AppStore
    private let actions: AppActions
    private var window: NSWindow?

    private static let autosaveName = "CirclowSettings"

    init(store: AppStore, actions: AppActions) {
        self.store = store
        self.actions = actions
        super.init()
        nav.onChange = { [weak self] in self?.sendState() }
    }

    var isOpen: Bool { window != nil }

    func show(section: SettingsSection, detail: String?) {
        nav.set(section: section, detail: detail)
        let window = self.window ?? makeWindow()
        self.window = window
        // As LumaCenter's window: a regular app while the window is open
        // (an accessory app's activation is often declined, leaving the
        // window behind the app in front), back to the menu bar when closed.
        NSApp.setActivationPolicy(.regular)
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
        sendState()
    }

    /// After an engine restart: tell the new engine the window is open.
    func resendIfOpen() {
        if isOpen { sendState() }
    }

    private func sendState() {
        guard isOpen else { return }
        actions.send(Cmd.settings(open: true, page: nav.page, detail: nav.detailKey, range: nav.range))
    }

    private func makeWindow() -> NSWindow {
        let root = SettingsRootView()
            .environment(store)
            .environment(nav)
            .environment(\.appActions, actions)
        let hosting = NSHostingController(rootView: root)
        hosting.sizingOptions = [.minSize]

        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1000, height: 700),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false)
        window.contentViewController = hosting
        window.title = "环流 设置"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(Palette.background)
        window.minSize = NSSize(width: 760, height: 520)
        window.collectionBehavior.insert(.fullScreenPrimary)
        window.delegate = self
        window.setContentSize(NSSize(width: 1000, height: 700))
        if !window.setFrameUsingName(Self.autosaveName) {
            window.center()
        }
        window.setFrameAutosaveName(Self.autosaveName)
        return window
    }

    // MARK: NSWindowDelegate

    func windowWillClose(_ notification: Notification) {
        actions.send(Cmd.settings(open: false, page: nav.page, detail: nav.detailKey, range: nav.range))
        // Release the window (and its views) once AppKit has finished closing it.
        let closing = window
        window = nil
        DispatchQueue.main.async {
            withExtendedLifetime(closing) {}
            NSApp.setActivationPolicy(.accessory)
        }
    }
}
