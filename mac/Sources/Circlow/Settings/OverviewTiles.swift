import SwiftUI

/// 概览's two headline tiles, drawn for every agent at once (as the panel's
/// burn chart draws every model): 额度变化 looks back over 30 minutes,
/// 预计用尽 looks ahead to when each window runs out.
///
/// Motion: the chart well unfolds from the tile's headline like a hinge
/// opening, then the lines draw in / the runways grow, one after another.
/// Pointing at a line or a runway brings that window to the front: the
/// others dim and the headline turns to it.
struct OverviewTiles: View {
    let metrics: [Metric]
    @Environment(\.layoutWidth) private var width

    var body: some View {
        if width >= 620 && metrics.count == 2 {
            HStack(alignment: .top, spacing: 14) {
                ForEach(metrics) { tile($0) }
            }
            .fixedSize(horizontal: false, vertical: true)
        } else {
            VStack(spacing: 14) {
                ForEach(metrics) { tile($0) }
            }
        }
    }

    @ViewBuilder
    private func tile(_ metric: Metric) -> some View {
        if let trend = metric.trend, !trend.lines.isEmpty {
            TrendTile(metric: metric, trend: trend)
        } else if let runway = metric.runway, !runway.rows.isEmpty {
            RunwayTile(metric: metric, runway: runway)
        } else {
            MetricCard(metric: metric, prominent: false).frame(maxHeight: .infinity)
        }
    }
}

// MARK: Shell

/// Title, headline and caption over a chart well that unfolds into place.
private struct TileShell<Chart: View>: View {
    let title: String
    let value: String
    let caption: String
    let tint: Color
    /// The source the arrow opens (the focused one).
    let key: String
    @ViewBuilder var chart: (_ unfolded: Bool) -> Chart

    @Environment(SettingsNav.self) private var nav
    @LocalState private var hovering = false
    @LocalState private var unfolded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { if !key.isEmpty { nav.showDetail(key) } } label: {
                VStack(alignment: .leading, spacing: 0) {
                    HStack(spacing: 6) {
                        Text(title).font(.system(size: 12)).foregroundStyle(Palette.text2).lineLimit(1)
                        Spacer(minLength: 0)
                        if !key.isEmpty {
                            Image(systemName: "arrow.up.right")
                                .font(.system(size: 9.5, weight: .bold))
                                .foregroundStyle(hovering ? Palette.text : Palette.text3)
                        }
                    }
                    Text(value.isEmpty ? "—" : value)
                        .font(.system(size: 26, weight: .semibold).width(.condensed))
                        .foregroundStyle(tint)
                        .lineLimit(1)
                        .minimumScaleFactor(0.55)
                        .contentTransition(.numericText())
                        .padding(.top, 10)
                    Text(caption)
                        .font(.system(size: 12))
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .contentTransition(.interpolate)
                        .padding(.top, 3)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("额度详情")
            .onHover { hovering = $0 }

            chart(unfolded)
                .frame(height: TileMetrics.chart)
                .padding(.top, 12)
                // A hinge along the headline: the well swings down and open.
                .rotation3DEffect(.degrees(unfolded ? 0 : -78), axis: (x: 1, y: 0, z: 0),
                                  anchor: .top, perspective: 0.55)
                .opacity(unfolded ? 1 : 0)
                .scaleEffect(x: 1, y: unfolded ? 1 : 0.6, anchor: .top)
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .surfaceCard(radius: 18, fill: hovering ? Palette.surfaceHi : Palette.surface)
        .animation(.snappy(duration: 0.18), value: hovering)
        .animation(.smooth(duration: 0.28), value: tint)
        .animation(.smooth(duration: 0.28), value: value)
        .onAppear {
            withAnimation(.spring(response: 0.78, dampingFraction: 0.78).delay(0.06)) { unfolded = true }
        }
    }
}

private enum TileMetrics {
    static let chart: CGFloat = 122
    static let gutter: CGFloat = 46        // the right-hand labels of the trend chart
}

private extension QuotaHead {
    /// The agent's colour, fainter for each further window of the same agent.
    var tint: Color {
        let base = Color.hex(color, Palette.text)
        return base.opacity([1, 0.72, 0.52, 0.4][min(slot, 3)])
    }
}

private func percentText(_ value: Double) -> String {
    let text = String(format: "%.1f", value)
    return (text.hasSuffix(".0") ? String(text.dropLast(2)) : text) + "%"
}

// MARK: 额度变化

/// Every window's remaining quota over the last 30 minutes, each drawn from
/// where it stood 30 minutes ago (0 at the top), so the steepest drop is the
/// lowest line whatever its window. Each line ends in a dot and its change.
private struct TrendTile: View {
    let metric: Metric
    let trend: QuotaTrendModel
    @LocalState private var focus: String?

