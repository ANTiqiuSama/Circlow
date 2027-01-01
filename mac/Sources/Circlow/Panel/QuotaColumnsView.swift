import SwiftUI

/// The panel's top row, laid out like LumaCenter's card: the source's quota
/// ring on the left with its reset inside, and big readings with
/// bars on the right (each quota window, then the extra figure and TPS
/// when there is room).
struct PanelTop: View {
    let model: PanelModel
    let grown: Bool
    var announcementTime: Double?

    /// LumaCenter's card: a 70 pt ring in a 74 pt row (PanelRings, PanelAppsBlock).
    static let ring: CGFloat = 70
    static let height: CGFloat = 74
    private static let gap: CGFloat = 14

    var body: some View {
        let readings = PanelTop.readings(model)
        HStack(alignment: .top, spacing: Self.gap) {
            QuotaRing(columns: model.columns, grown: grown, size: Self.ring,
                      showBalance: announcementTime != nil && model.columns.count == 1,
                      announcementColor: model.resetAnnounced ? Color.hex(model.color) : nil)
            ForEach(readings) { reading in
                ReadingColumn(column: reading.column, auxiliary: reading.auxiliary,
                              size: readings.count >= 3 ? 30 : 36, grown: grown,
                              namesWeek: model.columns.count == 1 && !reading.auxiliary
                                  && (model.provider != "codex" || model.extra?.tone == "credits") && model.provider != "grok",
                              announced: reading.auxiliary ? nil : announcementTime.map {
                                  AnnouncedResetView.reading(reading.column, now: $0)
                              }, paired: model.columns.count == 2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 1)
            }
        }
        .frame(minHeight: Self.height, alignment: .top)
    }

    struct Reading: Identifiable {
        var column: QuotaColumn
        var auxiliary: Bool
        var id: String {
            let name = column.name.isEmpty ? column.label : column.name
            return "\(auxiliary ? "a" : "q")|\(name)|\(column.windowSeconds ?? 0)|\(column.unit)"
        }
    }

    /// Credits and TPS fit beside a single plan window. Keep credit
    /// balances outside the reset ring and its forecast.
    static func readings(_ model: PanelModel) -> [Reading] {
        var out = model.columns.filter { !$0.isEmpty }.prefix(3).map { Reading(column: $0, auxiliary: false) }
        let capacity = model.extra?.tone == "credits" ? 3 : 2
        for aux in [model.extra, model.tps].compactMap({ $0 }).filter({ !$0.isEmpty }) where out.count < capacity {
            out.append(Reading(column: aux, auxiliary: true))
        }
        return out
    }

    /// TPS when it did not get a reading of its own (shown under the chart).
    static func spareTPS(_ model: PanelModel) -> QuotaColumn? {
        guard let tps = model.tps, !tps.isEmpty else { return nil }
        return readings(model).contains { $0.auxiliary && $0.column == tps } ? nil : tps
    }
}

// MARK: Ring

