import Foundation

/// The top lines of an item's right-click menu.
struct MenuInfo: Equatable, JSONModel {
    var summary = ""
    var lines: [String] = []
    var speed = ""
    var updated = ""
    var error = ""
    var sync = ""

    init() {}

    init(_ j: JSON) {
        summary = j["summary"].string
        lines = j["lines"].strings
        speed = j["speed"].string
        updated = j["updated"].string
        error = j["error"].string
        sync = j["sync"].string
    }

    /// Every non-empty line, in menu order.
    var infoLines: [String] {
        ([summary] + lines + [speed, updated, error, sync]).filter { !$0.isEmpty }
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
