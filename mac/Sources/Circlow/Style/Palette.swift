import SwiftUI

/// The app's colours: deep black surfaces, graphite lines, white text in
/// three strengths, and three meaning colours. Nothing here is blue, and
/// `Color.hex` moves any blue the engine sends into this palette.
enum Palette {
    // Surfaces
    static let canvas = Color(rgb: 0x08080A)
    static let sidebar = Color(rgb: 0x0D0D10)
    static let background = canvas
    /// Cards on the canvas.
    static let surface = Color(rgb: 0x131316)
    static let surfaceHi = Color(rgb: 0x18181C)

    // Lines and fills
    static let stroke = Color.white.opacity(0.075)
    static let hairline = Color.white.opacity(0.06)
    static let track = Color.white.opacity(0.08)
    static let rowFill = Color.white.opacity(0.03)
    static let hover = Color.white.opacity(0.045)
    static let selection = Color.white.opacity(0.085)

    // Text
    static let text = Color.white.opacity(0.94)
    static let text2 = Color.white.opacity(0.58)
    static let text3 = Color.white.opacity(0.36)

    // Meaning
    static let positive = Color(rgb: 0x6FD3A0)
    static let warning = Color(rgb: 0xF2BE5C)
    static let danger = Color(rgb: 0xF07A6E)
    /// The neutral control accent (selected states). Never blue.
    static let accent = Color(rgb: 0xECECEF)

    /// The black tint over the panel's glass.
    static let glassTint = Color.black.opacity(0.30)
}

extension Color {
    init(rgb: UInt32, opacity: Double = 1) {
        self.init(.sRGB,
                  red: Double((rgb >> 16) & 0xFF) / 255,
                  green: Double((rgb >> 8) & 0xFF) / 255,
                  blue: Double(rgb & 0xFF) / 255,
                  opacity: opacity)
    }

    /// `#rrggbb` (or `#rrggbbaa`) as sent, nil when it is not one.
    init?(hex: String) {
        guard let parsed = EngineColor(hex) else { return nil }
        self.init(.sRGB, red: parsed.r, green: parsed.g, blue: parsed.b, opacity: parsed.a)
    }

    /// The engine's colour moved into the palette (see `EngineColor.tuned`),
    /// or `fallback` when it sent none.
    static func hex(_ string: String, _ fallback: Color = Palette.text2) -> Color {
        guard let parsed = EngineColor(string)?.tuned else { return fallback }
        return Color(.sRGB, red: parsed.r, green: parsed.g, blue: parsed.b, opacity: parsed.a)
    }
}

/// An engine colour in RGB, and its version for this palette.
struct EngineColor: Equatable {
    var r: Double
    var g: Double
    var b: Double
    var a: Double = 1

    init(r: Double, g: Double, b: Double, a: Double = 1) {
        self.r = r
        self.g = g
        self.b = b
        self.a = a
    }

    init?(_ hex: String) {
        var s = hex.trimmingCharacters(in: .whitespaces)
        if s.hasPrefix("#") { s.removeFirst() }
        guard s.count == 6 || s.count == 8, let value = UInt64(s, radix: 16) else { return nil }
        let rgb = s.count == 6 ? value : value >> 8
        r = Double((rgb >> 16) & 0xFF) / 255
        g = Double((rgb >> 8) & 0xFF) / 255
        b = Double(rgb & 0xFF) / 255
        a = s.count == 8 ? Double(value & 0xFF) / 255 : 1
    }

    /// No blue on screen: cyan and teal become mint, saturated blue becomes
    /// violet, blue-grey becomes neutral grey. Other hues are kept.
    var tuned: EngineColor {
        var (h, s, v) = hsb
        guard s >= 0.06 else { return self }
        switch h {
        case 165..<205:                 // cyan / teal → mint
            h = 152
            s = max(s * 0.85, 0.34)
            v *= 0.95
        case 205..<252 where s < 0.32:  // blue-grey → neutral
            s = min(s * 0.2, 0.03)
            h = 250
        case 205..<252:                 // blue / periwinkle → violet
            h = 262
        default:
            return self
        }
        return EngineColor(hue: h, saturation: s, brightness: v, alpha: a)
    }

    var hsb: (Double, Double, Double) {
        let maxValue = max(r, g, b)
        let minValue = min(r, g, b)
        let delta = maxValue - minValue
        var hue = 0.0
        if delta > 0 {
            if maxValue == r {
                hue = 60 * ((g - b) / delta).truncatingRemainder(dividingBy: 6)
            } else if maxValue == g {
                hue = 60 * ((b - r) / delta + 2)
            } else {
                hue = 60 * ((r - g) / delta + 4)
            }
        }
        if hue < 0 { hue += 360 }
        return (hue, maxValue == 0 ? 0 : delta / maxValue, maxValue)
    }

    init(hue: Double, saturation: Double, brightness: Double, alpha: Double = 1) {
        let c = brightness * saturation
        let x = c * (1 - abs((hue / 60).truncatingRemainder(dividingBy: 2) - 1))
        let m = brightness - c
        let (r1, g1, b1): (Double, Double, Double)
        switch hue {
        case ..<60: (r1, g1, b1) = (c, x, 0)
        case ..<120: (r1, g1, b1) = (x, c, 0)
        case ..<180: (r1, g1, b1) = (0, c, x)
        case ..<240: (r1, g1, b1) = (0, x, c)
        case ..<300: (r1, g1, b1) = (x, 0, c)
        default: (r1, g1, b1) = (c, 0, x)
        }
        self.init(r: r1 + m, g: g1 + m, b: b1 + m, a: alpha)
    }
}

extension Font {
    /// Big figures: rounded, tabular digits.
    static func figure(_ size: CGFloat, weight: Font.Weight = .semibold) -> Font {
        .system(size: size, weight: weight, design: .rounded).monospacedDigit()
    }
}
