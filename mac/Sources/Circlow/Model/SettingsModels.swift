import Foundation

// The settings window's data (`state.settings`). The engine sends only the
// section of the page the app asked for; the store keeps the last value of
// every section (see `SettingsData`).

// MARK: Shared pieces

struct Metric: Equatable, ListModel {
    var id = 0
    var title: String
    var value: String
    var caption: String
    var color: String
    var key: String
    /// 额度变化: every window's last 30 minutes.
    var trend: QuotaTrendModel?
    /// 预计用尽: when every window runs out, against its reset.
    var runway: RunwayModel?

    init(_ j: JSON) {
        title = j["title"].string
        value = j["value"].string
        caption = j["caption"].string
        color = j["color"].string
        key = j["key"].string
        trend = j["trend"].model()
        runway = j["runway"].model()
    }
}

struct LabeledValue: Equatable, ListModel {
    var id = 0
    var label: String
    var value: String
    var warn: Bool

    init(_ j: JSON) {
        label = j["label"].string.isEmpty ? j["name"].string : j["label"].string
        value = j["value"].string
        warn = j["warn"].bool
    }
}

struct KeyName: Equatable, Identifiable {
    var key: String
    var name: String
    var id: String { key }

    /// `[["codex", "Codex"], …]`
    static func pairs(_ j: JSON) -> [KeyName] {
        var seen = Set<String>()
        var out: [KeyName] = []
        for pair in j.array {
            let key = pair[0].string
            guard !key.isEmpty, seen.insert(key).inserted else { continue }
            let name = pair[1].string
            out.append(KeyName(key: key, name: name.isEmpty ? key : name))
        }
        return out
    }
}

// MARK: Overview

struct OverviewModel: Equatable, JSONModel {
    var metrics: [Metric]
    var hidden: String
    var sources: [SourceQuota]
    var activity: ActivityModel?
    var daily: DailyModel?

    init(_ j: JSON) {
        metrics = j["metrics"].list()
        hidden = j["hidden"].string
        sources = j["sources"].list()
        activity = j["activity"].model()
        daily = j["daily"].model()
    }
}

struct SourceQuota: Equatable, ListModel {
    var id = 0
    var key: String
    var name: String
    var color: String
    var working: Bool
    var note: String
    var warn: Bool
    var rows: [QuotaRow]

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        working = j["working"].bool
        note = j["note"].string
        warn = j["warn"].bool
        rows = j["rows"].list()
    }
}

struct QuotaRow: Equatable, ListModel {
    var id = 0
    var label: String
    var value: String
    var fraction: Double?
    var warn: Bool
    /// When the window resets (Unix seconds), nil when unknown.
    var resetAt: Double?

    init(_ j: JSON) {
        label = j["label"].string
        value = j["value"].string
        fraction = j["fraction"].double.map { min(max($0, 0), 1) }
        warn = j["warn"].bool
        resetAt = j["reset_at"].double
    }
}

struct RangeOption: Equatable, Identifiable {
    var minutes: Int
    var label: String
    var id: Int { minutes }
}

struct ActivityModel: Equatable, JSONModel {
    var range: Int?
    var ranges: [RangeOption]
    var step: Double
    var start: Double
    var end: Double
    var series: [ActivitySeries]
    var total: String

    init(_ j: JSON) {
        range = j["range"].int
        var seen = Set<Int>()
        ranges = j["ranges"].array.compactMap { pair in
            guard let minutes = pair[0].int, seen.insert(minutes).inserted else { return nil }
            let label = pair[1].string
            return RangeOption(minutes: minutes, label: label.isEmpty ? "\(minutes)" : label)
        }
        step = max(j["step"].double ?? 60, 1)
        start = j["start"].double ?? 0
        end = j["end"].double ?? 0
        series = j["series"].list()
        total = j["total"].string
    }

    var bucketCount: Int { series.map(\.values.count).max() ?? 0 }
    var hasValues: Bool { series.contains { $0.values.contains { $0 > 0 } } }
}

struct ActivitySeries: Equatable, ListModel {
    var id = 0
    var key: String
    var name: String
    var color: String
    var values: [Double]

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        values = j["values"].array.map { max($0.double ?? 0, 0) }
    }
}

struct DailyModel: Equatable, JSONModel {
    var note: String
    var days: [DailyDay]
    var series: [SeriesInfo]

    init(_ j: JSON) {
        note = j["note"].string
        days = j["days"].list()
        series = j["series"].list()
    }

    var hasValues: Bool { days.contains { $0.values.values.contains { $0 > 0 } } }
}

struct DailyDay: Equatable, ListModel {
    var id = 0
    var date: String
    var label: String
    var total: String
    var values: [String: Double]

    init(_ j: JSON) {
        date = j["date"].string
        label = j["label"].string
        total = j["total"].string
        values = (j["values"].objectValue ?? [:]).compactMapValues { $0.double }
    }

    var display: String { label.isEmpty ? date : label }
}

struct SeriesInfo: Equatable, ListModel {
    var id = 0
    var key: String
    var name: String
    var color: String

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
    }
}

