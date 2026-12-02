import SwiftUI

/// The overview's sources as a fanned pile of equal cards seen in
/// perspective, leafed through with the pointer like the pages of a book;
/// laid out in rows when the pile has no room.
///
/// The most important source (first in the tray order) lies in the middle
/// and is open; the next ones go left, right, left, right, each less
/// important than the one before. Every card is hinged on its left edge and
/// turns its right side back, all the same way, and every card lies on the
/// one left of it: a turned card shows a strip from its left edge (its ring
/// and the start of its readings), the card at the right end all of itself.
///
/// The cards keep their size (`card` wide, as tall as the tallest face);
/// the width only changes how close they lie. The strips keep their
/// proportions: the ones next to the middle `ratio` of the ones at the ends,
/// those between in step. As the window narrows the strips shrink alike,
/// each no further than its ring; once even that has no room, the cards
/// slide flat into rows. Two sources, or one, lie side by side.
///
/// The card under the pointer opens, flat and a little larger, and the
/// middle card turns like the others. Which card lies on which never
/// changes, so nothing jumps in front of anything; every card's pose comes
/// from one animated position. Leaving the deck returns to the middle card;
/// a click opens the card in front.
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
    @LocalState private var faces: [String: CGFloat] = [:]

    /// Every card's width.
    static let card: CGFloat = 320
    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.5, dampingFraction: 0.86)
    /// Following the pointer: quick, so the cards track it as it moves.
    static let follow = Animation.interactiveSpring(response: 0.3, dampingFraction: 0.88)
    /// Between the fan and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)

    struct Metrics: Equatable {
        var width: CGFloat
        var count: Int
        var card: CGFloat = SourceDeck.card
        /// How far a card is turned away when the pointer is not on it, in degrees.
        var turn: Double = 35
        /// SwiftUI's perspective for the turn.
        var perspective: Double = 0.6
        /// Where the most important card lies.
        var middle: Int { count / 2 }
    }

    /// The strips next to the middle to the strips at the ends.
    static let ratio: CGFloat = 0.7
    /// The least a turned card shows, in points from its hinge: its ring.
    static let ring: CGFloat = 18 + 82 + 10

    /// The fan for `count` cards across `width`, and whether it has room:
    /// every turned card showing at least its ring, at rest and with a card
    /// at either end open. Else the rows.
    static func fan(width: CGFloat, count: Int) -> (metrics: Metrics, fits: Bool) {
        let metrics = Metrics(width: width, count: count)
        guard count > 2 else { return (metrics, false) }
        let room = [Double(metrics.middle), 0, Double(count - 1)].allSatisfy { focus in
            DeckLayout(focus: focus, lift: focus == Double(metrics.middle) ? 0 : 1, metrics: metrics).fits
        }
        return (metrics, room)
    }

    /// Whether the sources lie in rows rather than a fan.
    static func stacks(width: CGFloat, count: Int) -> Bool {
        !fan(width: width, count: count).fits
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

    /// In priority order from the middle out: first in the middle, then
    /// left, right, left, right (with an even count the middle is right of centre).
    static func centreOut<T>(_ items: [T]) -> [T] {
        guard let first = items.first else { return [] }
        let rest = Array(items.dropFirst())
        let left = rest.enumerated().filter { $0.offset % 2 == 0 }.map(\.element)
        let right = rest.enumerated().filter { $0.offset % 2 == 1 }.map(\.element)
        return left.reversed() + [first] + right
    }

    /// The card in front while the pointer is elsewhere: the middle one, the most important.
    private var resting: Double { Double(DevHooks.deck.flatMap { Int($0) } ?? sources.count / 2) }

    var body: some View {
        let cards = Self.centreOut(sources)
        // Each card's place in the rows: its priority.
        let slots = cards.map { card in sources.firstIndex { $0.key == card.key } ?? 0 }
        let (metrics, fits) = Self.fan(width: width, count: cards.count)
        // As tall as the tallest face, nothing left blank under it.
        let height = max(faces.values.max() ?? 150, 120)
        let rows = Rows(width: width, count: cards.count, height: height)
        let stacked = !fits
        let current = min(focus ?? resting, Double(cards.count - 1))
        let front = Int(current.rounded())
        ZStack(alignment: .topLeading) {
            ForEach(Array(cards.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let pointed = focus != nil && index == front
                SourceCardFace(source: source, grown: grown, hovering: pointed)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { faces[source.key] = $0 }
                    .modifier(DeckPose(focus: current, lift: lift, rows: stacked ? 1 : 0, index: index,
                                       metrics: metrics, height: height, slot: rows.origin(slots[index]),
                                       slotWidth: rows.card, tint: source.working ? color : nil,
                                       fill: pointed ? Palette.surfaceHi : Palette.surface))
                    .zIndex(Double(index))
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
                let next: Double? = stacked
                    ? rows.slot(at: point).flatMap { slot in slots.firstIndex(of: slot) }.map(Double.init)
                    : Self.focus(at: point.x, metrics: metrics)
                guard let next else {
                    if focus != nil { withAnimation(Self.settle) { focus = nil; lift = 0 } }
                    return
                }
                if stacked {
                    withAnimation(.snappy(duration: 0.18)) { focus = next }
                } else if focus == nil {
                    withAnimation(Self.settle) { focus = next; lift = 1 }
                } else {
                    withAnimation(Self.follow) { focus = next }
                }
            case .ended:
                withAnimation(Self.settle) { focus = nil; lift = 0 }
            }
        }
        .onTapGesture {
            guard !stacked || focus != nil else { return }
            nav.showDetail(cards[front].key)
        }
        .animation(Self.restack, value: stacked)
        .accessibilityElement(children: .contain)
        // As wide as the page offers, never holding it wider: the deck is
        // laid out for the width it is given and follows the window down.
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run(metrics) }
    }

    /// Which card the pointer at `x` opens, read against the deck at rest
    /// (so a card opening under the pointer does not move the target): the
    /// card whose part shows there, easing to the next only near the edge
    /// between them, so a card is easy to hold still on. Nil off the cards.
    static func focus(at x: CGFloat, metrics: Metrics) -> Double? {
        let rest = DeckLayout(focus: Double(metrics.middle), lift: 0, metrics: metrics)
        guard metrics.count > 1, let start = rest.starts.first,
              let end = rest.starts.last.map({ $0 + (rest.widths.last ?? 0) }),
              x >= start - 12, x <= end + 12 else { return nil }
        var focus = 0.0
        for index in 1..<metrics.count {
            let edge = rest.starts[index]
            let half = 0.4 * min(rest.widths[index - 1], rest.widths[index])
            let t = Double(min(max((x - edge + half) / (2 * half), 0), 1))
            focus += t * t * (3 - 2 * t)
        }
        return focus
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
            // A pointer gliding across the cards and back, for screenshots of the live poses.
            let rest = DeckLayout(focus: Double(metrics.middle), lift: 0, metrics: metrics)
            let start = rest.starts.first ?? 0, span = rest.used
            var tick = 0.0
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 33_000_000)
                tick += 1
                let x = start + span * CGFloat(0.5 - 0.5 * cos(tick / 150 * 2 * .pi))
                withAnimation(Self.follow) { focus = Self.focus(at: x, metrics: metrics) ?? focus; lift = 1 }
            }
        default:
            break
        }
    }
}

