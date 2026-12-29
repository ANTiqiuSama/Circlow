import SwiftUI

/// The main figure counts down to the effective reset. The forecast
/// above it can change with usage without moving that countdown.
struct AnnouncedResetView: View {
    let model: PanelModel
    let grown: Bool

    var body: some View {
        let paired = model.columns.count == 2
        let tint = Color.hex(model.color, Palette.positive)
        VStack(spacing: 11) {
            TimelineView(.periodic(from: .now, by: 10)) { context in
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
            .foregroundStyle(tint)
            .padding(.horizontal, 10).frame(maxWidth: .infinity, minHeight: 31)
            .background(tint.opacity(0.10), in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(tint.opacity(0.12), lineWidth: 0.5))
            .accessibilityElement(children: .combine)
        }
        .lineLimit(1).minimumScaleFactor(0.75)
    }

    struct Reading {
        var caption = ""
        var hours = 0
        var minutes = 0
        var message = ""
        var urgent = false

        /// Two windows keep their percentages beside a compact countdown.
        var compact: String {
            if !message.isEmpty { return message }
            let h = hours > 0 ? "\(hours)小时" : ""
            let m = minutes > 0 ? "\(minutes)" + (hours > 0 ? "分" : "分钟") : ""
            return h + m
        }
    }

    static func reading(_ column: QuotaColumn, now: Double) -> Reading {
        guard let reset = column.resetAt else { return Reading(message: "尚未开始") }
        guard reset > now else { return Reading(message: "等待更新") }

        // The engine already takes the earlier of the ordinary reset and
        // the announcement. Never substitute the projected depletion time.
        let total = Int(ceil((reset - now) / 60))
        var reading = Reading(hours: total / 60, minutes: total % 60)
        if let end = column.exhaustsAt {
            if now < end, end < reset {
                reading.caption = end - now < 60 ? "即将用完" : "预计" + clock(end, now: now) + " 用完"
                reading.urgent = end - now < 3600 && column.estimateFirst
            }
        } else if column.lastsUntilReset {
            reading.caption = column.estimate
        }
        return reading
    }

    private static func clock(_ end: Double, now: Double) -> String {
        let date = Date(timeIntervalSince1970: end)
        let calendar = Calendar.current
        let days = calendar.dateComponents([.day],
            from: calendar.startOfDay(for: Date(timeIntervalSince1970: now)),
            to: calendar.startOfDay(for: date)).day
        let prefix = days == 0 ? (calendar.component(.hour, from: date) >= 18 ? "今晚 " : "今天 ") :
            days == 1 ? "明天 " : ""
        let clock = days == 0 || days == 1 ? ChartFormat.hourMinute.format(date) : ChartFormat.monthDayTime.format(date)
        return prefix + clock
    }
}