    var body: some View {
        let lead = trend.lines.first { $0.head.identity == focus } ?? trend.lines.first
        TileShell(title: metric.title,
                  value: lead.map { $0.change >= 0.05 ? "−" + percentText($0.change) : "基本持平" } ?? metric.value,
                  caption: lead.map { line in
                      "\(line.head.name) · \(percentText(line.points.first?.value ?? 0)) → \(percentText(line.points.last?.value ?? 0))"
                  } ?? metric.caption,
                  tint: lead.map { $0.change >= 0.05 ? $0.head.tint : Palette.text } ?? Palette.text,
                  key: lead?.head.key ?? metric.key) { unfolded in
            TrendChart(trend: trend, focus: $focus, drawn: unfolded)
        }
    }
}

private struct TrendChart: View {
    let trend: QuotaTrendModel
    @Binding var focus: String?
    let drawn: Bool

    var body: some View {
        GeometryReader { geo in
            let plot = CGRect(x: 0, y: 4, width: max(10, geo.size.width - TileMetrics.gutter),
                              height: geo.size.height - 22)
            let depth = max(3, (trend.lines.map { -($0.deltas.map(\.value).min() ?? 0) }.max() ?? 0) * 1.18)
            let headroom = depth * 0.06
            let y = { (delta: Double) -> CGFloat in
                plot.minY + CGFloat((headroom - min(headroom, delta)) / (depth + headroom)) * plot.height
            }
            let x = { (time: Double) -> CGFloat in
                let span = max(1, trend.now - trend.start)
                return plot.minX + CGFloat(min(1, max(0, (time - trend.start) / span))) * plot.width
            }
            let order = Array(trend.lines.enumerated())
            ZStack(alignment: .topLeading) {
                grid(plot: plot, y: y, depth: depth)

                // Lines, the pointed-at (or steepest) one on top with a fill.
                ForEach(order.reversed(), id: \.element.head.identity) { index, line in
                    let points = line.deltas.map { CGPoint(x: x($0.time), y: y($0.value)) }
                    let lit = isLit(line)
                    let color = line.head.tint
                    if lit && line.change > 0.05 {
                        AreaShape(points: points, floor: plot.maxY)
                            .fill(LinearGradient(colors: [color.opacity(0.16), color.opacity(0)],
                                                 startPoint: .top, endPoint: .bottom))
                            .mask(alignment: .leading) {
                                Rectangle().frame(width: drawn ? plot.maxX + 8 : 0)
                            }
                            .animation(.easeOut(duration: 0.9).delay(0.25 + 0.09 * Double(index)), value: drawn)
                    }
                    LineShape(points: points)
                        .trim(from: 0, to: drawn ? 1 : 0)
                        .stroke(color.opacity(lit ? 1 : 0.28),
                                style: StrokeStyle(lineWidth: lit ? 2 : 1.4, lineCap: .round, lineJoin: .round))
                        .shadow(color: lit ? color.opacity(0.55) : .clear, radius: 4)
                        .animation(.easeInOut(duration: 0.85).delay(0.22 + 0.09 * Double(index)), value: drawn)
                    if let end = points.last {
                        EndDot(color: color, lit: lit, live: index == 0 && focus == nil && line.change >= 1)
                            .position(end)
                            .opacity(drawn ? 1 : 0)
                            .scaleEffect(drawn ? 1 : 0.2)
                            .animation(.spring(response: 0.45, dampingFraction: 0.6)
                                .delay(0.9 + 0.09 * Double(index)), value: drawn)
                    }
                }

                // Change at each line's end, nudged apart so none overlap.
                ForEach(labels(order.map { ($0.element, y($0.element.deltas.last?.value ?? 0)) }, plot: plot),
                        id: \.id) { label in
                    Text(label.text)
                        .font(.digits(11, weight: label.lit ? .bold : .medium))
                        .foregroundStyle(label.color.opacity(label.lit ? 1 : 0.55))
                        .fixedSize()
                        .position(x: plot.maxX + 8 + TileMetrics.gutter / 2 - 4, y: label.y)
                        .opacity(drawn ? 1 : 0)
                        .animation(.easeOut(duration: 0.3).delay(1.0), value: drawn)
                }

                // Hover: the window under the pointer (nearest line at that time).
                Color.clear
                    .contentShape(Rectangle())
                    .frame(width: geo.size.width, height: plot.maxY + 4)
                    .onContinuousHover { phase in
                        switch phase {
                        case .active(let point):
                            focus = nearest(to: point, x: x, y: y)
                        case .ended:
                            focus = nil
                        }
                    }

                axis(plot: plot)
            }
            .animation(.smooth(duration: 0.22), value: focus)
        }
    }

