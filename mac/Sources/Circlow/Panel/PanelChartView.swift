import AppKit
import SwiftUI

/// The panel's middle block, like LumaCenter's chart well: the remaining
/// quota of every model over time, drawn as the Windows panel draws it
/// (agent_panel.burn_sprite), with the small figures (TPS, today's tokens
/// and cost) on its top line.
///
/// - A legend names every line, the sources in use first and fullest first;
///   idle sources (faint lines) only while they fit. With one source in use,
///   when it runs out (or resets) is named beside it.
/// - The %-axis fits the readings in view: the top at the next round level,
///   0% always at the bottom, depth below the top mapped like an asinh /
///   symlog scale, so a few points of use stay readable.
/// - Sources in use get a fill, a solid line and their pace carried forward
///   dashed until the quota runs out, the window resets or the view ends;
///   resets are faint dashed rules, the earliest exhaustion a dashed rule in
///   its colour.
/// - Round clock times along the bottom, "now" brighter at its mark.
/// - While the panel stays open the view widens: at once to 30 minutes, then
///   after a rest to 2 hours and to 5 hours, each step easing (smootherstep)
///   by an even ratio, the %-axis easing between the two views' scales.
struct PanelChartView: View {
    let chart: PanelChart?
    /// Small figures on the top line, left to right.
    let stats: [String]
    /// When the panel came up: the view widens from then on.
    var opened: Date = .distantPast
    /// The well's inner width (the legend wraps to it).
    var width: CGFloat = PanelChartView.width
    var plotHeight: CGFloat = PanelChartView.plotHeight

    @LocalState private var settled = false

    /// The well's inner width (the panel's content minus the well's padding).
    static let width = PanelMetrics.width - 36 - 24
    static let plotHeight: CGFloat = 78

    var body: some View {
        let lines = chart.map { $0.series.filter { !$0.points.isEmpty } } ?? []
        VStack(alignment: .leading, spacing: 6) {
            header(lines)
            if let chart, !lines.isEmpty {
                TimelineView(.animation(minimumInterval: 1.0 / 30, paused: settled)) { context in
                    let base = Burn.View(start: chart.start, end: chart.end, now: chart.now)
                    let view = Burn.dwell(base, rested: context.date.timeIntervalSince(opened), lines: lines)
                    BurnPlot(lines: lines, view: view)
                }
                .frame(height: plotHeight)
                .task(id: TaskKey(opened: opened, start: chart.start, now: chart.now)) {
                    let base = (chart.now - chart.start) / 60
                    let left = opened.timeIntervalSinceNow + Burn.duration(base: base) + 0.1
                    settled = left <= 0
                    guard left > 0 else { return }
                    try? await Task.sleep(nanoseconds: UInt64(left * 1_000_000_000))
                    if !Task.isCancelled { settled = true }
                }
            }
        }
        .padding(EdgeInsets(top: 8, leading: 12, bottom: 6, trailing: 12))
        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private struct TaskKey: Equatable {
        var opened: Date
        var start: Double
        var now: Double
    }

    // MARK: Top line

    /// The legend (wrapping onto further rows when needed), the lone
    /// source's "runs out" tag, and the figures on the right.
    private func header(_ lines: [ChartSeries]) -> some View {
        let statsText = stats.joined(separator: " · ")
        let statsWidth = statsText.isEmpty ? 0 : Burn.measure(statsText, size: 11, digits: true) + 10
        let tag = Burn.tag(lines, now: chart?.now ?? Date().timeIntervalSince1970)
        let tagWidth = tag.map { Burn.measure($0.text, size: 10) + 12 } ?? 0
        let legend = Burn.legend(lines, firstRow: width - statsWidth, rows: width, idleReserve: tagWidth)
        let firstRowEnd = legend.filter { $0.row == 0 }.map(\.end).max() ?? 0
        // The row's gaps (8 between items, at least 6 of spacer) on top of
        // the measured widths, and a little slack for rounding.
        let showTag = tag != nil && firstRowEnd + tagWidth + statsWidth + 12 <= width
        let rows = (legend.map(\.row).max() ?? -1) + 1
        return VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                legendRow(legend.filter { $0.row == 0 })
                Spacer(minLength: 6)
                if showTag, let tag {
                    Text(tag.text)
                        .font(.system(size: 10))
                        .foregroundStyle(tag.color.map { Color.hex($0) } ?? Palette.text3)
                        .lineLimit(1)
                }
                if !statsText.isEmpty {
                    Text(statsText)
                        .font(.system(size: 11).monospacedDigit())
                        .foregroundStyle(Palette.text2)
                        .lineLimit(1)
                        .fixedSize()
                        .layoutPriority(1)
                        .contentTransition(.numericText())
                }
            }
            ForEach(Array(1..<max(rows, 1)), id: \.self) { row in
                legendRow(legend.filter { $0.row == row })
            }
        }
    }

    private func legendRow(_ entries: [Burn.LegendEntry]) -> some View {
        HStack(spacing: 12) {
            ForEach(entries) { entry in
                HStack(spacing: 3) {
                    if entry.dot {
                        Circle()
                            .fill(Color.hex(entry.color).opacity(entry.idle ? Burn.idleAlpha : 1))
                            .frame(width: 5, height: 5)
                    }
                    Text(entry.text)
                        .font(.system(size: 10))
                        .foregroundStyle(entry.muted ? Palette.text3 : Color.hex(entry.color))
                        .lineLimit(1)
                        .fixedSize()
                }
            }
        }
    }
}

