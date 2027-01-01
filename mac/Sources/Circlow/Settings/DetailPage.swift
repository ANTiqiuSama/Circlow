import SwiftUI

/// One source's 额度详情, pushed over 概览.
struct DetailPage: View {
    let model: DetailModel
    @Environment(SettingsNav.self) private var nav
    @Environment(\.layoutWidth) private var width

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                BackButton { nav.back() }
                Spacer(minLength: 8)
                if model.options.count > 1 {
                    ViewThatFits(in: .horizontal) {
                        PillPicker(options: model.options.map { ($0.key, $0.name) }, selection: sourceBinding)
                        sourceMenu
                    }
                }
            }

            header

            if !model.windows.isEmpty {
                LazyVGrid(columns: FillColumns.make(width: width, minimum: 280, items: model.windows.count),
                          alignment: .leading, spacing: 12) {
                    ForEach(model.windows) { window in
                        WindowCard(window: window, color: .hex(model.color))
                    }
                }
            }

            if !model.forecast.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "chart.line.downtrend.xyaxis")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color.hex(model.forecastColor, Palette.text2))
                    Text(model.forecast)
                        .font(.system(size: 13))
                        .foregroundStyle(Palette.text)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 11)
                .frame(maxWidth: .infinity, alignment: .leading)
                .surfaceCard(radius: 12)
            }

            if !model.credits.value.isEmpty {
                CreditCard(credits: model.credits).id(model.credits.owner)
            }

            if !model.metrics.isEmpty {
                LazyVGrid(columns: FillColumns.make(width: width, minimum: 170, items: model.metrics.count),
                          alignment: .leading, spacing: 12) {
                    ForEach(model.metrics) { metric in
                        MetricCard(metric: metric, prominent: false)
                    }
                }
            }

            if !model.groups.isEmpty {
                LazyVGrid(columns: FillColumns.make(width: width, minimum: 320, items: model.groups.count),
                          alignment: .leading, spacing: 12) {
                    ForEach(model.groups) { group in
                        GroupCard(group: group)
                    }
                }
            }
        }
    }

    private var header: some View {
        HStack(alignment: .center, spacing: 12) {
            SourceMark(color: .hex(model.color, Palette.text), letter: model.name, size: 40)
            VStack(alignment: .leading, spacing: 3) {
                Text(model.name)
                    .font(.system(size: 24, weight: .bold))
                    .tracking(-0.3)
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                if !model.status.isEmpty {
                    HStack(spacing: 6) {
                        ColorDot(color: .hex(model.statusColor, Palette.text2), size: 6)
                        Text(model.status)
                            .font(.system(size: 12))
                            .foregroundStyle(Palette.text2)
                            .lineLimit(1)
                    }
                }
            }
        }
    }

    private var sourceMenu: some View {
        Menu {
            ForEach(model.options) { option in
                Button(option.name) { nav.showDetail(option.key) }
            }
        } label: {
            Text(model.options.first { $0.key == (nav.detailKey ?? model.key) }?.name ?? model.name)
        }
        .menuStyle(.button)
        .circlowButton(.secondary)
        .fixedSize()
    }

    private var sourceBinding: Binding<String> {
        Binding(get: { nav.detailKey ?? model.key }, set: { nav.showDetail($0) })
    }
}

/// A quota window: a large ring with the remaining value in it, the title
/// and when it resets beside it.
private struct WindowCard: View {
    let window: DetailWindow
    let color: Color

    var body: some View {
        let tint = window.warn ? Palette.warning : color
        HStack(alignment: .center, spacing: 16) {
            ZStack {
                if let fraction = window.fraction {
                    RingGauge(fraction: fraction, color: tint, lineWidth: 7)
                } else {
                    Circle().fill(Color.white.opacity(0.04))
                }
                Text(window.value)
                    .font(.figure(window.value.count > 4 ? 15 : 19))
                    .foregroundStyle(window.warn ? Palette.warning : Palette.text)
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
                    .padding(.horizontal, 10)
                    .contentTransition(.numericText())
            }
            .frame(width: 84, height: 84)
            VStack(alignment: .leading, spacing: 5) {
                Text(window.title)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(Palette.text)
                    .lineLimit(2)
                NoteText(window.reset, color: window.warn ? Palette.warning.opacity(0.9) : Palette.text3,
                         font: .system(size: 12))
            }
            Spacer(minLength: 0)
        }
        .saturation(window.tone == "muted" ? 0 : 1)
        .opacity(window.tone == "muted" ? 0.55 : 1)
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .surfaceCard(radius: 14)
    }
}

private struct CreditCard: View {
    let credits: CreditDetails
    @Environment(\.appActions) private var actions
    @LocalState private var editing = false
    @LocalState private var dates = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("积分总余额").font(.headline)
                Text(credits.value).font(.figure(19))
                Spacer()
                if !credits.owner.isEmpty && !editing {
                    Button(credits.dates.isEmpty ? "登记到期日" : "编辑到期日") {
                        dates = credits.dates
                        editing = true
                    }.glassButtonStyle()
                }
            }
            if let fraction = credits.fraction {
                ProgressView(value: fraction)
                    .tint(credits.urgent ? Palette.warning : Palette.positive)
                    .help("本机记录的最高余额 " + credits.peak)
            }
            Text(credits.summary).foregroundStyle(credits.urgent ? Palette.warning : Palette.text)
            if !credits.projection.isEmpty { Text(credits.projection).foregroundStyle(Palette.text2) }
            if editing {
                Text("多个日期用逗号分隔，清空可取消。仅本机在到期前 7、3、1 天和当天提醒。")
                    .foregroundStyle(Palette.text2)
                HStack {
                    TextField("YYYY-MM-DD", text: $dates)
                    Button("取消") { editing = false }
                    Button("保存") {
                        actions.send(["cmd": "save_credit_dates", "owner": credits.owner, "dates": dates])
                        editing = false
                    }
                }
            } else {
                Text("优先使用套餐额度。总余额可能含多笔积分，到期金额以账户为准。")
                    .foregroundStyle(Palette.text2)
            }
        }
        .font(.system(size: 13))
        .padding(16)
        .surfaceCard(radius: 14)
    }
}

private struct GroupCard: View {
    let group: DetailGroup

    var body: some View {
        SectionCard(title: group.title.isEmpty ? nil : group.title) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(group.rows) { row in
                    if row.id > 0 { Hairline() }
                    LabeledValueRow(row: row)
                        .padding(.vertical, 7)
                }
            }
        }
    }
}

/// label on the left, value on the right (wrapping under the label when
/// both don't fit on one line).
struct LabeledValueRow: View {
    let row: LabeledValue

    var body: some View {
        let valueColor = row.warn ? Palette.warning : Palette.text
        ViewThatFits(in: .horizontal) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(row.label).foregroundStyle(Palette.text2).lineLimit(1)
                Spacer(minLength: 12)
                Text(row.value).foregroundStyle(valueColor).lineLimit(1).monospacedDigit()
            }
            VStack(alignment: .leading, spacing: 3) {
                Text(row.label).foregroundStyle(Palette.text2).lineLimit(1)
                Text(row.value)
                    .foregroundStyle(valueColor)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .font(.system(size: 13))
    }
}