// MARK: Detail

struct DetailModel: Equatable, JSONModel {
    var key: String
    var name: String
    var color: String
    var status: String
    var statusColor: String
    var options: [KeyName]
    var windows: [DetailWindow]
    var forecast: String
    var forecastColor: String
    var metrics: [Metric]
    var groups: [DetailGroup]

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        status = j["status"].string
        statusColor = j["status_color"].string
        options = KeyName.pairs(j["options"])
        windows = j["windows"].list()
        forecast = j["forecast"].string
        forecastColor = j["forecast_color"].string
        metrics = j["metrics"].list()
        groups = j["groups"].list()
    }
}

struct DetailWindow: Equatable, ListModel {
    var id = 0
    var title: String
    var value: String
    var fraction: Double?
    var reset: String
    var warn: Bool

    init(_ j: JSON) {
        title = j["title"].string
        value = j["value"].string
        fraction = j["fraction"].double.map { min(max($0, 0), 1) }
        reset = j["reset"].string
        warn = j["warn"].bool
    }
}

struct DetailGroup: Equatable, ListModel {
    var id = 0
    var title: String
    var rows: [LabeledValue]

    init(_ j: JSON) {
        title = j["title"].string
        rows = j["rows"].list()
    }
}

// MARK: Sources

struct SourcesModel: Equatable, JSONModel {
    var envNote: String
    var switches: [SourceSwitch]
    var menuBar: [MenuBarToggle]
    var mimo: MimoModel?
    var health: [LabeledValue]

    init(_ j: JSON) {
        envNote = j["env_note"].string
        switches = j["switches"].list()
        menuBar = j["menu_bar"].list()
        mimo = j["mimo"].model()
        health = j["health"].list()
    }
}

struct SourceSwitch: Equatable, ListModel {
    var id = 0
    var key: String
    var name: String
    var color: String
    var enabled: Bool
    var state: String

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        enabled = j["enabled"].bool
        state = j["state"].string
    }
}

struct MenuBarToggle: Equatable, ListModel {
    var id = 0
    var pinned: Bool
    var key: String
    var name: String
    var on: Bool
    var note: String

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        pinned = j["pinned"].bool
        on = j["on"].bool
        note = j["note"].string
    }
}

struct MimoModel: Equatable, JSONModel {
    var loggedIn: Bool
    var loginRunning: Bool
    var canLogin: Bool
    var head: String
    var plan: String
    var result: String
    var manual: MimoManual

    init(_ j: JSON) {
        loggedIn = j["logged_in"].bool
        loginRunning = j["login_running"].bool
        canLogin = j["can_login"].bool(default: true)
        head = j["head"].string
        plan = j["plan"].string
        result = j["result"].string
        manual = MimoManual(j["manual"])
    }
}

struct MimoManual: Equatable, JSONModel {
    var total: String
    var end: String
    var used: String
    var name: String

    init(_ j: JSON) {
        total = j["total"].string
        end = j["end"].string
        used = j["used"].string
        name = j["name"].string
    }
}

// MARK: Model IQ

struct IQModel: Equatable, JSONModel {
    var keySet: Bool
    var info: String
    var pick: String
    var models: [IQRow]
    var empty: String

    init(_ j: JSON) {
        keySet = j["key_set"].bool
        info = j["info"].string
        pick = j["pick"].string
        models = j["models"].list()
        empty = j["empty"].string
    }
}

struct IQRow: Equatable, ListModel {
    var id = 0
    var rank: String
    var name: String
    var vendor: String
    var score: String

    init(_ j: JSON) {
        rank = j["rank"].string
        name = j["name"].string
        vendor = j["vendor"].string
        score = j["score"].string
    }
}

// MARK: Tasks

struct TasksModel: Equatable, JSONModel {
    var herdr: Bool
    var herdrText: String
    var summary: SummaryModel
    var agents: [AgentRow]

    init(_ j: JSON) {
        herdr = j["herdr"].bool
        herdrText = j["herdr_text"].string
        summary = SummaryModel(j["summary"])
        agents = j["agents"].list()
    }
}

struct SummaryModel: Equatable, JSONModel {
    var enabled: Bool
    var url: String
    var keySet: Bool
    var model: String
    var envNote: String

    init(_ j: JSON) {
        enabled = j["enabled"].bool
        url = j["url"].string
        keySet = j["key_set"].bool
        model = j["model"].string
        envNote = j["env_note"].string
    }
}

struct AgentRow: Equatable, ListModel {
    var id = 0
    var name: String
    var detail: String
    var color: String
    var live: Bool
    var rate: String

    init(_ j: JSON) {
        name = j["name"].string
        detail = j["detail"].string
        color = j["color"].string
        live = j["live"].bool
        rate = j["rate"].string
    }
}

// MARK: General

struct GeneralModel: Equatable, JSONModel {
    var startup: Bool
    var cadence: [CadenceRow]
    var cadenceNote: String
    var sync: String
    var codex: CodexUpkeepModel?