/// One ring for the window that matters next, filled to what it has left,
/// with its reset inside: a used-up window (it decides when work can go
/// on), else the window that resets soonest (a weekly reset can come before
/// the 5-hour one), else the lowest share left.
struct QuotaRing: View {
    let columns: [QuotaColumn]
    let grown: Bool
    var size: CGFloat = 82
    var showBalance = false
    var announcementColor: Color?

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { context in
            let now = context.date.timeIntervalSince1970
            let focus = QuotaRing.focus(columns, now: now)
            let line = 7 * size / 70
            ZStack {
                if let focus, let fraction = focus.fraction {
                    let color = ringColor(focus)
                    let to = grown ? CGFloat(fraction) : 0
                    ZStack {
                        Circle().stroke(color.opacity(0.18), lineWidth: line)
                        Circle()
                            .trim(from: 0, to: max(0.001, to))
                            .stroke(color, style: StrokeStyle(lineWidth: line, lineCap: .round))
                            .opacity(to > 0 ? 1 : 0)
                        if focus.tone == "paid" {
                            Circle()
                                .stroke(Palette.positive.opacity(0.6), style: StrokeStyle(lineWidth: 1, dash: [2, 3]))
                        }
                    }
                    .rotationEffect(.degrees(-90))
                    .padding(line / 2)
                    .animation(.spring(duration: 0.9, bounce: 0.12), value: grown)
                    .animation(.smooth(duration: 0.4), value: fraction)
                    .id([focus.name.isEmpty ? focus.label : focus.name, String(focus.windowSeconds ?? 0)])
                } else {
                    Circle().stroke(Color.white.opacity(0.08), lineWidth: line).padding(line / 2)
                }
                CenterReading(column: focus, now: now, scale: size / 82, showBalance: showBalance)
                    .padding(.horizontal, line + 4)
            }
            .frame(width: size, height: size)
            .help(help(focus))
        }
    }

    /// The window the ring shows.
    static func focus(_ columns: [QuotaColumn], now: Double) -> QuotaColumn? {
        let rated = columns.filter { $0.fraction != nil && $0.tone != "muted" }
        let upcoming = { (column: QuotaColumn) -> Double? in
            column.resetAt.flatMap { $0 > now ? $0 : nil }
        }
        let empty = rated.filter { $0.fraction == 0 }
        if !empty.isEmpty {
            return empty.max { (upcoming($0) ?? 0) < (upcoming($1) ?? 0) }
        }
        if let warning = rated.filter({ ["low", "warning", "blocked"].contains($0.tone) }).min(by: { ($0.fraction ?? 1) < ($1.fraction ?? 1) }) {
            return warning
        }
        if let soonest = rated.filter({ upcoming($0) != nil }).min(by: { upcoming($0)! < upcoming($1)! }) {
            return soonest
        }
        return rated.min { ($0.fraction ?? 1) < ($1.fraction ?? 1) }
    }

    func ringColor(_ column: QuotaColumn) -> Color {
        // The arc signals the announcement. The centre figure and status chip
        // still carry the low-balance warning when both apply.
        if let announcementColor, !["paid", "blocked", "muted"].contains(column.tone) {
            return announcementColor
        }
        if column.tone == "low" { return Palette.warning }
        let color = Color.hex(column.color, Palette.text2)
        return column.tone == "blocked" ? color.opacity(0.45) : color
    }

    private func help(_ focus: QuotaColumn?) -> String {
        guard let focus else { return "" }
        let name = focus.name.isEmpty ? focus.label : focus.name
        if showBalance { return "\(name) 剩余 \(focus.value)\(focus.unit) · \(focus.planHint)" }
        let countdown = focus.resetAt.flatMap { ResetText.distance($0 - Date().timeIntervalSince1970) }
        return "\(name) 剩余 \(focus.value)\(focus.unit)" + (countdown.map { " · \($0)后重置" } ?? "")
    }
}

/// The ring's centre: when its window resets ("2.9h", "45m", "5.8d");
/// without a reset time, the share left.
private struct CenterReading: View {
    let column: QuotaColumn?
    let now: Double
    var scale: CGFloat = 1
    var showBalance = false

    var body: some View {
        VStack(spacing: 0) {
            if showBalance, let column {
                (Text(column.value).font(.digits(30 * scale))
                    + Text(column.unit).font(.system(size: 15 * scale, weight: .semibold)))
                    .foregroundStyle(column.tone == "low" ? Palette.warning : Palette.text)
                    .contentTransition(.numericText())
            } else if let reset = column?.resetAt, reset > now {
                let figure = ResetText.short(reset - now)
                (Text(figure.number).font(.digits(30 * scale))
                    + Text(figure.unit).font(.system(size: 15 * scale, weight: .semibold)))
                    .foregroundStyle(Palette.text)
                    .contentTransition(.numericText())
            } else if let fraction = column?.fraction {
                (Text(fraction > 0 && fraction < 0.01 ? "<1" : "\(Int((fraction * 100).rounded()))").font(.digits(30 * scale))
                    + Text("%").font(.system(size: 15 * scale, weight: .semibold)))
                    .foregroundStyle(Palette.text)
            } else {
                Text("—").font(.digits(24 * scale)).foregroundStyle(Palette.text3)
            }
        }
        .lineLimit(1)
        .minimumScaleFactor(0.6)
    }
}

enum ResetText {
    /// A reset `seconds` away as one figure and one unit letter, never a
    /// clock-like "2:58": "45m", "2.9h", "17h", "5.8d". Rounded up, so it
    /// never promises an earlier reset than the real one.
    static func short(_ seconds: Double) -> (number: String, unit: String) {
        let minutes = max(1, Int((seconds / 60).rounded(.up)))
        if minutes < 60 { return ("\(minutes)", "m") }
        let hours = Double(minutes) / 60
        if hours < 48 { return (figure(hours), "h") }
        return (figure(hours / 24), "d")
    }

