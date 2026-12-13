import SwiftUI

/// The overview's sources in a Cover Flow, as the album wall of iPad QQ
/// Music: square covers on a line, the one in the middle facing front and
/// larger, the others on both sides turned toward it and overlapping, each
/// a little further back and darker.
///
/// The most important source sits in the middle, the next ones alternate
/// right and left of it, so the flow is balanced at rest. The flow has one
/// state per cover and never stops between two: moving the pointer a
/// stride along the deck brings the next cover in that direction to the
/// middle, the covers sliding and turning there in one spring. Leaving the deck brings
/// the most important back; a click opens the cover in front. On appear the
/// covers fan out from behind the middle one.
///
/// When the deck has no room for the flow, the sources lie in rows of long
/// cards instead.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var focus: Double?
    /// Where the pointer was when the flow last moved (or the pointer came in).
    @LocalState private var anchor: CGFloat?
    /// Returning to rest after the pointer left, unless it comes back first.
    @LocalState private var leaving: Task<Void, Never>?
    @LocalState private var grown = false
    /// 0 while the covers still lie behind the middle one, 1 once fanned out.
    @LocalState private var spread = 0.0
    @LocalState private var faces: [String: CGFloat] = [:]
    @LocalState private var covers: [String: CGFloat] = [:]

    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.55, dampingFraction: 0.84)
    /// From one cover to the next.
    static let follow = Animation.spring(response: 0.46, dampingFraction: 0.92)
    /// Between the flow and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)

    /// The narrowest deck the flow uses; narrower, the rows.
    static let narrowest: CGFloat = 520
    /// How large the covers beside the middle one are (they sit further back).
    static let sideScale: CGFloat = 0.84
    /// How much of a cover's height its reflection shows.
    static let reflection: CGFloat = 0.16

    /// Whether the sources lie in rows rather than a flow.
    static func stacks(width: CGFloat, count: Int) -> Bool {
        count > 1 && width < narrowest
    }

    /// The order on the line: the most important in the middle, the next
    /// alternating right and left of it. `order[slot]` is the source's index.
    static func order(_ count: Int) -> [Int] {
        var line: [Int] = []
        for index in 0..<count {
            if index % 2 == 1 { line.append(index) } else { line.insert(index, at: 0) }
        }
        return line
    }

    /// The line across `width`, after iCarousel's CoverFlow: the middle cover
    /// facing front, the others turned on either side, laid so that at rest
    /// the covers on each side reach the deck's edge, slightly overlapping;
    /// the more covers per side, the further they turn.
    struct Flow: Equatable {
        var count: Int
        var width: CGFloat
        /// The cover's width.
        var card: CGFloat
        /// From the middle to the centre of the first cover beside it.
        var first: CGFloat
        /// Between the covers further out.
        var step: CGFloat
        /// How far the covers beside the middle one turn, in degrees.
        var turn: Double
        /// Where a cover's centre stops at the edge.
        var edge: CGFloat

        init(width: CGFloat, count: Int) {
            self.count = count
            self.width = width
            card = min(290, max(230, width * 0.35))
            let half = width / 2 - 24                         // perspective grows the outer edges past this
            let perSide = CGFloat(max(count / 2, 1))          // covers on the fuller side at rest
            let tuck = card * 0.10                            // the first slides this far under the middle one
            // The width each side cover shows, so that they fill the side.
            let shown = (half - card / 2 + tuck) / (1 + 0.92 * (perSide - 1))
            let scaled = card * SourceDeck.sideScale
            let cosine = min(max(shown / scaled, cos(72 * .pi / 180)), cos(40 * .pi / 180))
            turn = acos(Double(cosine)) * 180 / .pi
            let seen = scaled * cosine
            first = card / 2 - tuck + seen / 2
            edge = half - seen / 2
            step = perSide > 1 ? (edge - first) / (perSide - 1) : seen * 0.92
        }

        var middle: CGFloat { width / 2 }

        /// How far the pointer moves to bring the next cover to the middle:
        /// from the middle to either edge holds as many strides as covers
        /// lie on the fuller side, at most 130 points.
        var stride: CGFloat {
            let perSide = CGFloat(max(count / 2, 1))
            return min(130, max(70, (width / 2 - 30) / perSide))
        }
    }

    /// The rows: as many columns of at least 300 points as fit, in tray order.
    struct Rows: Equatable {
        var columns: Int
        var card: CGFloat
        var height: CGFloat
        var count: Int

        init(width: CGFloat, count: Int, height: CGFloat) {
            self.count = count
            self.height = height
            columns = max(1, min(count, Int((width + SourceDeck.spacing) / (300 + SourceDeck.spacing))))
            card = (width - SourceDeck.spacing * CGFloat(columns - 1)) / CGFloat(columns)
        }

        var total: CGFloat {
            let rows = (count + columns - 1) / columns
            return CGFloat(rows) * height + CGFloat(max(rows - 1, 0)) * SourceDeck.spacing
        }

        func origin(_ slot: Int) -> CGPoint {
            CGPoint(x: CGFloat(slot % columns) * (card + SourceDeck.spacing),
                    y: CGFloat(slot / columns) * (height + SourceDeck.spacing))
        }

        func slot(at point: CGPoint) -> Int? {
            guard point.x >= 0, point.y >= 0 else { return nil }
            let column = Int(point.x / (card + SourceDeck.spacing))
            let row = Int(point.y / (height + SourceDeck.spacing))
            let slot = row * columns + column
            guard column < columns, slot < count else { return nil }
            let origin = origin(slot)
            return point.x - origin.x <= card && point.y - origin.y <= height ? slot : nil
        }
    }

    var body: some View {
        let stacked = Self.stacks(width: width, count: sources.count)
        if stacked { rows } else { flow }
    }

    // MARK: The flow

    private var flow: some View {
        let line = Self.order(sources.count)
        let slots = Dictionary(uniqueKeysWithValues: line.enumerated().map { ($1, $0) })
        let layout = Flow(width: width, count: sources.count)
        // Rest on the most important; DevHooks.deck names a source for screenshots.
        let restIndex = DevHooks.deck.flatMap { Int($0) }.map { min(max($0, 0), sources.count - 1) } ?? 0
        let resting = Double(slots[restIndex] ?? 0)
        let current = min(max(focus ?? resting, 0), Double(max(sources.count - 1, 0)))
        let front = line[Int(current.rounded())]
        let height = max(covers.values.max() ?? 140, 110)
        let reflection = (height * Self.reflection).rounded()
        let frontColor = Color.hex(sources[front].color, Palette.text)
        return ZStack(alignment: .topLeading) {
            // A pool of the front source's colour on the floor under it.
            Ellipse()
                .fill(RadialGradient(colors: [frontColor.opacity(0.42), frontColor.opacity(0.10), .clear],
                                     center: .center, startRadius: 0, endRadius: layout.card * 0.75))
                .frame(width: layout.card * 1.7, height: 70)
                .blur(radius: 18)
                .offset(x: layout.middle - layout.card * 0.85, y: 8 + height - 46)
                .opacity(spread)
                .animation(.smooth(duration: 0.5), value: front)
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let slot = Double(slots[index] ?? 0)
                VStack(spacing: 1) {
                    SourceCover(source: source, grown: grown)
                        .frame(width: layout.card)
                        .fixedSize(horizontal: false, vertical: true)
                        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { covers[source.key] = $0 }
                        .frame(width: layout.card, height: height, alignment: .top)
                        .background { CoverBackground(color: color, front: index == front) }
                        .modifier(CoverSheen(offset: slot - current, spread: spread))
                    // The reflection on the floor: the cover upside down, fading out.
                    SourceCover(source: source, grown: grown)
                        .frame(width: layout.card, height: height, alignment: .top)
                        .background { CoverBackground(color: color, front: false) }
                        .scaleEffect(x: 1, y: -1)
                        .frame(width: layout.card, height: reflection, alignment: .top)
                        .clipped()
                        .mask(LinearGradient(colors: [.white.opacity(0.28), .clear], startPoint: .top, endPoint: .bottom))
                }
                .modifier(CoverPose(offset: slot - current, spread: spread, flow: layout, height: height))
                .zIndex(-abs(slot - current))
                .allowsHitTesting(false)
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: width, height: 8 + height + reflection, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            guard DevHooks.deck == nil else { return }      // screenshots: the pointer is ignored
            switch phase {
            case .active(let point):
                leaving?.cancel()
                leaving = nil
                track(point.x, layout: layout, resting: resting)
            case .ended:
                // Brushing past the deck's top or bottom edge mid-sweep
                // keeps the cover; only staying away returns to rest.
                anchor = nil
                leaving?.cancel()
                leaving = Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 700_000_000)
                    guard !Task.isCancelled else { return }
                    withAnimation(Self.settle) { focus = nil }
                }
            }
        }
        .onTapGesture { nav.showDetail(sources[front].key) }
        .accessibilityElement(children: .contain)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run(layout, resting: resting) }
    }

    /// The pointer at `x`: once it has moved a stride from where the flow
    /// last moved, the next cover that way comes to the middle. At either
    /// end the anchor follows the pointer, so turning back moves at once.
    private func track(_ x: CGFloat, layout: Flow, resting: Double) {
        guard let start = anchor else { anchor = x; return }
        let moved = x - start
        guard abs(moved) >= layout.stride else { return }
        // From the cover in front now (the state, not a value captured earlier).
        let current = (focus ?? resting).rounded()
        let target = min(max(current + (moved > 0 ? 1 : -1), 0), Double(sources.count - 1))
        anchor = x
        guard target != current else { return }
        withAnimation(Self.follow) { focus = target }
    }

    private func run(_ layout: Flow, resting: Double) async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        grown = true
        withAnimation(.spring(response: 0.95, dampingFraction: 0.78)) { spread = 1 }
        switch DevHooks.deck {
        case "cycle":
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let next = ((focus ?? resting).rounded() + 1).truncatingRemainder(dividingBy: Double(sources.count))
                withAnimation(Self.settle) { focus = next }
            }
        case "sweep":
            // A pointer gliding from the middle to either end and back, for
            // screenshots of the steps.
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = layout.width * CGFloat(0.5 + 0.5 * sin(tick / 150 * 2 * .pi))
                track(x, layout: layout, resting: resting)
            }
        default:
            break
        }
    }

    // MARK: The rows

    private var rows: some View {
        let height = max(faces.values.max() ?? 110, 60)
        let layout = Rows(width: width, count: sources.count, height: height)
        let pointed = focus.map { Int($0) }
        return ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                SourceCardFace(source: source, grown: true, hovering: pointed == index)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { faces[source.key] = $0 }
                    .frame(width: layout.card, height: height, alignment: .topLeading)
                    .surfaceCard(radius: 18, tint: source.working ? color : nil,
                                 fill: pointed == index ? Palette.surfaceHi : Palette.surface)
                    .offset(x: layout.origin(index).x, y: layout.origin(index).y)
                    .allowsHitTesting(false)
            }
        }
        .frame(width: width, height: layout.total, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            switch phase {
            case .active(let point):
                let next = layout.slot(at: point).map(Double.init)
                withAnimation(.snappy(duration: 0.18)) { focus = next }
            case .ended:
                withAnimation(.snappy(duration: 0.18)) { focus = nil }
            }
        }
        .onTapGesture {
            guard let index = pointed else { return }
            nav.showDetail(sources[index].key)
        }
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
    }
}

