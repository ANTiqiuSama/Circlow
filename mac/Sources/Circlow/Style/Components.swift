import SwiftUI

// MARK: Motion

enum Motion {
    /// Gauges filling, values settling.
    static let fill = Animation.spring(response: 0.85, dampingFraction: 0.86)
    /// Selection highlights sliding.
    static let slide = Animation.snappy(duration: 0.28, extraBounce: 0.04)
    /// Pages and sections cross-fading.
    static let page = Animation.smooth(duration: 0.3)
}

// MARK: Gauges

/// A ring filled clockwise from the top to `fraction`. It fills from empty
/// when it appears and glides to new values.
struct RingGauge: View {
    var fraction: Double
    var color: Color
    var lineWidth: CGFloat = 6
    var trackOpacity: Double = 1

    @LocalState private var shown: Double = 0

    var body: some View {
        ZStack {
            Circle()
                .stroke(Palette.track.opacity(trackOpacity), lineWidth: lineWidth)
            Circle()
                .trim(from: 0, to: shown)
                .stroke(
                    AngularGradient(colors: [color.opacity(0.72), color],
                                    center: .center,
                                    startAngle: .degrees(0),
                                    endAngle: .degrees(360 * max(shown, 0.01))),
                    style: StrokeStyle(lineWidth: lineWidth, lineCap: .round))
                .rotationEffect(.degrees(-90))
                .shadow(color: color.opacity(0.35), radius: 3)
        }
        .padding(lineWidth / 2)
        .onAppear {
            withAnimation(Motion.fill.delay(0.04)) { shown = clamped(fraction) }
        }
        .onChange(of: fraction) { _, value in
            withAnimation(Motion.fill) { shown = clamped(value) }
        }
        .accessibilityValue("\(Int((clamped(fraction) * 100).rounded()))%")
    }

    private func clamped(_ value: Double) -> Double { min(max(value, 0), 1) }
}

/// A capsule filled to `fraction` of its width (no GeometryReader, so it
/// sizes like any shape inside stacks and grids).
struct FillBarShape: Shape {
    var fraction: Double

    var animatableData: Double {
        get { fraction }
        set { fraction = newValue }
    }

    func path(in rect: CGRect) -> Path {
        let f = min(max(fraction, 0), 1)
        guard f > 0, rect.width > 0 else { return Path() }
        let width = max(rect.width * f, rect.height)
        return Path(roundedRect: CGRect(x: rect.minX, y: rect.minY, width: min(width, rect.width), height: rect.height),
                    cornerRadius: rect.height / 2)
    }
}

/// A thin track with a coloured fill that grows in when it appears.
struct MiniBar: View {
    var fraction: Double
    var color: Color
    var height: CGFloat = 5

    @LocalState private var shown: Double = 0

    var body: some View {
        ZStack {
            Capsule().fill(Palette.track)
            FillBarShape(fraction: shown)
                .fill(LinearGradient(colors: [color.opacity(0.75), color], startPoint: .leading, endPoint: .trailing))
        }
        .frame(height: height)
        .frame(maxWidth: .infinity)
        .onAppear { withAnimation(Motion.fill.delay(0.04)) { shown = fraction } }
        .onChange(of: fraction) { _, value in withAnimation(Motion.fill) { shown = value } }
        .accessibilityValue("\(Int((fraction * 100).rounded()))%")
    }
}

// MARK: Dots and chips

struct ColorDot: View {
    var color: Color
    var size: CGFloat = 8
    var filled = true

    var body: some View {
        Group {
            if filled {
                Circle().fill(color)
            } else {
                Circle().strokeBorder(color, lineWidth: 1.5)
            }
        }
        .frame(width: size, height: size)
    }
}

/// A dot with a soft halo that keeps expanding while something is live.
struct LiveDot: View {
    var color: Color
    var size: CGFloat = 7
    var pulsing = true

    @LocalState private var pulse = false

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: size, height: size)
            .background {
                if pulsing {
                    Circle()
                        .fill(color.opacity(0.5))
                        .scaleEffect(pulse ? 2.8 : 1)
                        .opacity(pulse ? 0 : 0.85)
                        .animation(.easeOut(duration: 1.7).repeatForever(autoreverses: false), value: pulse)
                }
            }
            .onAppear { pulse = pulsing }
    }
}

/// A small status capsule: a dot in the status colour and the text.
struct StatusChip: View {
    var text: String
    var color: Color
    var live = false

    var body: some View {
        HStack(spacing: 5) {
            if live {
                LiveDot(color: color, size: 6)
            } else {
                ColorDot(color: color, size: 6)
            }
            Text(text)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(Palette.text2)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .frame(height: 20)
        .background(Capsule().fill(Color.white.opacity(0.06)))
        .overlay(Capsule().strokeBorder(Color.white.opacity(0.06), lineWidth: 0.5))
        .fixedSize()
    }
}

/// A small tinted capsule label (badges).
struct TintCapsule: View {
    var text: String
    var color: Color
    var strong = false
    /// Beside a caption: no taller than its line.
    var small = false

    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .semibold))
            .lineLimit(1)
            .padding(.horizontal, small ? 6 : 7)
            .frame(height: small ? 16 : 18)
            .foregroundStyle(strong ? Color.black.opacity(0.85) : color)
            .background(Capsule().fill(strong ? color : color.opacity(0.15)))
            .fixedSize()
    }
}

