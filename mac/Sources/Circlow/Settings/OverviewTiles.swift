import SwiftUI

/// 概览's quota outlook: 额度变化 and 预计用尽 side by side over one chart,
/// the burn chart the panel (and the Windows panel) draws: every model's
/// remaining quota over time, its pace carried forward dashed until it runs
/// out or resets. The view widens from 30 minutes to hours while the page
/// stays open, as it does in the panel.
struct QuotaOutlookCard: View {
    let metrics: [Metric]
    let burn: PanelChart?

    @LocalState private var opened = Date()
    @LocalState private var inner: CGFloat = 600

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 0) {
                ForEach(Array(metrics.prefix(2).enumerated()), id: \.element.id) { index, metric in
                    if index > 0 {
                        Rectangle().fill(Palette.hairline).frame(width: 0.5).padding(.horizontal, 16)
                    }
                    OutlookFigure(metric: metric, alert: index > 0 && metric.value.contains("用完"))
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            if let burn, burn.hasData {
                // The chart well pads 12 on each side; the legend wraps to what is left.
                PanelChartView(chart: burn, stats: [], opened: opened, width: max(200, inner - 24), plotHeight: 150, glow: true)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .onGeometryChange(for: CGFloat.self) { $0.size.width - 32 } action: { inner = $0 }
        .surfaceCard(radius: 18)
        .onAppear { opened = Date() }
    }
}

/// One figure: its title (and an arrow to the source's detail), the value
/// large, what it is about under it.
private struct OutlookFigure: View {
    let metric: Metric
    let alert: Bool
    @Environment(SettingsNav.self) private var nav
    @LocalState private var hovering = false

    var body: some View {
        Button { if !metric.key.isEmpty { nav.showDetail(metric.key) } } label: {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 6) {
                    Text(metric.title).font(.system(size: 12)).foregroundStyle(Palette.text2).lineLimit(1)
                    if !metric.key.isEmpty {
                        Image(systemName: "arrow.up.right")
                            .font(.system(size: 9.5, weight: .bold))
                            .foregroundStyle(hovering ? Palette.text : Palette.text3)
                    }
                    Spacer(minLength: 0)
                }
                Text(metric.value.isEmpty ? "—" : metric.value)
                    .font(.system(size: 26, weight: .semibold).width(.condensed))
                    .foregroundStyle(alert ? Palette.warning : Palette.text)
                    .lineLimit(1)
                    .minimumScaleFactor(0.55)
                    .contentTransition(.numericText())
                    .padding(.top, 8)
                if !metric.caption.isEmpty {
                    Text(metric.caption)
                        .font(.system(size: 12))
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .padding(.top, 3)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .animation(.snappy(duration: 0.18), value: hovering)
        .help(metric.key.isEmpty ? "" : "额度详情")
    }
}
