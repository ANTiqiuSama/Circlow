import SwiftUI

/// The width available to a settings page's content. Pages pick their
/// layout from it (one or two columns) instead of fixed positions.
private struct LayoutWidthKey: EnvironmentKey {
    static let defaultValue: CGFloat = 600
}

extension EnvironmentValues {
    var layoutWidth: CGFloat {
        get { self[LayoutWidthKey.self] }
        set { self[LayoutWidthKey.self] = newValue }
    }
}

enum SettingsMetrics {
    static let pagePadding: CGFloat = 28
    /// Room for the traffic lights above the page.
    static let topPadding: CGFloat = 44
    static let sidebarWidth: CGFloat = 188
    /// Content at least this wide gets two columns.
    static let twoColumnWidth: CGFloat = 720
}

/// The settings window: a graphite sidebar and the page on a black canvas.
struct SettingsRootView: View {
    @Environment(AppStore.self) private var store
    @Environment(SettingsNav.self) private var nav

    var body: some View {
        HStack(spacing: 0) {
            SettingsSidebar()
            SettingsDetailArea()
                .disabled(!store.online)
                .safeAreaInset(edge: .bottom) {
                    if !store.connectionText.isEmpty || !store.pendingWrites.isEmpty {
                        Text(store.connectionText.isEmpty ? "正在确认保存…" : store.connectionText)
                            .font(.caption).foregroundStyle(.orange).padding(10)
                            .frame(maxWidth: .infinity).background(Palette.canvas)
                    }
                }
        }
        .background(Palette.canvas)
        .ignoresSafeArea()
        .frame(minWidth: 760, minHeight: 520)
        .preferredColorScheme(.dark)
        .tint(Palette.accent)
        .onChange(of: store.settings.overview?.activity?.range, initial: true) { _, range in
            nav.seedRange(range)
        }
    }
}