// MARK: Segmented choice

/// A segmented control: a graphite capsule track and a lighter pill that
/// slides to the chosen option. Used instead of the system control, whose
/// selection is the system accent.
struct PillPicker<Value: Hashable>: View {
    let options: [(value: Value, label: String)]
    @Binding var selection: Value
    @Namespace private var namespace
    @LocalState private var hovered: Int?

    var body: some View {
        HStack(spacing: 2) {
            ForEach(options.indices, id: \.self) { index in
                let option = options[index]
                let selected = option.value == selection
                Button {
                    withAnimation(Motion.slide) { selection = option.value }
                } label: {
                    Text(option.label)
                        .font(.system(size: 12, weight: selected ? .semibold : .medium))
                        .foregroundStyle(selected ? Palette.text : (hovered == index ? Palette.text : Palette.text2))
                        .lineLimit(1)
                        .padding(.horizontal, 11)
                        .frame(height: 24)
                        .background {
                            if selected {
                                Capsule()
                                    .fill(Color.white.opacity(0.13))
                                    .overlay(Capsule().strokeBorder(Color.white.opacity(0.08), lineWidth: 0.5))
                                    .matchedGeometryEffect(id: "pill", in: namespace)
                            }
                        }
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .onHover { inside in
                    if inside { hovered = index } else if hovered == index { hovered = nil }
                }
            }
        }
        .padding(2)
        .background(Capsule().fill(Color.white.opacity(0.045)))
        .overlay(Capsule().strokeBorder(Palette.hairline, lineWidth: 0.5))
        .fixedSize()
    }
}

// MARK: Layout

/// Lays children out left to right, wrapping to new lines.
struct FlowLayout: Layout {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var lineHeight: CGFloat = 0
        var widest: CGFloat = 0
        for view in subviews {
            let size = fittedSize(view, maxWidth: maxWidth)
            if x > 0, x + size.width > maxWidth {
                y += lineHeight + lineSpacing
                x = 0
                lineHeight = 0
            }
            x += size.width + spacing
            lineHeight = max(lineHeight, size.height)
            widest = max(widest, x - spacing)
        }
        let width = proposal.width.map { min($0, widest) } ?? widest
        return CGSize(width: width, height: subviews.isEmpty ? 0 : y + lineHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var lineHeight: CGFloat = 0
        for view in subviews {
            let size = fittedSize(view, maxWidth: bounds.width)
            if x > bounds.minX, x + size.width > bounds.maxX {
                y += lineHeight + lineSpacing
                x = bounds.minX
                lineHeight = 0
            }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            lineHeight = max(lineHeight, size.height)
        }
    }

    private func fittedSize(_ view: LayoutSubview, maxWidth: CGFloat) -> CGSize {
        let ideal = view.sizeThatFits(.unspecified)
        guard ideal.width > maxWidth, maxWidth.isFinite else { return ideal }
        return view.sizeThatFits(ProposedViewSize(width: maxWidth, height: nil))
    }
}

/// Grid columns that fill the width: as many as fit at `minimum` each, but
/// never more than there are items (so a row never ends in empty slots).
enum FillColumns {
    static func make(width: CGFloat, minimum: CGFloat, items: Int, spacing: CGFloat = 12) -> [GridItem] {
        let fit = max(1, Int((width + spacing) / (minimum + spacing)))
        let count = max(1, min(fit, items))
        return Array(repeating: GridItem(.flexible(), spacing: spacing, alignment: .top), count: count)
    }
}

// MARK: Settings building blocks

/// A titled card used on every settings page.
struct SectionCard<Content: View, Accessory: View>: View {
    var title: String?
    var subtitle: String?
    var tint: Color?
    @ViewBuilder var accessory: Accessory
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if title != nil || subtitle != nil {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 3) {
                        if let title {
                            Text(title)
                                .font(.system(size: 15, weight: .bold))
                                .foregroundStyle(Palette.text)
                        }
                        if let subtitle, !subtitle.isEmpty {
                            Text(subtitle)
                                .font(.system(size: 11.5))
                                .foregroundStyle(Palette.text3)
                        }
                    }
                    .layoutPriority(1)
                    Spacer(minLength: 8)
                    accessory
                }
            }
            content
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .surfaceCard(radius: 18, tint: tint)
    }
}

extension SectionCard where Accessory == EmptyView {
    init(title: String? = nil, subtitle: String? = nil, tint: Color? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.subtitle = subtitle
        self.tint = tint
        self.accessory = EmptyView()
        self.content = content()
    }
}

