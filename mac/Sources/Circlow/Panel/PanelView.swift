import SwiftUI

/// One source's panel, laid out like LumaCenter's card:
///
///     ● Codex                                  [可用购买额度]
///     (ring)    ● 5 小时        ● 每周
///      2.9h     58.9 K          84 %
///               ▬▬▬▬            ▬▬▬▬
///               购买额度         6天22小时后重置
///     ┌ 剩余 ─────────────────── 41.2 tok/s · 28.5M · $5.64 ┐
///     └ chart ──────────────────────────────────────────────┘
///     ⚠ forecast / hints / notices, one line each        ⚙
///     ─ tasks ─
///
/// Every empty field is hidden. The ring and bars fill as the card fades in.
/// The task rows are news, read once: after a few seconds on screen (not
/// while the pointer is on them) they fade away, and a task shows again only
/// when what it says changes.
struct PanelView: View {
    let model: PanelModel
    /// When the panel came up (the chart widens from then on).
    var opened: Date = .distantPast
    @Environment(\.appActions) private var actions
    @Environment(AppStore.self) private var store
    @LocalState private var grown: Bool
    @LocalState private var fading = false
    @LocalState private var pointing = false

    /// `grown`: the ring and bars start out filled (a snapshot shows them so too).
    init(model: PanelModel, opened: Date = .distantPast, grown: Bool = false) {
        self.model = model
        self.opened = opened
        _grown = LocalState(initialValue: grown || DevHooks.snapshotDir != nil)
    }

    /// LumaCenter's chart: 144 pt.
    static let chartHeight: CGFloat = 144
    /// The chart's well: darker than the card, the same in LumaCenter.
    static let well = Color.black.opacity(0.22)

    /// How long the task rows stay on screen before they count as read.
    static let readAfter: Duration = .seconds(4)

    private struct ReadKey: Equatable {
        var tasks: [String]
        var opened: Date
        var shown: Bool
        var pointing: Bool
    }

    var body: some View {
        let insights = Insight.list(model)
        let stats = statLine
        let tasks = store.unread(model.bubbles)
        VStack(alignment: .leading, spacing: 0) {
            header
                .frame(height: 24)

            if model.showsResetDuration {
                AnnouncedResetView(model: model, grown: grown)
                    .padding(.top, 10)
            } else if hasTop {
                PanelTop(model: model, grown: grown)
                    .padding(.top, 10)
            }

            if model.chart?.hasData == true || !stats.isEmpty {
                PanelChartView(chart: model.chart, stats: stats, delay: model.tps?.delay ?? "",
                               opened: opened, wellHeight: Self.chartHeight,
                               glow: true, panelFill: true, well: Self.well, provider: model.provider,
                               hasQuotaPlan: !model.quotaReset.isEmpty, focusReset: model.showsResetDuration)
                    .padding(.top, 12)
            }

            HStack(alignment: .bottom, spacing: 8) {
                InsightList(insights: insights)
                    .padding(.leading, 2)
                    .frame(maxWidth: .infinity, alignment: .leading)
                GearButton {
                    Log.debug("gear pressed")
                    actions.openSettings(.overview)
                }
            }
            // Straight under the chart, as LumaCenter's battery row.
            .padding(.top, insights.isEmpty ? 4 : 10)

            if !tasks.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(tasks) { bubble in
                        BubbleRow(bubble: bubble)
                    }
                }
                .padding(.top, 8)
                .padding(.horizontal, -8)
                .overlay(alignment: .top) {
                    Rectangle().fill(Color.white.opacity(0.07)).frame(height: 0.5).padding(.top, 2)
                }
                .padding(.top, 4)
                .opacity(fading && !tasks.contains(where: \.needsAttention) ? 0 : 1)
                .onHover { pointing = $0 }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            // The ring and bars fill in as the card fades in.
            try? await Task.sleep(nanoseconds: 120_000_000)
            grown = true
        }
        .task(id: ReadKey(tasks: tasks.map { $0.readID + "|" + $0.readState }, opened: opened,
                          shown: store.panelShown, pointing: pointing)) {
            await read(tasks.filter { !$0.needsAttention })
        }
    }

    /// Lets the task rows on screen be read: a few seconds, then they fade
    /// out and are put away. The pointer on them, or the panel going away,
    /// starts it over.
    private func read(_ tasks: [Bubble]) async {
        if fading { withAnimation(.easeOut(duration: 0.15)) { fading = false } }
        guard store.panelShown, !pointing, !tasks.isEmpty else {
            if !tasks.isEmpty { Log.debug("panel: task rows wait (shown \(store.panelShown), pointing \(pointing))") }
            return
        }
        try? await Task.sleep(for: Self.readAfter)
        guard !Task.isCancelled else { return }
        withAnimation(.easeOut(duration: 0.3)) { fading = true }
        try? await Task.sleep(for: .milliseconds(320))
        guard !Task.isCancelled else { return }
        Log.debug("panel: \(tasks.count) task rows read")
        store.markRead(tasks)
        fading = false
    }

    private var hasTop: Bool {
        !model.columns.isEmpty || model.tps != nil || model.extra != nil
    }

    private var restricted: String {
        guard model.tone != "stale" && model.tone != "error" else { return "" }
        let quotas = model.columns.filter { $0.tone != "paid" && $0.fraction != nil }
        let empty = quotas.filter { $0.fraction == 0 }
        guard let first = empty.first, empty.count < quotas.count else { return "" }
        let name = first.name.isEmpty ? first.label : first.name
        return empty.count == 1 ? name + " 已用完" : "\(empty.count) 项额度已用完"
    }

    private var header: some View {
        HStack(spacing: 8) {
            Circle().fill(Color.hex(model.color, Palette.text)).frame(width: 8, height: 8)
            Text(model.title)
                .font(.system(size: 16, weight: .bold))
                .foregroundStyle(Palette.text)
                .lineLimit(1)
            if model.sharedReset && !model.showsResetDuration {
                Text(model.quotaReset)
                    .font(.system(size: 12))
                    .monospacedDigit()
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .help("官方预告 · 5h 限额和周额度同时重置")
            }
            Spacer(minLength: 8)
            if !store.online {
                Text("连接中 · 旧数据").font(.caption).foregroundStyle(.orange).help(store.connectionText)
            } else if !restricted.isEmpty {
                ToneChip(text: restricted, tone: .orange, live: false)
            } else if !model.status.isEmpty {
                ToneChip(text: model.status, tone: .hex(model.toneColor, Palette.text2), live: model.tone == "live")
            }
        }
    }

    /// TPS (when it has no reading of its own) and today's tokens and cost.
    private var statLine: [String] {
        var out: [String] = []
        if let tps = PanelTop.spareTPS(model) {
            out.append([tps.value, tps.unit].filter { !$0.isEmpty }.joined(separator: " "))
        }
        if !model.tokens.isEmpty { out.append(model.tokens) }
        return out
    }
}

