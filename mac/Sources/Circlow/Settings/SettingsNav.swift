import Observation
import SwiftUI

enum SettingsSection: String, CaseIterable, Identifiable {
    case overview, sources, iq, tasks, general

    var id: String { rawValue }

    var title: String {
        switch self {
        case .overview: "概览"
        case .sources: "来源"
        case .iq: "模型智商"
        case .tasks: "任务"
        case .general: "常规"
        }
    }

    var symbol: String {
        switch self {
        case .overview: "square.grid.2x2"
        case .sources: "switch.2"
        case .iq: "brain.head.profile"
        case .tasks: "checklist"
        case .general: "gearshape"
        }
    }
}

/// Where the settings window is. Every change goes through a method that
/// tells the engine (`{"cmd":"settings",…}`).
@MainActor
@Observable
final class SettingsNav {
    private(set) var section: SettingsSection = .overview
    /// The source whose detail page is pushed over 概览 (nil: none).
    private(set) var detailKey: String?
    /// The activity chart's range in minutes (nil until known).
    private(set) var range: Int?

    @ObservationIgnored var onChange: () -> Void = {}

    /// The `page` the engine is told.
    var page: String { detailKey != nil ? "detail" : section.rawValue }

    func select(_ section: SettingsSection) {
        guard section != self.section || detailKey != nil else { return }
        self.section = section
        detailKey = nil
        onChange()
    }

    func showDetail(_ key: String) {
        guard !key.isEmpty else { return }
        section = .overview
        detailKey = key
        onChange()
    }

    func back() {
        detailKey = nil
        onChange()
    }

    func setRange(_ minutes: Int) {
        guard minutes != range else { return }
        range = minutes
        onChange()
    }

    /// Adopts the engine's range the first time it is seen (no command).
    func seedRange(_ minutes: Int?) {
        if range == nil, let minutes { range = minutes }
    }

    /// Positions the window without telling the engine (the caller does).
    func set(section: SettingsSection, detail: String?) {
        self.section = detail == nil ? section : .overview
        detailKey = detail
    }
}
