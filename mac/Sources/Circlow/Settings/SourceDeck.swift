import SwiftUI

/// The overview's sources as a horizontal deck, flipped through with the
/// pointer.
///
/// The cards keep their order, their place (each starts one strip further
/// right) and their stacking (a card lies over the ones after it), so
/// nothing ever jumps in front of anything else. One card is open at full
/// width; the cards before it fold to spines on the left, the cards after
/// it wait underneath, each showing its right edge and receding a little.
/// Pointing at a spine or an edge opens that card: only widths change, so
/// moving back and forth flips the deck smoothly. Leaving the deck returns
/// to the source at work; a click opens the open card's detail.
///
/// After Sonner's stacked toasts (gap × index, a 0.05-per-card scale for
/// depth, expand on hover), laid sideways, and the rule to keep cards in
/// their order and only move them apart instead of re-stacking them.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    @LocalState private var hovered: Int?
    @LocalState private var grown = false

    static let height: CGFloat = 186
    /// Space between two spines.
    static let gap: CGFloat = 8
    static let motion = Animation.spring(response: 0.42, dampingFraction: 0.86)

    struct Metrics: Equatable {
        /// The open card's width.
        var open: CGFloat
        /// How far each card starts after the one before it (a spine's or an edge's width).
        var strip: CGFloat
    }

    static func metrics(width: CGFloat, count: Int) -> Metrics? {
        guard count > 1 else { return nil }
        let others = CGFloat(count - 1)
        let open = min(560, max(380, width - others * 132))
        let strip = min(160, ((width - open) / others).rounded(.down))
        guard strip >= 76 else { return nil }
        return Metrics(open: open, strip: strip)
    }

    /// A deck for two sources or more when there is room; else the grid.
    static func fits(width: CGFloat, count: Int) -> Bool {
        metrics(width: width, count: count) != nil
    }

    /// The card open while the pointer is elsewhere: the source at work.
    private var resting: Int { DevHooks.deck.flatMap { Int($0) } ?? sources.firstIndex(where: \.working) ?? 0 }

    var body: some View {
        let metrics = Self.metrics(width: width, count: sources.count) ?? Metrics(open: width, strip: 0)
        let focus = min(hovered ?? resting, sources.count - 1)
        ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                DeckCard(source: source, place: place(index, focus), metrics: metrics, grown: grown,
                         pointed: hovered == index)
                    .offset(x: CGFloat(index) * metrics.strip)
                    .zIndex(Double(sources.count - index))
            }
        }
        .frame(width: CGFloat(sources.count - 1) * metrics.strip + metrics.open, height: Self.height,
               alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            switch phase {
            case .active(let point):
                let next = index(at: point.x, focus: focus, metrics: metrics)
                if next != hovered { withAnimation(Self.motion) { hovered = next } }
            case .ended:
                withAnimation(Self.motion) { hovered = nil }
            }
        }
        .onTapGesture { nav.showDetail(sources[focus].key) }
        .accessibilityElement(children: .contain)
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            try? await Task.sleep(nanoseconds: 120_000_000)
            grown = true
            while DevHooks.deck == "cycle", !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                withAnimation(Self.motion) { hovered = ((hovered ?? resting) + 1) % sources.count }
            }
        }
    }

    private func place(_ index: Int, _ focus: Int) -> DeckCard.Place {
        index < focus ? .spine : index == focus ? .open : .under(index - focus)
    }

    /// The card whose visible part is under `x`: a spine left of the open
    /// card, the open card, or an edge to its right.
    private func index(at x: CGFloat, focus: Int, metrics: Metrics) -> Int {
        let start = CGFloat(focus) * metrics.strip
        if x < start { return max(0, min(focus - 1, Int(x / metrics.strip))) }
        if x < start + metrics.open { return focus }
        return min(sources.count - 1, focus + 1 + Int((x - start - metrics.open) / metrics.strip))
    }
}

/// One card of the deck: its full face while open, else its spine (on the
/// left as a folded spine, on the right as the edge of a card underneath).
private struct DeckCard: View {
    enum Place: Equatable {
        case spine
        case open
        case under(Int)
    }

