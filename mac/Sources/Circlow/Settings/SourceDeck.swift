import SwiftUI

/// The overview's sources in a Cover Flow, as the album wall of iPad QQ
/// Music: covers on a line, the one in the middle facing front, the others
/// on both sides turned toward it like books on a shelf, near enough the
/// same size, perspective making their outer edges taller.
///
/// - The most important source sits in the middle, the next ones alternate
///   right and left of it, so the wall is balanced at rest.
/// - Pointing at a cover brings it to the middle. Where each cover lies is
///   taken from the wall at rest, so the cover under the pointer stays the
///   one shown however the wall has moved; leaving brings the most
///   important back (after a moment, so brushing an edge keeps the cover).
/// - A move closes the wall: the middle cover turns away with the rest and
///   the gap around it shuts while the wall slides, then the gap opens and
///   the new cover turns to face front.
/// - On appear the middle cover settles in from larger and tilted, and the
///   others slide in from both edges.
/// - The page behind takes a faint wash of the middle cover's colour.
///
/// When the deck has no room for the flow, the sources lie in rows of long
/// cards instead.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var focus: Double?
    /// Where the pointer was when the flow last moved (or the pointer came in).
    /// 1 with the gap open around a cover facing front, 0 while the wall moves.
    @LocalState private var open = 1.0
    /// The way the wall last moved (+1: covers came from the right).
    @LocalState private var motion = 1.0
    /// Opening the wall again once it stops.
    @LocalState private var opening: Task<Void, Never>?
    /// Returning to rest after the pointer left, unless it comes back first.
    @LocalState private var leaving: Task<Void, Never>?
    @LocalState private var grown = false
    /// 0 while the side covers are still off the edges, 1 once in place.
    @LocalState private var spread = 0.0
    @LocalState private var faces: [String: CGFloat] = [:]
    @LocalState private var covers: [String: CGFloat] = [:]

    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.55, dampingFraction: 0.84)
    /// From one cover to the next.
    static let follow = Animation.spring(response: 0.42, dampingFraction: 0.9)
    /// Between the flow and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)

    /// The narrowest deck the flow uses; narrower, the rows.
    static let narrowest: CGFloat = 520
    /// How large the covers beside the middle one are (a touch further back).
    static let sideScale: CGFloat = 0.95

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
        /// The width a turned cover shows.
        var seen: CGFloat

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
            seen = scaled * cosine
            first = card / 2 - tuck + seen / 2
            edge = half - seen / 2
            step = perSide > 1 ? (edge - first) / (perSide - 1) : seen * 0.92
        }

        var middle: CGFloat { width / 2 }

        /// How far from the middle a cover `offset` slots away sits, with the
        /// gap around the middle `open` of the way open.
        func reach(_ offset: Double, open: Double) -> CGFloat {
            let near = min(abs(offset), 1), far = max(abs(offset) - 1, 0)
            let gap = Double(first) * open + Double(seen) * 0.95 * (1 - open)
            return CGFloat(min(near * gap + far * Double(step), Double(edge)))
        }

        /// The slot under the pointer at `x` on the wall at rest on `resting`:
        /// the middle cover's face, or the strip a side cover shows beyond
        /// the one before it (the outermost reaching the deck's edge).
        func slot(at x: CGFloat, resting: Int) -> Int {
            let dx = x - middle
            let side = dx < 0 ? -1 : 1
            var edge = card / 2
            var slot = resting
            guard abs(dx) > edge else { return resting }
            while true {
                let next = slot + side
                guard next >= 0, next < count else { return slot }
                slot = next
                edge = reach(Double(slot - resting), open: 1) + seen / 2
                if abs(dx) <= edge { return slot }
            }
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
        let frontColor = Color.hex(sources[front].color, Palette.text)
        return ZStack(alignment: .topLeading) {
            // A faint wash of the middle cover's colour behind the wall.
            Ellipse()
                .fill(RadialGradient(colors: [frontColor.opacity(0.22), frontColor.opacity(0.06), .clear],
                                     center: .center, startRadius: 0, endRadius: width * 0.42))
                .frame(width: width * 0.9, height: height * 1.1)
                .blur(radius: 26)
                .offset(x: width * 0.05, y: 8)
                .opacity(spread)
                .animation(.smooth(duration: 0.6), value: front)
                .allowsHitTesting(false)
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let slot = Double(slots[index] ?? 0)
                SourceCover(source: source, grown: grown)
                    .frame(width: layout.card)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { covers[source.key] = $0 }
                    .frame(width: layout.card, height: height, alignment: .top)
                    .background { CoverBackground(color: color, front: index == front) }
                    .modifier(CoverSheen(offset: slot - current, open: open, spread: spread))
                    .modifier(CoverPose(offset: slot - current, open: open, spread: spread,
                                        motion: motion, flow: layout))
                    .zIndex(-abs(slot - current))
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: width, height: height + 22, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            guard DevHooks.deck == nil else { return }      // screenshots: the pointer is ignored
            switch phase {
            case .active(let point):
                leaving?.cancel()
                leaving = nil
                select(Double(layout.slot(at: point.x, resting: Int(resting))), resting: resting)
            case .ended:
                // Brushing past the deck's top or bottom edge keeps the
                // cover; only staying away returns to rest.
                leaving?.cancel()
                leaving = Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 700_000_000)
                    guard !Task.isCancelled else { return }
                    select(nil, resting: resting)
                }
            }
        }
        .onTapGesture { nav.showDetail(sources[front].key) }
        .accessibilityElement(children: .contain)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run(layout, resting: resting) }
    }

    /// Bring `slot` (nil: the resting one) to the middle: the wall closes
    /// as it slides and opens again around the new cover once it stops.
    private func select(_ slot: Double?, resting: Double) {
        let current = focus ?? resting
        let target = slot ?? resting
        guard target != current else {
            if slot == nil { focus = nil }
            return
        }
        motion = target > current ? 1 : -1
        opening?.cancel()
        withAnimation(.easeOut(duration: 0.16)) { open = 0 }
        withAnimation(Self.follow) { focus = slot }
        opening = Task { @MainActor in
            try? await Task.sleep(nanoseconds: 230_000_000)
            guard !Task.isCancelled else { return }
            withAnimation(.spring(response: 0.5, dampingFraction: 0.78)) { open = 1 }
        }
    }

    private func run(_ layout: Flow, resting: Double) async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        grown = true
        withAnimation(.spring(response: 1.0, dampingFraction: 0.82)) { spread = 1 }
        switch DevHooks.deck {
        case "cycle":
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let next = ((focus ?? resting).rounded() + 1).truncatingRemainder(dividingBy: Double(sources.count))
                select(next, resting: resting)
            }
        case "sweep":
            // A pointer gliding from the middle to either end and back, for
            // screenshots of the steps.
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = layout.width * CGFloat(0.5 + 0.5 * sin(tick / 150 * 2 * .pi))
                select(Double(layout.slot(at: x, resting: Int(resting))), resting: resting)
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