    /// A reset `seconds` away in words, as the engine writes it: "4小时32分钟",
    /// "3天7小时", "35分钟", "323天". Rounded up, never "0分钟"; nil once due.
    static func distance(_ seconds: Double) -> String? {
        guard seconds > 0 else { return nil }
        let total = max(1, Int((seconds / 60).rounded(.up)))
        let days = total / 1440, hours = total % 1440 / 60, minutes = total % 60
        if days >= 30 { return "\(days)天" }
        if days > 0 { return hours > 0 ? "\(days)天\(hours)小时" : "\(days)天" }
        if hours > 0 { return minutes > 0 ? "\(hours)小时\(minutes)分钟" : "\(hours)小时" }
        return "\(minutes)分钟"
    }

    /// One decimal below ten ("2.9"), whole numbers above ("17").
    private static func figure(_ value: Double) -> String {
        let tenths = (value * 10).rounded(.up) / 10
        return tenths < 10 ? String(format: "%.1f", tenths) : "\(Int(value.rounded(.up)))"
    }
}

// MARK: Readings

/// A reading, as tall as the ring: on top a dot and how long until the
/// window resets, counting down live (its name when it has no reset time),
/// then the big figure and unit, and at the bottom, level with the ring's
/// lower edge, a bar for quota windows.
struct ReadingColumn: View {
    let column: QuotaColumn
    let auxiliary: Bool
    let size: CGFloat
    let grown: Bool
    /// The source's only window, so a weekly one says so; Codex's shows the countdown alone.
    let namesWeek: Bool
    let announced: AnnouncedResetView.Reading?
    let paired: Bool

    /// Where the bar sits, as LumaCenter's: its lower edge level with the
    /// ring's (the readings sit 1 pt lower).
    static let barTop: CGFloat = PanelTop.ring - BarTrack.line - 1