    let source: SourceQuota
    let place: Place
    let metrics: SourceDeck.Metrics
    let grown: Bool
    let pointed: Bool
    @Namespace private var ring

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        let open = place == .open
        let spineWidth = metrics.strip - SourceDeck.gap
        // Everything hangs from the card's left edge, so nothing inside jumps
        // when the card changes place; a card underneath shows its spine at
        // its right edge.
        let edge = depth > 0 ? metrics.open - spineWidth : 0
        ZStack(alignment: .topLeading) {
            // What is leaving goes at once; what comes, a moment later: never
            // both at half strength. A face coming out from underneath slides
            // in from the edge with its ring, so the ring never crosses its text.
            SourceCardFace(source: source, grown: grown, hovering: pointed && open, ringSlot: ring, ringActive: open)
                .frame(width: metrics.open, height: SourceDeck.height, alignment: .topLeading)
                .offset(x: edge)
                .opacity(open ? 1 : 0)
                .animation(open ? .easeOut(duration: 0.22).delay(0.06) : .easeOut(duration: 0.1), value: open)
            DeckSpine(source: source, width: spineWidth, ringSlot: ring, ringActive: !open)
                .offset(x: edge)
                .opacity(open ? 0 : 1)
                .animation(open ? .easeOut(duration: 0.08) : .easeOut(duration: 0.2).delay(0.1), value: open)
            // One ring, gliding between the spine and the face.
            if !source.rows.isEmpty {
                QuotaRing(columns: source.ringColumns, grown: grown, size: open ? 82 : DeckSpine.ringSize(spineWidth))
                    .matchedGeometryEffect(id: "ring", in: ring, isSource: false)
            }
        }
        .frame(width: place == .spine ? spineWidth : metrics.open, height: SourceDeck.height, alignment: .topLeading)
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .surfaceCard(radius: 18, tint: open && source.working ? color : nil,
                     fill: open && pointed ? Palette.surfaceHi : Palette.surface)
        .overlay {
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(Color.black.opacity(dim))
                .allowsHitTesting(false)
        }
        .scaleEffect(scale, anchor: place == .spine ? .leading : .trailing)
        // A card casts its shadow on the one underneath, to its right.
        .shadow(color: .black.opacity(place == .spine ? 0 : 0.5), radius: 14, x: 8, y: 0)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
    }

    private var depth: Int {
        if case .under(let depth) = place { return depth }
        return 0
    }

    /// Cards underneath recede a little more each (Sonner's depth).
    private var scale: CGFloat {
        switch place {
        case .open: 1
        case .spine: 0.985
        case .under(let depth): 1 - 0.035 * CGFloat(min(depth, 4))
        }
    }

    private var dim: Double {
        switch place {
        case .open: 0
        case .spine: 0.16
        case .under(let depth): min(0.4, 0.12 + 0.08 * Double(depth))
        }
    }
}

/// A closed card's spine: the source's name, its ring with the next reset,
/// and that window's share left.
private struct DeckSpine: View {
    let source: SourceQuota
    let width: CGFloat
    let ringSlot: Namespace.ID
    let ringActive: Bool

    static func ringSize(_ width: CGFloat) -> CGFloat { min(82, width - 26) }

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        let columns = source.ringColumns
        VStack(spacing: 12) {
            HStack(spacing: 6) {
                if source.working {
                    LiveDot(color: color, size: 6)
                } else {
                    Circle().fill(color).frame(width: 7, height: 7)
                }
                if width >= 96 {
                    Text(source.name)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)
                }
            }
            .frame(height: 18)
            if !columns.isEmpty {
                Color.clear
                    .frame(width: Self.ringSize(width), height: Self.ringSize(width))
                    .matchedGeometryEffect(id: "ring", in: ringSlot, isSource: ringActive)
                if let focus = QuotaRing.focus(columns, now: Date().timeIntervalSince1970) {
                    Text("\(focus.label) \(focus.value)")
                        .font(.system(size: 11.5).monospacedDigit())
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                }
            }
        }
        .padding(.top, 18)
        .padding(.horizontal, 8)
        .frame(width: width, height: SourceDeck.height, alignment: .top)
    }
}
