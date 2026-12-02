import SwiftUI

/// The overview's sources as a pile of equal cards seen in perspective,
/// leafed through with the pointer like the pages of a book.
///
/// Each later card lies on the earlier ones, all hinged on their left edge.
/// How far a card is opened follows how close the pointer is, continuously,
/// as in the Dock: the card under the pointer leans in, flat and a little
/// larger; its neighbours half turn toward it; the rest stay turned away
/// (their right side going back), smaller and darker the farther they are,
/// and packed tighter. The gaps follow the pointer as it moves, so the deck
/// breathes open around it; near is big, far is small. Every card shows its
/// left part, where its name and ring are.
///
/// The stacking never changes, so nothing jumps in front of anything; the
/// whole pose of every card comes from one animated position. Leaving the
/// deck returns to the source at work; a click opens the front card.
///
/// After the Dock's magnification (influence falling off with distance),
/// Cover Flow and Swiper's coverflow (equal cards turned in perspective),
/// and Sonner's stacked toasts (each further card a little smaller).
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var focus: Double?
    @LocalState private var lift = 0.0
    @LocalState private var grown = false

    static let height: CGFloat = 186
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.5, dampingFraction: 0.86)
    /// Following the pointer: quick, so the gaps track it as it moves.
    static let follow = Animation.interactiveSpring(response: 0.3, dampingFraction: 0.88)

    struct Metrics: Equatable {
        var width: CGFloat
        var count: Int
        /// Every card's width.
        var card: CGFloat
        /// How far a card is turned away when the pointer is far, in degrees.
        var turn: Double = 50
    }

    static func metrics(width: CGFloat, count: Int) -> Metrics? {
        guard count > 1 else { return nil }
        let metrics = Metrics(width: width, count: count, card: min(380, max(320, width * 0.38)))
        // Room for every card at its tightest, with the deck open in the middle or at an end.
        let tightest = [0, Double(count - 1) / 2].map { DeckLayout(focus: $0, metrics: metrics).gap }.min() ?? 0
        return tightest >= 40 ? metrics : nil
    }

    /// A deck for two sources or more when there is room; else the grid.
    static func fits(width: CGFloat, count: Int) -> Bool {
        metrics(width: width, count: count) != nil
    }

    /// The card in front while the pointer is elsewhere: the source at work.
    private var resting: Double { Double(DevHooks.deck.flatMap { Int($0) } ?? sources.firstIndex(where: \.working) ?? 0) }

    var body: some View {
        let metrics = Self.metrics(width: width, count: sources.count) ?? Metrics(width: width, count: sources.count, card: width)
        let current = min(focus ?? resting, Double(sources.count - 1))
        let front = Int(current.rounded())
        ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let pointed = focus != nil && index == front
                SourceCardFace(source: source, grown: grown, hovering: pointed)
                    .frame(width: metrics.card, height: Self.height, alignment: .topLeading)
                    .surfaceCard(radius: 18, tint: source.working ? color : nil,
                                 fill: pointed ? Palette.surfaceHi : Palette.surface)
                    .modifier(DeckPose(focus: current, lift: lift, index: index, metrics: metrics))
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: metrics.width, height: Self.height, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            switch phase {
            case .active(let point):
                let next = Self.focus(at: point.x, metrics: metrics)
                if focus == nil {
                    withAnimation(Self.settle) { focus = next; lift = 1 }
                } else {
                    withAnimation(Self.follow) { focus = next }
                }
            case .ended:
                withAnimation(Self.settle) { focus = nil; lift = 0 }
            }
        }
        .onTapGesture { nav.showDetail(sources[front].key) }
        .accessibilityElement(children: .contain)
        .frame(maxWidth: .infinity, alignment: .leading)
        .task { await run(metrics) }
    }

    /// Where the deck is open for a pointer at `x`: from the first card at
    /// the left to the last at the right, resting fully on each card for
    /// most of its stretch and opening the next only toward the boundary,
    /// so a card is easy to hold still on.
    static func focus(at x: CGFloat, metrics: Metrics) -> Double {
        let margin = metrics.card * 0.3
        let last = Double(metrics.count - 1)
        let raw = min(max(Double((x - margin) / (metrics.width - 2 * margin)) * last, 0), last)
        let whole = min(raw.rounded(.down), last - 1)
        let part = raw - whole
        let t = min(max((part - 0.2) / 0.6, 0), 1)
        return whole + t * t * (3 - 2 * t)
    }

    private func run(_ metrics: Metrics) async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        grown = true
        switch DevHooks.deck {
        case "cycle":
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let next = ((focus ?? resting).rounded() + 1).truncatingRemainder(dividingBy: Double(sources.count))
                withAnimation(Self.settle) { focus = next; lift = 1 }
            }
        case "sweep":
            // A pointer gliding across and back, for screenshots of the live gaps.
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = metrics.width * CGFloat(0.5 - 0.5 * cos(tick / 150 * 2 * .pi))
                withAnimation(Self.follow) { focus = Self.focus(at: x, metrics: metrics); lift = 1 }
            }
        default:
            break
        }
    }
}

