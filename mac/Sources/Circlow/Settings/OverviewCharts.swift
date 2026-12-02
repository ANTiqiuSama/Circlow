import Charts
import SwiftUI

// MARK: Activity (output tokens, stacked by source)

struct ActivityCard: View {
    let activity: ActivityModel
    @Environment(SettingsNav.self) private var nav

    var body: some View {
        SectionCard(title: nil) {
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 12) {
                    title
                    Spacer(minLength: 8)
                    rangePicker
                }
                VStack(alignment: .leading, spacing: 8) {
                    title
                    rangePicker
                }
            }
            ActivityChart(activity: activity)
                .frame(height: 160)
            SeriesLegend(items: activity.series
                .filter { $0.values.contains { $0 > 0 } }
                .map { ($0.name, $0.color) })
        }
    }

    private var title: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("输出 tokens").font(.system(size: 15, weight: .bold)).foregroundStyle(Palette.text)
            NoteText(activity.total)
        }
    }

    @ViewBuilder
    private var rangePicker: some View {
        if activity.ranges.count > 1 {
            PillPicker(options: activity.ranges.map { ($0.minutes, $0.label) }, selection: rangeBinding)
        }
    }

    private var rangeBinding: Binding<Int> {
        Binding(
            get: { nav.range ?? activity.range ?? activity.ranges.first?.minutes ?? 30 },
            set: { nav.setRange($0) })
    }
}

private struct StackedBar: Identifiable {
    let id: Int
    let start: Date
    let end: Date
    let low: Double
    let high: Double
    let color: Color
}

struct ActivityChart: View {
    let activity: ActivityModel

    var body: some View {
        let bars = stackedBars
        Chart {
            ForEach(bars) { bar in
                RectangleMark(xStart: .value("开始", bar.start),
                              xEnd: .value("结束", bar.end),
                              yStart: .value("下", bar.low),
                              yEnd: .value("上", bar.high))
                    .foregroundStyle(bar.color)
                    .cornerRadius(1.5)
            }
        }
        .chartXScale(domain: domain)
        .chartYScale(domain: 0...yMax)
        .chartXAxis { xAxis }
        .chartYAxis { compactCountAxis() }
        .chartLegend(.hidden)
        .overlay {
            if bars.isEmpty {
                Text("暂无输出")
                    .font(.system(size: 11.5))
                    .foregroundStyle(Palette.text3)
            }
        }
    }

    /// HH:mm, or MM/dd once the range spans days.
    private var xAxis: some AxisContent {
        let spansDays = activity.step * Double(activity.bucketCount) > 86_400 * 2
        let format = spansDays ? ChartFormat.monthDay : ChartFormat.hourMinute
        return AxisMarks(values: .automatic(desiredCount: 5)) { _ in
            AxisGridLine().foregroundStyle(Color.white.opacity(0.04))
            AxisValueLabel(format: format)
                .font(.system(size: 9.5).monospacedDigit())
                .foregroundStyle(Palette.text3)
        }
    }

    private var startTime: Double {
        let span = activity.step * Double(activity.bucketCount)
        if activity.start > 0 { return activity.start }
        if activity.end > 0 { return activity.end - span }
        return Date().timeIntervalSince1970 - span
    }

    private var domain: ClosedRange<Date> {
        let start = startTime
        let end = max(start + activity.step * Double(max(activity.bucketCount, 1)), activity.end)
        return Date(timeIntervalSince1970: start)...Date(timeIntervalSince1970: end)
    }

    private var yMax: Double {
        var top = 0.0
        for index in 0..<activity.bucketCount {
            let sum = activity.series.reduce(0) { $0 + ($1.values.indices.contains(index) ? $1.values[index] : 0) }
            top = max(top, sum)
        }
        return top > 0 ? top * 1.1 : 1
    }

    /// Bars stacked by hand (rectangles spanning each bucket), so each
    /// segment keeps its source colour.
    private var stackedBars: [StackedBar] {
        let start = startTime
        let step = activity.step
        var bars: [StackedBar] = []
        for index in 0..<activity.bucketCount {
            let t0 = start + Double(index) * step
            let t1 = t0 + step * 0.82
            var low = 0.0
            for series in activity.series {
                guard series.values.indices.contains(index) else { continue }
                let value = series.values[index]
                guard value > 0 else { continue }
                bars.append(StackedBar(id: bars.count,
                                       start: Date(timeIntervalSince1970: t0),
                                       end: Date(timeIntervalSince1970: t1),
                                       low: low,
                                       high: low + value,
                                       color: .hex(series.color)))
                low += value
            }
        }
        return bars
    }
}

