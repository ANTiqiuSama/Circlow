import AppKit
import SwiftUI

/// Development helpers, inert unless their environment variable is set.
///
/// - `CIRCLOW_OPEN=panel:<key>` | `settings:<page>` | `detail:<key>` opens
///   that surface once the first state arrived (for screenshots).
///   `CIRCLOW_CLOSE=<seconds>` closes it again that much later (to measure
///   what the app costs with everything closed).
/// - `CIRCLOW_DECK=<n>` | `cycle` | `sweep` opens, flips or leafs through the overview's source deck;
///   `CIRCLOW_DECK_COUNT=<n>` shows it with n sources.
/// - `CIRCLOW_SNAPSHOT=<dir>` renders the panel of every item and every
///   settings page at several widths to PNG files in <dir>, then quits.
///   (ImageRenderer: glass and AppKit controls render as placeholders, but
///   text, cards and charts lay out exactly as on screen.)
@MainActor
enum DevHooks {
    static let openRequest = ProcessInfo.processInfo.environment["CIRCLOW_OPEN"]
    static let closeAfter = ProcessInfo.processInfo.environment["CIRCLOW_CLOSE"].flatMap { Double($0) }
    /// `CIRCLOW_DECK=<n>` opens the overview deck's card n; `cycle` flips
    /// through the deck by itself, `sweep` glides a make-believe pointer
    /// across it and back (to record the motion).
    static let deck = ProcessInfo.processInfo.environment["CIRCLOW_DECK"]
    static let snapshotDir = ProcessInfo.processInfo.environment["CIRCLOW_SNAPSHOT"]
    /// `CIRCLOW_DECK_COUNT=<n>` shows n sources in the overview deck (the
    /// first n, repeated past the end), to see the fan for other counts.
    static let deckCount = ProcessInfo.processInfo.environment["CIRCLOW_DECK_COUNT"].flatMap { Int($0) }

    static func deckSources(_ sources: [SourceQuota]) -> [SourceQuota] {
        guard let count = deckCount, count > 0, !sources.isEmpty else { return sources }
        return (0..<count).map { index in
            var source = sources[index % sources.count]
            if index >= sources.count { source.key += "#\(index)" }
            return source
        }
    }

    static func handleOpen(_ request: String, actions: AppActions, openPanel: (String) -> Void) {
        let parts = request.split(separator: ":", maxSplits: 1).map(String.init)
        guard parts.count == 2 else { return }
        switch parts[0] {
        case "panel":
            openPanel(parts[1])
        case "settings":
            actions.openSettings(SettingsSection(rawValue: parts[1]) ?? .overview)
        case "detail":
            actions.openSettings(.overview, detail: parts[1])
        default:
            break
        }
    }

    // MARK: Snapshots

    static func runSnapshots(store: AppStore, actions: AppActions, directory: String) {
        Task { @MainActor in
            let dir = URL(fileURLWithPath: directory, isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let nav = SettingsNav()

            for item in store.items {
                actions.send(Cmd.panel(item.key))
                guard await waitFor({ store.panels[item.key] != nil }) else { continue }
                try? await Task.sleep(nanoseconds: 300_000_000)
                if let model = store.panels[item.key] {
                    let view = PanelView(model: model)
                        .padding(14)
                        .frame(width: PanelMetrics.width)
                        .background(Palette.canvas)
                    write(view, store: store, nav: nav, actions: actions, width: PanelMetrics.width,
                          to: dir.appendingPathComponent("panel-\(item.key).png"))
                }
            }
            actions.send(Cmd.panel(nil))

            // Content widths: the minimum window, a typical one, full screen.
            let widths: [CGFloat] = [532, 760, 1280]
            let pages: [(String, String?)] = [("overview", nil), ("detail", store.items.first?.key ?? "codex"),
                                              ("sources", nil), ("iq", nil), ("tasks", nil), ("general", nil)]
            for (page, detail) in pages {
                actions.send(Cmd.settings(open: true, page: page, detail: detail, range: nil))
                guard await waitFor({ section(page, in: store.settings) }) else {
                    Log.info("snapshot: no \(page) section")
                    continue
                }
                try? await Task.sleep(nanoseconds: 300_000_000)
                if let detail { nav.set(section: .overview, detail: detail) } else {
                    nav.set(section: SettingsSection(rawValue: page) ?? .overview, detail: nil)
                }
                for width in widths {
                    guard let view = pageView(page, settings: store.settings) else { continue }
                    let framed = view
                        .padding(SettingsMetrics.pagePadding)
                        .frame(width: width + SettingsMetrics.pagePadding * 2)
                        .background(Palette.background)
                        .environment(\.layoutWidth, width)
                    write(framed, store: store, nav: nav, actions: actions, width: width,
                          to: dir.appendingPathComponent("settings-\(page)-\(Int(width)).png"))
                }
            }
            actions.send(Cmd.settings(open: false, page: "overview", detail: nil, range: nil))
            Log.info("snapshots written to \(dir.path)")
            terminateApp()
        }
    }

    private static func section(_ page: String, in s: SettingsData) -> Bool {
        switch page {
        case "overview": s.overview != nil
        case "detail": s.detail != nil
        case "sources": s.sources != nil
        case "iq": s.iq != nil
        case "tasks": s.tasks != nil
        case "general": s.general != nil
        default: false
        }
    }

    private static func pageView(_ page: String, settings s: SettingsData) -> AnyView? {
        switch page {
        case "overview": s.overview.map { AnyView(OverviewPage(model: $0)) }
        case "detail": s.detail.map { AnyView(DetailPage(model: $0)) }
        case "sources": s.sources.map { AnyView(SourcesPage(model: $0)) }
        case "iq": s.iq.map { AnyView(IQPage(model: $0)) }
        case "tasks": s.tasks.map { AnyView(TasksPage(model: $0)) }
        case "general": s.general.map { AnyView(GeneralPage(model: $0)) }
        default: nil
        }
    }

    private static func waitFor(_ condition: () -> Bool, seconds: Double = 6) async -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        while !condition() {
            if Date() > deadline { return false }
            try? await Task.sleep(nanoseconds: 100_000_000)
        }
        return true
    }

    private static func write<V: View>(_ view: V, store: AppStore, nav: SettingsNav, actions: AppActions,
                                       width: CGFloat, to url: URL) {
        let content = view
            .environment(store)
            .environment(nav)
            .environment(\.appActions, actions)

            .environment(\.colorScheme, .dark)
            .environment(\.plainGlass, true)
        let renderer = ImageRenderer(content: content)
        renderer.scale = 2
        guard let image = renderer.cgImage else {
            Log.info("snapshot failed: \(url.lastPathComponent)")
            return
        }
        let rep = NSBitmapImageRep(cgImage: image)
        guard let data = rep.representation(using: .png, properties: [:]) else { return }
        try? data.write(to: url)
        Log.info("snapshot \(url.lastPathComponent) \(image.width / 2)x\(image.height / 2)")
    }
}
