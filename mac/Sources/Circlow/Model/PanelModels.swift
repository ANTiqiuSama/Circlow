import Foundation

/// The click-to-open panel of one source (`state.panel`).
struct PanelModel: Equatable, JSONModel {
    var provider: String
    var title: String
    var color: String
    var status: String
    var tone: String
    var toneColor: String
    var tokens: String
    var banner: String
    var bannerAlert: String
    var intel: [IntelScore]
    var intelNote: String
    var quotaReset: String
    var sharedReset: Bool
    var resetAnnounced: Bool

    /// Only an automatic Codex reset. A Claude card needs manual activation.
    var showsResetDuration: Bool {
        provider == "codex" && tone != "stale" && tone != "error"
            && !quotaReset.isEmpty && (1...2).contains(columns.count)
            && columns.allSatisfy { !$0.planLabel.isEmpty && $0.tag.isEmpty && ($0.fraction ?? 0) > 0 }
    }

    var columns: [QuotaColumn]
    var tps: QuotaColumn?
    var extra: QuotaColumn?
    var forecast: String
    var forecastTone: String
    var forecastColor: String
    var hints: [Hint]
    var bubbles: [Bubble]
    var chart: PanelChart?

    init(_ j: JSON) {
        provider = j["provider"].string
        title = j["title"].string
        color = j["color"].string
        status = j["status"].string
        tone = j["tone"].string
        toneColor = j["tone_color"].string
        tokens = j["tokens"].string
        banner = j["banner"].string
        bannerAlert = j["banner_alert"].string
        intel = j["intel"].list()
        intelNote = j["intel_note"].string
        quotaReset = j["quota_reset"].string
        sharedReset = j["shared_reset"].bool
        resetAnnounced = j["reset_announced"].bool
        columns = j["columns"].list()
        tps = j["tps"].model()
        extra = j["extra"].model()
        forecast = j["forecast"].string
        forecastTone = j["forecast_tone"].string
        forecastColor = j["forecast_color"].string
        hints = j["hints"].list()
        bubbles = j["bubbles"].list()
        chart = j["chart"].model()
    }
}

struct IntelScore: Equatable, ListModel {
    var id = 0
    var name: String
    var score: String
    var color: String
    var running: Bool

    init(_ j: JSON) {
        name = j["name"].string
        score = j["score"].string
        color = j["color"].string
        running = j["running"].bool
    }
}

/// A quota window, or the TPS / extra figure (which have no fraction).
struct QuotaColumn: Equatable, ListModel {
    var id = 0
    var label: String
    /// The window's own name ("5 小时", "每周"); the label is its countdown.
    var name: String
    /// Per-window details for an announced reset. Empty on older engines.
    var planLabel = ""
    var planHint = ""
    var estimate = ""
    var estimateShort = ""
    var estimateFirst = false
    var exhaustsAt: Double?
    var lastsUntilReset = false
    /// What the countdown runs to when it is not the window's reset ("重置卡").
    var tag = ""
    /// "scores": a model's score, titled by the scores' glyph and its label.
    var glyph = ""
    /// TPS only: the wait for the first output, which the rate leaves out ("首字 1.1 秒"). Empty on older engines.
    var delay = ""
    /// When the window resets (Unix seconds), nil when unknown.
    var resetAt: Double?
    /// How long the window is, nil when unknown (its bar compares the quota with the time left).
    var windowSeconds: Double?
    var value: String
    var unit: String
    var fraction: Double?
    var note: String
    var color: String
    var tone: String

    init(_ j: JSON) {
        label = j["label"].string
        name = j["name"].string
        planLabel = j["plan_label"].string
        planHint = j["plan_hint"].string
        estimate = j["estimate"].string
        estimateShort = j["estimate_short"].string
        estimateFirst = j["estimate_first"].bool
        exhaustsAt = j["exhausts_at"].double
        lastsUntilReset = j["lasts_until_reset"].bool
        tag = j["tag"].string
        glyph = j["glyph"].string
        delay = j["delay"].string
        resetAt = j["reset_at"].double
        windowSeconds = j["window_seconds"].double
        value = j["value"].string
        unit = j["unit"].string
        fraction = j["fraction"].double.map { min(max($0, 0), 1) }
        note = j["note"].string
        color = j["color"].string
        tone = j["tone"].string
    }

    var isEmpty: Bool { label.isEmpty && value.isEmpty && note.isEmpty && planLabel.isEmpty && estimate.isEmpty }
    var hasPlan: Bool { !planLabel.isEmpty || !estimate.isEmpty }

    /// A column made on this side (the overview's quota rows drawn as rings).
    init(label: String, name: String = "", resetAt: Double? = nil, value: String, unit: String = "",
         fraction: Double?, note: String = "", color: String, tone: String = "") {
        self.label = label
        self.name = name
        self.resetAt = resetAt
        self.value = value
        self.unit = unit
        self.fraction = fraction
        self.note = note
        self.color = color
        self.tone = tone
    }
}

struct Hint: Equatable, ListModel {
    var id = 0
    var kind: String
    var text: String
    var color: String

    init(_ j: JSON) {
        kind = j["kind"].string
        text = j["text"].string
        color = j["color"].string
    }
}