    private func isLit(_ line: TrendLine) -> Bool {
        if let focus { return line.head.identity == focus }
        return line.head.identity == trend.lines.first?.head.identity
    }

    private func grid(plot: CGRect, y: @escaping (Double) -> CGFloat, depth: Double) -> some View {
        ZStack(alignment: .topLeading) {
            Path { path in
                path.move(to: CGPoint(x: plot.minX, y: y(0)))
                path.addLine(to: CGPoint(x: plot.maxX, y: y(0)))
            }
            .stroke(Palette.text3.opacity(0.7), style: StrokeStyle(lineWidth: 0.6, dash: [2, 3]))
            ForEach([0.5, 1.0], id: \.self) { share in
                Path { path in
                    let level = y(-depth / 1.18 * share)
                    path.move(to: CGPoint(x: plot.minX, y: level))
                    path.addLine(to: CGPoint(x: plot.maxX, y: level))
                }
                .stroke(Palette.hairline, lineWidth: 0.5)
            }
        }
    }

    private func axis(plot: CGRect) -> some View {
        HStack {
            Text("30 分钟前")
            Spacer()
            Text("15 分钟")
            Spacer()
            Text("现在").foregroundStyle(Palette.text2)
        }
        .font(.system(size: 10))
        .foregroundStyle(Palette.text3)
        .frame(width: plot.width)
        .offset(y: plot.maxY + 5)
    }

    private struct Label: Identifiable {
        var id: String
        var text: String
        var color: Color
        var lit: Bool
        var y: CGFloat
    }

    private func labels(_ ends: [(TrendLine, CGFloat)], plot: CGRect) -> [Label] {
        var out = ends.map { line, y in
            Label(id: line.head.identity,
                  text: line.change >= 0.05 ? "−" + percentText(line.change) : "0%",
                  color: line.head.tint, lit: isLit(line), y: y)
        }
        out.sort { $0.y < $1.y }
        let gap: CGFloat = 13
        for index in out.indices.dropFirst() where out[index].y - out[index - 1].y < gap {
            out[index].y = out[index - 1].y + gap
        }
        if let last = out.last, last.y > plot.maxY {         // pushed past the floor: shift the stack up
            let shift = last.y - plot.maxY
            for index in out.indices { out[index].y -= shift }
        }
        return out
    }

    private func nearest(to point: CGPoint, x: (Double) -> CGFloat, y: (Double) -> CGFloat) -> String? {
        var best: (String, CGFloat)?
        for line in trend.lines {
            let points = line.deltas.map { CGPoint(x: x($0.time), y: y($0.value)) }
            guard let level = Self.level(points, at: point.x) else { continue }
            let distance = abs(level - point.y)
            if best == nil || distance < best!.1 { best = (line.head.identity, distance) }
        }
        return best.flatMap { $0.1 < 28 ? $0.0 : nil }
    }

