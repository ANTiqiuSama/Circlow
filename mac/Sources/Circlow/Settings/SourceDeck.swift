import SwiftUI

/// The overview's sources as a pile of long cards: the most important in
/// front at the left, the others behind it in priority order, each a little
/// smaller and darker, stacked toward the lower right with a strip of each
/// showing past the one in front.
///
/// Pointing along the strips leafs through the pile: the cards in front of
/// the one pointed at fade out until it shows, growing to full size as it
/// comes up; moving back to the left fades them in again. Which card lies on
/// which never changes; every card's pose comes from one animated position.
/// Leaving the pile returns to the front card; a click opens the card that
/// shows.
///
/// The cards are as long as the pile leaves room for and only as tall as
/// their faces need. When even that has no room, the cards slide flat into
/// rows.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var focus: Double?
    @LocalState private var grown = DevHooks.snapshotDir != nil      // a snapshot shows the bars filled
    @LocalState private var faces: [String: CGFloat] = [:]

    static let spacing: CGFloat = 14
    /// Back to rest, or a step of the screenshot cycle.
    static let settle = Animation.spring(response: 0.5, dampingFraction: 0.86)
    /// Following the pointer: quick, so the cards track it as it moves.
    static let follow = Animation.interactiveSpring(response: 0.3, dampingFraction: 0.88)
    /// Between the pile and the rows.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)
    /// Each card behind is this much smaller than the one in front of it.
    static let recede = 0.86
    /// The shortest card the pile uses; shorter, the rows.
    static let shortest: CGFloat = 380

    /// The pile across `width`: every card's length, the strip each card
    /// behind shows, and whether there is room for it.
    struct Pile: Equatable {
        var count: Int
        var strip: CGFloat
        var card: CGFloat
        var fits: Bool

        init(width: CGFloat, count: Int) {
            self.count = count
            strip = count > 1 ? min(max((width * 0.04).rounded(), 26), 44) : 0
            card = max(width - strip * CGFloat(count - 1), 1)
            fits = count > 0 && card >= SourceDeck.shortest
        }

        /// Which card the pointer at `x` brings up, fractional between two:
        /// the card whose strip it is on, easing to the next across the
        /// edge between them (so each strip has a stretch where its card
        /// shows whole); the front card left of the strips.
        func focus(at x: CGFloat) -> Double {
            guard count > 1 else { return 0 }
            let ease = strip * 0.6
            var focus = 0.0
            for index in 1..<count {
                let edge = card + strip * CGFloat(index - 1)
                let t = Double(min(max((x - edge + ease / 2) / ease, 0), 1))
                focus += t * t * (3 - 2 * t)
            }
            return focus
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
                    .modifier(PilePose(focus: current, rows: stacked ? 1 : 0, index: index, pile: pile,
                                       height: height, slot: rows.origin(index), slotWidth: rows.card,
                                       color: color, tint: source.working ? color : nil,
                                       fill: pointed ? Palette.surfaceHi : Palette.surface))
                    .zIndex(-Double(index))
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
        .onTapGesture { point in
            // Compute the target at the tap. A queued hover can still name
            // the previous source after a rapid move or a layout change.
            let slot = stacked ? rows.slot(at: point) : Int(pile.focus(at: point.x).rounded())
            guard let slot, sources.indices.contains(slot) else { return }
            nav.showDetail(sources[slot].key)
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
        switch DevHooks.deck {
        case "cycle":
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                let next = ((focus ?? resting).rounded() + 1).truncatingRemainder(dividingBy: Double(sources.count))
                withAnimation(Self.settle) { focus = next }
            }
        case "sweep":
            // A pointer gliding along the strips and back, for screenshots of the live poses.
            let start = pile.card - pile.strip, span = pile.strip * CGFloat(pile.count)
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

/// One card's pose in a pile showing card `focus` (fractional between two),
/// `rows` of the way from the pile to its slot in the rows. Animated, so the
/// cards fade and grow smoothly as the pointer moves, and flatten into rows
/// (and back) as the window narrows (and widens).
private struct PilePose: ViewModifier, Animatable {
    var focus: Double
    var rows: Double
    let index: Int
    let pile: SourceDeck.Pile
    let height: CGFloat
    let slot: CGPoint
    let slotWidth: CGFloat
    let color: Color
    let tint: Color?
    let fill: Color

    var animatableData: AnimatablePair<Double, Double> {
        get { AnimatablePair(focus, rows) }
        set { focus = newValue.first; rows = newValue.second }
    }

    func body(content: Content) -> some View {
        let pileShare = 1 - rows
        // How far behind the card that shows this card lies, and how far it
        // has faded out in front of it.
        let depth = max(Double(index) - focus, 0)
        let faded = min(max(focus - Double(index), 0), 1)
        let scale = pow(SourceDeck.recede, depth)
        content
            // A card behind shows only its colour; its face comes in as it comes up.
            .opacity(1 - 0.92 * min(depth, 1) * pileShare)
            .frame(width: pile.card * pileShare + slotWidth * rows, height: height, alignment: .topLeading)
            .surfaceCard(radius: 18, tint: tint, fill: fill)
            .overlay {
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .fill(Color.black.opacity(pileShare * min(0.5, 0.14 * depth)))
            }
            // A card behind shows its colour on the strip past the one in front.
            .overlay(alignment: .trailing) {
                Capsule()
                    .fill(color.opacity(0.85))
                    .frame(width: 3, height: height * 0.42)
                    .padding(.trailing, 8)
                    .opacity(pileShare * min(depth, 1))
            }
            // Smaller toward the lower right, the right edge on its strip.
            .scaleEffect(1 + (scale - 1) * pileShare, anchor: UnitPoint(x: 1, y: 0.8))
            .shadow(color: .black.opacity(0.35 * pileShare), radius: 10, x: 4, y: 4)
            .opacity(1 - faded * pileShare)
            .offset(x: pile.strip * CGFloat(index) * pileShare + slot.x * rows, y: slot.y * rows)
    }
}