    init(_ j: JSON) {
        startup = j["startup"].bool
        cadence = j["cadence"].list()
        cadenceNote = j["cadence_note"].string
        sync = j["sync"].string
        codex = j["codex"].model()
    }
}

/// Codex upkeep (codex_upkeep.py): app version, default model, bridge, update state.
struct CodexUpkeepModel: Equatable, JSONModel {
    var discover, automatic, follow: Bool
    var rows: [LabeledValue]
    var busy: Bool
    var pending: Bool
    var note: String

    init(_ j: JSON) {
        rows = j["rows"].list()
        busy = j["busy"].bool
        pending = j["pending"].bool
        discover = j["discover"].bool; automatic = j["auto_update"].bool; follow = j["follow_model"].bool
        note = j["note"].string
    }
}

struct CadenceRow: Equatable, ListModel {
    var id = 0
    var key: String
    var name: String
    var color: String
    var idle: String
    var active: String
    var hover: String
    var next: String

    init(_ j: JSON) {
        key = j["key"].string
        name = j["name"].string
        color = j["color"].string
        idle = j["idle"].string
        active = j["active"].string
        hover = j["hover"].string
        next = j["next"].string
    }
}

// MARK: The merged settings data

/// The last value of every settings section. A state message replaces only
/// the sections it carries.
struct SettingsData: Equatable {
    var page = ""
    var notice = ""
    var overview: OverviewModel?
    var detail: DetailModel?
    var sources: SourcesModel?
    var iq: IQModel?
    var tasks: TasksModel?
    var general: GeneralModel?

    /// Merges one `state.settings` object into the kept sections.
    func merged(with j: JSON) -> SettingsData {
        var next = self
        next.page = j["page"].string
        next.notice = j["notice"].string
        if j.has("overview") { next.overview = j["overview"].model() }
        if j.has("detail") { next.detail = j["detail"].model() }
        if j.has("sources") { next.sources = j["sources"].model() }
        if j.has("iq") { next.iq = j["iq"].model() }
        if j.has("tasks") { next.tasks = j["tasks"].model() }
        if j.has("general") { next.general = j["general"].model() }
        return next
    }
}

// MARK: Overview tiles' charts (mac/PROTOCOL.md `overview.metrics`)

/// A quota window as the overview tiles name and colour it.
struct QuotaHead: Equatable {
    var key: String
    var agent: String
    var window: String
    var slot: Int
    var color: String

    init(_ j: JSON) {
        key = j["key"].string
        agent = j["agent"].string
        window = j["window"].string
        slot = j["slot"].int ?? 0
        color = j["color"].string
    }

    var name: String {
        if window.isEmpty || window == agent { return agent }
        return window.hasPrefix(agent + " · ") ? window : "\(agent) · \(window)"
    }
    /// A stable identity across updates (the list position is not).
    var identity: String { "\(key)#\(slot)" }
}

struct TrendLine: Equatable, ListModel {
    var id = 0
    var head: QuotaHead
    /// Points of quota used in the 30 minutes (positive = used).
    var change: Double
    var points: [ChartPoint]

    init(_ j: JSON) {
        head = QuotaHead(j)
        change = j["change"].double ?? 0
        points = []
        for pair in j["points"].array {
            guard let t = pair[0].double, let v = pair[1].double else { continue }
            points.append(ChartPoint(id: points.count, time: t, value: min(max(v, 0), 100)))
        }
    }

    /// Remaining % at `time`, relative to the first reading (0 at the start, negative as quota goes).
    var deltas: [ChartPoint] {
        guard let base = points.first?.value else { return [] }
        return points.map { ChartPoint(id: $0.id, time: $0.time, value: $0.value - base) }
    }
}

struct QuotaTrendModel: Equatable, JSONModel {
    var start: Double
    var now: Double
    var lines: [TrendLine]

    init(_ j: JSON) {
        start = j["start"].double ?? 0
        now = j["now"].double ?? 0
        lines = j["lines"].list().filter { $0.points.count > 1 }
    }
}

struct RunwayRow: Equatable, ListModel {
    var id = 0
    var head: QuotaHead
    var remaining: Double
    var rate: Double?
    var exhaustsAt: Double?
    var resetAt: Double?
    var runsOut: Bool
    var paid: Bool
    var basis: String

    init(_ j: JSON) {
        head = QuotaHead(j)
        remaining = j["remaining"].double ?? 0
        rate = j["rate"].double.flatMap { $0 > 0 ? $0 : nil }
        exhaustsAt = j["exhausts_at"].double
        resetAt = j["reset_at"].double
        runsOut = j["runs_out"].bool
        paid = j["paid"].bool
        basis = j["basis"].string
    }

    /// Already used up (waiting for its reset).
    var empty: Bool { remaining <= 0.5 }
}

struct RunwayModel: Equatable, JSONModel {
    var now: Double
    var rows: [RunwayRow]

    init(_ j: JSON) {
        now = j["now"].double ?? 0
        rows = j["rows"].list()
    }
}
