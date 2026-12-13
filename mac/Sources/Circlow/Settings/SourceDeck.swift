import SwiftUI

/// The overview's sources in a Cover Flow (as iPad QQ Music's album wall):
/// the most important card faces front in the middle, the others turn
/// toward it on either side, the first beside it half seen and the rest as
/// coloured spines, each a little smaller and darker.
///
/// Sweeping the pointer across the deck leafs through it: every card slides
/// through the turn as the position follows the pointer, and the one
/// reaching the middle turns to face front. Which card lies where never
/// changes; every card's pose comes from one animated position. Leaving the
/// deck returns to the front card; a click opens the card in front. On
/// appear the front card settles in and the others fan out from behind it.
///
/// The cards are only as tall as their faces need. When the deck has no
/// room, the cards slide flat into rows.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var focus: Double?
    @LocalState private var grown = false
    /// 0 while the cards still lie behind the front one, 1 once fanned out.
    @LocalState private var spread = 0.0
    @LocalState private var faces: [String: CGFloat] = [:]

    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.5, dampingFraction: 0.86)
    /// Following the pointer: quick, so the cards track it as it moves.
    static let follow = Animation.interactiveSpring(response: 0.3, dampingFraction: 0.88)
    /// Between the pile and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)
    /// How far a card turns once it is beside the front one.
    static let turn: Double = 58
    /// Width of each spine past the first card on a side.
    static let spine: CGFloat = 16
    /// The shortest front card the flow uses; shorter, the rows.
    static let shortest: CGFloat = 380

    /// The flow across `width`: the front card's length and where it sits.
    struct Pile: Equatable {
        var count: Int
        var width: CGFloat
        var card: CGFloat
        var fits: Bool

        init(width: CGFloat, count: Int) {
            self.count = count
            self.width = width
            card = count > 1 ? min(width * 0.58, 600) : width
            fits = count > 0 && card >= SourceDeck.shortest
        }

        /// The front card's left edge (centred).
        var left: CGFloat { (width - card) / 2 }

        /// Which card the pointer at `x` brings to the front, fractional
        /// between two: the deck's width shared out evenly among the cards.
        func focus(at x: CGFloat) -> Double {
            guard count > 1 else { return 0 }
            let share = Double(min(max(x / max(width, 1), 0), 1))
            return min(max(share * Double(count) - 0.5, 0), Double(count - 1))
        }
    }

    /// Whether the sources lie in rows rather than a pile.
    static func stacks(width: CGFloat, count: Int) -> Bool {
        !Pile(width: width, count: count).fits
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

    /// The card that shows while the pointer is elsewhere: the first, the most important.
    private var resting: Double { DevHooks.deck.flatMap { Double($0) } ?? 0 }

    var body: some View {
        let pile = Pile(width: width, count: sources.count)
        let stacked = !pile.fits
        // As tall as the tallest face, nothing left blank under it.
        let height = max(faces.values.max() ?? 110, 60)
        let rows = Rows(width: width, count: sources.count, height: height)
        let current = min(max(focus ?? resting, 0), Double(sources.count - 1))
        let front = Int(current.rounded())
        ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let pointed = focus != nil && index == front
                SourceCardFace(source: source, grown: grown, hovering: pointed)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { faces[source.key] = $0 }
                    .modifier(PilePose(focus: current, rows: stacked ? 1 : 0, spread: spread, index: index, pile: pile,
                                       height: height, slot: rows.origin(index), slotWidth: rows.card,
                                       color: color, tint: source.working ? color : nil,
                                       fill: pointed ? Palette.surfaceHi : Palette.surface))
                    .zIndex(stacked ? -Double(index) : -abs(Double(index) - current))
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: width, height: stacked ? rows.total : height, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            guard DevHooks.deck == nil else { return }      // screenshots: the pointer is ignored
            switch phase {
            case .active(let point):
                if stacked {
                    let next = rows.slot(at: point).map(Double.init)
                    withAnimation(.snappy(duration: 0.18)) { focus = next }
                } else {
                    withAnimation(focus == nil ? Self.settle : Self.follow) { focus = pile.focus(at: point.x) }
                }
            case .ended:
                withAnimation(Self.settle) { focus = nil }
            }
        }
        .onTapGesture {
            guard !stacked || focus != nil else { return }
            nav.showDetail(sources[front].key)
        }
        .animation(Self.restack, value: stacked)
        .accessibilityElement(children: .contain)
        // As wide as the page offers, never holding it wider: the pile is
        // laid out for the width it is given and follows the window down.
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run(pile) }
    }

    private func run(_ pile: Pile) async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        grown = true
        withAnimation(.spring(response: 0.9, dampingFraction: 0.8)) { spread = 1 }
        switch DevHooks.deck {
        case "cycle":
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let next = ((focus ?? resting).rounded() + 1).truncatingRemainder(dividingBy: Double(sources.count))
                withAnimation(Self.settle) { focus = next }
            }
        case "sweep":
            // A pointer gliding along the strips and back, for screenshots of the live poses.
            let start: CGFloat = 0, span = pile.width
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = start + span * CGFloat(0.5 - 0.5 * cos(tick / 150 * 2 * .pi))
                withAnimation(Self.follow) { focus = pile.focus(at: x) }
            }
        default:
            break
        }
    }
}

