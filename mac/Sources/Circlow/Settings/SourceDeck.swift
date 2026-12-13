import SwiftUI

/// The overview's sources as a shelf of covers, every one facing front and
/// readable at a glance, the most important first.
///
/// - Pointing at a cover brings it forward: a little larger, lifted, lit in
///   its colour. The covers beside it turn toward it, as in Cover Flow, step
///   back and dim a little, still readable; leaving lays them flat again.
///   A click opens the cover's detail.
/// - On appear the covers stand packed in the middle as spines, turned
///   away, and unfold outward to their places, turning to face front, the
///   middle ones first.
/// - The covers share out the width, as many to a row as fit at 136 points
///   or more (at most 230 each); further rows below, each row centred.
struct SourceDeck: View {
    let sources: [SourceQuota]
    let width: CGFloat
    @Environment(SettingsNav.self) private var nav
    /// The cover under the pointer.
    @LocalState private var pointed: Int?
    @LocalState private var grown = false
    /// 0 while the covers stand packed in the middle, 1 once in place.
    @LocalState private var unfold = 0.0
    @LocalState private var faces: [String: CGFloat] = [:]

    static let gap: CGFloat = 12
    static let narrowest: CGFloat = 136
    static let widest: CGFloat = 230
    /// Pointing and leaving.
    static let lean = Animation.spring(response: 0.42, dampingFraction: 0.82)
    /// The shelf rewrapping as the window changes.
    static let restack = Animation.spring(response: 0.55, dampingFraction: 0.84)

    /// Whether the shelf takes more than one row (the page below moves along when that changes).
    static func stacks(width: CGFloat, count: Int) -> Bool {
        Shelf(width: width, count: count, height: 0).rows > 1
    }

    /// Where each cover sits.
    struct Shelf: Equatable {
        var count: Int
        var width: CGFloat
        var height: CGFloat
        var columns: Int
        var card: CGFloat

        init(width: CGFloat, count: Int, height: CGFloat) {
            self.count = count
            self.width = width
            self.height = height
            columns = max(1, min(count, Int((width + SourceDeck.gap) / (SourceDeck.narrowest + SourceDeck.gap))))
            card = min(SourceDeck.widest, (width - SourceDeck.gap * CGFloat(columns - 1)) / CGFloat(columns))
        }

        var rows: Int { count == 0 ? 0 : (count + columns - 1) / columns }
        var total: CGFloat { CGFloat(rows) * height + CGFloat(max(rows - 1, 0)) * SourceDeck.gap }

        func row(_ index: Int) -> Int { index / columns }
        func column(_ index: Int) -> Int { index % columns }

        /// How many covers lie in `row`.
        func length(_ row: Int) -> Int { min(columns, count - row * columns) }

        func origin(_ index: Int) -> CGPoint {
            let row = row(index), length = CGFloat(length(row))
            let start = (width - (length * card + (length - 1) * SourceDeck.gap)) / 2
            return CGPoint(x: start + CGFloat(column(index)) * (card + SourceDeck.gap),
                           y: CGFloat(row) * (height + SourceDeck.gap))
        }

        /// The cover under `point`, gaps included, so the pointer moving
        /// along the row never falls between two.
        func index(at point: CGPoint) -> Int? {
            guard height > 0, point.y >= 0 else { return nil }
            let row = Int(point.y / (height + SourceDeck.gap))
            guard row < rows else { return nil }
            let first = row * columns, length = length(row)
            let start = origin(first).x
            let column = Int(((point.x - start + SourceDeck.gap / 2) / (card + SourceDeck.gap)).rounded(.down))
            guard column >= 0, column < length else { return nil }
            return first + column
        }
    }