/// A source as a cover: its name on top, the ring on the left, its windows
/// beside it.
private struct SourceCover: View {
    let source: SourceQuota
    let grown: Bool

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Circle().fill(color).frame(width: 7, height: 7)
                    .shadow(color: source.working ? color : .clear, radius: 4)
                Text(source.name)
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                Spacer(minLength: 4)
                if !source.note.isEmpty {
                    Text(source.note)
                        .font(.system(size: 10, weight: .medium))
                        .foregroundStyle(source.warn ? Palette.warning : (source.working ? color : Palette.text2))
                        .lineLimit(1)
                }
            }
            HStack(alignment: .center, spacing: 14) {
                if !source.rows.isEmpty {
                    QuotaRing(columns: source.ringColumns, grown: grown, size: 70)
                }
                VStack(spacing: 5) {
                    ForEach(source.rows.prefix(4)) { row in
                        RowReading(row: row, color: Color.hex(source.shade(row.id), Palette.text),
                                   compact: true, grown: grown)
                    }
                }
                .frame(maxWidth: .infinity)
            }
        }
        .padding(14)
    }
}

/// A cover's card: the source's colour washed from the top left, like an
/// album's art, and a faint rim.
private struct CoverBackground: View {
    let color: Color
    let front: Bool

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Palette.surface)
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(LinearGradient(colors: [color.opacity(0.38), color.opacity(0.10), .clear],
                                     startPoint: .topLeading, endPoint: .bottomTrailing))
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(LinearGradient(colors: [.white.opacity(front ? 0.22 : 0.10), .white.opacity(0.03)],
                                             startPoint: .top, endPoint: .bottom), lineWidth: 0.6)
        }
    }
}

