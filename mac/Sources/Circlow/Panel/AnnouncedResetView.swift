import SwiftUI

/// The time the balance can support at the recent pace and the announced
/// refill deadline are independent. Only the latter goes on the green strip.
struct AnnouncedResetView: View {
    let model: PanelModel
    let grown: Bool

    var body: some View {
        let paired = model.columns.count == 2
        VStack(spacing: 11) {
            TimelineView(.everyMinute) { context in
                HStack(spacing: 12) {
                    ForEach(model.columns) { column in
                        HStack(spacing: paired ? 8 : 14) {
                            QuotaRing(columns: [column], grown: grown, size: paired ? 60 : 74, showBalance: true)
                            reading(column, now: context.date.timeIntervalSince1970, paired: paired)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                    if !paired, let tps = model.tps, !tps.isEmpty {
                        Rectangle().fill(Palette.track).frame(width: 0.5, height: 57)
                        rate(tps).frame(width: 109, alignment: .leading)
                    }
                }
                .frame(height: 78)
            }
            HStack(spacing: 6) {
                Image(systemName: "arrow.clockwise").fontWeight(.bold)
                if paired, !model.sharedReset,
                   let first = model.columns.min(by: { ($0.resetAt ?? .infinity) < ($1.resetAt ?? .infinity) }),
                   model.columns.allSatisfy({ $0.resetAt != nil }) {
                    Text(first.planLabel)
                    Text("·")
                }
                Text(model.quotaReset)
            }
            .font(.system(size: 12, weight: .semibold).monospacedDigit())
            .foregroundStyle(Palette.positive)
            .padding(.horizontal, 10).frame(maxWidth: .infinity, minHeight: 31)
            .background(Palette.positive.opacity(0.10), in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(Palette.positive.opacity(0.12), lineWidth: 0.5))
            .accessibilityElement(children: .combine)
        }
        .lineLimit(1).minimumScaleFactor(0.75)
    }

    /// Avoid presenting a reset countdown as an estimate, even on engines
    /// that supply only the compact text, or when the pace goes idle.
    static func runTime(_ column: QuotaColumn, now: Double) -> (hours: Int, minutes: Int, until: String)? {
        guard let end = column.exhaustsAt, let reset = column.resetAt, now < end, end < reset else { return nil }
        let minutes = end - now < 60 ? 0 : Int(((end - now) / 60).rounded())
        let date = Date(timeIntervalSince1970: end)
        let days = Calendar.current.dateComponents([.day],
            from: Calendar.current.startOfDay(for: Date(timeIntervalSince1970: now)),
            to: Calendar.current.startOfDay(for: date)).day
        let prefix = days == 0 ? (Calendar.current.component(.hour, from: date) >= 18 ? "今晚 " : "今天 ") :
            days == 1 ? "明天 " : ""
        let clock = days == 0 || days == 1 ? ChartFormat.hourMinute.format(date) : ChartFormat.monthDayTime.format(date)
        return (minutes / 60, minutes % 60, prefix + clock)
    }

    private func reading(_ column: QuotaColumn, now: Double, paired: Bool) -> some View {
        let size: CGFloat = paired ? 24 : 29
        return VStack(alignment: .leading, spacing: 3) {
            if let time = Self.runTime(column, now: now) {
                Text(paired ? "预计还可用" : "按近期用量，还能用约")
                HStack(alignment: .firstTextBaseline, spacing: 3) {
                    if time.hours > 0 {
                        Text("\(time.hours)").font(.digits(size))
                        Text("小时").foregroundStyle(Palette.text2)
                    }
                    if time.minutes > 0 {
                        Text("\(time.minutes)").font(.digits(size))
                        Text(time.hours == 0 ? "分钟" : "分").foregroundStyle(Palette.text2)
                    } else if time.hours == 0 {
                        Text("不足 1 分钟").font(.system(size: paired ? 17 : 20, weight: .semibold))
                    }
                }
                .foregroundStyle(time.hours == 0 && column.estimateFirst ? Palette.warning : Palette.text)
                .contentTransition(.numericText())
                Text((paired ? "到" : "预计可用到") + time.until)
                    .monospacedDigit()
            } else if column.lastsUntilReset, let reset = column.resetAt, reset > now {
                Text("按近期用量")
                Text("可用至重置").font(.system(size: paired ? 17 : 20, weight: .semibold))
                    .foregroundStyle(Palette.text)
                Text(column.estimate).monospacedDigit()
            } else if let reset = column.resetAt, let distance = ResetText.distance(reset - now) {
                Text("距重置截止时间")
                Text(distance).font(.system(size: paired ? 15 : 19, weight: .semibold).monospacedDigit())
                    .foregroundStyle(Palette.text)
            } else {
                Text(column.resetAt == nil ? "下次使用时开始计时" : "等待更新")
            }
        }
        .font(.system(size: 11.5, weight: .medium))
        .foregroundStyle(Palette.text2)
        .help([column.planHint, column.estimate].filter { !$0.isEmpty }.joined(separator: " · "))
        .accessibilityElement(children: .combine)
    }

    private func rate(_ tps: QuotaColumn) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 4) {
                Image(systemName: "waveform.path")
                Text(tps.label)
            }
            HStack(alignment: .firstTextBaseline, spacing: 3) {
                Text(tps.value).font(.digits(29)).foregroundStyle(Palette.text).contentTransition(.numericText())
                Text(tps.unit)
            }
            if !tps.note.isEmpty { Text(tps.note).monospacedDigit() }
        }
        .font(.system(size: 11.5, weight: .medium))
        .foregroundStyle(Palette.text2)
        .accessibilityElement(children: .combine)
    }
}