/// The section list. The selection is a soft graphite plate that slides
/// between rows; hovering lights a row faintly.
private struct SettingsSidebar: View {
    @Environment(SettingsNav.self) private var nav
    @Namespace private var namespace
    @LocalState private var hovered: SettingsSection?

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            ForEach(SettingsSection.allCases) { section in
                row(section)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10)
        .padding(.top, 50)
        .frame(width: SettingsMetrics.sidebarWidth)
        .frame(maxHeight: .infinity, alignment: .top)
        .background(Palette.sidebar)
        .overlay(alignment: .trailing) {
            Rectangle().fill(Palette.hairline).frame(width: 0.5)
        }
    }

    private func row(_ section: SettingsSection) -> some View {
        let selected = nav.section == section
        let lit = selected || hovered == section
        return Button {
            withAnimation(Motion.slide) { nav.select(section) }
        } label: {
            HStack(spacing: 10) {
                Image(systemName: section.symbol)
                    .font(.system(size: 13, weight: .medium))
                    .symbolRenderingMode(.monochrome)
                    .foregroundStyle(selected ? Palette.text : Palette.text3)
                    .frame(width: 18)
                Text(section.title)
                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                    .foregroundStyle(lit ? Palette.text : Palette.text2)
                    .lineLimit(1)
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background {
                let shape = RoundedRectangle(cornerRadius: 8, style: .continuous)
                if selected {
                    shape
                        .fill(Palette.selection)
                        .overlay(shape.strokeBorder(Color.white.opacity(0.05), lineWidth: 0.5))
                        .matchedGeometryEffect(id: "selection", in: namespace)
                } else if hovered == section {
                    shape.fill(Palette.hover)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { inside in
            if inside { hovered = section } else if hovered == section { hovered = nil }
        }
        .animation(.easeOut(duration: 0.12), value: hovered)
    }
}

/// The page area: the scrolling page (cross-fading between pages) and the
/// notice toast.
private struct SettingsDetailArea: View {
    @Environment(AppStore.self) private var store
    @Environment(SettingsNav.self) private var nav
    @LocalState private var width: CGFloat = 600

    var body: some View {
        ZStack {
            ScrollView(.vertical) {
                page
                    .padding(.horizontal, SettingsMetrics.pagePadding)
                    .padding(.top, SettingsMetrics.topPadding)
                    .padding(.bottom, SettingsMetrics.pagePadding)
                    .frame(maxWidth: .infinity, alignment: .topLeading)
            }
            .scrollIndicators(.automatic)
            .id(nav.page)
            .transition(.asymmetric(insertion: .opacity.combined(with: .offset(y: 8)),
                                    removal: .opacity))
        }
        .animation(Motion.page, value: nav.page)
        .onGeometryChange(for: CGFloat.self) { proxy in
            proxy.size.width
        } action: { newWidth in
            width = max(newWidth - SettingsMetrics.pagePadding * 2, 280)
        }
        .environment(\.layoutWidth, width)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Palette.canvas)
        .overlay(alignment: .bottom) {
            NoticeToast(notice: store.settings.notice)
        }
    }

    @ViewBuilder
    private var page: some View {
        let settings = store.settings
        if let key = nav.detailKey {
            if let detail = settings.detail, detail.key == key {
                DetailPage(model: detail)
            } else {
                DetailLoading()
            }
        } else {
            switch nav.section {
            case .overview:
                sectionPage(settings.overview, title: "概览") { OverviewPage(model: $0) }
            case .sources:
                sectionPage(settings.sources, title: "来源") { SourcesPage(model: $0) }
            case .iq:
                sectionPage(settings.iq, title: "模型智商") { IQPage(model: $0) }
            case .tasks:
                sectionPage(settings.tasks, title: "任务") { TasksPage(model: $0) }
            case .general:
                sectionPage(settings.general, title: "常规") { GeneralPage(model: $0) }
            }
        }
    }

    @ViewBuilder
    private func sectionPage<M, V: View>(_ model: M?, title: String, @ViewBuilder content: (M) -> V) -> some View {
        if let model {
            content(model)
        } else {
            VStack(alignment: .leading, spacing: 20) {
                PageTitle(title)
                LoadingView(minHeight: 240)
            }
        }
    }
}

private struct DetailLoading: View {
    @Environment(SettingsNav.self) private var nav

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            BackButton { nav.back() }
            LoadingView(minHeight: 240)
        }
    }
}

struct BackButton: View {
    var action: () -> Void

    var body: some View {
        Button(action: action) {
            Label("概览", systemImage: "chevron.left")
        }
        .circlowButton(.quiet)
        .keyboardShortcut("[", modifiers: .command)
    }
}

/// `settings.notice`, shown briefly whenever it changes.
private struct NoticeToast: View {
    let notice: String
    @LocalState private var shown = ""
    @LocalState private var hideTask: Task<Void, Never>?

    var body: some View {
        ZStack {
            if !shown.isEmpty {
                HStack(spacing: 7) {
                    if shown.hasPrefix("✓") {
                        Image(systemName: "checkmark.circle.fill")
                            .foregroundStyle(Palette.positive)
                    }
                    Text(shown.hasPrefix("✓") ? String(shown.dropFirst()).trimmed : shown)
                        .foregroundStyle(Palette.text)
                        .lineLimit(2)
                }
                .font(.system(size: 12.5, weight: .medium))
                .padding(.horizontal, 14)
                .frame(height: 34)
                .background(Capsule().fill(Palette.surfaceHi))
                .overlay(Capsule().strokeBorder(Color.white.opacity(0.1), lineWidth: 0.5))
                .shadow(color: .black.opacity(0.5), radius: 16, y: 6)
                .padding(.bottom, 20)
                .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.spring(response: 0.4, dampingFraction: 0.82), value: shown)
        .allowsHitTesting(false)
        .onChange(of: notice, initial: true) { _, text in
            guard !text.isEmpty else { return }
            shown = text
            hideTask?.cancel()
            hideTask = Task { @MainActor in
                try? await Task.sleep(nanoseconds: 2_600_000_000)
                guard !Task.isCancelled else { return }
                shown = ""
            }
        }
    }
}