    var body: some View {
        let muted = column.tone == "muted"
        let low = column.tone == "low"
        let credits = column.tone == "credits"
        let balanceOnly = credits || muted || low || column.tone == "scheduled" || column.hasPlan
        let color = muted ? Palette.text3 : low ? Palette.warning : Color.hex(column.color, Palette.text2)
        let blocked = column.tone == "blocked"
        let active = column.tone == "active"
        return ZStack(alignment: .topLeading) {
            TimelineView(.periodic(from: .now, by: 10)) { context in
                let now = context.date.timeIntervalSince1970
                HStack(spacing: 5) {
                    if column.glyph == "scores" {
                        Image(systemName: "chart.bar.fill")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Palette.text3)
                    } else {
                        Circle().fill(auxiliary ? Palette.text3 : color).frame(width: 6, height: 6)
                    }
                    if tagged(now: now) { TintCapsule(text: column.tag, color: color, small: true) }
                    caption(now: now)
                        .font(.system(size: 12, weight: active ? .semibold : .regular))
                        .foregroundStyle(announced?.urgent == true ? Palette.warning :
                            muted ? Palette.text3 : active ? Palette.text : Palette.text2)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)
                        .contentTransition(.numericText())
                }
                .frame(height: 17)
                .help(column.planHint.isEmpty ? (column.name.isEmpty ? column.label : column.name) : column.planHint)
                .accessibilityHint(column.planHint)
            }
            HStack(alignment: .firstTextBaseline, spacing: 3) {
                if let announced, !paired {
                    if !announced.message.isEmpty {
                        Text(announced.message).font(.system(size: 21, weight: .semibold))
                            .foregroundStyle(Palette.text)
                    } else {
                        HStack(alignment: .firstTextBaseline, spacing: 3) {
                            if announced.hours > 0 {
                                figure(String(announced.hours), unit: "小时", color: Palette.text)
                            }
                            if announced.minutes > 0 {
                                figure(String(announced.minutes), unit: announced.hours > 0 ? "分" : "分钟",
                                       color: Palette.text, digitSize: announced.hours > 0 ? 21 : size)
                            }
                        }
                        .accessibilityElement(children: .ignore)
                        .accessibilityLabel("重置倒计时 " + announced.compact)
                    }
                } else {
                    figure(column.value, unit: column.unit,
                           color: blocked || muted ? Palette.text3 : low ? Palette.warning : Palette.text)
                }
                if let announced {
                    if paired {
                        Text(announced.compact).font(.system(size: 11.5)).monospacedDigit()
                            .foregroundStyle(Palette.text2)
                            .padding(.leading, 4)
                    }
                } else if !auxiliary, !column.estimateShort.isEmpty {
                    Text(column.estimateShort)
                        .font(.system(size: 11.5, weight: column.estimateFirst ? .medium : .regular))
                        .monospacedDigit()
                        .foregroundStyle(column.estimateFirst ? Palette.warning : Palette.text2)
                        .padding(.leading, 4)
                        .contentTransition(.opacity)
                        .help(column.estimate)
                        .accessibilityLabel(column.estimate)
                } else if !auxiliary, !blocked, !balanceOnly, column.tone != "warning", column.tone != "paid" {
                    PaceNote(value: column.fraction, resetAt: column.resetAt, windowSeconds: column.windowSeconds,
                             size: size >= 36 ? 12 : 11)
                        .padding(.leading, 3)
                }
            }
            .lineLimit(1)
            .minimumScaleFactor(0.6)
            .animation(Motion.fill, value: column.value)
            .padding(.top, 17)
            if let fraction = column.fraction, !auxiliary || credits {
                BarTrack(value: grown ? fraction : 0, color: blocked ? color.opacity(0.45) : color,
                         resetAt: column.resetAt, windowSeconds: column.windowSeconds, balanceOnly: balanceOnly)
                    .opacity(muted ? 0.55 : 1)
                    .animation(.spring(duration: 0.9, bounce: 0.12), value: grown)
                    .padding(.top, Self.barTop)
            }
        }
        .frame(height: PanelTop.height - 1, alignment: .topLeading)
    }

    @ViewBuilder
    private func figure(_ value: String, unit: String, color: Color, digitSize: CGFloat? = nil) -> some View {
        Text(value.isEmpty ? "—" : value)
            .font(.digits(digitSize ?? size))
            .foregroundStyle(color)
            .contentTransition(.numericText())
        if !unit.isEmpty {
            Text(unit)
                .font(.system(size: size >= 36 ? 15 : 13))
                .foregroundStyle(column.tone == "muted" ? Palette.text3 : Palette.text2)
        }
    }

    /// Whether the countdown is named by the column's tag, on a tint before it.
    private func tagged(now: Double) -> Bool {
        !column.tag.isEmpty && column.planLabel.isEmpty && column.tone != "muted" && (column.resetAt ?? 0) > now
    }

    /// How long until the window resets, counting down ("4小时20分钟"),
    /// then a note from the engine (bought credit); without a reset time,
    /// the window's name.
    private func caption(now: Double) -> Text {
        if column.tone == "credits" {
            return Text(column.label + (column.note.isEmpty ? "" : " · " + column.note))
        }
        if let announced {
            let name = column.windowSeconds == 604800 ? "每周" : "5 小时"
            if announced.caption.isEmpty { return Text(paired ? name : "重置倒计时") }
            return Text((paired ? name + " · " : "") + announced.caption)
        }
        if !column.planLabel.isEmpty { return Text(column.planLabel) }
        if !column.glyph.isEmpty { return Text(column.label) }
        let countdown = column.resetAt.flatMap { ResetText.distance($0 - now) }
        let name = column.name.isEmpty ? column.label : column.name
        if column.tone == "muted" { return Text("\(name) · 受周额度限制") }
        if column.tone == "low", !tagged(now: now) { return Text(countdown.map { "\(name) · \($0)" } ?? name) }
        let showName = !tagged(now: now) && ((namesWeek && column.windowSeconds == 7 * 86400)
            || (column.note == column.name && !column.name.isEmpty))
        let head = countdown.map { showName ? "\(name) · \($0)" : $0 } ?? name
        let note = column.note == column.name || column.note == column.label ? "" : column.note
        guard !note.isEmpty else { return Text(head) }
        let tail = Text(note).foregroundStyle(column.tone == "paid" ? Palette.positive : Palette.text3)
        return head.isEmpty ? tail : Text(head) + Text(" · ") + tail
    }
}

/// How a window's quota compares with the clock (forecast.py's pace_bar and
/// pace_text in the engine): what is left of it against what an even pace
/// would have left, the share of the window's time still to go.
enum Pace {
    /// The middle of a bar: an even pace.
    static let even = 0.5
    /// This much of the quota to spare fills the bar's right half.
    static let spareFull = 0.30