struct Bubble: Equatable, ListModel {
    var id = 0
    /// The engine's id for this task (for open_session / merge / split).
    var key: String
    var title: String
    var doing: String
    var detail: String
    var color: String
    var live: Bool
    var waiting: String
    var count: Int
    var focus: Bool

    init(_ j: JSON) {
        key = j["key"].string
        title = j["title"].string
        doing = j["doing"].string
        detail = j["detail"].string
        color = j["color"].string
        live = j["live"].bool
        waiting = j["waiting"].string
        count = j["count"].int ?? 1
        focus = j["focus"].bool(default: true)
    }

    /// Which task this row is, for remembering it was read.
    var needsAttention: Bool { ["blocked", "asked", "failed"].contains(waiting) }
    var readID: String { key.isEmpty ? title : key }

    /// What the row says that counts as news: whether it runs (not each
    /// step it takes), how it ended ("已完成", without the "· 20分" that
    /// ages), a question waiting, how many sessions. Not the title, which
    /// the engine tidies up after the fact.
    var readState: String {
        let state = live ? "live" : (doing.components(separatedBy: " · ").first ?? doing)
        return [state, waiting, String(count)].joined(separator: "|")
    }
}

struct ChartPoint: Equatable, Identifiable {
    var id: Int
    var time: Double
    var value: Double
    var date: Date { Date(timeIntervalSince1970: time) }
}

struct ChartSeries: Equatable, ListModel {
    var id = 0
    var key: String
    var group: String
    var period: String
    var stale: Bool
    var companion = false
    var background = false
    var windowMinutes: Double?
    var comparisonColor: String { windowMinutes == 10080 ? "#68D2E8" : "#FABD71" }
    var label: String
    var color: String
    var idle: Bool
    var points: [ChartPoint]
    var forecast: [ChartPoint]
    /// The pace in % per hour (nil when idle or flat), and the next reset:
    /// the forecast is drawn again from them as a hover widens the view.
    var rate: Double?
    var resetAt: Double?

    init(_ j: JSON) {
        label = j["label"].string
        key = j["key"].string.isEmpty ? label : j["key"].string
        group = j["group"].string
        period = j["period"].string
        windowMinutes = j["window_minutes"].double
        stale = j["stale"].bool
        color = j["color"].string
        idle = j["idle"].bool
        points = ChartSeries.points(j["points"])
        forecast = ChartSeries.points(j["forecast"])
        rate = j["rate"].double.flatMap { $0 > 0 ? $0 : nil }
        resetAt = j["reset_at"].double
    }

    private static func points(_ j: JSON) -> [ChartPoint] {
        var out: [ChartPoint] = []
        for pair in j.array {
            guard let t = pair[0].double, let v = pair[1].double else { continue }
            out.append(ChartPoint(id: out.count, time: t, value: min(max(v, 0), 100)))
        }
        return out
    }
}

/// Remaining % over time.
struct PanelChart: Equatable, JSONModel {
    var start: Double
    var end: Double
    var now: Double
    var series: [ChartSeries]
    var options: [ChartSeries]

    init(_ j: JSON) {
        start = j["start"].double ?? 0
        end = j["end"].double ?? 0
        now = j["now"].double ?? 0
        series = j["series"].list()
        let all = series + j["alternatives"].list(ChartSeries.self)
        let byKey = Dictionary(all.map { ($0.key, $0) }, uniquingKeysWith: { a, _ in a })
        options = j["order"].strings.compactMap { byKey[$0] }.filter { !$0.group.isEmpty && !$0.points.isEmpty }
    }

    var hasData: Bool { series.contains { !$0.points.isEmpty || !$0.forecast.isEmpty } }

    /// Keep an explicit choice across updates. The automatic series is
    /// just the initial choice for that model, never an index into a list.
    func choices(selected: String) -> [ChartSeries] {
        var groups = Set<String>()
        return options.filter { groups.insert($0.group).inserted }.map { first in
            options.first { $0.group == first.group && $0.key == selected }
                ?? series.first { $0.group == first.group } ?? first
        }
    }

    func preferred(_ provider: String) -> String {
        let matches = series.filter { $0.key == provider || $0.key.hasPrefix(provider + ":") }
        let active = matches.filter { !$0.idle }
        let candidates = active.isEmpty ? matches : active
        return candidates.first(where: { $0.key.contains(":pool:\(provider):") })?.key ?? candidates.first?.key ?? ""
    }

    /// The focused period drives the cursor. Its peers and the other
    /// models share the same axes, without competing forecasts.
    func comparison(_ selected: ChartSeries) -> [ChartSeries] {
        var first = selected
        let peers = options.filter { $0.group == selected.group && $0.key != selected.key }
        if !peers.isEmpty { first.color = selected.comparisonColor }
        var lines = [first]
        for var peer in peers {
            peer.idle = true
            peer.rate = nil
            peer.companion = true
            peer.color = peer.comparisonColor
            lines.append(peer)
        }
        for var other in series where other.group != selected.group {
            other.idle = true
            other.rate = nil
            other.background = true
            lines.append(other)
        }
        return lines
    }

    func inspected(_ key: String) -> ChartSeries? {
        guard var line = options.first(where: { $0.key == key }) else { return nil }
        // An idle line is readable on its own, without a made-up forecast.
        if line.idle { line.rate = nil }
        line.idle = false
        return line
    }
}
