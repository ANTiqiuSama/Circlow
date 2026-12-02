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
    @ObservationIgnored private(set) var items: [StatusItemModel] = []
    @ObservationIgnored private(set) var icons: [String: StatusIcon] = [:]
    @ObservationIgnored private var iconRevision = 0

    /// The provider whose panel is open (set by the panel controller).
    var openPanelKey: String?
    /// The last panel model of every provider, so a panel reopens at once.
    private(set) var panels: [String: PanelModel] = [:]

    /// The settings sections last received.
    private(set) var settings = SettingsData()
    /// Replies to commands that carried an `id`.
    private(set) var results: [String: CommandResult] = [:]

    // MARK: Applying engine messages

    /// Applies a `state` message. Returns true when the items changed.
    @discardableResult
    func applyState(_ j: JSON) -> Bool {
        var seen = Set<String>()
        let newItems = j["items"].array
            .filter(\.isObject)
            .map(StatusItemModel.init)
            .filter { !$0.key.isEmpty && seen.insert($0.key).inserted }
        let itemsChanged = newItems != items
        if itemsChanged { items = newItems }

        if let panel = j["panel"].model(PanelModel.self), !panel.provider.isEmpty,
           panels[panel.provider] != panel {
            panels[panel.provider] = panel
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
        image.isTemplate = true
        iconRevision += 1
        icons[key] = StatusIcon(image: image, revision: iconRevision)
        return key
    }

    func applyResult(_ j: JSON) {
        let id = j["id"].string
        guard !id.isEmpty else { return }
        results[id] = CommandResult(ok: j["ok"].bool, text: j["text"].string)
    }

    func item(_ key: String) -> StatusItemModel? {
        items.first { $0.key == key }
    }
}