// MARK: The plot

/// The lines in one view of the chart.
private struct BurnPlot: View {
    let lines: [ChartSeries]
    let view: Burn.View

    var body: some View {
        Canvas { context, size in
            draw(in: &context, size: size)
        }
    }

    private static let grid = Color(red: 240 / 255, green: 238 / 255, blue: 230 / 255)

    private func draw(in context: inout GraphicsContext, size: CGSize) {
        let column: CGFloat = 30              // the %-labels, on the right as in LumaCenter's wells
        let axisRow: CGFloat = 13
        let left: CGFloat = 0, right = size.width - column, top: CGFloat = 5, bottom = size.height - axisRow
        let span = max(1, view.end - view.start)
        let drawn = lines.map { (line: $0, points: Burn.points($0, in: view)) }
        let fitted = Burn.axisValues(drawn.map { ($0.line, $0.points.history) })
        let axis = view.axis ?? Burn.scale(fitted)
        let ticks = Burn.ticks(axis, values: fitted.flatMap { $0 })
        func X(_ t: Double) -> CGFloat { left + (right - left) * CGFloat((t - view.start) / span) }
        func Y(_ r: Double) -> CGFloat { top + (bottom - top) * CGFloat(axis.position(r)) }

        // Levels: a faint rule each, 0% a little brighter, the label on the right.
        for level in ticks {
            var rule = Path()
            rule.move(to: CGPoint(x: left, y: Y(level)))
            rule.addLine(to: CGPoint(x: right, y: Y(level)))
            context.stroke(rule, with: .color(Self.grid.opacity(level == 0 ? 34 / 255 : 16 / 255)), lineWidth: 1)
            context.draw(Text(Burn.levelText(level)).font(.system(size: 9).monospacedDigit()).foregroundColor(Palette.text3),
                         at: CGPoint(x: size.width, y: Y(level)), anchor: .trailing)
        }

        // Resets of the sources in use: faint dashed rules.
        let resets = Set(lines.filter { !$0.idle }.compactMap(\.resetAt))
        for reset in resets where view.start <= reset && reset <= view.end {
            context.stroke(vertical(X(reset), top, bottom), with: .color(Self.grid.opacity(70 / 255)),
                           style: StrokeStyle(lineWidth: 1, dash: [2, 2]))
        }

        // Fills under the sources in use (lighter when several overlap), then
        // every line over all fills, idle ones thin and faint underneath.
        let filled = drawn.filter { !$0.line.idle && $0.points.history.count >= 2 }.count
        for item in drawn where !item.line.idle && item.points.history.count >= 2 {
            let color = Color.hex(item.line.color)
            let history = item.points.history
            var area = polyline(history, X, Y)
            area.addLine(to: CGPoint(x: X(history[history.count - 1].time), y: bottom))
            area.addLine(to: CGPoint(x: X(history[0].time), y: bottom))
            area.closeSubpath()
            let strength = filled == 1 ? 0.28 : 0.14
            context.fill(area, with: .linearGradient(Gradient(colors: [color.opacity(strength), color.opacity(0.02)]),
                                                    startPoint: CGPoint(x: 0, y: top), endPoint: CGPoint(x: 0, y: bottom)))
        }
        for item in drawn.sorted(by: { $0.line.idle && !$1.line.idle }) {
            let color = Color.hex(item.line.color)
            if item.points.history.count >= 2 {
                context.stroke(polyline(item.points.history, X, Y),
                               with: .color(item.line.idle ? color.opacity(Burn.idleAlpha) : color),
                               style: StrokeStyle(lineWidth: item.line.idle ? 1 : 1.6, lineCap: .round, lineJoin: .round))
            }
            if !item.line.idle {
                if item.points.projection.count >= 2 {
                    context.stroke(polyline(Burn.curve(item.points.projection), X, Y), with: .color(color.opacity(200 / 255)),
                                   style: StrokeStyle(lineWidth: 1.3, lineCap: .round, dash: [5, 4]))
                }
                if let last = item.points.history.last {
                    let dot = CGRect(x: X(last.time) - 2, y: Y(last.value) - 2, width: 4, height: 4)
                    context.fill(Path(ellipseIn: dot), with: .color(color))
                }
            }
        }

        // The earliest exhaustion in view: a dashed rule in its colour.
        let exhaustions = drawn.filter { !$0.line.idle }.compactMap { item in item.points.exhausts.map { (at: $0, line: item.line) } }
        if let first = exhaustions.min(by: { $0.at < $1.at }), view.start <= first.at, first.at <= view.end {
            context.stroke(vertical(X(first.at), top, bottom), with: .color(Color.hex(first.line.color).opacity(140 / 255)),
                           style: StrokeStyle(lineWidth: 1, dash: [2, 2]))
        }

        if drawn.allSatisfy({ $0.points.history.count < 2 }) {
            context.draw(Text("正在积累用量记录").font(.system(size: 10)).foregroundColor(Palette.text3),
                         at: CGPoint(x: (left + right) / 2, y: (top + bottom) / 2))
        }

        clock(in: &context, X: X, left: left, right: size.width, bottom: bottom, axisRow: axisRow)
    }

