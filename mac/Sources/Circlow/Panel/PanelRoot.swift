import SwiftUI

/// The panel window's SwiftUI root: the glass rim, the open provider's
/// panel (or a placeholder until it arrives), and the content height
/// reported to the controller so the window fits it, with the source it
/// measured and whether its panel (not the placeholder) was in it.
/// Switching providers cross-fades.
///
/// No scroll view: the panel never becomes key, so every click in it is a
/// first click, and a scroll view does not take first clicks; the buttons
/// inside it (the gear) would never hear a thing. The card fits the screen.
struct PanelRoot: View {
    @Environment(AppStore.self) private var store
    let onHeight: (_ height: CGFloat, _ key: String?, _ ready: Bool) -> Void

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: PanelMetrics.radius, style: .continuous)
        ZStack(alignment: .top) {
            content
                .id(store.openPanelKey ?? "")
                .transition(.opacity.combined(with: .offset(y: -4)))
        }
        .padding(.horizontal, 18)
        .padding(.top, 15)
        .padding(.bottom, 14)
        .frame(width: PanelMetrics.width)
        .fixedSize(horizontal: false, vertical: true)
        .modifier(FirstClicks())
        .onGeometryChange(for: CGFloat.self) { proxy in
            proxy.size.height
        } action: { height in
            let key = store.openPanelKey
            onHeight(height, key, key.flatMap { store.panels[$0] } != nil)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(PanelFallbackTint())
        .overlay(GlassRim(radius: PanelMetrics.radius))
        .clipShape(shape)
        .environment(\.colorScheme, .dark)
        .tint(Palette.accent)
    }

    @ViewBuilder
    private var content: some View {
        if let key = store.openPanelKey, let model = store.panels[key] {
            PanelView(model: model, opened: store.panelOpened)
        } else {
            LoadingView(minHeight: 110)
        }
    }
}

/// Before macOS 26 the HUD material is lighter than the tinted glass: add
/// the same 0.30 black there.
private struct PanelFallbackTint: View {
    var body: some View {
        #if compiler(>=6.2)
        if #available(macOS 26.0, *) {
            Color.clear
        } else {
            Color.black.opacity(0.30)
        }
        #else
        Color.black.opacity(0.30)
        #endif
    }
}

/// Every click in the panel is the first click on a window that is not
/// active: let the views in it take such clicks (macOS 15 and later).
private struct FirstClicks: ViewModifier {
    func body(content: Content) -> some View {
        if #available(macOS 15.0, *) {
            content.allowsWindowActivationEvents(true)
        } else {
            content
        }
    }
}