/// A small heading above a group (panel sections, overview sections).
struct SectionLabel: View {
    var text: String
    var trailing: String = ""

    init(_ text: String, trailing: String = "") {
        self.text = text
        self.trailing = trailing
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(text)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(Palette.text3)
            if !trailing.isEmpty {
                Text(trailing)
                    .font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(Palette.text3)
            }
            Spacer(minLength: 0)
        }
    }
}

/// The large title at the top of a settings page.
struct PageTitle: View {
    var text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(.system(size: 26, weight: .bold))
            .tracking(-0.3)
            .foregroundStyle(Palette.text)
    }
}

/// Secondary text that is hidden when empty.
struct NoteText: View {
    var text: String
    var color: Color = Palette.text3
    var font: Font = .system(size: 11.5)

    init(_ text: String, color: Color = Palette.text3, font: Font = .system(size: 11.5)) {
        self.text = text
        self.color = color
        self.font = font
    }

    var body: some View {
        if !text.isEmpty {
            Text(text)
                .font(font)
                .foregroundStyle(color)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// A thin divider.
struct Hairline: View {
    var body: some View {
        Rectangle().fill(Palette.hairline).frame(height: 0.5)
    }
}

/// A placeholder while a section has not arrived: three soft bars that
/// shimmer instead of a spinner.
struct LoadingView: View {
    var minHeight: CGFloat = 120
    @LocalState private var bright = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(0..<3, id: \.self) { index in
                RoundedRectangle(cornerRadius: 6, style: .continuous)
                    .fill(Color.white.opacity(bright ? 0.07 : 0.035))
                    .frame(height: index == 0 ? 18 : 12)
                    .frame(maxWidth: index == 2 ? 180 : .infinity, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, minHeight: minHeight, alignment: .topLeading)
        .animation(.easeInOut(duration: 0.9).repeatForever(autoreverses: true), value: bright)
        .onAppear { bright = true }
    }
}

// MARK: Fields

/// A text field without the system focus ring: a graphite well with a faint
/// edge.
struct FieldWell: ViewModifier {
    func body(content: Content) -> some View {
        content
            .textFieldStyle(.plain)
            .font(.system(size: 13))
            .foregroundStyle(Palette.text)
            .focusEffectDisabled()
            .padding(.horizontal, 10)
            .frame(height: 28)
            .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Color.white.opacity(0.05)))
            .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous)
                .strokeBorder(Color.white.opacity(0.09), lineWidth: 0.5))
    }
}

extension View {
    func fieldWell() -> some View { modifier(FieldWell()) }
}

/// The source's initial on a softly tinted rounded square.
struct SourceMark: View {
    var color: Color
    var letter: String
    var size: CGFloat = 30

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: size * 0.3, style: .continuous)
        Text(letter.first.map { String($0).uppercased() } ?? "·")
            .font(.system(size: size * 0.46, weight: .bold, design: .rounded))
            .foregroundStyle(color)
            .frame(width: size, height: size)
            .background(shape.fill(LinearGradient(colors: [color.opacity(0.24), color.opacity(0.10)],
                                                  startPoint: .top, endPoint: .bottom)))
            .overlay(shape.strokeBorder(color.opacity(0.28), lineWidth: 0.5))
    }
}

// MARK: Switch

/// A switch drawn here: mint when on, graphite when off, the knob gliding
/// across on a spring. (The system switch follows the accent colour.)
struct CirclowSwitchStyle: ToggleStyle {
    func makeBody(configuration: Configuration) -> some View {
        CirclowSwitch(configuration: configuration)
    }
}

private struct CirclowSwitch: View {
    let configuration: ToggleStyleConfiguration
    @Environment(\.isEnabled) private var isEnabled
    @LocalState private var hovering = false

    var body: some View {
        let on = configuration.isOn
        Capsule()
            .fill(on ? Palette.positive : Color.white.opacity(hovering ? 0.16 : 0.12))
            .overlay(Capsule().strokeBorder(Color.white.opacity(on ? 0 : 0.08), lineWidth: 0.5))
            .frame(width: 34, height: 20)
            .overlay(alignment: on ? .trailing : .leading) {
                Circle()
                    .fill(Color.white)
                    .shadow(color: .black.opacity(0.3), radius: 1.5, y: 1)
                    .frame(width: 16, height: 16)
                    .padding(2)
            }
            .opacity(isEnabled ? 1 : 0.4)
            .contentShape(Capsule())
            .onTapGesture {
                guard isEnabled else { return }
                withAnimation(.spring(response: 0.3, dampingFraction: 0.75)) { configuration.isOn.toggle() }
            }
            .onHover { hovering = $0 }
            .animation(.spring(response: 0.3, dampingFraction: 0.75), value: on)
            .accessibilityElement()
            .accessibilityAddTraits(.isButton)
            .accessibilityValue(on ? "开" : "关")
    }
}