    /// The line's height at `x` (held flat before its first and after its last reading).
    private static func level(_ points: [CGPoint], at x: CGFloat) -> CGFloat? {
        guard let first = points.first, let last = points.last else { return nil }
        if x <= first.x { return first.y }
        if x >= last.x { return last.y }
        for (a, b) in zip(points, points.dropFirst()) where x <= b.x {
            let t = b.x > a.x ? (x - a.x) / (b.x - a.x) : 0
            return a.y + (b.y - a.y) * t
        }
        return last.y
    }
}

/// A line's last reading: a dot, ringed when lit; the steepest line's dot breathes.
private struct EndDot: View {
    let color: Color
    let lit: Bool
    let live: Bool
    @LocalState private var pulse = false

    var body: some View {
        ZStack {
            if live {
                Circle().stroke(color.opacity(0.6), lineWidth: 1)
                    .frame(width: 14, height: 14)
                    .scaleEffect(pulse ? 1.5 : 0.6)
                    .opacity(pulse ? 0 : 0.9)
            }
            Circle().fill(Palette.surface).frame(width: lit ? 8 : 6, height: lit ? 8 : 6)
            Circle().fill(color.opacity(lit ? 1 : 0.5)).frame(width: lit ? 5 : 4, height: lit ? 5 : 4)
        }
        .onAppear {
            guard live else { return }
            withAnimation(.easeOut(duration: 1.6).repeatForever(autoreverses: false)) { pulse = true }
        }
    }
}

private struct LineShape: Shape {
    let points: [CGPoint]

    func path(in rect: CGRect) -> Path {
        Path { path in
            guard let first = points.first else { return }
            path.move(to: first)
            for point in points.dropFirst() { path.addLine(to: point) }
        }
    }
}

private struct AreaShape: Shape {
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

// MARK: 预计用尽

/// Each window's runway on one time axis from now: a bar as long as its
/// quota lasts at its pace, ending in amber where it runs out before the
/// reset, or reaching the reset mark (↻) when it lasts. The axis is
/// logarithmic, so the next hour and next week both read.
private struct RunwayTile: View {
    let metric: Metric
    let runway: RunwayModel
    @LocalState private var focus: String?

    var body: some View {
        let row = runway.rows.first { $0.head.identity == focus }
        TileShell(title: metric.title,
                  value: row.map { RunwayText.headline($0, now: runway.now) } ?? metric.value,
                  caption: row.map { RunwayText.caption($0) } ?? metric.caption,
                  tint: row.map { $0.runsOut ? Palette.warning : $0.head.tint } ?? headTint,
                  key: row?.head.key ?? metric.key) { unfolded in
            RunwayChart(runway: runway, lead: runway.lead, focus: $focus, drawn: unfolded)
        }
    }

    private var headTint: Color {
        runway.lead.flatMap { id in runway.rows.first { $0.head.identity == id } }?.runsOut == true
            ? Palette.warning : Palette.text
    }
}

private enum RunwayText {
    static func headline(_ row: RunwayRow, now: Double) -> String {
        if row.empty { return row.paid ? "免费额度已用完" : "额度已用完" }
        if row.runsOut, let at = row.exhaustsAt { return "约 \(ResetText.distance(at - now) ?? "1分钟")后用完" }
        return "可撑到重置"
    }

