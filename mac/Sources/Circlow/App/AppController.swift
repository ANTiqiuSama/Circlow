import AppKit

/// Wires the engine to the store and the three surfaces (menu bar items,
/// panel, settings window) and routes engine messages.
@MainActor
final class AppController {
    let store = AppStore()
    let actions = AppActions()
    private let engine = EngineSupervisor()
    private let notifier = Notifier()
    private let statusBar: StatusBarController
    private let panel: PanelController
    private let settings: SettingsWindowController
    private var quitting = false
    private var terminateRequested = false
    private var sawFirstState = false

    init() {
        statusBar = StatusBarController(store: store, actions: actions)
        panel = PanelController(store: store, actions: actions)
        settings = SettingsWindowController(store: store, actions: actions)

        actions.sendHandler = { [weak self] command in self?.engine.send(command) }
        actions.openSettingsHandler = { [weak self] section, detail in
            self?.panel.close()
            self?.settings.show(section: section, detail: detail)
        }
        actions.closePanelHandler = { [weak self] in self?.panel.close() }
        actions.quitHandler = { [weak self] in self?.quitAll() }

        statusBar.onPrimaryClick = { [weak self] key in self?.panel.toggle(key) }
        statusBar.onMenuWillShow = { [weak self] in self?.panel.close() }
        panel.button = { [weak self] key in self?.statusBar.button(for: key) }
        panel.itemUnderPointer = { [weak self] in
            guard let self else { return nil }
            let key = statusBar.itemUnderPointer
            if key == nil { Log.debug("items at \(statusBar.itemFrames)") }
            return key
        }

        engine.onMessage = { [weak self] message in self?.handle(message) }
        engine.onAnotherCopy = { [weak self] in self?.terminate() }
    }

    func start() {
        notifier.requestAuthorization()
        engine.start()
    }

    /// Opens the settings window (the app was opened again from Finder).
    func reopen() {
        settings.show(section: .overview, detail: nil)
    }

    // MARK: Engine messages

    private func handle(_ message: JSON) {
        let type = message["type"].string
        switch type {
        case "hello":
            Log.debug("recv hello version=\(message["version"].string) pid=\(message["pid"].string)")
            // A restarted engine knows nothing yet: tell it what is open.
            if let key = panel.openKey { engine.send(Cmd.panel(key)) }
            settings.resendIfOpen()
        case "icon":
            let key = store.applyIcon(message)
            Log.debug("recv icon \(key ?? "(bad)")")
            if let key { statusBar.iconChanged(key) }
        case "state":
            let itemsChanged = store.applyState(message)
            Log.debug("recv state items=\(store.items.count) panel=\(message["panel"]["provider"].string.isEmpty ? "-" : message["panel"]["provider"].string) settings=\(message["settings"]["page"].string.isEmpty ? "-" : message["settings"]["page"].string)")
            if itemsChanged {
                statusBar.apply(store.items)
                panel.itemsChanged()
            }
            if !sawFirstState {
                sawFirstState = true
                firstStateArrived()
            }
        case "notify":
            Log.debug("recv notify")
            notifier.post(title: message["title"].string, body: message["body"].string)
        case "result":
            Log.debug("recv result id=\(message["id"].string) ok=\(message["ok"].bool)")
            store.applyResult(message)
        case "restart":
            Log.debug("recv restart")
            engine.expectExit()
            SingleInstance.relaunchAfterQuit()
            terminate()
        case "quit":
            Log.debug("recv quit")
            engine.expectExit()
            terminate()
        default:
            Log.debug("recv unknown type '\(type)'")
        }
    }

    /// Development hooks (CIRCLOW_OPEN / CIRCLOW_SNAPSHOT).
    private func firstStateArrived() {
        if let dir = DevHooks.snapshotDir, !dir.isEmpty {
            DevHooks.runSnapshots(store: store, actions: actions, directory: dir)
        } else if let request = DevHooks.openRequest, !request.isEmpty {
            DevHooks.handleOpen(request, actions: actions) { [weak self] key in self?.panel.open(key) }
        }
    }

    // MARK: Quitting

    /// Asks the engine to save and quit; ends the app on its `quit` or after 3 s.
    private func quitAll() {
        guard !quitting else { return }
        quitting = true
        panel.close()
        engine.expectExit()
        engine.send(Cmd.quit)
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in
            MainActor.assumeIsolated { self?.terminate() }
        }
    }

    private func terminate() {
        guard !terminateRequested else { return }
        terminateRequested = true
        terminateApp()
    }

    /// Called from applicationShouldTerminate. Returns true when the app must
    /// wait for `completion` (the engine is still running).
    func shutdown(completion: @escaping () -> Void) -> Bool {
        panel.close()
        statusBar.removeAll()
        guard engine.isRunning else {
            engine.expectExit()
            return false
        }
        engine.stop(completion: completion)
        return true
    }
}
