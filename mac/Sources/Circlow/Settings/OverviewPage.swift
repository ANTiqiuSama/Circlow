import SwiftUI

/// 概览, in the panel's language: headline tiles, then the sources as a
/// horizontal deck flipped through with the pointer (a grid when narrow),
/// then the activity and daily charts (side by side when wide).
struct OverviewPage: View {
    let model: OverviewModel
    @Environment(\.layoutWidth) private var width

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .lastTextBaseline, spacing: 12) {
                PageTitle("概览")
                Spacer(minLength: 8)
                if !model.hidden.isEmpty {
                    Label(model.hidden, systemImage: "eye.slash")
                        .font(.system(size: 11.5))
                        .labelStyle(TightLabelStyle())
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                }
            }

            if !model.metrics.isEmpty {
                LazyVGrid(columns: FillColumns.make(width: width, minimum: 190, items: model.metrics.count),
                          alignment: .leading, spacing: 14) {
                    ForEach(model.metrics) { metric in
                        MetricCard(metric: metric, prominent: false)
                    }
                }
            }

            if !model.sources.isEmpty {
                if SourceDeck.fits(width: width, count: model.sources.count) {
                    SourceDeck(sources: model.sources, width: width)
                } else {
                    LazyVGrid(columns: FillColumns.make(width: width, minimum: 300, items: model.sources.count, spacing: 14),
                              alignment: .leading, spacing: 14) {
                        ForEach(model.sources) { source in
                            SourceCard(source: source)
                        }
                    }
                }
            }

            charts
        }
    }

    @ViewBuilder
    private var charts: some View {
        let daily = model.daily.flatMap { $0.days.isEmpty ? nil : $0 }
        if width >= SettingsMetrics.twoColumnWidth, let activity = model.activity, let daily {
            HStack(alignment: .top, spacing: 14) {
                ActivityCard(activity: activity).frame(maxWidth: .infinity)
                DailyCard(daily: daily).frame(maxWidth: .infinity)
            }
        } else {
            if let activity = model.activity { ActivityCard(activity: activity) }
            if let daily { DailyCard(daily: daily) }
        }
    }
}

/// A group heading on a page.
struct GroupTitle: View {
    var text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(.system(size: 15, weight: .bold))
            .foregroundStyle(Palette.text)
    }
}

// MARK: Metrics

/// A headline tile like LumaCenter's: caption, big value, detail. The first
/// one carries its source's colour. Tiles with a source open its detail.
struct MetricCard: View {
    let metric: Metric
    let prominent: Bool
    var minHeight: CGFloat = 112
    @Environment(SettingsNav.self) private var nav
    @LocalState private var hovering = false

    var body: some View {
        let color = Color.hex(metric.color, Palette.text)
        let card = VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                if prominent {
                    Circle().fill(color).frame(width: 6, height: 6)
                }
                Text(metric.title)
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                Spacer(minLength: 0)
                if !metric.key.isEmpty {
                    Image(systemName: "arrow.up.right")
                        .font(.system(size: 9.5, weight: .bold))
                        .foregroundStyle(hovering ? Palette.text : Palette.text3)
                }
            }
            Spacer(minLength: 8)
            Text(metric.value.isEmpty ? "—" : metric.value)
                .font(.system(size: 26, weight: .semibold).width(.condensed))
                .foregroundStyle(prominent ? color : Palette.text)
                .lineLimit(1)
                .minimumScaleFactor(0.55)
                .contentTransition(.numericText())
            if !metric.caption.isEmpty {
                Text(metric.caption)
                    .font(.system(size: 12))
                    .foregroundStyle(Palette.text3)
                    .lineLimit(2)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 4)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, minHeight: minHeight, alignment: .topLeading)
        .surfaceCard(radius: 18, tint: prominent ? color : nil, fill: hovering ? Palette.surfaceHi : Palette.surface)

        if metric.key.isEmpty {
            card
        } else {
            Button { nav.showDetail(metric.key) } label: { card.contentShape(Rectangle()) }
                .buttonStyle(.plain)
                .onHover { hovering = $0 }
                .animation(.snappy(duration: 0.18), value: hovering)
                .help("额度详情")
        }
    }
}

