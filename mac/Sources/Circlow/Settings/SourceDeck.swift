import SwiftUI

/// The overview's sources in a Cover Flow, as the album wall of iPad QQ
/// Music: square covers on a line, the one in the middle facing front and
/// larger, the others on both sides turned toward it and overlapping, each
/// a little further back and darker.
///
/// The most important source sits in the middle, the next ones alternate
/// right and left of it, so the flow is balanced at rest. Sweeping the
/// pointer across the deck leafs through it: the position follows the
/// pointer, every cover slides along the line and through the turn, and
/// the one reaching the middle turns to face front. Leaving the deck brings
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
    @LocalState private var grown = false
    /// 0 while the covers still lie behind the middle one, 1 once fanned out.
    @LocalState private var spread = 0.0
    @LocalState private var faces: [String: CGFloat] = [:]
    @LocalState private var covers: [String: CGFloat] = [:]

    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.55, dampingFraction: 0.84)
    /// Following the pointer: quick, so the covers track it as it moves.
    static let follow = Animation.interactiveSpring(response: 0.32, dampingFraction: 0.86)
    /// Between the flow and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)

    /// How far a cover beside the middle one is turned.
    static let turn: Double = 52
    /// The cover's side.
    static let cover: CGFloat = 214
    /// The narrowest deck the flow uses; narrower, the rows.
    static let narrowest: CGFloat = 520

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

    /// The line across `width`: where each slot's cover sits for a position.
    struct Flow: Equatable {
        var count: Int
        var width: CGFloat
        /// From the middle to the centre of the first cover beside it.
        var first: CGFloat
        /// Between the covers further out.
        var step: CGFloat

        init(width: CGFloat, count: Int) {
            self.count = count
            self.width = width
            let side = SourceDeck.cover
            first = side * 0.68
            // At rest the outermost cover's far edge stays inside the deck;
            // swept to one end, the covers further out pile at the edge.
            let perSide = CGFloat((count - 1 + 1) / 2)
            let room = width / 2 - first - side * 0.36
            step = max(18, min(side * 0.46, room / max(perSide - 1, 1)))
        }

        var middle: CGFloat { width / 2 }

        /// Which slot the pointer at `x` brings to the middle, fractional
        /// between two: the deck's width shared out evenly among the covers.
        func focus(at x: CGFloat) -> Double {
            guard count > 1 else { return 0 }
            let share = Double(min(max(x / max(width, 1), 0), 1))
            return min(max(share * Double(count) - 0.5, 0), Double(count - 1))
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
        let height = max(covers.values.max() ?? Self.cover, Self.cover)
        return ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let slot = Double(slots[index] ?? 0)
                SourceCover(source: source, grown: grown, front: index == front)
                    .frame(width: Self.cover)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { covers[source.key] = $0 }
                    .frame(width: Self.cover, height: height, alignment: .top)
                    .background { CoverBackground(color: color, front: index == front) }
                    .modifier(CoverPose(offset: slot - current, spread: spread, flow: layout, color: color,
                                        working: source.working, height: height))
                    .zIndex(-abs(slot - current))
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: width, height: height + 24, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            guard DevHooks.deck == nil else { return }      // screenshots: the pointer is ignored
            switch phase {
            case .active(let point):
                withAnimation(focus == nil ? Self.settle : Self.follow) { focus = layout.focus(at: point.x) }
            case .ended:
                withAnimation(Self.settle) { focus = nil }
            }
        }
        .onTapGesture { nav.showDetail(sources[front].key) }
        .accessibilityElement(children: .contain)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run(layout, resting: resting) }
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
            // A pointer gliding across the deck and back, for screenshots of the live poses.
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = layout.width * CGFloat(0.5 - 0.5 * cos(tick / 150 * 2 * .pi))
                withAnimation(Self.follow) { focus = layout.focus(at: x) }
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

/// A source as an album cover: its colour washed over the card, the ring in
/// the middle, its name and windows under it.
private struct SourceCover: View {
    let source: SourceQuota
    let grown: Bool
    let front: Bool

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        VStack(spacing: 10) {
            HStack(spacing: 6) {
                Circle().fill(color).frame(width: 7, height: 7)
                Text(source.name)
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                Spacer(minLength: 0)
                if source.working {
                    Circle().fill(color).frame(width: 5, height: 5)
                        .shadow(color: color, radius: 3)
                }
            }
            if !source.rows.isEmpty {
                QuotaRing(columns: source.ringColumns, grown: grown, size: 86)
                    .padding(.vertical, 2)
            }
            if !source.note.isEmpty {
                Text(source.note)
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(source.warn ? Palette.warning : (source.working ? color : Palette.text2))
                    .lineLimit(1)
            }
            VStack(spacing: 5) {
                ForEach(source.rows.prefix(4)) { row in
                    RowReading(row: row, color: Color.hex(source.shade(row.id), Palette.text),
                               compact: true, grown: grown)
                }
            }
        }
        .padding(14)
    }
}

/// A cover's card: the source's colour washed from the top, like an album's art.
private struct CoverBackground: View {
    let color: Color
    let front: Bool

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Palette.surface)
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(LinearGradient(colors: [color.opacity(0.34), color.opacity(0.08), .clear],
                                     startPoint: .top, endPoint: .bottom))
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.white.opacity(front ? 0.12 : 0.06), lineWidth: 0.5)
        }
    }
}

/// One cover's pose on the line: `offset` slots from the middle (fractional
/// while the flow moves), `spread` of the way fanned out. Animated, so the
/// covers slide and turn continuously as the position follows the pointer.
private struct CoverPose: ViewModifier, Animatable {
    var offset: Double
    var spread: Double
    let flow: SourceDeck.Flow
    let color: Color
    let working: Bool
    let height: CGFloat

    var animatableData: AnimatablePair<Double, Double> {
        get { AnimatablePair(offset, spread) }
        set { offset = newValue.first; spread = newValue.second }
    }

    func body(content: Content) -> some View {
        let side: Double = offset < 0 ? -1 : 1
        let near = min(abs(offset), 1)                      // 0 in the middle, 1 once beside it
        let far = max(abs(offset) - 1, 0)                   // covers further out
        let edge = Double(flow.middle - SourceDeck.cover * 0.36)
        let reach = min(near * Double(flow.first) + far * Double(flow.step), edge) * spread
        let centre = Double(flow.middle) + side * reach
        // Facing the middle: the outer edge comes forward, the inner one goes back.
        let angle = -side * SourceDeck.turn * near * spread
        let scale = 1 - 0.14 * near - 0.025 * min(far, 4)
        content
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .fill(Color.black.opacity(min(0.55, 0.22 * near + 0.09 * far)))
            }
            .shadow(color: .black.opacity(0.45), radius: 14, x: 0, y: 8)
            .rotation3DEffect(.degrees(angle), axis: (x: 0, y: 1, z: 0), anchor: .center, perspective: 0.55)
            .scaleEffect(scale)
            .offset(x: CGFloat(centre) - SourceDeck.cover / 2, y: 10)
            // Behind the middle cover until fanned out; gone well past the edges.
            .opacity(abs(offset) > 6.5 ? 0 : (abs(offset) < 0.5 ? 1 : spread))
    }
}