    static func caption(_ row: RunwayRow) -> String {
        if row.empty { return row.paid ? "\(row.head.name) · 可用付费额度" : row.head.name }
        return [row.head.name, percentText(row.remaining) + " 剩余", row.rate == nil ? "" : row.basis]
            .filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// The figure at a runway's end: how long it lasts, or when it comes back.
    static func trailing(_ row: RunwayRow, now: Double) -> String {
        if row.empty { return row.resetAt.flatMap { ResetText.distance($0 - now) }.map { $0 + "后恢复" } ?? "已用完" }
        if row.runsOut, let at = row.exhaustsAt { return ResetText.distance(at - now) ?? "即将用完" }
        return "撑到重置"
    }
}

private extension RunwayModel {
    /// The row the tile's headline names: of the windows running out, unpaid
    /// ones first, then the soonest (as the engine picks it); else the first.
    var lead: String? {
        let running = rows.filter(\.runsOut).min { a, b in
            (a.paid ? 1 : 0, a.exhaustsAt ?? .infinity) < (b.paid ? 1 : 0, b.exhaustsAt ?? .infinity)
        }
        return (running ?? rows.first)?.head.identity
    }
}

private struct RunwayChart: View {
    let runway: RunwayModel
    let lead: String?
    @Binding var focus: String?
    let drawn: Bool

    static let label: CGFloat = 128
    static let row: CGFloat = 14
    static let gap: CGFloat = 6
    static let trailing: CGFloat = 76

    var body: some View {
        let now = runway.now
        let horizon = Self.horizon(runway.rows, now: now)
        VStack(alignment: .leading, spacing: 0) {
            VStack(spacing: Self.gap) {
                ForEach(Array(runway.rows.enumerated()), id: \.element.head.identity) { index, row in
                    line(row, index: index, now: now, horizon: horizon)
                }
            }
            // One hover layer over the rows (as the trend chart): the row under the pointer.
            .overlay {
                Color.clear
                    .contentShape(Rectangle())
                    .onContinuousHover { phase in
                        switch phase {
                        case .active(let point):
                            let index = Int((point.y + Self.gap / 2) / (Self.row + Self.gap))
                            focus = runway.rows.indices.contains(index) ? runway.rows[index].head.identity : nil
                        case .ended:
                            focus = nil
                        }
                    }
            }
            Spacer(minLength: 4)
            ticks(now: now, horizon: horizon)
        }
        .animation(.smooth(duration: 0.22), value: focus)
    }

    private func line(_ row: RunwayRow, index: Int, now: Double, horizon: Double) -> some View {
        let lit = (focus ?? lead) == row.head.identity
        let dim = focus != nil && !lit
        let color = row.head.tint
        let end = row.empty ? (row.resetAt ?? now) : (row.runsOut ? (row.exhaustsAt ?? now) : (row.resetAt ?? row.exhaustsAt ?? now))
        let reach = Self.position(end - now, horizon: horizon)
        let reset = row.resetAt.map { Self.position($0 - now, horizon: horizon) }
        let delay = 0.28 + 0.08 * Double(index)
        return HStack(spacing: 8) {
            HStack(spacing: 5) {
                Circle().fill(color).frame(width: 6, height: 6)
                Text(row.head.name)
                    .font(.system(size: 11, weight: lit ? .semibold : .regular))
                    .foregroundStyle(lit ? Palette.text : Palette.text2)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .truncationMode(.tail)
            }
            .frame(width: Self.label, alignment: .leading)

            GeometryReader { geo in
                let w = geo.size.width
                ZStack(alignment: .leading) {
                    Capsule().fill(Palette.track.opacity(0.7)).frame(height: 4)
                    if row.empty {
                        // Used up: a hatched wait until the reset brings it back.
                        Capsule()
                            .fill(Palette.danger.opacity(0.18))
                            .overlay(Capsule().strokeBorder(Palette.danger.opacity(0.55),
                                                            style: StrokeStyle(lineWidth: 1, dash: [2, 2])))
                            .frame(width: max(6, w * reach), height: 6)
                            .scaleEffect(x: drawn ? 1 : 0.001, anchor: .leading)
                    } else {
                        let fade = row.runsOut
                            ? LinearGradient(colors: [color, Palette.warning], startPoint: .leading, endPoint: .trailing)
                            : LinearGradient(colors: [color, color.opacity(0.35)], startPoint: .leading, endPoint: .trailing)
                        Capsule()
                            .fill(fade)
                            .frame(width: max(6, w * reach), height: lit ? 7 : 5)
                            .shadow(color: lit ? (row.runsOut ? Palette.warning : color).opacity(0.45) : .clear, radius: 4)
                            .scaleEffect(x: drawn ? 1 : 0.001, anchor: .leading)
                        if row.runsOut {
                            // Where it runs out: a bright cap.
                            Circle().fill(Palette.warning)
                                .frame(width: lit ? 9 : 7, height: lit ? 9 : 7)
                                .overlay(Circle().stroke(Palette.surface, lineWidth: 1.5))
                                .offset(x: max(0, w * reach - (lit ? 4.5 : 3.5)))
                                .opacity(drawn ? 1 : 0)
                                .scaleEffect(drawn ? 1 : 0.2)
                                .animation(.spring(response: 0.4, dampingFraction: 0.55).delay(delay + 0.55), value: drawn)
                        }
                    }
                    if let reset, reset <= 1 {
                        Rectangle().fill(Palette.text2)
                            .frame(width: 1.2, height: 12)
                            .offset(x: w * reset)
                            .opacity(drawn ? 0.9 : 0)
                            .animation(.easeOut(duration: 0.3).delay(delay + 0.5), value: drawn)
                    }
                }
                .frame(height: geo.size.height)
            }
            .frame(height: 14)
            .animation(.spring(response: 0.75, dampingFraction: 0.82).delay(delay), value: drawn)

            Text(RunwayText.trailing(row, now: now))
                .font(.system(size: 11, weight: lit ? .semibold : .regular).monospacedDigit())
                .foregroundStyle(row.runsOut || row.empty ? Palette.warning : Palette.text2)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
                .frame(width: Self.trailing, alignment: .trailing)
                .contentTransition(.numericText())
        }
        .frame(height: Self.row)
        .opacity(dim ? 0.4 : 1)
    }