/// Where every card is for a deck open at `focus` (fractional between two
/// cards): how open each card is, how large, and the stretch of the deck
/// it shows (from `starts` over `widths`).
struct DeckLayout {
    /// 1 for the card in front, falling to 0 a card away.
    var openness: [Double] = []
    var scales: [Double] = []
    var starts: [CGFloat] = []
    var widths: [CGFloat] = []
    /// Whether every turned card shows at least its ring.
    var fits = true
    /// The width of the whole deck.
    var used: CGFloat = 0

    static let reach = 1.0

    static func openness(at distance: Double) -> Double {
        0.5 * (1 + cos(min(distance / reach, 1) * .pi))
    }

    static func scale(at distance: Double, open: Double, lift: Double) -> Double {
        DeckPose.scale(open, distance: distance) + 0.03 * open * lift
    }

    /// The screen width of the first `length` points from a card's hinge,
    /// for a card `distance` from the one in front, turned in perspective.
    static func shown(_ length: CGFloat, at distance: Double, open: Double, lift: Double, metrics: SourceDeck.Metrics) -> CGFloat {
        let scaled = Double(length) * scale(at: distance, open: open, lift: lift)
        let angle = metrics.turn * (1 - open) * .pi / 180
        return CGFloat(scaled * cos(angle) / (1 + metrics.perspective * scaled * sin(angle) / Double(metrics.card)))
    }