    /// Round times at even steps, and "now" at its mark, brighter; a time
    /// too close to "now" or the left edge is left out.
    private func clock(in context: inout GraphicsContext, X: (Double) -> CGFloat,
                       left: CGFloat, right: CGFloat, bottom: CGFloat, axisRow: CGFloat) {
        let y = bottom + 3 + axisRow / 2
        let font = Font.system(size: 9).monospacedDigit()
        let nowX = X(min(view.now, view.end))
        let now = context.resolve(Text(Burn.clock(view.now, now: view.now)).font(font).foregroundColor(Palette.text2))
        let nowWidth = now.measure(in: CGSize(width: 200, height: 20)).width
        let nowLeft = min(nowX - nowWidth / 2, right - nowWidth)
        context.stroke(vertical(nowX, bottom, bottom + 2.5), with: .color(Palette.text2.opacity(0.6)), lineWidth: 1)
        context.draw(now, at: CGPoint(x: nowLeft, y: y), anchor: .leading)
        var edge = left
        for stamp in Burn.timeTicks(view) {
            let x = X(stamp)
            let label = context.resolve(Text(Burn.clock(stamp, now: view.now)).font(font).foregroundColor(Palette.text3))
            let half = label.measure(in: CGSize(width: 200, height: 20)).width / 2
            if x - half < edge || x + half > nowLeft - 6 { continue }
            context.stroke(vertical(x, bottom, bottom + 2), with: .color(Palette.text3.opacity(0.5)), lineWidth: 1)
            context.draw(label, at: CGPoint(x: x, y: y))
            edge = x + half + 6
        }
    }

    private func vertical(_ x: CGFloat, _ from: CGFloat, _ to: CGFloat) -> Path {
        var path = Path()
        path.move(to: CGPoint(x: x, y: from))
        path.addLine(to: CGPoint(x: x, y: to))
        return path
    }

    private func polyline(_ points: [Burn.Point], _ X: (Double) -> CGFloat, _ Y: (Double) -> CGFloat) -> Path {
        var path = Path()
        for (index, point) in points.enumerated() {
            let p = CGPoint(x: X(point.time), y: Y(point.value))
            if index == 0 { path.move(to: p) } else { path.addLine(to: p) }
        }
        return path
    }
}

// MARK: The maths (agent_panel.py, burn_*)

enum Burn {
    struct Point: Equatable {
        var time: Double
        var value: Double
    }

    /// The span shown and the forecast strip; `axis` is set while a zoom
    /// eases between two views' scales.
    struct View: Equatable {
        var start: Double
        var end: Double
        var now: Double
        var axis: Scale?
    }

