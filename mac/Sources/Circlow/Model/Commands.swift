import Foundation

/// App → engine commands (one JSON object per line on the engine's stdin).
enum Cmd {
    typealias Payload = [String: Any]

    static func panel(_ provider: String?) -> Payload {
        ["cmd": "panel", "provider": orNull(provider)]
    }

    static func menu(_ provider: String, open: Bool) -> Payload {
        ["cmd": "menu", "provider": provider, "open": open]
    }

    static func settings(open: Bool, page: String, detail: String?, range: Int?) -> Payload {
        var payload: Payload = ["cmd": "settings", "open": open, "page": page, "detail": orNull(detail)]
        if let range { payload["range"] = range }
        return payload
    }

    static func refresh(_ providers: [String]?) -> Payload {
        ["cmd": "refresh", "providers": providers.map { $0 as Any } ?? NSNull()]
    }

    static func openSource(_ provider: String) -> Payload {
        ["cmd": "open_source", "provider": provider]
    }

    /// A plain click on a task bubble: open its session.
    static func openSession(_ key: String) -> Payload {
        ["cmd": "open_session", "key": key]
    }

    /// Bubble `first` was dropped on bubble `second`: one task.
    static func merge(first: String, second: String) -> Payload {
        ["cmd": "merge", "first": first, "second": second]
    }

    /// A merged bubble goes back to separate ones.
    static func split(_ key: String) -> Payload {
        ["cmd": "split", "key": key]
    }

    static func setSources(_ changes: [String: Bool]) -> Payload {
        ["cmd": "set_sources", "changes": changes]
    }

    static func setMenuBar(_ keys: [String]) -> Payload {
        ["cmd": "set_menu_bar", "keys": keys]
    }

    static func setStartup(_ on: Bool) -> Payload { ["cmd": "set_startup", "on": on] }

    static func setHerdr(_ on: Bool) -> Payload { ["cmd": "set_herdr", "on": on] }

    /// `key` is sent only when the user typed a new one.
    static func setSummary(enabled: Bool, url: String, model: String, key: String?) -> Payload {
        var payload: Payload = ["cmd": "set_summary", "enabled": enabled, "url": url, "model": model]
        if let key, !key.isEmpty { payload["key"] = key }
        return payload
    }

    static func testSummary(id: String) -> Payload { ["cmd": "test_summary", "id": id] }

    enum ScoreSource: String {
        case asl = "ASL"
        case aa = "AA"
    }

    static func setIQKey(_ key: String, source: ScoreSource = .asl) -> Payload {
        ["cmd": source == .aa ? "set_aa_key" : "set_iq_key", "key": key]
    }

    /// A read and an optional key change use one request. A blank field leaves the saved key intact.
    static func refreshIQ(_ source: ScoreSource, key: String = "") -> Payload {
        var payload: Payload = ["cmd": source == .aa ? "refresh_aa" : "refresh_iq"]
        if !key.isEmpty { payload["key"] = key }
        return payload
    }

    static func saveMimoManual(total: String, end: String, used: String, name: String) -> Payload {
        ["cmd": "save_mimo_manual", "total": total, "end": end, "used": used, "name": name]
    }

    static let mimoLogin: Payload = ["cmd": "mimo_login"]
    static let mimoLogout: Payload = ["cmd": "mimo_logout"]
    static let testNotify: Payload = ["cmd": "test_notify"]
    static let openDataFolder: Payload = ["cmd": "open_data_folder"]
    static let codexUpdate: Payload = ["cmd": "codex_update"]
    static let quit: Payload = ["cmd": "quit"]

    /// A fresh id for a command whose `result` the app waits for.
    static func newID(_ prefix: String) -> String {
        "\(prefix)-\(UUID().uuidString.prefix(8).lowercased())"
    }

    private static func orNull(_ value: String?) -> Any {
        value.map { $0 as Any } ?? NSNull()
    }
}
