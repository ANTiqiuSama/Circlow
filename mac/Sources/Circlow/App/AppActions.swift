import SwiftUI

/// What views and controllers can ask the app to do. The app controller
/// fills in the handlers; views reach it through the environment.
final class AppActions {
    var sendHandler: ([String: Any]) -> Void = { _ in }
    var openSettingsHandler: (SettingsSection, String?) -> Void = { _, _ in }
    var closePanelHandler: () -> Void = {}
    var quitHandler: () -> Void = {}

    func send(_ command: [String: Any]) { sendHandler(command) }

    /// Opens the settings window on a page, or on a source's detail page.
    func openSettings(_ section: SettingsSection = .overview, detail: String? = nil) {
        openSettingsHandler(section, detail)
    }

    func closePanel() { closePanelHandler() }

    /// The "退出" flow: the engine saves and says `quit`, then the app ends.
    func quitAll() { quitHandler() }
}

private struct AppActionsKey: EnvironmentKey {
    static let defaultValue = AppActions()
}

extension EnvironmentValues {
    var appActions: AppActions {
        get { self[AppActionsKey.self] }
        set { self[AppActionsKey.self] = newValue }
    }
}
