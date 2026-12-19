import AppKit
import Observation

/// A menu bar picture from an `icon` message.
struct StatusIcon {
    let image: NSImage
    let revision: Int
}

/// Everything the engine told the app, on the main actor. Properties are
/// assigned only when their value changed, so SwiftUI views redraw only
/// when something they show changed (state arrives about once a second).
@MainActor
@Observable
final class AppStore {
    var online = false
    var reconnectAt: Date?
    var commandWarning = ""
    private(set) var pendingWrites = Set<String>()
    @ObservationIgnored private var requestedReplies = Set<String>()
    @ObservationIgnored private var failedInBatch = false
    @ObservationIgnored private(set) var lastState: Date?
    var connectionText: String {
        if online { return commandWarning }
        let last = lastState.map { " · 上次同步 " + $0.formatted(date: .omitted, time: .standard) } ?? ""
        guard let date = reconnectAt else { return "正在连接引擎…" + last }
        return "引擎断开，将于 " + date.formatted(date: .omitted, time: .standard) + " 重连" + last
    }
    func disconnected(retry: TimeInterval) {
        online = false; reconnectAt = Date().addingTimeInterval(retry)
        for id in pendingWrites { expireWrite(id) }
    }

    /// Track only IDs. Commands may contain private form data and must never be replayed.
    func beginWrite(_ callerID: String?) -> String {
        if pendingWrites.isEmpty { failedInBatch = false }
        let id = callerID ?? Cmd.newID("save")
        if callerID != nil { requestedReplies.insert(id) }
        pendingWrites.insert(id)
        return id
    }

    func expireWrite(_ id: String) {
        guard pendingWrites.remove(id) != nil else { return }
        failedInBatch = true
        commandWarning = "上次更改未确认，请核对后重试"
        if requestedReplies.remove(id) != nil {
            results[id] = CommandResult(ok: false, text: commandWarning)
        }
    }
    @ObservationIgnored private(set) var items: [StatusItemModel] = []
    @ObservationIgnored private(set) var icons: [String: StatusIcon] = [:]
    @ObservationIgnored private var iconRevision = 0

    /// The provider whose panel is open, nil once it is hidden (set by the panel controller).
    var openPanelKey: String?
    /// The provider whose panel was the last to be hidden: opened again, its
    /// ring and bars are there at once instead of filling in anew.
    @ObservationIgnored var lastPanelKey: String?
    /// When the panel last came up: the chart widens from then on.
    var panelOpened = Date.distantPast
    /// Whether the panel is on screen (set by the panel controller).
    var panelShown = false
    /// Task rows the panel has shown long enough to count as read, by
    /// task, with what they said then: they stay away until that changes.
    private(set) var readBubbles: [String: String] = [:]

    func markRead(_ bubbles: [Bubble]) {
        for bubble in bubbles { readBubbles[bubble.readID] = bubble.readState }
    }

    func unread(_ bubbles: [Bubble]) -> [Bubble] {
        bubbles.filter { $0.needsAttention || readBubbles[$0.readID] != $0.readState }
    }
    /// The last panel model of every provider, so a panel reopens at once.
    private(set) var panels: [String: PanelModel] = [:]

    @ObservationIgnored private var receivedPanelAt: [String: TimeInterval] = [:]

    /// Reuse a very recent panel on a quick return, never a previous session's chart.
    func preparePanel(_ key: String, now: TimeInterval = ProcessInfo.processInfo.systemUptime) {
        if let at = receivedPanelAt[key], now - at > 2 {
            panels.removeValue(forKey: key)
            receivedPanelAt.removeValue(forKey: key)
        }
    }

    /// The settings sections last received.
    private(set) var settings = SettingsData()
    /// Replies to commands that carried an `id`.
    private(set) var results: [String: CommandResult] = [:]

    // MARK: Applying engine messages

    /// Applies a `state` message. Returns true when the items changed.
    @discardableResult
    func applyState(_ j: JSON) -> Bool {
        lastState = Date()
        if !online { online = true; reconnectAt = nil }
        var seen = Set<String>()
        let newItems = j["items"].array
            .filter(\.isObject)
            .map(StatusItemModel.init)
            .filter { !$0.key.isEmpty && seen.insert($0.key).inserted }
        let itemsChanged = newItems != items
        if itemsChanged { items = newItems }

        if let panel = j["panel"].model(PanelModel.self), !panel.provider.isEmpty {
            receivedPanelAt[panel.provider] = ProcessInfo.processInfo.systemUptime
            if panels[panel.provider] != panel { panels[panel.provider] = panel }
        }

        if j["settings"].isObject {
            let merged = settings.merged(with: j["settings"])
            if merged != settings { settings = merged }
        }
        return itemsChanged
    }

    /// Applies an `icon` message. Returns the item key when it decoded.
    func applyIcon(_ j: JSON) -> String? {
        let key = j["key"].string
        guard !key.isEmpty,
              let data = Data(base64Encoded: j["png"].string, options: .ignoreUnknownCharacters),
              let image = NSImage(data: data) else { return nil }
        let scale = max(j["scale"].double ?? 2, 0.5)
        if let rep = image.representations.first, rep.pixelsWide > 0, rep.pixelsHigh > 0 {
            image.size = NSSize(width: CGFloat(rep.pixelsWide) / scale, height: CGFloat(rep.pixelsHigh) / scale)
        }
        image.isTemplate = j["template"].bool(default: true)
        iconRevision += 1
        icons[key] = StatusIcon(image: image, revision: iconRevision)
        return key
    }

    func applyResult(_ j: JSON) {
        let id = j["id"].string
        guard !id.isEmpty else { return }
        let reply = CommandResult(ok: j["ok"].bool, text: j["text"].string)
        if pendingWrites.remove(id) != nil {
            if !reply.ok {
                failedInBatch = true
                commandWarning = "更改未保存 · " + reply.text
            } else if pendingWrites.isEmpty && !failedInBatch { commandWarning = "" }
            if requestedReplies.remove(id) != nil { results[id] = reply }
            return
        }
        // A reply after a timeout or disconnect cannot confirm the current draft.
        guard !id.hasPrefix("save-"), results[id] == nil else { return }
        results[id] = reply
    }

    func item(_ key: String) -> StatusItemModel? {
        items.first { $0.key == key }
    }
}