    private func ticks(now: Double, horizon: Double) -> some View {
        let marks: [(Double, String)] = [(0, "现在"), (3600, "1 小时"), (5 * 3600, "5 小时"),
                                         (86400, "1 天"), (3 * 86400, "3 天"), (7 * 86400, "7 天")]
            .filter { $0.0 <= horizon * 1.001 }
        return HStack(spacing: 8) {
            HStack(spacing: 3) {
                Rectangle().fill(Palette.text2).frame(width: 1.2, height: 9)
                Text("重置")
            }
            .frame(width: Self.label, alignment: .leading)
            GeometryReader { geo in
                let placed = Self.spaced(marks.map { seconds, name in
                    (min(geo.size.width - 14, max(12, geo.size.width * Self.position(seconds, horizon: horizon))), name)
                })
                ZStack(alignment: .topLeading) {
                    ForEach(placed, id: \.1) { x, name in
                        Text(name).fixedSize().position(x: x, y: 6)
                    }
                }
            }
            .frame(height: 12)
            Color.clear.frame(width: Self.trailing, height: 1)
        }
        .font(.system(size: 10))
        .foregroundStyle(Palette.text3)
    }

    /// Marks at least 40 pt apart, the last (furthest) one kept.
    static func spaced(_ marks: [(CGFloat, String)]) -> [(CGFloat, String)] {
        var out: [(CGFloat, String)] = []
        for mark in marks {
            if let previous = out.last, mark.0 - previous.0 < 40 {
                if mark == marks.last! && out.count > 1 { out[out.count - 1] = mark }
                continue
            }
            out.append(mark)
        }
        return out
    }

    /// How far the axis reaches: the furthest end or reset shown, at least an hour, at most a week.
    static func horizon(_ rows: [RunwayRow], now: Double) -> Double {
        let ends = rows.flatMap { [$0.exhaustsAt, $0.resetAt].compactMap { $0 } }.map { $0 - now }
        return min(7 * 86400, max(3600, (ends.max() ?? 3600) * 1.04))
    }

    /// Log-time: the first minutes spread out, days still fit.
    static func position(_ seconds: Double, horizon: Double) -> CGFloat {
        let tau = 1200.0
        guard seconds > 0 else { return 0 }
        return CGFloat(min(1, log1p(seconds / tau) / log1p(horizon / tau)))
    }
}