    /// Remaining-% axis: `top` at the upper edge, 0% always at the baseline;
    /// about linear within `width` points of the top, logarithmic beyond.
    struct Scale: Equatable {
        var top = 100.0
        var width = 100.0

        /// 0 at the top edge, 1 at 0% left.
        func position(_ remaining: Double) -> Double {
            let depth = top - max(0, min(top, remaining))
            return log1p(depth / width) / log1p(top / width)
        }
    }

    static let spans: [Double] = [10, 30, 60, 120, 300]
    static let ticksEvery: [Double] = [2, 5, 15, 30, 60]          // minutes between clock labels, per span
    static let futureShare = 0.10, minFuture = 60.0
    /// The hover zoom: (target minutes, rest, ease). The first beat still
    /// ahead of the opened span starts at once; later ones keep their rest.
    static let beats: [(target: Double, delay: Double, ease: Double)] = [(30, 0, 1.2), (120, 2.5, 1.2), (300, 2.5, 1.2)]
    static let tops: [Double] = [1, 2, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 95, 98, 99, 100]
    static let levels: [Double] = [99.5, 99, 98, 95, 90, 85, 80, 75, 70, 60, 50, 40, 30, 20, 10, 5, 2, 1]
    static let minSpread = 1.0      // % points: flatter series are readings, not trends to magnify
    static let band = 0.6           // share of the plot a trend may take; the rest keeps 0% in sight
    static let tickGap = 0.28       // of plot height, so labels never touch
    static let idleAlpha = 110.0 / 255

    static func smootherstep(_ t: Double) -> Double {
        let t = min(1, max(0, t))
        return t * t * t * (t * (6 * t - 15) + 10)
    }

    static func future(_ back: Double) -> Double { max(futureShare * back, min(back, minFuture)) }

    static func view(_ view: View, minutes: Double) -> View {
        let back = minutes * 60
        return View(start: view.now - back, end: view.now + future(back), now: view.now)
    }

    // Zoom

    static func plan(base: Double) -> [(target: Double, delay: Double, ease: Double)] {
        var plan: [(target: Double, delay: Double, ease: Double)] = []
        for beat in beats where base < beat.target - 1e-6 {
            plan.append((beat.target, plan.isEmpty ? 0 : beat.delay, beat.ease))
        }
        return plan
    }

    /// How long the zoom from `base` minutes takes in all.
    static func duration(base: Double) -> Double {
        plan(base: base).reduce(0) { $0 + $1.delay + $1.ease }
    }

    /// The view after the panel has been open `rested` seconds.
    static func dwell(_ chart: View, rested: Double, lines: [ChartSeries]) -> View {
        var chart = chart, rested = rested
        var base = (chart.now - chart.start) / 60
        for beat in plan(base: base) {
            let p = beat.ease > 0 ? smootherstep((rested - beat.delay) / beat.ease) : 1
            if p < 1 { return eased(chart, origin: base, target: beat.target, p: p, lines: lines) }
            chart = view(chart, minutes: beat.target)
            base = beat.target
            rested -= beat.delay + beat.ease
        }
        return chart
    }

    /// Widening from `origin` minutes to `target` by `p`: the span grows by
    /// an even ratio, the %-axis eases between the two views' scales.
    private static func eased(_ chart: View, origin: Double, target: Double, p: Double, lines: [ChartSeries]) -> View {
        guard p > 0 else { return chart }
        var widened = view(chart, minutes: origin * pow(target / origin, p))
        let a = axis(chart, lines: lines), b = axis(view(chart, minutes: target), lines: lines)
        widened.axis = Scale(top: a.top + (b.top - a.top) * p, width: a.width * pow(b.width / a.width, p))
        return widened
    }

    static func axis(_ view: View, lines: [ChartSeries]) -> Scale {
        scale(axisValues(lines.map { ($0, points($0, in: view).history) }))
    }

    // Lines