/// One card's pose in a Cover Flow showing card `focus` (fractional between
/// two), `rows` of the way from the flow to its slot in the rows, the flow
/// `spread` of the way fanned out. Animated, so the cards slide through the
/// turn as the pointer moves, fan out on appear, and flatten into rows (and
/// back) as the window narrows (and widens).
private struct PilePose: ViewModifier, Animatable {
    var focus: Double
    var rows: Double
    var spread: Double
    let index: Int
    let pile: SourceDeck.Pile
    let height: CGFloat
    let slot: CGPoint
    let slotWidth: CGFloat
    let color: Color
    let tint: Color?
    let fill: Color

    var animatableData: AnimatablePair<AnimatablePair<Double, Double>, Double> {
        get { AnimatablePair(AnimatablePair(focus, rows), spread) }
        set { focus = newValue.first.first; rows = newValue.first.second; spread = newValue.second }
    }

    func body(content: Content) -> some View {
        let flow = 1 - rows
        let offset = Double(index) - focus                  // in cards, negative to the left
        let side: Double = offset < 0 ? -1 : 1
        let near = min(abs(offset), 1)                      // 0 in front, 1 once beside it
        let far = max(abs(offset) - 1, 0)                   // spines past the first
        let x = Double(pile.left) + side * (near * Double(pile.card) * 0.60 + far * Double(SourceDeck.spine)) * spread
        let angle = side * SourceDeck.turn * near * spread * flow
        let scale = 1 - (0.12 * near + 0.03 * min(far, 3)) * flow
        content
            // A turned card shows its face dimmed; past the first, only its colour.
            .opacity(1 - 0.85 * min(far, 1) * flow)
            .frame(width: pile.card * flow + slotWidth * rows, height: height, alignment: .topLeading)
            .surfaceCard(radius: 18, tint: tint, fill: fill)
            .overlay {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.black.opacity(flow * min(0.6, 0.34 * near + 0.08 * far)))
            }
            // The spine's colour, on the edge turned away.
            .overlay(alignment: side < 0 ? .leading : .trailing) {
                Capsule()
                    .fill(color.opacity(0.9))
                    .frame(width: 3, height: height * 0.46)
                    .padding(.horizontal, 9)
                    .opacity(flow * min(near * 1.4, 1))
            }
            .rotation3DEffect(.degrees(angle), axis: (x: 0, y: 1, z: 0), anchor: .center, perspective: 0.38)
            .scaleEffect(scale)
            .shadow(color: .black.opacity(0.4 * flow), radius: 12, x: 0, y: 6)
            // Hidden while it still lies behind the front card, and far past the edges.
            .opacity(abs(offset) < 0.5 ? 1 : (abs(offset) > 5.5 ? 0 : 1 - (1 - spread) * flow))
            .offset(x: CGFloat(x) * flow + slot.x * rows, y: slot.y * rows)
    }
}
