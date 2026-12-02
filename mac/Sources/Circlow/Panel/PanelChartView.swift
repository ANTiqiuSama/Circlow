import Charts
import SwiftUI

/// The panel's middle block, like LumaCenter's chart well: remaining % over
/// time (a line per window, the leading one over a soft gradient, the pace
/// forecast dashed, a rule at "now"), with the small figures that used to
/// sit in their own rows (TPS, today's tokens and cost) on its top line.
struct PanelChartView: View {
    let chart: PanelChart?
    /// Small figures on the top line, left to right.
    let stats: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let chart, chart.hasData {
                    Text("剩余")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(Palette.text3)
                }
                Spacer(minLength: 6)
                ForEach(Array(stats.enumerated()), id: \.offset) { index, stat in
                    if index > 0 {
                        Text("·").foregroundStyle(Palette.text3)
                    }
                    Text(stat)
                        .foregroundStyle(Palette.text2)
                        .contentTransition(.numericText())
                }
                .font(.system(size: 11).monospacedDigit())
                .lineLimit(1)
            }
            if let chart, chart.hasData {
                plot(chart)
                    .frame(height: 78)
            }
        }
        .padding(EdgeInsets(top: 8, leading: 12, bottom: 6, trailing: 12))
        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private func legend(_ chart: PanelChart) -> some View {
        HStack(spacing: 8) {
            ForEach(chart.series.prefix(3)) { series in
                HStack(spacing: 3) {
                    Circle()
                        .fill(Color.hex(series.color).opacity(series.idle ? 0.5 : 1))
                        .frame(width: 5, height: 5)
                    Text(series.label)
                        .font(.system(size: 10))
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                }
            }
        }
        .lineLimit(1)
    }

    private func plot(_ chart: PanelChart) -> some View {
        let filled = (chart.series.first { !$0.idle && !$0.points.isEmpty } ?? chart.series.first { !$0.points.isEmpty })?.id
        return Chart {
            ForEach(chart.series) { series in
                seriesMarks(series, filled: series.id == filled)
            }
            if chart.now > 0 {
                RuleMark(x: .value("现在", Date(timeIntervalSince1970: chart.now)))
                    .foregroundStyle(Color.white.opacity(0.2))
                    .lineStyle(StrokeStyle(lineWidth: 0.8, dash: [2, 3]))
            }
        }
        .chartXScale(domain: xDomain(chart))
        .chartYScale(domain: 0...100)
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4)) { _ in
                AxisValueLabel(format: ChartFormat.hourMinute)
                    .font(.system(size: 9).monospacedDigit())
                    .foregroundStyle(Palette.text3)
            }
        }
        .chartYAxis {
            AxisMarks(position: .trailing, values: [0, 50, 100]) { value in
                AxisGridLine().foregroundStyle(Color.white.opacity(0.05))
                AxisValueLabel {
                    if let v = value.as(Double.self) {
                        Text("\(Int(v))")
                            .font(.system(size: 9).monospacedDigit())
                            .foregroundStyle(Palette.text3)
                    }
                }
            }
        }
        .chartLegend(.hidden)
        .chartPlotStyle { $0.clipped() }
    }

    @ChartContentBuilder
    private func seriesMarks(_ series: ChartSeries, filled: Bool) -> some ChartContent {
        let base = Color.hex(series.color)
        let color = base.opacity(series.idle && !filled ? 0.45 : 1)
        if filled {
            ForEach(series.points) { point in
                AreaMark(x: .value("时间", point.date),
                         yStart: .value("底", 0),
                         yEnd: .value("剩余", point.value),
                         series: .value("系列", "\(series.id)-area"))
                    .foregroundStyle(LinearGradient(colors: [base.opacity(0.28), base.opacity(0)],
                                                    startPoint: .top, endPoint: .bottom))
                    .interpolationMethod(.monotone)
            }
        }
        ForEach(series.points) { point in
            LineMark(x: .value("时间", point.date),
                     y: .value("剩余", point.value),
                     series: .value("系列", "\(series.id)"))
                .foregroundStyle(color)
                .lineStyle(StrokeStyle(lineWidth: filled ? 1.8 : 1.2, lineCap: .round, lineJoin: .round))
                .interpolationMethod(.monotone)
        }
        ForEach(series.forecast) { point in
            LineMark(x: .value("时间", point.date),
                     y: .value("剩余", point.value),
                     series: .value("系列", "\(series.id)-forecast"))
                .foregroundStyle(color.opacity(0.7))
                .lineStyle(StrokeStyle(lineWidth: 1.2, lineCap: .round, dash: [3, 3]))
        }
        if let last = series.points.last {
            PointMark(x: .value("时间", last.date), y: .value("剩余", last.value))
                .foregroundStyle(color)
                .symbolSize(filled ? 20 : 10)
        }
    }

    private func xDomain(_ chart: PanelChart) -> ClosedRange<Date> {
        if chart.end > chart.start, chart.start > 0 {
            return Date(timeIntervalSince1970: chart.start)...Date(timeIntervalSince1970: chart.end)
        }
        let times = chart.series.flatMap { $0.points.map(\.time) + $0.forecast.map(\.time) }
        let low = times.min() ?? (chart.now > 0 ? chart.now - 3600 : Date().timeIntervalSince1970 - 3600)
        let high = max(times.max() ?? low + 3600, low + 60)
        return Date(timeIntervalSince1970: low)...Date(timeIntervalSince1970: high)
    }
}

enum ChartFormat {
    /// HH:mm on a 24-hour clock in every locale.
    static let hourMinute = Date.VerbatimFormatStyle(
        format: "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
        timeZone: .current, calendar: .current)
    /// MM/dd.
    static let monthDay = Date.VerbatimFormatStyle(
        format: "\(month: .twoDigits)/\(day: .twoDigits)",
        timeZone: .current, calendar: .current)
}
