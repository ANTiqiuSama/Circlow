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
    /// The wait for the first output, before those figures when the line has room for it.
    var delay = ""
    /// When the panel came up: the view widens from then on.
    var opened: Date = .distantPast
    /// The well's inner width (the legend wraps to it).
    var width: CGFloat = PanelChartView.width
    var plotHeight: CGFloat = PanelChartView.plotHeight
    /// The whole well's height, when it is fixed (the panel: LumaCenter's
    /// 144 pt chart); the plot takes what the legend leaves.
    var wellHeight: CGFloat? = nil
    /// Lines that draw themselves in and glow, as the overview's (GlowBurnPlot).
    var glow = false
    /// The colour under the lines.
    var filled = true
    /// The panel's fill (the flat chart's: 0.28 for one source, 0.14 for
    /// several) instead of the overview's lighter one.
    var panelFill = false
    /// The well behind the chart: a light lift on the overview's card, darker
    /// than the card in the panel (as LumaCenter's).
    var well: Color = .white.opacity(0.05)

    var provider = ""
    var hasQuotaPlan = false
    var focusReset = false
    @LocalState private var settled = false
    @Namespace private var highlight
    @LocalState private var selection: String?
    @LocalState private var selectedGroup = ""
    @LocalState private var switched = false
    private var animate: Bool { !reduceMotion && DevHooks.snapshotDir == nil }
    @LocalState private var zoom = Burn.Zoom()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// The well's inner width (the panel's content minus the well's padding).
    static let width = PanelMetrics.width - 36 - 24
    static let plotHeight: CGFloat = 78

    var body: some View {
        let key = selection ?? chart?.preferred(provider) ?? ""
        let fallback = chart?.series.first { !selectedGroup.isEmpty && $0.group == selectedGroup }?.key ?? ""
        let selected = chart?.inspected(key) ?? chart?.inspected(fallback)
        let focused = focusReset && selected?.key.split(separator: ":").first == provider[...]
        let showRange = focused && chart?.options.filter({ $0.group == selected?.group }).count == 1
        let lines: [ChartSeries] = if let chart, let selected {
            focused ? [selected] : chart.comparison(selected)
        } else {
            chart?.series.filter { !$0.points.isEmpty } ?? []
        }
        VStack(alignment: .leading, spacing: 6) {
            if let chart, !chart.options.isEmpty {
                models(chart, selected: selected)
            }
            if let chart, let selected {
                if !showRange { periods(chart, selected: selected) }
            } else {
                header(lines)
            }
            if let chart, !lines.isEmpty {
                TimelineView(.animation(minimumInterval: 1.0 / 30, paused: settled || reduceMotion || zoom.paused)) { context in
                    let base = Burn.View(start: chart.start, end: chart.end, now: chart.now)
                    let elapsed = zoom.elapsed(since: opened, at: context.date)
                    let view: Burn.View = if let frozen = zoom.frozen {
                        frozen
                    } else if focused, let selected {
                        Burn.focusedView(base, line: selected, rested: reduceMotion ? .infinity : elapsed)
                    } else if selected != nil {
                        Burn.comparisonView(base, options: chart.options, rested: reduceMotion ? .infinity : elapsed)
                    } else {
                        reduceMotion ? base : Burn.dwell(base, rested: elapsed, lines: lines)
                    }
                    VStack(spacing: 6) {
                        if showRange, let selected { focusedHeader(selected, view: view) }
                        // Cross-fade whole plots. Each plot keeps its own axes
                        // and local endpoint positions throughout the transition.
                        ZStack {
                            Group {
                                if glow {
                                    GlowBurnPlot(lines: lines, view: view, filled: filled, panelFill: panelFill,
                                                 inspecting: selected != nil, immediate: switched, zoom: $zoom)
                                } else {
                                    BurnPlot(lines: lines, view: view)
                                }
                            }
                            .compositingGroup()
                            .id(selected?.key ?? "")
                            .transition(.opacity)
                        }
                        .animation(animate ? .smooth(duration: 0.24) : nil, value: selected?.key)
                    }
                }
                .frame(minHeight: wellHeight == nil ? plotHeight : 40, idealHeight: plotHeight,
                       maxHeight: wellHeight == nil ? plotHeight : .infinity)
                .task(id: TaskKey(opened: opened, start: chart.start, now: chart.now, paused: zoom.paused)) {
                    guard !zoom.paused else { return }
                    let base = (chart.now - chart.start) / 60
                    let left = Burn.duration(base: base) - zoom.elapsed(since: opened, at: .now) + 0.1
                    settled = left <= 0
                    guard left > 0 else { return }
                    try? await Task.sleep(nanoseconds: UInt64(left * 1_000_000_000))
                    if !Task.isCancelled { settled = true }
                }
            }
        }
        .padding(EdgeInsets(top: 8, leading: 12, bottom: 6, trailing: 12))
        .frame(height: wellHeight.map { $0 + ((chart?.options.isEmpty ?? true) ? 0 : 27) }, alignment: .top)
        .background(well, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .onAppear {
            if selection == nil && !key.isEmpty {
                selection = key
                selectedGroup = selected?.group ?? ""
            }
        }
        .onChange(of: opened) { _, _ in zoom = Burn.Zoom() }
        .onChange(of: focused) { _, _ in zoom.resume() }
        .onChange(of: chart?.options.map(\.key)) { _, keys in
            if let selection, !selection.isEmpty, keys?.contains(selection) != true { choose(fallback) }
        }
    }

    private func choose(_ key: String) {
        guard selection != key else { return }
        switched = true
        selectedGroup = chart?.inspected(key)?.group ?? ""
        selection = key
        zoom.resume()
    }

    private func tab(_ label: String, key: String, on: Bool, tint: Color, period: Bool = false) -> some View {
        Button { choose(key) } label: {
            Text(label).font(.system(size: 10.5, weight: on ? .semibold : .medium))
                .lineLimit(1).minimumScaleFactor(0.83)
                .foregroundStyle(period ? tint : (on ? (focusReset ? tint : Palette.text) : Palette.text2))
                .monospacedDigit()
                .padding(.horizontal, 5).frame(minWidth: period ? 80 : nil, minHeight: 21, maxHeight: 21)
                .contentTransition(period ? .identity : .opacity)
                .background {
                    Capsule().fill(tint.opacity(focusReset && !period ? 0 : 0.04))
                    if on {
                        Capsule().fill(tint.opacity(0.21))
                            .overlay(Capsule().strokeBorder(tint.opacity(0.20), lineWidth: 0.5))
                            .matchedGeometryEffect(id: period ? "period" : "model", in: highlight)
                    }
                }
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .overlay {
            if panelFill && DevHooks.snapshotDir == nil {
                FirstClickTarget(action: { choose(key) }, hover: { _ in })
            }
        }
        .accessibilityAddTraits(on ? .isSelected : [])
    }

    private func models(_ chart: PanelChart, selected: ChartSeries?) -> some View {
        HStack(spacing: 3) {
            tab("全部", key: "", on: selected == nil, tint: .white)
            ForEach(chart.choices(selected: selected?.key ?? ""), id: \.group) { item in
                tab(item.group, key: item.key, on: item.key == selected?.key, tint: .hex(item.color))
                    .help("查看 \(item.group) 的额度曲线")
            }
            Spacer(minLength: 0)
        }
        .animation(animate ? Motion.slide : nil, value: selected?.group)
    }

    private func focusedHeader(_ line: ChartSeries, view: Burn.View) -> some View {
        let points = Burn.points(line, in: view).history
        let color = Color.hex(line.color)
        return HStack(spacing: 5) {
            Circle().fill(color).frame(width: 5, height: 5)
            if let time = zoom.sampleTime {
                Text(readout(line, at: time, prefix: false)).foregroundStyle(color)
                Spacer()
                Text(Burn.clock(time, now: view.now)).foregroundStyle(Palette.text2)
            } else if let first = points.first, let last = points.last {
                let from = percent(first.value), to = percent(last.value)
                Text(from == to ? to : from + " → " + to)
                    .foregroundStyle(color)
                Spacer()
                let minutes = Int(((view.now - view.start) / 60).rounded())
                let span = minutes.isMultiple(of: 60) ? "\(minutes / 60) 小时" : "\(minutes) 分钟"
                Text((line.stale ? "旧数据 · " : "") + "近 " + span).foregroundStyle(Palette.text2)
            }
        }
        .font(.system(size: 11.5, weight: .medium).monospacedDigit())
        .frame(height: 19).lineLimit(1)
    }

    private func periods(_ chart: PanelChart, selected: ChartSeries) -> some View {
        let periods = chart.options.filter { $0.group == selected.group }
        let compare = periods.count > 1 && !(focusReset && selected.key.split(separator: ":").first == provider[...])
        let now = chart.now
        let time = zoom.sampleTime ?? selected.points.last?.time
        return HStack(spacing: 4) {
            // Keep the same label view for a matching period across
            // model switches so old and new digits never overlap.
            ForEach(periods, id: \.period) { item in
                tab(readout(item, at: time), key: item.key, on: item.key == selected.key,
                    tint: .hex(compare ? item.comparisonColor : item.color), period: true)
            }
            Spacer(minLength: 2)
            if let time {
                Text((selected.stale ? "旧数据 · " : "") + Burn.clock(time, now: now))
                    .font(.system(size: 11, weight: .medium).monospacedDigit())
                    .foregroundStyle(Color.hex(compare ? selected.comparisonColor : selected.color)).lineLimit(1)
                    .contentTransition(.opacity)
            }
        }
        .animation(animate ? Motion.slide : nil, value: selected.key)
    }

    private func readout(_ item: ChartSeries, at time: Double?, prefix: Bool = true) -> String {
        let label = prefix ? item.period + "  " : ""
        guard let time, let point = item.points.last(where: { $0.time <= time }) else { return label + "—" }
        return label + percent(point.value)
    }

    private func percent(_ value: Double) -> String {
        if value > 0 && value < 0.1 { return "<0.1%" }
        return value.formatted(.number.precision(.fractionLength(0...1))) + "%"
    }

    private struct TaskKey: Equatable {
        var opened: Date
        var start: Double
        var now: Double
        var paused: Bool
    }

    // MARK: Top line

    /// The legend (wrapping onto further rows when needed), the lone
    /// source's "runs out" tag, and the figures on the right.
    private func header(_ lines: [ChartSeries]) -> some View {
        let statsText = stats.joined(separator: " · ")
        let statsWidth = statsText.isEmpty ? 0 : Burn.measure(statsText, size: 11, digits: true) + 10
        let tag = Burn.tag(lines, now: chart?.now ?? Date().timeIntervalSince1970,
                           planned: hasQuotaPlan ? provider : "")
        let tagWidth = tag.map { Burn.measure($0.text, size: 10) + 12 } ?? 0
        let legend = Burn.legend(lines, firstRow: width - statsWidth, rows: width, idleReserve: tagWidth)
        let firstRowEnd = legend.filter { $0.row == 0 }.map(\.end).max() ?? 0
        // The row's gaps (8 between items, at least 6 of spacer) on top of
        // the measured widths, and a little slack for rounding.
        let showTag = tag != nil && firstRowEnd + tagWidth + statsWidth + 12 <= width
        let delayText = delay.isEmpty || statsText.isEmpty ? delay : delay + " · "
        let delayWidth = delayText.isEmpty ? 0 : Burn.measure(delayText, size: 11, digits: true)
        let showDelay = firstRowEnd + (showTag ? tagWidth : 0) + statsWidth + delayWidth + 12 <= width
        let figures = (showDelay ? delayText : "") + statsText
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
                if !figures.isEmpty {
                    Text(figures)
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
    /// Only the levels, resets and clock: GlowBurnPlot draws the lines over them.
    var axesOnly = false

    var body: some View {
        Canvas { context, size in
            draw(in: &context, size: size)
        }
    }

    private static let grid = Color(red: 240 / 255, green: 238 / 255, blue: 230 / 255)
    /// LumaCenter's chart grid: hairlines across and down, the same strength everywhere.
    private static let gridLine = Color.white.opacity(0.10)
    /// The labels' size and the time row under the plot, as LumaCenter's.
    static let labelSize: CGFloat = 10.5
    static let axisRow: CGFloat = 15

    private func draw(in context: inout GraphicsContext, size: CGSize) {
        let column: CGFloat = 30              // the %-labels, on the right as in LumaCenter's wells
        let axisRow = Self.axisRow
        let left: CGFloat = 0, right = size.width - column, top: CGFloat = 5, bottom = size.height - axisRow
        let span = max(1, view.end - view.start)
        let drawn = lines.map { (line: $0, points: Burn.points($0, in: view)) }
        let fitted = Burn.axisValues(drawn.map { ($0.line, $0.points.history) })
        let axis = view.axis ?? Burn.scale(fitted)
        let ticks = Burn.ticks(axis, values: view.comparing ? [] : fitted.flatMap { $0 })
        func X(_ t: Double) -> CGFloat { left + (right - left) * CGFloat((t - view.start) / span) }
        func Y(_ r: Double) -> CGFloat { top + (bottom - top) * CGFloat(axis.position(r)) }

        // LumaCenter's grid: a hairline down at each labelled time, one across
        // at each level, the level's label on the right.
        for stamp in labelled(in: &context, X: X, left: left, right: size.width) {
            context.stroke(vertical(X(stamp.time), top, bottom), with: .color(Self.gridLine), lineWidth: 0.5)
        }
        for level in ticks {
            var rule = Path()
            rule.move(to: CGPoint(x: left, y: Y(level)))
            rule.addLine(to: CGPoint(x: right, y: Y(level)))
            context.stroke(rule, with: .color(Self.gridLine), lineWidth: 0.5)
            context.draw(Text(Burn.levelText(level)).font(.system(size: Self.labelSize).monospacedDigit()).foregroundColor(Palette.text3),
                         at: CGPoint(x: size.width, y: Y(level)), anchor: .trailing)
        }

        // Resets of the sources in use: faint dashed rules.
        let resets = Set(lines.filter { !$0.idle }.compactMap(\.resetAt))
        for reset in resets where view.start <= reset && reset <= view.end {
            context.stroke(vertical(X(reset), top, bottom), with: .color(Self.grid.opacity(70 / 255)),
                           style: StrokeStyle(lineWidth: 1, dash: [2, 2]))
        }

        if axesOnly {
            clock(in: &context, X: X, left: left, right: size.width, bottom: bottom, axisRow: axisRow)
            return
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
        let nowX = X(min(view.now, view.end))
        let now = context.resolve(Text(Burn.clock(view.now, now: view.now)).font(Self.clockFont).foregroundColor(Palette.text2))
        let nowLeft = Self.nowLeft(nowX, now.measure(in: CGSize(width: 200, height: 20)).width, right: right)
        context.stroke(vertical(nowX, bottom, bottom + 2.5), with: .color(Palette.text2.opacity(0.6)), lineWidth: 1)
        context.draw(now, at: CGPoint(x: nowLeft, y: y), anchor: .leading)
        for stamp in labelled(in: &context, X: X, left: left, right: right) {
            context.draw(stamp.label, at: CGPoint(x: X(stamp.time), y: y))
        }
    }

    private static let clockFont = Font.system(size: labelSize).monospacedDigit()

    private static func nowLeft(_ x: CGFloat, _ width: CGFloat, right: CGFloat) -> CGFloat {
        min(x - width / 2, right - width)
    }

    /// The round times that get a label: those clear of the left edge, of
    /// each other and of "now".
    private func labelled(in context: inout GraphicsContext, X: (Double) -> CGFloat,
                          left: CGFloat, right: CGFloat) -> [(time: Double, label: GraphicsContext.ResolvedText)] {
        let nowX = X(min(view.now, view.end))
        let now = context.resolve(Text(Burn.clock(view.now, now: view.now)).font(Self.clockFont))
        let nowLeft = Self.nowLeft(nowX, now.measure(in: CGSize(width: 200, height: 20)).width, right: right)
        var edge = left
        var out: [(time: Double, label: GraphicsContext.ResolvedText)] = []
        for stamp in Burn.timeTicks(view) {
            let x = X(stamp)
            let label = context.resolve(Text(Burn.clock(stamp, now: view.now)).font(Self.clockFont).foregroundColor(Palette.text3))
            let half = label.measure(in: CGSize(width: 200, height: 20)).width / 2
            if x - half < edge || x + half > nowLeft - 6 { continue }
            out.append((stamp, label))
            edge = x + half + 6
        }
        return out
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

// MARK: The glowing plot (the overview's)

/// The same lines as BurnPlot over its levels and clock, drawn as views so
/// they can move: on appear each line draws itself from the left, its fill
/// sweeping in under it, the pace carried forward fading in after it and
/// the last reading's dot springing up and breathing. The pointer lights
/// the line nearest it (a glow and a fill), dims the others and marks its
/// reading under the pointer with a dot on a faint rule.
private struct GlowBurnPlot: View {
    let lines: [ChartSeries]
    let view: Burn.View
    var filled = true
    var panelFill = false
    var inspecting: Bool
    var immediate: Bool
    @Binding var zoom: Burn.Zoom
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @LocalState private var revealed = false
    private var drawn: Bool { inspecting || immediate || revealed || reduceMotion || DevHooks.snapshotDir != nil }
    @LocalState private var pointer: CGPoint?

    private struct Drawn: Identifiable {
        var id: String { line.key }
        var order: Int
        var line: ChartSeries
        var history: [CGPoint]
        var projection: [CGPoint]
        var exhausts: CGPoint?
    }

    var body: some View {
        GeometryReader { geo in
            let right = geo.size.width - 30, top: CGFloat = 5, bottom = geo.size.height - BurnPlot.axisRow
            let items = layout(right: right, top: top, bottom: bottom)
            let lit = inspecting ? nil : pointer.flatMap { nearest(items, to: $0) }
            ZStack(alignment: .topLeading) {
                BurnPlot(lines: lines, view: view, axesOnly: true)
                ForEach(Array(items.reversed())) { item in
                    lineView(item, lit: lit, bottom: bottom, right: right)
                        .zIndex(item.id == lit ? 1 : (item.line.background ? -2 : item.line.idle ? -1 : 0))
                }
                if items.allSatisfy({ $0.history.count < 2 }) {
                    Text(items.isEmpty ? "近 5 小时暂无记录" : "正在积累用量记录")
                        .font(.system(size: 11)).foregroundStyle(Palette.text3)
                        .position(x: right / 2, y: bottom / 2)
                }
                if let pointer, let item = items.first(where: { $0.id == (inspecting ? lines.first?.key : lit) }),
                   let level = Self.level(inspecting ? item.history : item.history + item.projection, at: pointer.x) {
                    let x = pointer.x
                    let color = Color.hex(item.line.color)
                    Path { path in
                        path.move(to: CGPoint(x: x, y: top))
                        path.addLine(to: CGPoint(x: x, y: bottom))
                    }
                    .stroke(color.opacity(0.35), style: StrokeStyle(lineWidth: 1, dash: [2, 3]))
                    Circle().fill(color).frame(width: 7, height: 7)
                        .shadow(color: color, radius: 5)
                        .position(x: x, y: level)
                        .zIndex(2)
                }
                Color.clear
                    .contentShape(Rectangle())
                    .frame(width: right, height: bottom)
                    .onContinuousHover { phase in
                        switch phase {
                        case .active(let point):
                            pointer = point
                            if inspecting { zoom.inspect(point.x / max(1, right), in: view) }
                        case .ended:
                            pointer = nil
                            if inspecting { zoom.resume() }
                        }
                    }
            }
            // The pointer and data share one coordinate system. Never tween
            // positions when the nearest line, axis, or provider changes.
            .transaction { $0.animation = nil }
        }
        .task {
            guard !drawn else { return }
            try? await Task.sleep(nanoseconds: 150_000_000)
            if !Task.isCancelled { revealed = true }
        }
    }

    @ViewBuilder
    private func lineView(_ item: Drawn, lit: String?, bottom: CGFloat, right: CGFloat) -> some View {
        let color = Color.hex(item.line.color)
        let delay = 0.08 * Double(item.order)
        let focused = lit == item.id
        let dimmed = lit != nil && !focused
        if item.line.idle {
            let alpha = item.line.companion ? 0.87 : (item.line.background ? 0.33 : Burn.idleAlpha * 0.7)
            if (item.line.companion || item.history.count == 1), let end = item.history.last {
                Circle().fill(color.opacity(alpha)).frame(width: 4, height: 4)
                    .opacity(drawn ? 1 : 0).position(end)
            }
            GlowLine(points: item.history)
                .trim(from: 0, to: drawn ? 1 : 0)
                .stroke(color.opacity(dimmed ? 0.12 : alpha), lineWidth: item.line.companion ? 1.5 : 1)
                .animation(.easeInOut(duration: 1.0).delay(delay), value: drawn)
        } else {
            if filled {
                let resting = panelFill ? (lines.filter { !$0.idle }.count == 1 ? 0.28 : 0.14) : 0.16
                let fill = focused ? max(0.34, resting) : (dimmed ? 0.04 : resting)
                GlowArea(points: item.history, floor: bottom)
                    .fill(LinearGradient(colors: [color.opacity(fill), color.opacity(panelFill ? 0.02 : 0)], startPoint: .top, endPoint: .bottom))
                    .mask(alignment: .leading) { Rectangle().frame(width: drawn ? right + 4 : 0) }
                    .animation(.easeOut(duration: 1.1).delay(delay + 0.1), value: drawn)
            }
            if item.projection.count >= 2 {
                GlowLine(points: item.projection)
                    .stroke(color.opacity(dimmed ? 0.2 : 0.75),
                            style: StrokeStyle(lineWidth: 1.4, lineCap: .round, dash: [4, 4]))
                    .opacity(drawn ? 1 : 0)
                    .animation(.easeOut(duration: 0.5).delay(delay + 1.0), value: drawn)
            }
            GlowLine(points: item.history)
                .trim(from: 0, to: drawn ? 1 : 0)
                .stroke(color.opacity(dimmed ? 0.3 : 1),
                        style: StrokeStyle(lineWidth: focused ? 2.4 : 1.8, lineCap: .round, lineJoin: .round))
                .shadow(color: color.opacity(dimmed ? 0 : (focused ? 0.9 : 0.5)), radius: focused ? 6 : 3)
                .animation(.easeInOut(duration: 1.0).delay(delay), value: drawn)
            if let exhausts = item.exhausts {
                // Where it runs out: a ring on the floor, in its colour.
                Circle().strokeBorder(color.opacity(dimmed ? 0.25 : 0.85), lineWidth: 1.4)
                    .frame(width: 8, height: 8)
                    .opacity(drawn ? 1 : 0)
                    .animation(.easeOut(duration: 0.4).delay(delay + 1.3), value: drawn)
                    .position(exhausts)
            }
            if let end = item.history.last {
                // Scale the 14 pt glyph about its own centre. A positioned
                // view occupies the whole plot, so scaling it moves the dot.
                PulseDot(color: color, live: !dimmed && !reduceMotion)
                    .frame(width: 14, height: 14)
                    .opacity(drawn ? (dimmed ? 0.4 : 1) : 0)
                    .scaleEffect(drawn ? 1 : 0.2)
                    .animation(.spring(response: 0.45, dampingFraction: 0.6).delay(delay + 0.95), value: drawn)
                    .position(end)
            }
        }
    }

    private func layout(right: CGFloat, top: CGFloat, bottom: CGFloat) -> [Drawn] {
        let span = max(1, view.end - view.start)
        let pieces = lines.map { (line: $0, points: Burn.points($0, in: view)) }
        let fitted = Burn.axisValues(pieces.map { ($0.line, $0.points.history) })
        let axis = view.axis ?? Burn.scale(fitted)
        func X(_ t: Double) -> CGFloat { right * CGFloat((t - view.start) / span) }
        func Y(_ r: Double) -> CGFloat { top + (bottom - top) * CGFloat(axis.position(r)) }
        return pieces.enumerated().compactMap { index, piece in
            guard !piece.points.history.isEmpty, let last = piece.line.points.last, last.time >= view.start else { return nil }
            let exhausts = piece.points.exhausts.flatMap { at in
                view.start <= at && at <= view.end ? CGPoint(x: X(at), y: Y(0)) : nil
            }
            return Drawn(order: index, line: piece.line,
                         history: piece.points.history.map { CGPoint(x: X($0.time), y: Y($0.value)) },
                         projection: Burn.curve(piece.points.projection).map { CGPoint(x: X($0.time), y: Y($0.value)) },
                         exhausts: exhausts)
        }
    }

    /// The line in use nearest the pointer, within reach.
    private func nearest(_ items: [Drawn], to point: CGPoint) -> String? {
        var best: (String, CGFloat)?
        for item in items where !item.line.idle {
            guard let level = Self.level(item.history + item.projection, at: point.x) else { continue }
            let distance = abs(level - point.y)
            if best == nil || distance < best!.1 { best = (item.id, distance) }
        }
        return best.flatMap { $0.1 < 30 ? $0.0 : nil }
    }

    /// The line's height at `x`, or nil outside it.
    private static func level(_ points: [CGPoint], at x: CGFloat) -> CGFloat? {
        guard let first = points.first, let last = points.last, first.x <= x, x <= last.x else { return nil }
        // A vertical reset has two heights at one instant. The readout
        // and the dot both select the post-reset sample.
        if let exact = points.last(where: { abs($0.x - x) < 0.00001 }) { return exact.y }
        for (a, b) in zip(points, points.dropFirst()) where x <= b.x {
            let t = b.x > a.x ? (x - a.x) / (b.x - a.x) : 0
            return a.y + (b.y - a.y) * t
        }
        return last.y
    }
}

/// A line's last reading: a dot on a dark rim, breathing a ring while live.
private struct PulseDot: View {
    let color: Color
    let live: Bool
    @LocalState private var pulse = false

    var body: some View {
        ZStack {
            if live {
                Circle().stroke(color.opacity(0.7), lineWidth: 1)
                    .frame(width: 14, height: 14)
                    .scaleEffect(pulse ? 1.7 : 0.5)
                    .opacity(pulse ? 0 : 0.9)
                    .onAppear {
                        pulse = false
                        withAnimation(.easeOut(duration: 1.8).repeatForever(autoreverses: false)) { pulse = true }
                    }
            }
            Circle().fill(Palette.surface).frame(width: 9, height: 9)
            Circle().fill(color).frame(width: 5.5, height: 5.5)
                .shadow(color: color, radius: 3)
        }
    }
}

private struct GlowLine: Shape {
    let points: [CGPoint]

    func path(in rect: CGRect) -> Path {
        Path { path in
            guard let first = points.first else { return }
            path.move(to: first)
            for point in points.dropFirst() { path.addLine(to: point) }
        }
    }
}

private struct GlowArea: Shape {
    let points: [CGPoint]
    let floor: CGFloat

    func path(in rect: CGRect) -> Path {
        Path { path in
            guard let first = points.first, let last = points.last else { return }
            path.move(to: CGPoint(x: first.x, y: floor))
            for point in points { path.addLine(to: point) }
            path.addLine(to: CGPoint(x: last.x, y: floor))
            path.closeSubpath()
        }
    }
}

// MARK: The maths (agent_panel.py, burn_*)

enum Burn {
    /// Hold the exact displayed axes while inspecting a sample. Time spent
    /// reading the plot does not consume the rest before the next zoom.
    struct Zoom {
        private var pausedAt: Date?
        private var delay: TimeInterval = 0
        private(set) var frozen: View?
        private(set) var sampleTime: Double?
        var paused: Bool { pausedAt != nil }

        func elapsed(since opened: Date, at date: Date) -> TimeInterval {
            max(0, (pausedAt ?? date).timeIntervalSince(opened) - delay)
        }

        mutating func inspect(_ fraction: CGFloat, in view: View, at date: Date = .now) {
            if !paused {
                pausedAt = date
                frozen = view
            }
            let shown = frozen ?? view
            sampleTime = min(shown.now, shown.start + max(0, Double(fraction)) * (shown.end - shown.start))
        }

        mutating func resume(at date: Date = .now) {
            guard let pausedAt else { return }
            delay += max(0, date.timeIntervalSince(pausedAt))
            self.pausedAt = nil
            frozen = nil
            sampleTime = nil
        }
    }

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
        var comparing = false
    }

    /// Keep background positions and tick labels stable as the selection
    /// changes. Only the highlighted curves need to fade.
    static func comparisonView(_ base: View, options: [ChartSeries], rested: Double) -> View {
        var start = base
        start.comparing = true
        var result = dwell(start, rested: rested, lines: options)
        if result.axis == nil { result.axis = axis(result, lines: options) }
        return result
    }

    /// The comparison axis runs down to 0% with a logarithmic tail.
    /// A single-window reset chart uses evenly spaced ticks down to linearFloor.
    struct Scale: Equatable {
        var top = 100.0
        var width = 100.0
        var linearFloor: Double?

        /// 0 at the top edge, 1 at the lower bound.
        func position(_ remaining: Double) -> Double {
            if let low = linearFloor { return min(1, max(0, (top - remaining) / (top - low))) }
            let depth = top - max(0, min(top, remaining))
            return log1p(depth / width) / log1p(top / width)
        }
    }

    /// A single selected window shows only recorded history. Fit three or
    /// four evenly spaced labels without magnifying a flat reading.
    static func focusedView(_ base: View, line: ChartSeries, rested: Double) -> View {
        // The engine rounds the chart clock to a grid. A newer sample
        // can be a few seconds to its right and still belongs in history.
        var result = dwell(base, rested: rested, lines: [])
        let latest = max(base.now, line.points.last?.time ?? base.now)
        result.start += latest - base.now
        result.now = latest
        result.end = latest
        result.axis = nil
        let values = points(line, in: result).history.map(\.value)
        if let low = values.min(), let high = values.max() {
            for step in [5.0, 10, 20, 25, 50] {
                let bottom = min((low / step).rounded(.down) * step, 100 - 2 * step)
                let top = max((high / step).rounded(.up) * step, bottom + 2 * step)
                if top - bottom <= 3 * step {
                    result.axis = Scale(top: top, width: step, linearFloor: bottom)
                    break
                }
            }
        }
        return result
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
        return View(start: view.now - back, end: view.now + future(back), now: view.now, comparing: view.comparing)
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
        let pairs = lines.map { ($0, points($0, in: view).history) }
        return scale(view.comparing ? pairs.map { $0.1.map(\.value) } : axisValues(pairs))
    }

    // Lines

    /// One line in a view: its readings (entering at the left edge at the
    /// level it had then), the forecast from the last reading at its pace
    /// until it runs out, resets or the view ends, and when it runs out
    /// (before its reset).
    static func points(_ line: ChartSeries, in view: View) -> (history: [Point], projection: [Point], exhausts: Double?) {
        let all = line.points.map { Point(time: $0.time, value: max(0, min(100, $0.value))) }
        var history = all.filter { view.start <= $0.time && $0.time <= view.end }
        if !history.isEmpty, let earlier = all.last(where: { $0.time < view.start }), history.first.map({ $0.time > view.start }) ?? true {
            var value = earlier.value
            if let next = history.first {
                value += (next.value - earlier.value) * (view.start - earlier.time) / max(1e-9, next.time - earlier.time)
            }
            history.insert(Point(time: view.start, value: value), at: 0)
        }
        guard view.axis?.linearFloor == nil, let last = history.last, let rate = line.rate, rate > 0, !line.idle
        else { return (history, [], nil) }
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
        if pairs.contains(where: { $0.0.companion || $0.0.background }) {
            return pairs.map { $0.1.map(\.value) }
        }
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

    /// Fixed steps for the detail view, otherwise the top, 0% and round levels nearest the data.
    static func ticks(_ scale: Scale, values: [Double]) -> [Double] {
        if let low = scale.linearFloor { return Array(stride(from: scale.top, through: low, by: -scale.width)) }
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
        var id: String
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
        for (_, line) in ranked {
            let text = single ? "\(line.label) · 剩余额度" : (line.idle ? shortLabel(line.label) : line.label)
            let width = measure(text, size: 10) + (single ? 0 : 8)
            let limit = row == 0 ? firstRow : rows
            if line.idle && x + width > limit - (row == 0 ? idleReserve : 0) { continue }
            if x > 0 && x + width > limit {
                x = 0
                row += 1
            }
            out.append(LegendEntry(id: line.key, row: row, end: x + width, text: text, color: line.color,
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
    static func tag(_ lines: [ChartSeries], now: Double, planned: String = "") -> (text: String, color: String?)? {
        let live = lines.filter { !$0.idle }
        guard live.count == 1, let line = live.first else { return nil }
        if !planned.isEmpty && (line.key == planned || line.key.hasPrefix(planned + ":")) { return nil }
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