    /// One line in a view: its readings (entering at the left edge at the
    /// level it had then), the forecast from the last reading at its pace
    /// until it runs out, resets or the view ends, and when it runs out
    /// (before its reset).
    static func points(_ line: ChartSeries, in view: View) -> (history: [Point], projection: [Point], exhausts: Double?) {
        let all = line.points.map { Point(time: $0.time, value: max(0, min(100, $0.value))) }
        var history = all.filter { view.start <= $0.time && $0.time <= view.end }
        if let earlier = all.last(where: { $0.time < view.start }), history.first.map({ $0.time > view.start }) ?? true {
            var value = earlier.value
            if let next = history.first {
                value += (next.value - earlier.value) * (view.start - earlier.time) / max(1e-9, next.time - earlier.time)
            }
            history.insert(Point(time: view.start, value: value), at: 0)
        }
        guard let last = history.last, let rate = line.rate, rate > 0, !line.idle else { return (history, [], nil) }
        let exhausts = last.time + last.value / rate * 3600
        let stop = min(min(view.end, line.resetAt ?? view.end), exhausts)
        let seen: Double? = line.resetAt.map { exhausts <= $0 ? exhausts : nil } ?? exhausts
        guard stop > last.time else { return (history, [], seen) }
        return (history, [last, Point(time: stop, value: max(0, last.value - rate * (stop - last.time) / 3600))], seen)
    }

    /// A straight forecast sampled, so it bends with the axis.
    static func curve(_ projection: [Point], steps: Int = 32) -> [Point] {
        guard projection.count >= 2, let a = projection.first, let b = projection.last else { return projection }
        return (0...steps).map { index in
            let f = Double(index) / Double(steps)
            return Point(time: a.time + (b.time - a.time) * f, value: a.value + (b.value - a.value) * f)
        }
    }

    // Axis

    /// The values the axis fits: the sources in use, or every source when none is.
    static func axisValues(_ pairs: [(ChartSeries, [Point])]) -> [[Double]] {
        let live = pairs.filter { !$0.0.idle }.map { $0.1 }
        return (live.isEmpty ? pairs.map { $0.1 } : live).map { $0.map(\.value) }
    }

    /// The top at the next round level above the highest reading; the width
    /// so the series with the least room gets as much height as it can (up
    /// to `band`), the most linear among equal fits.
    static func scale(_ series: [[Double]]) -> Scale {
        let series = series.filter { !$0.isEmpty }
        guard let highest = series.compactMap({ $0.max() }).max() else { return Scale() }
        let top = tops.first { $0 >= highest - 1e-9 } ?? 100
        let trends = series.compactMap { values -> (low: Double, high: Double)? in
            guard let low = values.min(), let high = values.max(), high - low >= minSpread else { return nil }
            return (low, high)
        }
        guard let narrowest = trends.map({ $0.high - $0.low }).min() else { return Scale(top: top, width: top) }
        let floor = max(0.05, narrowest / 3)
        var best = -1.0, chosen = top * 50
        for step in 0..<64 {
            let width = top * 50 * pow(floor / (top * 50), Double(step) / 63)
            let scale = Scale(top: top, width: width)
            let fit = min(band, trends.map { scale.position($0.low) - scale.position($0.high) }.min() ?? 0)
            if fit > best + 1e-3 {
                best = fit
                chosen = width
            }
        }
        return Scale(top: top, width: chosen)
    }

    /// The top and 0% always; round levels between them, nearest the data first.
    static func ticks(_ scale: Scale, values: [Double]) -> [Double] {
        var ticks = [scale.top, 0]
        let middle = values.isEmpty ? 0.5 : values.map(scale.position).reduce(0, +) / Double(values.count)
        let candidates = levels.filter { 0 < $0 && $0 < scale.top }
            .sorted { abs(scale.position($0) - middle) < abs(scale.position($1) - middle) }
        for level in candidates where ticks.count < 4 {
            if ticks.allSatisfy({ abs(scale.position(level) - scale.position($0)) >= tickGap }) {
                ticks.append(level)
            }
        }
        return ticks.sorted(by: >)
    }

    /// "99.5%", "80%"; mid-zoom the top edge between two levels, to the whole percent.
    static func levelText(_ level: Double) -> String {
        if levels.contains(level) || tops.contains(level) || level == 0 {
            return level == level.rounded() ? "\(Int(level))%" : String(format: "%.1f%%", level)
        }
        return "\(Int(level.rounded()))%"
    }

    // Clock

    /// Round clock times inside the view, up to "now" (which has its own label).
    static func timeTicks(_ view: View) -> [Double] {
        let minutes = (view.now - view.start) / 60
        // Mid-zoom spans use the steps of the next span up, so labels do not reshuffle every frame.
        let index = spans.firstIndex { $0 >= minutes - 1e-6 } ?? spans.count - 1
        let every = ticksEvery[index] * 60
        let offset = Double(TimeZone.current.secondsFromGMT(for: Date(timeIntervalSince1970: view.now)))
        var stamp = ((view.start + offset) / every).rounded(.up) * every - offset
        var ticks: [Double] = []
        while stamp < view.now - max(every * 0.3, 60) {
            ticks.append(stamp)
            stamp += every
        }
        return ticks
    }

