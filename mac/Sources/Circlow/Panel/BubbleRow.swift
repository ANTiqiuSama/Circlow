import SwiftUI

/// A task row: a circle in the task's colour (filled while live, outlined
/// otherwise; a count badge for several sessions; an amber ring while it
/// waits), the title and what it is doing. Dimmed when not in focus.
///
/// Click: open the task's session. Drag onto another bubble: merge the two.
/// Right click (merged bubbles only): 拆开.
struct BubbleRow: View {
    let bubble: Bubble
    @Environment(\.appActions) private var actions
    @LocalState private var dropTargeted = false
    @LocalState private var hovering = false

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        let row = HStack(alignment: .center, spacing: 10) {
            BubbleDot(color: .hex(bubble.color, Palette.text2),
                      live: bubble.live,
                      count: bubble.count,
                      waiting: bubble.waiting)
            VStack(alignment: .leading, spacing: 2) {
                if !bubble.title.isEmpty {
                    Text(bubble.title)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                }
                if !bubble.doing.isEmpty {
                    Text(bubble.doing)
                        .font(.system(size: 11))
                        .foregroundStyle(bubble.live ? Palette.text2 : Palette.text3)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 0)
            if hovering && !bubble.key.isEmpty {
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 10, weight: .semibold))
                    .foregroundStyle(Palette.text3)
                    .transition(.opacity)
            }
        }
        .padding(.vertical, 6)
        .padding(.horizontal, 8)
        .background(shape.fill(Color.white.opacity(background)))
        .overlay {
            if dropTargeted {
                shape.strokeBorder(Color.white.opacity(0.45), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
            }
        }
        .opacity(bubble.focus || bubble.live || dropTargeted || hovering ? 1 : 0.6)
        .contentShape(shape)
        .animation(.easeOut(duration: 0.14), value: hovering)
        .animation(.easeOut(duration: 0.14), value: dropTargeted)
        .help(helpText)

        if bubble.key.isEmpty {
            row
        } else {
            row
                .onHover { hovering = $0 }
                .onTapGesture { actions.send(Cmd.openSession(bubble.key)) }
                .draggable(bubble.key) {
                    BubbleDot(color: .hex(bubble.color, Palette.text2),
                              live: false, count: bubble.count, waiting: "")
                }
                .dropDestination(for: String.self) { keys, _ in
                    guard let first = keys.first, !first.isEmpty, first != bubble.key else { return false }
                    actions.send(Cmd.merge(first: first, second: bubble.key))
                    return true
                } isTargeted: { targeted in
                    dropTargeted = targeted
                }
                .modifier(SplitMenu(bubble: bubble) { actions.send(Cmd.split(bubble.key)) })
        }
    }

    private var background: Double {
        if dropTargeted { return 0.1 }
        if hovering { return 0.06 }
        return bubble.focus ? 0.03 : 0
    }

    private var helpText: String {
        [bubble.detail, bubble.waiting].filter { !$0.isEmpty }.joined(separator: "\n")
    }
}

/// The right-click menu, only for a merged bubble.
private struct SplitMenu: ViewModifier {
    let bubble: Bubble
    let split: () -> Void

    func body(content: Content) -> some View {
        if bubble.count > 1 {
            content.contextMenu {
                Button("拆开", action: split)
            }
        } else {
            content
        }
    }
}

/// The task's dot: filled and breathing while live, an outline otherwise,
/// a count for merged tasks, and a ring in the colour of what it waits for
/// (approval amber, question lavender, failure red, finished green).
struct BubbleDot: View {
    let color: Color
    let live: Bool
    let count: Int
    let waiting: String

    @LocalState private var pulse = false

    var body: some View {
        let size: CGFloat = count > 1 ? 16 : 8
        ZStack {
            if live {
                LiveDot(color: color, size: size)
            } else {
                Circle()
                    .strokeBorder(color.opacity(0.8), lineWidth: 1.4)
                    .frame(width: size, height: size)
            }
            if count > 1 {
                Text("\(count)")
                    .font(.system(size: 9, weight: .bold, design: .rounded).monospacedDigit())
                    .foregroundStyle(live ? Color.black.opacity(0.8) : color)
            }
        }
        .frame(width: 18, height: 18)
        .overlay {
            if let ring = waitColor {
                Circle()
                    .strokeBorder(ring, lineWidth: 1.4)
                    .padding(-2)
                    .opacity(pulses && pulse ? 0.35 : 1)
                    .animation(pulses ? .easeInOut(duration: 0.9).repeatForever(autoreverses: true) : nil,
                               value: pulse)
                    .onAppear { pulse = pulses }
            }
        }
    }

    private var waitColor: Color? {
        switch waiting {
        case "": nil
        case "blocked": Palette.warning
        case "asked": Color(rgb: 0xC4A7F7)
        case "failed": Palette.danger
        case "done": Palette.positive
        default: Palette.warning
        }
    }

    private var pulses: Bool { ["blocked", "asked", "failed"].contains(waiting) }
}