    /// The share of the window's time still left, 0...1; nil when the reset or the length is unknown.
    static func timeLeft(_ resetAt: Double?, _ windowSeconds: Double?, now: Double) -> Double? {
        guard let resetAt, let windowSeconds, windowSeconds > 0, resetAt > now else { return nil }
        return min(1, (resetAt - now) / windowSeconds)
    }

    /// How far a bar is filled from its left end, 0...1.
    static func reach(_ value: Double, _ share: Double) -> Double {
        let left = min(max(value, 0), 1)
        if left < share { return even * left / share }
        return left > 0 ? even + even * min(1, (left - share) / spareFull) : 0
    }

    /// Points of the whole quota to spare, below zero when it goes faster than the clock.
    static func points(_ value: Double, _ share: Double) -> Int {
        Int((min(max(value, 0), 1) * 100 - share * 100 + 0.5).rounded(.down))
    }
}

/// A quota bar, its middle an even pace. The fill runs from the left: behind
/// the clock it stops short of the middle, as far as the quota keeps up;
/// with time to spare it goes on past the middle in green. All of it as
/// thick as the bars under LumaCenter's big readings; only the mark in the
/// middle stands out. Nothing is drawn while the reset or the window's
/// length is unknown.
struct BarTrack: View {
    var value: Double
    var color: Color
    var resetAt: Double?
    var windowSeconds: Double?

    var balanceOnly = false

    static let line: CGFloat = 4
    static let mark: CGFloat = 8

    var body: some View {
        // Once a minute: the shortest window (5 hours) moves a third of a percent in that time.
        TimelineView(.periodic(from: .now, by: 60)) { context in
            if balanceOnly {
                ZStack {
                    Color.white.opacity(0.13)
                    BarSpan(from: 0, reach: min(1, max(value, 0)), to: 1).fill(color)
                }
                .frame(height: Self.line)
                .clipShape(Capsule())
            } else if let share = Pace.timeLeft(resetAt, windowSeconds, now: context.date.timeIntervalSince1970) {
                let reach = Pace.reach(value, share)
                ZStack {
                    ZStack {
                        Color.white.opacity(0.13)
                        BarSpan(from: 0, reach: reach, to: Pace.even).fill(color)
                        BarSpan(from: Pace.even, reach: reach, to: 1).fill(Palette.positive)
                    }
                    .frame(height: Self.line)      // or the taller mark would stretch it
                    .clipShape(Capsule())
                    Capsule().fill(Palette.text)
                        .frame(width: 1.5, height: Self.mark)
                        .opacity(reach > 0 ? 1 : 0)
                }
            }
        }
        .frame(height: Self.line)      // the mark reaches past it
    }
}

/// The part of a bar between `from` and `to` that `reach` has got to.
private struct BarSpan: Shape {
    var from: Double
    var reach: Double
    var to: Double

    var animatableData: Double {
        get { reach }
        set { reach = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let end = min(reach, to)
        guard end > from else { return Path() }
        // Never less than a dot at the left end.
        let width = max(rect.width * CGFloat(end - from), from == 0 ? rect.height : 0)
        return Path(CGRect(x: rect.minX + rect.width * CGFloat(from), y: rect.minY, width: width, height: rect.height))
    }
}

/// "宽裕 7%" or "超前 23%": the bar in words. Empty when even, used up or unknown.
struct PaceNote: View {
    var value: Double?
    var resetAt: Double?
    var windowSeconds: Double?
    var size: CGFloat = 12

    var body: some View {
        TimelineView(.periodic(from: .now, by: 60)) { context in
            if let value, value > 0,
               let share = Pace.timeLeft(resetAt, windowSeconds, now: context.date.timeIntervalSince1970) {
                let points = Pace.points(value, share)
                if points != 0 {
                    Text(points > 0 ? "宽裕 \(points)%" : "超前 \(-points)%")
                        .font(.system(size: size, weight: .medium))
                        .foregroundStyle(points > 0 ? Palette.positive : Palette.danger)
                        .monospacedDigit()
                        .help("和匀速使用相比")
                }
            }
        }
    }
}

extension Font {
    /// LumaCenter's figures: condensed semibold, tabular digits.
    static func digits(_ size: CGFloat, weight: Font.Weight = .semibold) -> Font {
        .system(size: size, weight: weight).width(.condensed).monospacedDigit()
    }
}