    /// "14:05" today, "12-03 14:05" otherwise.
    static func clock(_ moment: Double, now: Double) -> String {
        let date = Date(timeIntervalSince1970: moment)
        let sameDay = abs(moment - now) < 20 * 3600
            && Calendar.current.isDate(date, inSameDayAs: Date(timeIntervalSince1970: now))
        return (sameDay ? ChartFormat.hourMinute : ChartFormat.monthDayTime).format(date)
    }

    // Legend

    struct LegendEntry: Identifiable {
        var id: Int
        var row: Int
        var end: CGFloat
        var text: String
        var color: String
        var dot: Bool
        var idle: Bool
        var muted: Bool
    }

    /// One entry per line: the sources in use first, fullest first, wrapping
    /// onto further rows; idle ones under a short name, only while they fit
    /// on the row in hand, leaving `idleReserve` free on the first row for
    /// the lone source's tag. A lone line is named "… · 剩余额度".
    static func legend(_ lines: [ChartSeries], firstRow: CGFloat, rows: CGFloat, idleReserve: CGFloat = 0) -> [LegendEntry] {
        let single = lines.count == 1
        let ranked = lines.enumerated().sorted { a, b in
            if a.element.idle != b.element.idle { return !a.element.idle }
            let x = a.element.points.last?.value ?? -.infinity, y = b.element.points.last?.value ?? -.infinity
            return x != y ? x > y : a.offset < b.offset
        }
        var x: CGFloat = 0, row = 0
        var out: [LegendEntry] = []
        for (index, line) in ranked {
            let text = single ? "\(line.label) · 剩余额度" : (line.idle ? shortLabel(line.label) : line.label)
            let width = measure(text, size: 10) + (single ? 0 : 8)
            let limit = row == 0 ? firstRow : rows
            if line.idle && x + width > limit - (row == 0 ? idleReserve : 0) { continue }
            if x > 0 && x + width > limit {
                x = 0
                row += 1
            }
            out.append(LegendEntry(id: index, row: row, end: x + width, text: text, color: line.color,
                                   dot: !single, idle: line.idle, muted: single || line.idle))
            x += width + 12
        }
        return out
    }

    /// "Codex · 5 小时" -> "Codex"; "Gemini · Argon" -> "Argon".
    static func shortLabel(_ label: String) -> String {
        let parts = label.components(separatedBy: " · ")
        return parts.first == "Gemini" && parts.count > 1 ? parts[1] : (parts.first ?? label)
    }

    /// With one source in use: when it runs out, in its colour, else its next reset.
    static func tag(_ lines: [ChartSeries], now: Double) -> (text: String, color: String?)? {
        let live = lines.filter { !$0.idle }
        guard live.count == 1, let line = live.first else { return nil }
        let wide = View(start: now - 300 * 60, end: .greatestFiniteMagnitude, now: now)
        if let exhausts = points(line, in: wide).exhausts {
            return ("约 \(clock(exhausts, now: now)) 用完", line.color)
        }
        if let reset = line.resetAt {
            return ("重置 \(clock(reset, now: now))", nil)
        }
        return nil
    }

    static func measure(_ text: String, size: CGFloat, digits: Bool = false) -> CGFloat {
        let font = digits ? NSFont.monospacedDigitSystemFont(ofSize: size, weight: .regular) : NSFont.systemFont(ofSize: size)
        return ceil((text as NSString).size(withAttributes: [.font: font]).width)
    }
}

enum ChartFormat {
    /// HH:mm on a 24-hour clock in every locale.
    static let hourMinute = Date.VerbatimFormatStyle(
        format: "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
        timeZone: .current, calendar: .current)
    /// MM-dd HH:mm.
    static let monthDayTime = Date.VerbatimFormatStyle(
        format: "\(month: .twoDigits)-\(day: .twoDigits) \(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
        timeZone: .current, calendar: .current)
    /// MM/dd.
    static let monthDay = Date.VerbatimFormatStyle(
        format: "\(month: .twoDigits)/\(day: .twoDigits)",
        timeZone: .current, calendar: .current)
}