    /// The strip each card shows, by its distance from the middle: `ratio`
    /// next to the middle (and for the middle itself), 1 at the ends.
    static func weights(_ metrics: SourceDeck.Metrics) -> [CGFloat] {
        let distances = (0..<metrics.count).map { max(abs($0 - metrics.middle), 1) }
        let farthest = distances.dropLast().max() ?? 1
        return distances.map { distance in
            farthest <= 1 ? 1 : SourceDeck.ratio + (1 - SourceDeck.ratio) * CGFloat(distance - 1) / CGFloat(farthest - 1)
        }
    }

    init(focus: Double, lift: Double, metrics: SourceDeck.Metrics) {
        let count = metrics.count
        let distances = (0..<count).map { abs(Double($0) - focus) }
        for distance in distances {
            let open = Self.openness(at: distance)
            openness.append(open)
            scales.append(Self.scale(at: distance, open: open, lift: lift))
        }
        // Each card lies on the one left of it, which shows a strip (all of
        // itself when open); the last shows all of itself. The strips are
        // their weights times `share`, found so the deck reaches both edges,
        // between the ring and the whole card.
        let openness = openness
        let whole = (0..<count).map { Self.shown(metrics.card, at: distances[$0], open: openness[$0], lift: lift, metrics: metrics) }
        let least = (0..<count).map { Self.shown(SourceDeck.ring, at: distances[$0], open: openness[$0], lift: lift, metrics: metrics) }
        let weights = Self.weights(metrics)
        func widths(_ share: CGFloat) -> [CGFloat] {
            (0..<count).map { index in
                guard index < count - 1 else { return whole[index] }
                let strip = min(max(share * weights[index], least[index]), whole[index])
                return strip + (whole[index] - strip) * CGFloat(openness[index])
            }
        }
        func total(_ share: CGFloat) -> CGFloat { widths(share).reduce(0, +) }
        var low: CGFloat = 0, high = metrics.card / SourceDeck.ratio
        fits = total(low) <= metrics.width + 0.5
        if total(high) <= metrics.width {
            low = high
        } else if fits {
            for _ in 0..<24 {
                let mid = (low + high) / 2
                if total(mid) > metrics.width { high = mid } else { low = mid }
            }
        }
        self.widths = widths(low)
        used = self.widths.reduce(0, +)
        // Edge to edge; centred only if even that leaves room.
        var x = max(0, (metrics.width - used) / 2)
        for width in self.widths {
            starts.append(x)
            x += width
        }
    }
}

/// One card's pose for a deck open at `focus`, `rows` of the way from the
/// fan to its slot in the rows. Animated, so the cards turn and slide
/// smoothly as the pointer moves, and flatten into rows (and back) as the
/// window narrows (and widens).
private struct DeckPose: ViewModifier, Animatable {
    var focus: Double
    var lift: Double
    var rows: Double
    let index: Int
    let metrics: SourceDeck.Metrics
    let height: CGFloat
    let slot: CGPoint
    let slotWidth: CGFloat
    let tint: Color?
    let fill: Color

    var animatableData: AnimatablePair<AnimatablePair<Double, Double>, Double> {
        get { AnimatablePair(AnimatablePair(focus, lift), rows) }
        set { focus = newValue.first.first; lift = newValue.first.second; rows = newValue.second }
    }

    /// Near is big, far is small: a turned card a little smaller, smaller
    /// still the farther it is.
    static func scale(_ openness: Double, distance: Double) -> Double {
        max(0.76, 1 - 0.08 * (1 - openness) - 0.03 * max(distance - 1, 0))
    }

    func body(content: Content) -> some View {
        let layout = DeckLayout(focus: focus, lift: lift, metrics: metrics)
        let open = layout.openness[index]
        let distance = abs(Double(index) - focus)
        let fan = 1 - rows
        content
            .frame(width: metrics.card * fan + slotWidth * rows, height: height, alignment: .topLeading)
            .surfaceCard(radius: 18, tint: tint, fill: fill)
            .overlay {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.black.opacity(fan * min(0.5, 0.24 * (1 - open) + 0.05 * max(distance - 1, 0))))
            }
            // Hinged on the left edge, the right side turned back.
            .scaleEffect(1 + (layout.scales[index] - 1) * fan, anchor: .leading)
            .rotation3DEffect(.degrees(metrics.turn * (1 - open) * fan), axis: (x: 0, y: 1, z: 0),
                              anchor: .leading, perspective: metrics.perspective)
            // Each card shades the one it lies on, to its left.
            .shadow(color: .black.opacity((0.3 + 0.2 * open) * fan), radius: 12 + 8 * open, x: -3, y: 6)
            .offset(x: layout.starts[index] * fan + slot.x * rows, y: slot.y * rows)
    }
}
