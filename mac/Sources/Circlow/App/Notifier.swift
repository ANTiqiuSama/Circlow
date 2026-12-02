import Foundation
import UserNotifications

/// Posts the engine's `notify` messages: through the notification center
/// when the app runs from a bundle, else through `osascript`.
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    private var center: UNUserNotificationCenter? {
        // UNUserNotificationCenter needs a bundle; the bare debug binary has none.
        Bundle.main.bundleIdentifier == nil ? nil : UNUserNotificationCenter.current()
    }

    func requestAuthorization() {
        guard let center else { return }
        center.delegate = self
        center.requestAuthorization(options: [.alert, .sound]) { granted, error in
            if let error {
                Log.debug("notification authorization failed: \(error.localizedDescription)")
            } else {
                Log.debug("notifications \(granted ? "allowed" : "not allowed")")
            }
        }
    }

    func post(title: String, body: String) {
        guard !(title.isEmpty && body.isEmpty) else { return }
        guard let center else {
            Self.osascript(title: title, body: body)
            return
        }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        center.add(request) { error in
            guard let error else { return }
            Log.debug("notification failed (\(error.localizedDescription)); using osascript")
            Self.osascript(title: title, body: body)
        }
    }

    // Show banners even though the app counts as frontmost while a window is open.
    func userNotificationCenter(_ center: UNUserNotificationCenter,
                                willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    private static func osascript(title: String, body: String) {
        func quoted(_ s: String) -> String {
            "\"" + s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "\"", with: "\\\"") + "\""
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        process.arguments = ["-e", "display notification \(quoted(body)) with title \(quoted(title.isEmpty ? "环流" : title))"]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try? process.run()
    }
}
