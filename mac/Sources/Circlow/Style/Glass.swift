import AppKit
import SwiftUI

private struct PlainGlassKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    /// Offscreen snapshots (ImageRenderer cannot capture AppKit glass).
    var plainGlass: Bool {
        get { self[PlainGlassKey.self] }
        set { self[PlainGlassKey.self] = newValue }
    }
}

// MARK: Cards

/// A card on the black canvas: a graphite surface, an optional tint washed
/// in from the top-left corner, and a very weak edge that is lighter at the
/// top (light from above).
struct SurfaceCard: ViewModifier {
    var radius: CGFloat = 14
    var tint: Color?
    var fill: Color = Palette.surface

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        content
            .background {
                ZStack {
                    shape.fill(fill)
                    if let tint {
                        shape.fill(LinearGradient(colors: [tint.opacity(0.17), tint.opacity(0.03)],
                                                  startPoint: .topLeading, endPoint: .bottomTrailing))
                    }
                }
            }
            .overlay {
                shape.strokeBorder(
                    LinearGradient(colors: [(tint ?? .white).opacity(tint == nil ? 0.10 : 0.30),
                                            (tint ?? .white).opacity(tint == nil ? 0.04 : 0.08)],
                                   startPoint: .top, endPoint: .bottom),
                    lineWidth: 0.5)
            }
    }
}

extension View {
    func glassCard(radius: CGFloat = 14, tint: Color? = nil) -> some View {
        modifier(SurfaceCard(radius: radius, tint: tint))
    }

    func surfaceCard(radius: CGFloat = 14, tint: Color? = nil, fill: Color = Palette.surface) -> some View {
        modifier(SurfaceCard(radius: radius, tint: tint, fill: fill))
    }

    /// The app's buttons: secondary (graphite) or prominent (white).
    func glassButtonStyle(prominent: Bool = false) -> some View {
        buttonStyle(CirclowButtonStyle(kind: prominent ? .primary : .secondary))
    }

    func circlowButton(_ kind: CirclowButtonStyle.Kind) -> some View {
        buttonStyle(CirclowButtonStyle(kind: kind))
    }
}

// MARK: Buttons

/// Capsule buttons with hover and press feedback. No accent colour: the
/// primary button is white with black text, the others are graphite.
struct CirclowButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, danger, quiet }
    var kind: Kind

    func makeBody(configuration: Configuration) -> some View {
        CirclowButton(configuration: configuration, kind: kind)
    }
}

private struct CirclowButton: View {
    let configuration: ButtonStyleConfiguration
    let kind: CirclowButtonStyle.Kind
    @Environment(\.isEnabled) private var isEnabled
    @LocalState private var hovering = false

    var body: some View {
        let pressed = configuration.isPressed
        configuration.label
            .font(.system(size: 12.5, weight: .medium))
            .labelStyle(TightLabelStyle())
            .foregroundStyle(foreground)
            .padding(.horizontal, kind == .quiet ? 8 : 13)
            .frame(height: 28)
            .background(Capsule().fill(fill(pressed: pressed)))
            .overlay(Capsule().strokeBorder(stroke, lineWidth: 0.5))
            .contentShape(Capsule())
            .scaleEffect(pressed ? 0.97 : 1)
            .opacity(isEnabled ? 1 : 0.38)
            .onHover { hovering = $0 && isEnabled }
            .animation(.snappy(duration: 0.16), value: hovering)
            .animation(.snappy(duration: 0.12), value: pressed)
    }

    private var foreground: Color {
        switch kind {
        case .primary: Color.black.opacity(0.88)
        case .secondary: Palette.text
        case .danger: Palette.danger
        case .quiet: hovering ? Palette.text : Palette.text2
        }
    }

    private func fill(pressed: Bool) -> Color {
        switch kind {
        case .primary: Color.white.opacity(pressed ? 0.78 : (hovering ? 1 : 0.9))
        case .secondary: Color.white.opacity(pressed ? 0.15 : (hovering ? 0.11 : 0.07))
        case .danger: Palette.danger.opacity(pressed ? 0.24 : (hovering ? 0.18 : 0.11))
        case .quiet: Color.white.opacity(pressed ? 0.1 : (hovering ? 0.06 : 0))
        }
    }

    private var stroke: Color {
        switch kind {
        case .primary: .clear
        case .secondary: Color.white.opacity(0.08)
        case .danger: Palette.danger.opacity(0.25)
        case .quiet: .clear
        }
    }
}

/// Icon and title close together, the icon a touch smaller.
struct TightLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 5) {
            configuration.icon.imageScale(.small)
            configuration.title
        }
    }
}

// MARK: Panel backdrop

/// The specular edge of the glass, kept faint: a hint of light on the top
/// edge, less on the bottom, no sheen.
struct GlassRim: View {
    var radius: CGFloat

    var body: some View {
        RoundedRectangle(cornerRadius: radius, style: .continuous)
            .strokeBorder(LinearGradient(stops: [.init(color: .white.opacity(0.22), location: 0),
                                                 .init(color: .white.opacity(0.06), location: 0.15),
                                                 .init(color: .white.opacity(0.03), location: 0.5),
                                                 .init(color: .white.opacity(0.05), location: 0.85),
                                                 .init(color: .white.opacity(0.12), location: 1)],
                                         startPoint: .top, endPoint: .bottom),
                          lineWidth: 1)
            .blendMode(.plusLighter)
            .allowsHitTesting(false)
    }
}

/// The panel window's backdrop, the same as LumaCenter's card: clear Liquid
/// Glass (far less frost than regular, so what is behind shows through)
/// with a 0.30 black tint on macOS 26; a dark HUD material elsewhere.
@MainActor
enum PanelBackdrop {
    static func make(content: NSView, radius: CGFloat) -> NSView {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            let glass = NSGlassEffectView()
            glass.cornerRadius = radius
            glass.style = .clear
            glass.tintColor = NSColor.black.withAlphaComponent(0.30)
            content.autoresizingMask = [.width, .height]
            glass.contentView = content
            return glass
        }
        #endif
        let effect = NSVisualEffectView()
        effect.material = .hudWindow
        effect.blendingMode = .behindWindow
        effect.state = .active
        effect.maskImage = roundedMask(radius: radius)
        content.translatesAutoresizingMaskIntoConstraints = false
        effect.addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: effect.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
            content.topAnchor.constraint(equalTo: effect.topAnchor),
            content.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
        ])
        return effect
    }

    /// A stretchable rounded-rect mask for NSVisualEffectView.
    private static func roundedMask(radius: CGFloat) -> NSImage {
        let edge = radius * 2 + 1
        let image = NSImage(size: NSSize(width: edge, height: edge), flipped: false) { rect in
            NSColor.black.setFill()
            NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius).fill()
            return true
        }
        image.capInsets = NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius)
        image.resizingMode = .stretch
        return image
    }
}
