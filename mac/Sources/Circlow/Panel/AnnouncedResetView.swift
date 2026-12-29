import SwiftUI

/// The time the balance can support at the recent pace and the announced
/// refill deadline are independent. Only the latter goes on the green strip.
struct AnnouncedResetView: View {
    let model: PanelModel
    let grown: Bool

    var body: some View {
        let paired = model.columns.count == 2
        VStack(spacing: 11) {
            TimelineView(.periodic(from: .now, by: 30)) { context in
                PanelTop(model: model, grown: grown, announcementTime: context.date.timeIntervalSince1970)
            }
            HStack(spacing: 6) {
                Image(systemName: "arrow.clockwise").fontWeight(.bold)
                if paired, !model.sharedReset,
                   let first = model.columns.min(by: { ($0.resetAt ?? .infinity) < ($1.resetAt ?? .infinity) }),
                   model.columns.allSatisfy({ $0.resetAt != nil }) {
                    Text(first.planLabel)
                    Text("·")
                }
                Text(model.quotaReset.replacingOccurrences(of: "周额度 · ", with: "每周 ")
                    .replacingOccurrences(of: "5h 限额 · ", with: "5h "))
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

    /// Keep both balances visible when two windows share the same ring.
    /// A single window can put its balance in the ring and use the full
    /// first column for hours and minutes.
    struct Reading {
        let caption: String
        var hours = 0
        var minutes = 0
        var message = ""
        var urgent = false

        var compact: String {
            if !message.isEmpty { return message }
            let h = hours > 0 ? "\(hours)小时" : ""
            let m = minutes > 0 ? "\(minutes)分" : ""
            return "约" + h + m
        }
    }

    static func reading(_ column: QuotaColumn, now: Double) -> Reading {
        if let time = runTime(column, now: now) {
            return Reading(caption: "预计可用到" + time.until, hours: time.hours, minutes: time.minutes,
                           message: time.hours + time.minutes == 0 ? "不足 1 分钟" : "",
                           urgent: time.hours == 0 && column.estimateFirst)
        }
        guard let reset = column.resetAt, reset > now else {
            return Reading(caption: "", message: column.resetAt == nil ? "尚未开始" : "等待更新")
        }
        if column.lastsUntilReset {
            return Reading(caption: column.estimate, message: "可用至重置")
        }
        let total = Int(ceil((reset - now) / 60))
        return Reading(caption: "距重置截止时间", hours: total / 60, minutes: total % 60)
    }
}