// MARK: Sources

extension SourceQuota {
    /// The source colour, fainter for each further window.
    func shade(_ index: Int) -> String {
        let alpha = ["FF", "B8", "85", "66"][min(index, 3)]
        return color.count == 7 ? color + alpha : color
    }

    /// The windows as ring columns (a window at 25 % or less in amber).
    var ringColumns: [QuotaColumn] {
        rows.map { row in
            QuotaColumn(label: row.label, name: row.label, resetAt: row.resetAt, value: row.value,
                        fraction: row.fraction, color: row.warn ? "#F2BE5C" : shade(row.id))
        }
    }
}

/// A source's face, like the panel's top: name and status chip, the quota
/// ring with the next reset inside, and a reading with a bar per window.
struct SourceCardFace: View {
    let source: SourceQuota
    let grown: Bool
    var hovering = false
    /// In the deck: the ring is drawn by the card and glides between its
    /// face and its spine; the face only keeps its place.
    var ringSlot: Namespace.ID? = nil
    var ringActive = true

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Circle().fill(color).frame(width: 8, height: 8)
                Text(source.name)
                    .font(.system(size: 15, weight: .bold))
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                Spacer(minLength: 6)
                if !source.note.isEmpty {
                    ToneChip(text: source.note,
                             tone: source.warn ? Palette.warning : (source.working ? color : Palette.text2),
                             live: source.working)
                }
                Image(systemName: "chevron.right")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(hovering ? Palette.text2 : Palette.text3)
                    .offset(x: hovering ? 2 : 0)
            }
            if !source.rows.isEmpty {
                HStack(alignment: .center, spacing: 16) {
                    if let ringSlot {
                        Color.clear
                            .frame(width: 82, height: 82)
                            .matchedGeometryEffect(id: "ring", in: ringSlot, isSource: ringActive)
                    } else {
                        QuotaRing(columns: source.ringColumns, grown: grown)
                    }
                    VStack(alignment: .leading, spacing: source.rows.count > 2 ? 6 : 10) {
                        ForEach(source.rows) { row in
                            RowReading(row: row, color: Color.hex(source.shade(row.id), Palette.text),
                                       compact: source.rows.count > 2, grown: grown)
                        }
                    }
                }
            }
        }
        .padding(18)
    }
}

/// One source in the grid (narrow windows): its face as a button that
/// opens the source's detail.
struct SourceCard: View {
    let source: SourceQuota
    @Environment(SettingsNav.self) private var nav
    @LocalState private var hovering = false
    @LocalState private var grown = false

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        Button { nav.showDetail(source.key) } label: {
            SourceCardFace(source: source, grown: grown, hovering: hovering)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .surfaceCard(radius: 18, tint: source.working ? color : nil,
                             fill: hovering ? Palette.surfaceHi : Palette.surface)
                .contentShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .animation(.snappy(duration: 0.18), value: hovering)
        .help("额度详情")
        .task {
            try? await Task.sleep(nanoseconds: 120_000_000)
            grown = true
        }
    }
}

/// A window beside the ring: a dot and its name, the value on the right,
/// a bar under them.
struct RowReading: View {
    let row: QuotaRow
    let color: Color
    let compact: Bool
    let grown: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: compact ? 3 : 5) {
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Circle().fill(row.warn ? Palette.warning : color).frame(width: 6, height: 6)
                Text(row.label)
                    .font(.system(size: compact ? 11.5 : 12))
                    .foregroundStyle(Palette.text2)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 6)
                Text(row.value)
                    .font(.digits(compact ? 14 : 18))
                    .foregroundStyle(row.warn ? Palette.warning : Palette.text)
                    .contentTransition(.numericText())
            }
            if let fraction = row.fraction {
                BarTrack(value: grown ? fraction : 0, color: row.warn ? Palette.warning : color,
                         height: compact ? 3 : 4)
                    .animation(.spring(duration: 0.9, bounce: 0.12), value: grown)
            }
        }
    }
}