/// Where every card is for a deck open at `focus` (fractional between two
/// cards): how open each card is, and where its left edge lies.
struct DeckLayout {
    /// 1 for the card in front, falling to 0 a card and a half away.
    var openness: [Double] = []
    var lefts: [CGFloat] = []
    /// The narrowest a fully turned card shows.
    var gap: CGFloat = 0

    static let reach = 1.4

    init(focus: Double, metrics: SourceDeck.Metrics) {
        let count = metrics.count
        openness = (0..<count).map { index in
            let distance = min(abs(Double(index) - focus) / Self.reach, 1)
            return 0.5 * (1 + cos(distance * .pi))
        }
        let card = metrics.card
        let last = count - 1
        // The last card shows all of itself, as turned as it is.
        let tail = card * CGFloat(DeckPose.scale(openness[last], distance: abs(Double(last) - focus))
            * cos(metrics.turn * (1 - openness[last]) * .pi / 180))
        // Each other card shows from its left edge to the next one's: all of
        // itself when open, `gap` when turned away, in between when half open.
        let opened = openness[..<last].reduce(0, +)
        let turned = Double(last) - opened
        let room = metrics.width - tail - card * CGFloat(opened)
        gap = turned > 0.05 ? min(card * 0.5, room / CGFloat(turned)) : card * 0.5
        var x: CGFloat = 0
        var lefts: [CGFloat] = []
        for index in 0..<count {
            lefts.append(x)
            x += gap + (card - gap) * CGFloat(openness[index])
        }
        // A short deck (few sources) sits centred.
        let used = (lefts.last ?? 0) + tail
        let inset = max(0, (metrics.width - used) / 2)
        self.lefts = lefts.map { $0 + inset }
    }
}

/// One card's pose for a deck open at `focus`. Animated, so the gaps and
/// turns move smoothly as the pointer moves.
private struct DeckPose: ViewModifier, Animatable {
    var focus: Double
    var lift: Double
    let index: Int
    let metrics: SourceDeck.Metrics

    var animatableData: AnimatablePair<Double, Double> {
        get { AnimatablePair(focus, lift) }
        set { focus = newValue.first; lift = newValue.second }
    }

    /// Near is big, far is small: a turned card a little smaller, smaller
    /// still the farther it is.
    static func scale(_ openness: Double, distance: Double) -> Double {
        max(0.76, 1 - 0.08 * (1 - openness) - 0.03 * max(distance - 1, 0))
    }

    func body(content: Content) -> some View {
        let layout = DeckLayout(focus: focus, metrics: metrics)
        let open = layout.openness[index]
        let distance = abs(Double(index) - focus)
        // The card under the pointer leans in a little.
        let scale = Self.scale(open, distance: distance) + 0.03 * open * lift
        content
            .overlay {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.black.opacity(min(0.5, 0.24 * (1 - open) + 0.05 * max(distance - 1, 0))))
            }
            .scaleEffect(scale, anchor: .leading)
            .rotation3DEffect(.degrees(metrics.turn * (1 - open)), axis: (x: 0, y: 1, z: 0),
                              anchor: .leading, perspective: 0.6)
            // Each card shades the one it lies on, to its left.
            .shadow(color: .black.opacity(0.3 + 0.2 * open), radius: 12 + 8 * open, x: -3, y: 6)
            .offset(x: layout.lefts[index])
    }
}
