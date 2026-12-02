import AppKit

/// One NSStatusItem per `state.items[]` entry. Items are created or removed
/// only when the key list changes; otherwise they are updated in place and
/// AppKit is touched only for values that changed.
@MainActor
final class StatusBarController: NSObject, NSMenuDelegate {
    /// A left click on an item whose `panel` is true.
    var onPrimaryClick: (String) -> Void = { _ in }
    /// A menu is about to open (the panel closes).
    var onMenuWillShow: () -> Void = {}

    private final class Entry {
        let key: String
        let item: NSStatusItem
        var model: StatusItemModel?
        var iconRevision = -1

        init(key: String, item: NSStatusItem) {
            self.key = key
            self.item = item
        }
    }

    private let store: AppStore
    private let actions: AppActions
    private var entries: [String: Entry] = [:]
    private var orderedKeys: [String] = []
    private var menuKey: String?
    private weak var openMenu: NSMenu?

    private static let infoTag = 1
    private static let infoSeparatorTag = 2

    private lazy var placeholder: NSImage = {
        let config = NSImage.SymbolConfiguration(pointSize: 13, weight: .regular)
        let image = NSImage(systemSymbolName: "circle.dashed", accessibilityDescription: "环流")?
            .withSymbolConfiguration(config) ?? NSImage(size: NSSize(width: 16, height: 16))
        image.isTemplate = true
        return image
    }()

    init(store: AppStore, actions: AppActions) {
        self.store = store
        self.actions = actions
    }

    // MARK: Updates

    func apply(_ items: [StatusItemModel]) {
        let keys = items.map(\.key)
        if keys != orderedKeys { rebuild(keys) }
        for model in items {
            guard let entry = entries[model.key] else { continue }
            update(entry, with: model)
        }
        refreshOpenMenu()
    }

    func iconChanged(_ key: String) {
        guard let entry = entries[key] else { return }
        applyIcon(entry)
    }

    func button(for key: String) -> NSStatusBarButton? {
        guard let entry = entries[key], entry.item.isVisible else { return nil }
        return entry.item.button
    }

    /// The item under the pointer, if one of ours. The panel's click
    /// watching acts on a press there itself: while an item is highlighted
    /// the menu bar holds back its click and hands it over at the next click
    /// anywhere (macOS 26 and later).
    var itemUnderPointer: String? {
        let point = NSEvent.mouseLocation
        return entries.values.first { entry in
            guard entry.item.isVisible, let button = entry.item.button, let window = button.window else { return false }
            // The button's own rectangle on screen (its window may be wider).
            let frame = window.convertToScreen(button.convert(button.bounds, to: nil))
            return frame.insetBy(dx: -2, dy: -2).contains(point)
        }?.key
    }

    /// Where each item is on screen, for the debug log.
    var itemFrames: String {
        entries.values.compactMap { entry in
            guard let button = entry.item.button, let window = button.window else { return nil }
            let frame = window.convertToScreen(button.convert(button.bounds, to: nil))
            return "\(entry.key) \(Int(frame.minX))-\(Int(frame.maxX))x\(Int(frame.minY))-\(Int(frame.maxY)) win \(Int(window.frame.minX)),\(Int(window.frame.width))"
        }.joined(separator: "; ")
    }

    func removeAll() {
        for entry in entries.values { NSStatusBar.system.removeStatusItem(entry.item) }
        entries = [:]
        orderedKeys = []
    }

    private func rebuild(_ keys: [String]) {
        removeAll()
        // A new status item appears to the LEFT of the existing ones, so
        // create them right to left to read left-to-right as listed.
        for key in keys.reversed() {
            let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
            item.autosaveName = "Circlow.\(key)"
            if let button = item.button {
                button.identifier = NSUserInterfaceItemIdentifier(key)
                button.target = self
                button.action = #selector(buttonClicked(_:))
                button.sendAction(on: [.leftMouseUp, .rightMouseUp])
                button.imagePosition = .imageOnly
            }
            entries[key] = Entry(key: key, item: item)
        }
        orderedKeys = keys
    }

    private func update(_ entry: Entry, with model: StatusItemModel) {
        let old = entry.model
        entry.model = model
        if old?.visible != model.visible {
            entry.item.isVisible = model.visible
        }
        if old?.tip != model.tip {
            entry.item.button?.toolTip = model.tip.isEmpty ? nil : model.tip
        }
        if old?.name != model.name {
            entry.item.button?.setAccessibilityLabel(model.name)
        }
        applyIcon(entry)
    }