    var body: some View {
        let height = max(faces.values.max() ?? 180, 120)
        let shelf = Shelf(width: width, count: sources.count, height: height)
        let lit = DevHooks.deck.flatMap { Int($0) } ?? pointed
        ZStack(alignment: .topLeading) {
            ForEach(Array(sources.enumerated()), id: \.element.key) { index, source in
                let color = Color.hex(source.color, Palette.text)
                let mine = lit.map { shelf.row($0) == shelf.row(index) } ?? false
                let lean = mine ? Double(shelf.column(index) - shelf.column(lit ?? index)) : 0
                SourceCover(source: source, grown: grown)
                    .frame(width: shelf.card)
                    .fixedSize(horizontal: false, vertical: true)
                    .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { faces[source.key] = $0 }
                    .frame(width: shelf.card, height: height, alignment: .top)
                    .background { CoverCard(color: color, working: source.working, lit: lit == index) }
                    .modifier(ShelfPose(
                        lean: lean,
                        active: lit == nil ? 0 : (mine ? 1 : 0.4),
                        unfold: unfold,
                        spot: Double(shelf.column(index)) - Double(shelf.length(shelf.row(index)) - 1) / 2,
                        origin: shelf.origin(index), middle: width / 2, card: shelf.card,
                        glow: color, lit: lit == index))
                    .zIndex(lit == index ? 2 : -abs(lean))
                    .allowsHitTesting(false)
                    .accessibilityElement(children: .combine)
                    .accessibilityAddTraits(.isButton)
            }
        }
        .frame(width: width, height: shelf.total, alignment: .topLeading)
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            switch phase {
            case .active(let point):
                let next = shelf.index(at: point)
                if next != pointed { withAnimation(Self.lean) { pointed = next } }
            case .ended:
                withAnimation(Self.lean) { pointed = nil }
            }
        }
        .onTapGesture {
            guard let lit, sources.indices.contains(lit) else { return }
            nav.showDetail(sources[lit].key)
        }
        .accessibilityElement(children: .contain)
        .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
        .task { await run() }
    }

    private func run() async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        grown = true
        withAnimation(.spring(response: 1.1, dampingFraction: 0.86)) { unfold = 1 }
        guard DevHooks.deck == "cycle" else { return }
        try? await Task.sleep(nanoseconds: 1_400_000_000)
        while !Task.isCancelled {
            for next in sources.indices.map(Optional.some) + [nil] {
                withAnimation(Self.lean) { pointed = next }
                try? await Task.sleep(nanoseconds: 900_000_000)
                if Task.isCancelled { return }
            }
        }
    }
}

/// A source as a cover: its name beside its ring on top, its windows
/// under them.
private struct SourceCover: View {
    let source: SourceQuota
    let grown: Bool

    var body: some View {
        let color = Color.hex(source.color, Palette.text)
        VStack(alignment: .leading, spacing: 9) {
            // The name (and its state) beside the ring, so the windows start high.
            HStack(alignment: .center, spacing: 6) {
                VStack(alignment: .leading, spacing: 3) {
                    // The ring and the card's wash carry the colour; the name has the room.
                    Text(source.name)
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                        .minimumScaleFactor(0.75)
                    if !source.note.isEmpty {
                        Text(source.note)
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(source.warn ? Palette.warning : (source.working ? color : Palette.text3))
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                    }
                }
                .layoutPriority(1)
                Spacer(minLength: 0)
                if !source.rows.isEmpty {
                    QuotaRing(columns: source.ringColumns, grown: grown, size: 44)
                }
            }
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Self.groups(source.rows), id: \.name) { group in
                    if group.titled {
                        Text(group.name)
                            .font(.system(size: 10, weight: .medium))
                            .foregroundStyle(Palette.text3)
                            .lineLimit(1)
                    }
                    ForEach(group.rows) { row in
                        RowReading(row: row, color: Color.hex(source.shade(row.id), Palette.text),
                                   compact: true, grown: grown)
                    }
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 11)
    }

