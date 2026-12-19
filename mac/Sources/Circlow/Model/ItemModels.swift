import Foundation

/// A single heading. Older engines supplied a summary and extra diagnostic rows.
struct MenuInfo: Equatable, JSONModel {
    var compact = ""

    init() {}

    init(_ j: JSON) {
        compact = j["compact"].string
        if compact.isEmpty { compact = j["summary"].string }
    }
}

/// One menu bar item (`state.items[]`).
struct StatusItemModel: Equatable, JSONModel {
    var key: String
    var name: String
    var color: String
    var visible: Bool
    var panel: Bool
    var tip: String
    var menu: MenuInfo

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        visible = j["visible"].bool(default: true)
        panel = j["panel"].bool(default: true)
        tip = j["tip"].string
        menu = j["menu"].model(MenuInfo.self) ?? MenuInfo()
    }
}

/// A reply to a command that carried an `id`.
struct CommandResult: Equatable {
    var ok: Bool
    var text: String
}
