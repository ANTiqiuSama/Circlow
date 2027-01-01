import SwiftUI

/// 概览, in the panel's language: the quota outlook, then the sources as a
/// pile of long cards leafed through with the pointer (rows when narrow),
/// then the activity and daily charts (side by side when wide).
struct OverviewPage: View {
    let model: OverviewModel
    @Environment(\.layoutWidth) private var width

    var body: some View {
        let sources = DevHooks.deckSources(model.sources)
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

            if !model.metrics.isEmpty || model.burn?.hasData == true {
                QuotaOutlookCard(metrics: model.metrics, burn: model.burn)
            }

            if !sources.isEmpty {
                SourceDeck(sources: sources, width: width)
            }

            charts
        }
        // The deck folding into rows (or back) moves what lies under it along.
        .animation(SourceDeck.restack, value: SourceDeck.stacks(width: width, count: sources.count))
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
                        fraction: row.fraction, color: row.warn ? "#F2BE5C" : shade(row.id), tone: row.tone)
        }
    }
}

/// A source's face as a long card, only as tall as it needs: the quota
/// ring with the next reset inside, the name and status chip, then a reading
/// with a bar per window side by side (in two columns, or one under another,
/// when they do not fit in a line).
struct SourceCardFace: View {
    let source: SourceQuota
    let grown: Bool
    var hovering = false

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        HStack(alignment: .center, spacing: 18) {
            if !source.rows.isEmpty {
                QuotaRing(columns: source.ringColumns, grown: grown)
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 7) {
                    Circle().fill(color).frame(width: 8, height: 8)
                    Text(source.name)
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                }
                if !source.note.isEmpty {
                    ToneChip(text: source.note,
                             tone: source.warn ? Palette.warning : (source.working ? color : Palette.text2),
                             live: source.working)
                }
                if !source.creditNote.isEmpty {
                    Text(source.creditNote)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(source.creditUrgent ? Palette.warning : Palette.text2)
                }
            }
            .fixedSize()
            if source.rows.isEmpty {
                Spacer(minLength: 0)
            } else {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .center, spacing: 20) {
                        ForEach(source.rows) { row in reading(row).frame(minWidth: 120, maxWidth: .infinity) }
                    }
                    Grid(alignment: .leading, horizontalSpacing: 20, verticalSpacing: 8) {
                        ForEach(Array(stride(from: 0, to: source.rows.count, by: 2)), id: \.self) { start in
                            GridRow {
                                reading(source.rows[start]).frame(minWidth: 120, maxWidth: .infinity)
                                if start + 1 < source.rows.count {
                                    reading(source.rows[start + 1]).frame(minWidth: 120, maxWidth: .infinity)
                                } else {
                                    Color.clear.frame(height: 1)
                                }
                            }
                        }
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(source.rows) { row in reading(row) }
                    }
                }
            }
            Image(systemName: "chevron.right")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(hovering ? Palette.text2 : Palette.text3)
                .offset(x: hovering ? 2 : 0)
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
    }

    private func reading(_ row: QuotaRow) -> some View {
        RowReading(row: row, color: Color.hex(source.shade(row.id), Palette.text),
                   compact: source.rows.count > 2, grown: grown)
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
                if !row.tag.isEmpty { TintCapsule(text: row.tag, color: color, small: true) }
                Spacer(minLength: 6)
                if row.tone.isEmpty {
                    PaceNote(value: row.fraction, resetAt: row.resetAt, windowSeconds: row.windowSeconds, size: compact ? 10.5 : 11)
                        .lineLimit(1)
                        .fixedSize()
                }
                Text(row.value)
                    .font(.digits(compact ? 14 : 18))
                    .foregroundStyle(row.warn ? Palette.warning : Palette.text)
                    .contentTransition(.numericText())
            }
            if let fraction = row.fraction {
                BarTrack(value: grown ? fraction : 0, color: row.warn ? Palette.warning : color,
                         resetAt: row.resetAt, windowSeconds: row.windowSeconds, balanceOnly: !row.tone.isEmpty)
                    .animation(.spring(duration: 0.9, bounce: 0.12), value: grown)
            }
        }
        .saturation(row.tone == "muted" ? 0 : 1)
        .opacity(row.tone == "muted" ? 0.55 : 1)
    }
}