    /// The windows by model: a source quoting several models ("Claude/GPT ·
    /// 5 小时", "Gemini · 5 小时") gets each model's name once above its
    /// windows, which then read "5 小时", "7 天"; a single model's stay as they are.
    static func groups(_ rows: [QuotaRow]) -> [(name: String, titled: Bool, rows: [QuotaRow])] {
        let split = rows.map { row -> (String, QuotaRow) in
            guard let cut = row.label.range(of: " · ") else { return ("", row) }
            var short = row
            short.label = String(row.label[cut.upperBound...])
            return (String(row.label[..<cut.lowerBound]), short)
        }
        let names = split.map(\.0).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
        guard names.count > 1 else { return [("", false, rows)] }
        return names.map { name in (name, !name.isEmpty, split.filter { $0.0 == name }.map(\.1)) }
    }
}

/// A cover's card: the source's colour washed from the top, a faint rim,
/// lit in its colour while pointed at.
private struct CoverCard: View {
    let color: Color
    let working: Bool
    let lit: Bool

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 16, style: .continuous).fill(lit ? Palette.surfaceHi : Palette.surface)
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .fill(LinearGradient(colors: [color.opacity(lit ? 0.34 : (working ? 0.22 : 0.14)), .clear],
                                     startPoint: .top, endPoint: .center))
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(lit ? color.opacity(0.55) : Color.white.opacity(0.07), lineWidth: lit ? 1 : 0.5)
        }
    }
}

/// One cover's pose on the shelf, animated as a whole so the turns and
/// shifts glide as the pointer moves from cover to cover.
///
/// - `lean`: how many places the cover lies from the pointed one in its
///   row (0 for that one), `active` how much the pointing shows (0 with
///   nothing pointed at, less for covers on other rows).
/// - `unfold`: 0 with the covers packed in the middle and turned away, 1 in
///   place; `spot` is the cover's place from the row's middle, so the
///   middle ones arrive first.
private struct ShelfPose: ViewModifier, Animatable {
    var lean: Double
    var active: Double
    var unfold: Double
    let spot: Double
    let origin: CGPoint
    let middle: CGFloat
    let card: CGFloat
    let glow: Color
    let lit: Bool

    var animatableData: AnimatablePair<AnimatablePair<Double, Double>, Double> {
        get { AnimatablePair(AnimatablePair(lean, active), unfold) }
        set { lean = newValue.first.first; active = newValue.first.second; unfold = newValue.second }
    }

    static func ease(_ t: Double) -> Double { t * t * (3 - 2 * t) }

    func body(content: Content) -> some View {
        // Pointing: the pointed cover forward, the others turned toward it.
        let side: Double = lean < 0 ? -1 : 1
        let near = min(abs(lean), 1), far = max(abs(lean) - 1, 0)
        let angle = -side * (14 * near + 3 * min(far, 2)) * active
        let scale = 1 + (0.06 * (1 - near) - 0.06 * near) * active
        // Away from the pointed cover, to make room for it; the turn's
        // perspective already widens the outer edges, so only a little.
        let shift = side * (6 * near + 2 * min(far, 2)) * active
        let lift = -5 * (1 - near) * active
        let shade = min(0.3, 0.16 * near + 0.05 * far) * active

        // Unfolding: middle ones first, each from the middle, turned away, to its place.
        let delay = min(abs(spot) * 0.14, 0.5)
        let t = Self.ease(min(max((unfold - delay) / (1 - delay), 0), 1))
        let place = Double(origin.x) + Double(card) / 2
        let x = Double(middle) + (place - Double(middle)) * t
        let turnAway = spot == 0 ? 0 : (spot < 0 ? 1.0 : -1.0) * 72 * (1 - t)

        content
            .overlay {
                RoundedRectangle(cornerRadius: 16, style: .continuous).fill(Color.black.opacity(shade))
            }
            .shadow(color: lit ? glow.opacity(0.35 * active) : .black.opacity(0.3),
                    radius: lit ? 18 : 8, x: 0, y: lit ? 8 : 4)
            .rotation3DEffect(.degrees(angle + turnAway), axis: (x: 0, y: 1, z: 0), anchor: .center, perspective: 0.5)
            .scaleEffect(scale * (0.9 + 0.1 * t))
            .offset(x: CGFloat(x + shift) - card / 2, y: origin.y + CGFloat(lift))
            .opacity(0.25 + 0.75 * min(t * 1.6, 1))
    }
}
