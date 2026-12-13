import SwiftUI

/// 来源: which sources are read (saving restarts the app), which get a menu
/// bar icon, the MiMo account, and the health of every reader.
struct SourcesPage: View {
    let model: SourcesModel
    @Environment(\.layoutWidth) private var width

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageTitle("来源")

            if !model.envNote.isEmpty {
                Label(model.envNote, systemImage: "exclamationmark.triangle.fill")
                    .font(.system(size: 12.5))
                    .foregroundStyle(Palette.warning)
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .glassCard(radius: 14, tint: Palette.warning)
            }

            let twoColumns = width >= SettingsMetrics.twoColumnWidth
            if twoColumns {
                HStack(alignment: .top, spacing: 16) {
                    VStack(spacing: 16) { leftColumn }.frame(maxWidth: .infinity)
                    VStack(spacing: 16) { rightColumn }.frame(maxWidth: .infinity)
                }
            } else {
                leftColumn
                rightColumn
            }
        }
    }

    @ViewBuilder
    private var leftColumn: some View {
        if !model.switches.isEmpty {
            SourceSwitchesCard(switches: model.switches)
        }
        if !model.menuBar.isEmpty {
            MenuBarCard(toggles: model.menuBar)
        }
    }

    @ViewBuilder
    private var rightColumn: some View {
        if let mimo = model.mimo {
            MimoCard(mimo: mimo)
        }
        if !model.health.isEmpty {
            SectionCard(title: "读取状态") {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(model.health) { row in
                        if row.id > 0 { Hairline() }
                        LabeledValueRow(row: row).padding(.vertical, 7)
                    }
                }
            }
        }
    }
}

// MARK: Source switches

/// Changes are batched and saved 1.2 s after the last one; the engine then
/// restarts the app to apply them.
private struct SourceSwitchesCard: View {
    let switches: [SourceSwitch]
    @Environment(\.appActions) private var actions
    @LocalState private var pending: [String: Bool] = [:]
    @LocalState private var debouncer = Debouncer(seconds: 1.2)
    @LocalState private var restarting = false
    @LocalState private var warning = ""
    @Environment(AppStore.self) private var store

    var body: some View {
        SectionCard(title: "数据来源") {
            if !warning.isEmpty { Text(warning).font(.caption).foregroundStyle(.orange) }
            if restarting {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在重启以应用…").font(.system(size: 12.5)).foregroundStyle(Palette.text2)
                }
            }
        } content: {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(switches) { source in
                    if source.id > 0 { Hairline() }
                    SwitchRow(title: source.name,
                              caption: source.state,
                              color: .hex(source.color),
                              isOn: binding(for: source),
                              disabled: restarting)
                }
            }
        }
    }

    private func binding(for source: SourceSwitch) -> Binding<Bool> {
        Binding(
            get: { pending[source.key] ?? source.enabled },
            set: { value in
                guard value || switches.contains(where: { $0.key != source.key && (pending[$0.key] ?? $0.enabled) }) else {
                    warning = "请先开启另一个数据来源"
                    return
                }
                warning = ""
                pending[source.key] = value
                debouncer.schedule { save() }
            })
    }

    private func save() {
        let changes = pending.filter { key, value in
            switches.first { $0.key == key }?.enabled != value
        }
        guard !changes.isEmpty else {
            pending = [:]
            return
        }
        guard store.online else { warning = "变更未发送，请重新确认"; return }
        restarting = true
        actions.send(Cmd.setSources(changes))
        // The engine answers with `restart`; if the app is still here after
        // a while, show the switches again.
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 10_000_000_000)
            restarting = false
            pending = [:]
        }
    }
}

// MARK: Menu bar icons

private struct MenuBarCard: View {
    let toggles: [MenuBarToggle]
    @Environment(\.appActions) private var actions
    @LocalState private var pending: [String: Bool] = [:]
    @LocalState private var expiry: Task<Void, Never>?