/// The light on a cover: a gloss across it that slides as it turns, and a
/// little shade on a cover turned away.
private struct CoverSheen: ViewModifier, Animatable {
    var offset: Double
    var open: Double
    var spread: Double

    var animatableData: AnimatablePair<AnimatablePair<Double, Double>, Double> {
        get { AnimatablePair(AnimatablePair(offset, open), spread) }
        set { offset = newValue.first.first; open = newValue.first.second; spread = newValue.second }
    }

    func body(content: Content) -> some View {
        let turned = max(CoverPose.ease(min(abs(offset), 1)), 1 - open) * spread
        let far = max(abs(offset) - 1, 0)
        // The gloss's band moves across the face with the turn.
        let band = 0.5 - 0.5 * max(min(offset, 1), -1)
        content
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(LinearGradient(stops: [
                        .init(color: .clear, location: max(band - 0.35, 0)),
                        .init(color: .white.opacity(0.06 + 0.08 * turned), location: band),
                        .init(color: .clear, location: min(band + 0.35, 1)),
                    ], startPoint: .topLeading, endPoint: .bottomTrailing))
                    .blendMode(.plusLighter)
            }
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color.black.opacity(min(0.4, 0.16 * turned + 0.07 * far)))
            }
    }
}

/// One cover's pose on the wall, `offset` slots from the middle (fractional
/// while it slides), the gap around the middle `open` of the way open and
/// the wall `spread` of the way in. Animated, so the covers slide, the gap
/// shuts and opens and the turns follow continuously.
private struct CoverPose: ViewModifier, Animatable {
    var offset: Double
    var open: Double
    var spread: Double
    /// The way the wall last moved: which way the middle cover turns while it is shut.
    let motion: Double
    let flow: SourceDeck.Flow

    var animatableData: AnimatablePair<AnimatablePair<Double, Double>, Double> {
        get { AnimatablePair(AnimatablePair(offset, open), spread) }
        set { offset = newValue.first.first; open = newValue.first.second; spread = newValue.second }
    }

    /// The turn, eased in and out as a cover passes the middle.
    static func ease(_ t: Double) -> Double { t * t * (3 - 2 * t) }

    func body(content: Content) -> some View {
        let side: Double = abs(offset) < 0.001 ? motion : (offset < 0 ? -1 : 1)
        let near = min(abs(offset), 1)
        let shut = 1 - open
        // Every cover turned while the wall is shut; at rest only those beside the middle.
        let turned = max(Self.ease(near), shut)
        let settled = Double(flow.middle) + side * Double(flow.reach(offset, open: open))
        // Coming in: the side covers slide in from beyond the deck's edges.
        let outside = Double(flow.middle) + side * Double(flow.width / 2 + flow.card)
        let centre = abs(offset) < 0.5 ? settled : outside + (settled - outside) * spread
        let angle = -side * flow.turn * turned
        let scale = 1 - (1 - SourceDeck.sideScale) * turned
        // The middle cover settles in from larger and tilted.
        let arrival = abs(offset) < 0.5 ? 1 - spread : 0
        content
            .rotation3DEffect(.degrees(angle - 14 * arrival), axis: (x: 0.12 * arrival, y: 1, z: 0),
                              anchor: .center, perspective: 0.62)
            .scaleEffect(scale * (1 + 0.22 * arrival))
            .shadow(color: .black.opacity(0.5), radius: 14, x: 0, y: 8)
            .offset(x: CGFloat(centre) - flow.card / 2, y: 8)
            .opacity(abs(offset) > 6.5 ? 0 : 1)
    }
}