/// LumaCenter's status chip: the text in the tone's colour on a capsule
/// tinted with it; a breathing dot while something is at work.
struct ToneChip: View {
    var text: String
    var tone: Color
    var live = false

    var body: some View {
        HStack(spacing: 5) {
            if live { LiveDot(color: tone, size: 5) }
            Text(text)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(tone)
                .lineLimit(1)
                .contentTransition(.opacity)
        }
        .padding(.horizontal, 9)
        .padding(.vertical, 3)
        .background(Capsule().fill(tone.opacity(0.16)))
        .overlay(Capsule().strokeBorder(tone.opacity(0.18), lineWidth: 0.5))
        .fixedSize()
    }
}

/// The gear: opens the settings. The click is taken by an AppKit view, not
/// a SwiftUI button: the panel never becomes key, so every click in it is a
/// first click on a window that is not active, and a SwiftUI button there
/// may let it go.
private struct GearButton: View {
    let action: () -> Void
    @LocalState private var hovering = false

    var body: some View {
        Image(systemName: "gearshape.fill")
            .font(.system(size: 15))
            .foregroundStyle(hovering ? Palette.text : Palette.text3)
            .frame(width: 28, height: 28)
            .overlay {
                if DevHooks.snapshotDir == nil {
                    FirstClickTarget(action: action, hover: { hovering = $0 })
                }
            }
            .animation(.easeOut(duration: 0.12), value: hovering)
            .help("打开设置")
            .accessibilityElement()
            .accessibilityLabel("打开设置")
            .accessibilityAddTraits(.isButton)
            .accessibilityAction { action() }
    }
}

/// A click target that takes the first click even in a window that is not
/// key or active, and reports the pointer coming and going.
struct FirstClickTarget: NSViewRepresentable {
    var action: () -> Void
    var hover: (Bool) -> Void

    func makeNSView(context: Context) -> TargetView {
        let view = TargetView()
        view.action = action
        view.hover = hover
        return view
    }

    func updateNSView(_ view: TargetView, context: Context) {
        view.action = action
        view.hover = hover
    }

    final class TargetView: NSView {
        var action: () -> Void = {}
        var hover: (Bool) -> Void = { _ in }
        private var pressed = false

        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

        override func mouseDown(with event: NSEvent) {
            pressed = true
        }

        override func mouseUp(with event: NSEvent) {
            defer { pressed = false }
            guard pressed, bounds.contains(convert(event.locationInWindow, from: nil)) else { return }
            action()
        }

        override func updateTrackingAreas() {
            super.updateTrackingAreas()
            for area in trackingAreas { removeTrackingArea(area) }
            addTrackingArea(NSTrackingArea(rect: .zero, options: [.mouseEnteredAndExited, .activeAlways, .inVisibleRect],
                                           owner: self))
        }

        override func mouseEntered(with event: NSEvent) { hover(true) }
        override func mouseExited(with event: NSEvent) { hover(false) }
    }
}

// MARK: Insights

/// One line under the chart: the forecast, a hint, a notice or the model
/// scores, each with a glyph.
struct Insight: Equatable, Identifiable {
    var id: String
    var symbol: String
    var color: Color
    var text: String
    var badge = ""
    var urgent = false
    var scores: [IntelScore] = []