// MARK: Daily (every token per day, stacked by source)

struct DailyCard: View {
    let daily: DailyModel
    @LocalState private var selected: String?

    var body: some View {
        SectionCard(title: nil) {
            VStack(alignment: .leading, spacing: 2) {
                Text("每日用量").font(.system(size: 15, weight: .bold)).foregroundStyle(Palette.text)
                if let day = selectedDay {
                    Text("\(day.display) · \(day.total)")
                        .font(.system(size: 11.5).monospacedDigit())
                        .foregroundStyle(Palette.text)
                } else {
                    NoteText(daily.note)
                }
            }
            DailyChart(daily: daily, selected: $selected)
                .frame(height: 160)
            SeriesLegend(items: daily.series
                .filter { series in daily.days.contains { ($0.values[series.key] ?? 0) > 0 } }
                .map { ($0.name, $0.color) })
        }
    }

    private var selectedDay: DailyDay? {
        guard let selected else { return nil }
        return daily.days.first { $0.date == selected }
    }
}

private struct DaySegment: Identifiable {
    let id: Int
    let date: String
    let low: Double
    let high: Double
    let color: Color
}

private struct DailyChart: View {
    let daily: DailyModel
    @Binding var selected: String?

    var body: some View {
        let segments = self.segments
        Chart {
            ForEach(segments) { segment in
                BarMark(x: .value("日期", segment.date),
                        yStart: .value("下", segment.low),
                        yEnd: .value("上", segment.high),
                        width: .ratio(0.62))
                    .foregroundStyle(segment.color)
                    .cornerRadius(2)
                    .opacity(selected == nil || selected == segment.date ? 1 : 0.4)
            }
        }
        .chartXScale(domain: daily.days.map(\.date))
        .chartXSelection(value: $selected)
        .chartXAxis {
            AxisMarks(values: axisDates) { value in
                AxisValueLabel {
                    if let date = value.as(String.self) {
                        Text(label(for: date))
                            .font(.system(size: 9.5).monospacedDigit())
                            .foregroundStyle(Palette.text3)
                    }
                }
            }
        }
        .chartYAxis { compactCountAxis() }
        .chartLegend(.hidden)
        .overlay {
            if segments.isEmpty {
                Text("暂无用量")
                    .font(.system(size: 11.5))
                    .foregroundStyle(Palette.text3)
            }
        }
    }

    /// Every n-th day so labels never crowd.
    private var axisDates: [String] {
        let dates = daily.days.map(\.date)
        guard dates.count > 7 else { return dates }
        let stride = Int((Double(dates.count) / 7).rounded(.up))
        return dates.enumerated()
            .filter { index, _ in (dates.count - 1 - index) % stride == 0 }
            .map(\.element)
    }

    private func label(for date: String) -> String {
        daily.days.first { $0.date == date }?.display ?? date
    }

    private var segments: [DaySegment] {
        var out: [DaySegment] = []
        for day in daily.days {
            var low = 0.0
            for series in daily.series {
                let value = day.values[series.key] ?? 0
                guard value > 0 else { continue }
                out.append(DaySegment(id: out.count, date: day.date, low: low, high: low + value, color: .hex(series.color)))
                low += value
            }
        }
        return out
    }
}

/// A leading count axis with compact labels (1.2万 / 1.2K by locale).
func compactCountAxis() -> some AxisContent {
    AxisMarks(position: .leading, values: .automatic(desiredCount: 3)) { value in
        AxisGridLine(stroke: StrokeStyle(lineWidth: 0.5, dash: [2, 3])).foregroundStyle(Color.white.opacity(0.07))
        AxisValueLabel {
            if let number = value.as(Double.self) {
                Text(number, format: .number.notation(.compactName))
                    .font(.system(size: 9.5).monospacedDigit())
                    .foregroundStyle(Palette.text3)
            }
        }
    }
}

// MARK: Legend

struct SeriesLegend: View {
    let items: [(String, String)]

    var body: some View {
        if items.count > 1 {
            FlowLayout(spacing: 12, lineSpacing: 4) {
                ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                    HStack(spacing: 5) {
                        Circle().fill(Color.hex(item.1)).frame(width: 6, height: 6)
                        Text(item.0).font(.system(size: 10.5)).foregroundStyle(Palette.text2).lineLimit(1)
                    }
                }
            }
        }
    }
}