    private func applyIcon(_ entry: Entry) {
        let icon = store.icons[entry.key]
        let revision = icon?.revision ?? 0
        guard revision != entry.iconRevision else { return }
        entry.iconRevision = revision
        entry.item.button?.image = icon?.image ?? placeholder
    }

    // MARK: Clicks

    @objc private func buttonClicked(_ sender: NSStatusBarButton) {
        guard let key = sender.identifier?.rawValue, let entry = entries[key] else { return }
        let event = NSApp.currentEvent
        Log.debug("item \(key) clicked (event \(event.map { "\($0.type.rawValue)@\($0.timestamp)" } ?? "none"))")
        let secondary = event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true
        if secondary || entry.model?.panel == false {
            showMenu(key)
        } else {
            onPrimaryClick(key)
        }
    }

    /// Shows an item's menu. The menu is attached only while it is open: a
    /// permanently attached menu would swallow left clicks.
    func showMenu(_ key: String) {
        guard let entry = entries[key], let button = entry.item.button else { return }
        onMenuWillShow()
        let menu = buildMenu(key: key, model: entry.model)
        menu.delegate = self
        menuKey = key
        openMenu = menu
        entry.item.menu = menu
        button.performClick(nil)
        entry.item.menu = nil
    }

    private func buildMenu(key: String, model: StatusItemModel?) -> NSMenu {
        let menu = NSMenu()
        menu.autoenablesItems = false
        insertInfoLines(model?.menu.infoLines ?? [], into: menu)
        menu.addItem(actionItem("额度详情…", #selector(openDetail(_:)), key))
        menu.addItem(actionItem("立即刷新", #selector(refreshNow(_:)), key))
        menu.addItem(actionItem("打开来源", #selector(openSource(_:)), key))
        menu.addItem(actionItem("设置…", #selector(openSettings(_:)), key))
        menu.addItem(.separator())
        menu.addItem(actionItem("退出 环流 (Circlow)", #selector(quit(_:)), key))
        return menu
    }

    private func insertInfoLines(_ lines: [String], into menu: NSMenu) {
        guard !lines.isEmpty else { return }
        for (index, line) in lines.enumerated() {
            let item = NSMenuItem(title: line, action: nil, keyEquivalent: "")
            item.isEnabled = false
            item.tag = Self.infoTag
            menu.insertItem(item, at: index)
        }
        let separator = NSMenuItem.separator()
        separator.tag = Self.infoSeparatorTag
        menu.insertItem(separator, at: lines.count)
    }

    /// Keeps the info lines of an open menu current.
    private func refreshOpenMenu() {
        guard let menu = openMenu, let key = menuKey else { return }
        let lines = entries[key]?.model?.menu.infoLines ?? []
        let shown = menu.items.filter { $0.tag == Self.infoTag }.map(\.title)
        guard shown != lines else { return }
        for item in menu.items where item.tag == Self.infoTag || item.tag == Self.infoSeparatorTag {
            menu.removeItem(item)
        }
        insertInfoLines(lines, into: menu)
    }

    private func actionItem(_ title: String, _ action: Selector, _ key: String) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: "")
        item.target = self
        item.representedObject = key
        item.isEnabled = true
        return item
    }

    @objc private func openDetail(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        actions.openSettings(.overview, detail: key)
    }

    @objc private func refreshNow(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        actions.send(Cmd.refresh([key]))
    }

    @objc private func openSource(_ sender: NSMenuItem) {
        guard let key = sender.representedObject as? String else { return }
        actions.send(Cmd.openSource(key))
    }

    @objc private func openSettings(_ sender: NSMenuItem) {
        actions.openSettings(.overview)
    }

    @objc private func quit(_ sender: NSMenuItem) {
        actions.quitAll()
    }

    // MARK: NSMenuDelegate

    func menuWillOpen(_ menu: NSMenu) {
        guard let key = menuKey else { return }
        actions.send(Cmd.menu(key, open: true))
    }

    func menuDidClose(_ menu: NSMenu) {
        guard let key = menuKey else { return }
        actions.send(Cmd.menu(key, open: false))
        menuKey = nil
        openMenu = nil
    }
}