/// The light on a cover: a gloss across it that slides as it turns, and
/// the shade of a cover turned away.
private struct CoverSheen: ViewModifier, Animatable {
    var offset: Double
    var spread: Double

    var animatableData: AnimatablePair<Double, Double> {
        get { AnimatablePair(offset, spread) }
        set { offset = newValue.first; spread = newValue.second }
    }

    func body(content: Content) -> some View {
        let near = CoverPose.ease(min(abs(offset), 1)) * spread
        let far = max(abs(offset) - 1, 0)
        // The gloss's band moves across the face with the turn.
        let band = 0.5 - 0.5 * max(min(offset, 1), -1)
        content
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(LinearGradient(stops: [
                        .init(color: .clear, location: max(band - 0.35, 0)),
                        .init(color: .white.opacity(0.07 + 0.08 * near), location: band),
                        .init(color: .clear, location: min(band + 0.35, 1)),
                    ], startPoint: .topLeading, endPoint: .bottomTrailing))
                    .blendMode(.plusLighter)
            }
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color.black.opacity(min(0.6, 0.26 * near + 0.08 * far)))
            }
    }
}

/// One cover's pose on the line, `offset` slots from the middle (fractional
/// while the flow moves) and `spread` of the way fanned out: as iCarousel's
/// CoverFlow, the cover beside the middle one turned and set back, the
/// ones further out at the same turn, a step further along. Animated, so
/// the covers slide and turn continuously as the position follows the pointer.
private struct CoverPose: ViewModifier, Animatable {
    var offset: Double
    var spread: Double
    let flow: SourceDeck.Flow
    let height: CGFloat