    /// Keep the two most pressing messages. Reserve one score row so a
    /// forecast and a reset notice can never displace the scores.
    static func list(_ model: PanelModel) -> [Insight] {
        var out: [Insight] = []
        let alert = !model.bannerAlert.isEmpty
        if alert, !model.banner.isEmpty {
            out.append(Insight(id: "banner", symbol: "megaphone.fill", color: Palette.warning,
                               text: model.banner, badge: model.bannerAlert, urgent: true))
        }
        for hint in model.hints where hint.kind == "stuck" {
            out.append(Insight(id: "hint\(hint.id)", symbol: "exclamationmark.triangle.fill", color: Palette.danger,
                               text: hint.text, urgent: true))
        }
        if !model.forecast.isEmpty {
            let color = Color.hex(model.forecastColor, Palette.text2)
            let symbol: String
            switch model.forecastTone {
            case "ok": symbol = "checkmark.circle.fill"
            case "warn": symbol = "exclamationmark.circle.fill"
            case "danger": symbol = "xmark.circle.fill"
            default: symbol = "chart.line.downtrend.xyaxis"
            }
            out.append(Insight(id: "forecast", symbol: symbol, color: color, text: model.forecast,
                               urgent: model.forecastTone == "danger"))
        }
        for hint in model.hints where hint.kind != "stuck" {
            let symbol: String
            switch hint.kind {
            case "wait": symbol = "hourglass"
            case "spare": symbol = "sparkles"
            case "idea": symbol = "lightbulb.fill"
            default: symbol = "circle.fill"
            }
            out.append(Insight(id: "hint\(hint.id)", symbol: symbol, color: .hex(hint.color, Palette.text2),
                               text: hint.text))
        }
        if !alert, !model.banner.isEmpty {
            out.append(Insight(id: "banner", symbol: "info.circle.fill", color: Palette.text3, text: model.banner))
        }
        var visible = Array(out.prefix(2))
        if !model.intel.isEmpty || !model.intelNote.isEmpty {
            let scores = Array(model.intel.prefix(3))
            let source = model.intelNote.isEmpty ? "AA 智能" : model.intelNote
            let text = ([source] + scores.map { "\($0.name) \($0.score)" }).joined(separator: " · ")
            // The glyph says whose scores they are; only their age ("AA 智能 · 旧") or a missing key is worth words.
            let badge = scores.isEmpty ? source : source.components(separatedBy: " · ").dropFirst().joined(separator: " · ")
            visible.append(Insight(id: "iq", symbol: "chart.bar.fill", color: Palette.text3,
                                   text: text, badge: badge, scores: scores))
        }
        return visible
    }
}

/// The insight lines: the first in full strength, the rest secondary; a
/// line's text cross-fades when it changes.
struct InsightList: View {
    let insights: [Insight]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(insights.enumerated()), id: \.element.id) { index, item in
                if item.id == "iq" {
                    ScoreRow(item: item)
                } else {
                    HStack(spacing: 8) {
                        Image(systemName: item.symbol)
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(item.color)
                            .frame(width: 15)
                        if !item.badge.isEmpty {
                            TintCapsule(text: item.badge, color: Palette.warning, strong: true)
                        }
                        Text(item.text)
                            .font(.system(size: 13))
                            .foregroundStyle(item.urgent ? item.color : (index == 0 ? Palette.text : Palette.text2))
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .contentTransition(.opacity)
                    }
                    .frame(height: 24, alignment: .leading)
                    .help(item.text)
                }
            }
        }
        .animation(.smooth(duration: 0.3), value: insights)
    }
}

/// Let long model names shrink independently and keep every score readable.
private struct ScoreRow: View {
    let item: Insight
    @Environment(\.appActions) private var actions
    @LocalState private var hovering = false

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: item.symbol)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(hovering ? Palette.text : item.color)
                .frame(width: 15)
            if !item.badge.isEmpty { TintCapsule(text: item.badge, color: Palette.text2) }
            ForEach(item.scores) { model in
                HStack(spacing: 4) {
                    Text(model.name)
                        .foregroundStyle(model.running ? Palette.positive : (hovering ? Palette.text : Palette.text2))
                        .minimumScaleFactor(0.82)
                        .truncationMode(.middle)
                    Text(model.score)
                        .fontWeight(.semibold)
                        .monospacedDigit()
                        .foregroundStyle(Palette.text)
                        .fixedSize()
                }
            }
        }
        .font(.system(size: 12))
        .lineLimit(1)
        .contentTransition(.opacity)
        .frame(maxWidth: .infinity, alignment: .leading)
        .frame(height: 24)
        .overlay {
            if DevHooks.snapshotDir == nil {
                FirstClickTarget(action: { actions.openSettings(.iq) }, hover: { hovering = $0 })
            }
        }
        .help(item.text + "\n点击查看模型智商")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(item.text)
        .accessibilityHint("打开模型智商设置")
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { actions.openSettings(.iq) }
    }
}