    var body: some View {
        SectionCard(title: "菜单栏图标") {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(toggles) { toggle in
                    if toggle.id > 0 { Hairline() }
                    let on = isOn(toggle)
                    HStack(spacing: 12) {
                        SwitchRow(title: toggle.name,
                                  caption: toggle.note,
                                  isOn: binding(for: toggle),
                                  disabled: on && onCount == 1)
                        Button {
                            actions.send(["cmd": "set_pin", "provider": toggle.key, "on": !toggle.pinned])
                        } label: {
                            Image(systemName: toggle.pinned ? "pin.fill" : "pin")
                                .frame(width: 22, height: 26)
                        }
                        .buttonStyle(.borderless)
                        .disabled(!on)
                        .help(toggle.pinned ? "取消固定" : "固定图标，额度用完仍显示")
                        .accessibilityLabel(toggle.pinned ? "取消固定 " + toggle.name : "固定 " + toggle.name)
                    }
                }
            }
        }
        .onChange(of: toggles) { _, remote in
            // Drop choices the engine has confirmed.
            for item in remote where pending[item.key] == item.on {
                pending[item.key] = nil
            }
        }
    }

    private func isOn(_ toggle: MenuBarToggle) -> Bool {
        pending[toggle.key] ?? toggle.on
    }

    private var onCount: Int {
        toggles.filter(isOn).count
    }

    private func binding(for toggle: MenuBarToggle) -> Binding<Bool> {
        Binding(
            get: { isOn(toggle) },
            set: { value in
                // The last icon can never be turned off.
                if !value && onCount <= 1 { return }
                pending[toggle.key] = value
                let keys = toggles.filter(isOn).map(\.key)
                actions.send(Cmd.setMenuBar(keys))
                expiry?.cancel()
                expiry = Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 5_000_000_000)
                    guard !Task.isCancelled else { return }
                    pending = [:]
                }
            })
    }
}

// MARK: MiMo

private struct MimoCard: View {
    let mimo: MimoModel
    @Environment(\.appActions) private var actions

    var body: some View {
        SectionCard(title: "小米 MiMo", subtitle: mimo.head) {
            if !mimo.plan.isEmpty {
                Text(mimo.plan)
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.text)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 10) {
                if mimo.loggedIn {
                    Button("退出登录") { actions.send(Cmd.mimoLogout) }
                        .glassButtonStyle()
                        .disabled(mimo.loginRunning)
                } else if mimo.canLogin {
                    Button("登录控制台") { actions.send(Cmd.mimoLogin) }
                        .glassButtonStyle(prominent: true)
                        .disabled(mimo.loginRunning)
                }
                if mimo.loginRunning {
                    ProgressView().controlSize(.small)
                    Text("等待登录完成…").font(.system(size: 11.5)).foregroundStyle(Palette.text2)
                }
            }

            NoteText(mimo.result, color: Palette.text2)

            Hairline()

            VStack(alignment: .leading, spacing: 8) {
                Text("手动套餐").font(.system(size: 12.5, weight: .semibold)).foregroundStyle(Palette.text)
                MimoManualForm(remote: mimo.manual)
            }
        }
    }
}

/// The manual plan form. Saved 0.8 s after the last keystroke, once total
/// and end date are filled. Incoming state never overwrites a field while
/// it is being edited.
private struct MimoManualForm: View {
    let remote: MimoManual
    @Environment(\.appActions) private var actions

    private enum Field: Hashable { case total, end, used, name }

    @LocalState private var total = ""
    @LocalState private var end = ""
    @LocalState private var used = ""
    @LocalState private var name = ""
    @LocalState private var debouncer = Debouncer(seconds: 0.8)
    @FocusState private var focus: Field?

    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
            FieldRow(label: "总量") {
                TextField("总量", text: edit($total), prompt: Text("如 60B"))
                    .focused($focus, equals: .total)
            }
            FieldRow(label: "到期") {
                TextField("到期", text: edit($end), prompt: Text("如 2026-12-31"))
                    .focused($focus, equals: .end)
            }
            FieldRow(label: "已用") {
                TextField("已用", text: edit($used), prompt: Text("可留空"))
                    .focused($focus, equals: .used)
            }
            FieldRow(label: "套餐名") {
                TextField("套餐名", text: edit($name), prompt: Text("可留空"))
                    .focused($focus, equals: .name)
            }
        }
        .labelsHidden()
        .onAppear { seed(force: true) }
        .onChange(of: remote) { _, _ in seed(force: false) }
        .onChange(of: focus) { _, _ in seed(force: false) }
        .onDisappear { debouncer.flush { save() } }
    }

    private func edit(_ field: Binding<String>) -> Binding<String> {
        Binding(
            get: { field.wrappedValue },
            set: { value in
                field.wrappedValue = value
                debouncer.schedule { save() }
            })
    }

    private func seed(force: Bool) {
        guard force || (focus == nil && !debouncer.isPending) else { return }
        total = remote.total
        end = remote.end
        used = remote.used
        name = remote.name
    }

    private func save() {
        let t = total.trimmed
        let e = end.trimmed
        guard !t.isEmpty, !e.isEmpty else { return }
        actions.send(Cmd.saveMimoManual(total: t, end: e, used: used.trimmed, name: name.trimmed))
    }
}