    var animatableData: AnimatablePair<Double, Double> {
        get { AnimatablePair(offset, spread) }
        set { offset = newValue.first; spread = newValue.second }
    }

    /// The turn, eased in and out as a cover passes the middle.
    static func ease(_ t: Double) -> Double { t * t * (3 - 2 * t) }

    func body(content: Content) -> some View {
        let side: Double = offset < 0 ? -1 : 1
        let near = min(abs(offset), 1)                      // 0 in the middle, 1 once beside it
        let far = max(abs(offset) - 1, 0)                   // covers further out
        let turned = Self.ease(near)
        let reach = min(near * Double(flow.first) + far * Double(flow.step), Double(flow.edge)) * spread
        let centre = Double(flow.middle) + side * reach
        // Facing the middle: the outer edge forward, the inner one back.
        let angle = -side * flow.turn * turned * spread
        let scale = 1 - (1 - SourceDeck.sideScale) * near * spread
        content
            .rotation3DEffect(.degrees(angle), axis: (x: 0, y: 1, z: 0),
                              anchor: UnitPoint(x: 0.5, y: 0.35), perspective: 0.62)
            .scaleEffect(scale, anchor: UnitPoint(x: 0.5, y: 0.35))
            .shadow(color: .black.opacity(0.5), radius: 16, x: 0, y: 10)
            .offset(x: CGFloat(centre) - flow.card / 2, y: 8)
            // Behind the middle cover until fanned out; gone well past the ends.
            .opacity(abs(offset) > 6.5 ? 0 : (abs(offset) < 0.5 ? 1 : spread))
    }
}
