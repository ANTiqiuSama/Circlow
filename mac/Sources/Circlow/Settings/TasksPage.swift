import SwiftUI

/// 任务: the herdr adapter, the agents seen, and task naming.
struct TasksPage: View {
    let model: TasksModel
    @Environment(\.appActions) private var actions
    @Environment(\.layoutWidth) private var width

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageTitle("任务")

            if width >= SettingsMetrics.twoColumnWidth {
                HStack(alignment: .top, spacing: 16) {
                    VStack(spacing: 16) { herdrCard; agentsCard }.frame(maxWidth: .infinity)
                    SummaryCard(summary: model.summary).frame(maxWidth: .infinity)
                }
            } else {
                herdrCard
                agentsCard
                SummaryCard(summary: model.summary)
            }
        }
    }

    private var herdrCard: some View {
        SectionCard(title: "herdr") {
            OptimisticSwitchRow(title: "接入 herdr",
                                caption: model.herdrText,
                                remote: model.herdr) { on in
                actions.send(Cmd.setHerdr(on))
            }
        }
    }

    @ViewBuilder
    private var agentsCard: some View {
        if !model.agents.isEmpty {
            SectionCard(title: "Agent") {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(model.agents) { agent in
                        if agent.id > 0 { Hairline() }
                        AgentRowView(agent: agent).padding(.vertical, 7)
                    }
                }
            }
        }
    }
}

private struct AgentRowView: View {
    let agent: AgentRow

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            ColorDot(color: .hex(agent.color), size: 8, filled: agent.live)
            VStack(alignment: .leading, spacing: 2) {
                Text(agent.name)
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                    .truncationMode(.tail)
                if !agent.detail.isEmpty {
                    Text(agent.detail)
                        .font(.caption)
                        .foregroundStyle(Palette.text3)
                        .lineLimit(1)
                }
            }
            .layoutPriority(1)
            Spacer(minLength: 8)
            if !agent.rate.isEmpty {
                Text(agent.rate)
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(agent.live ? Palette.positive : Palette.text2)
                    .fixedSize()
            }
        }
        .opacity(agent.live ? 1 : 0.7)
        .help([agent.name, agent.detail].filter { !$0.isEmpty }.joined(separator: "\n"))
    }
}

/// Task naming: saved 0.8 s after the last change. The key is sent only
/// when one was typed; incoming state never overwrites a field being edited.
private struct SummaryCard: View {
    let summary: SummaryModel
    @Environment(AppStore.self) private var store
    @Environment(\.appActions) private var actions

    private enum Field: Hashable { case url, model, key }

    @LocalState private var enabled = false
    @LocalState private var url = ""
    @LocalState private var modelName = ""
    @LocalState private var key = ""
    @LocalState private var debouncer = Debouncer(seconds: 0.8)
    @LocalState private var testID: String?
    @FocusState private var focus: Field?

    var body: some View {
        SectionCard(title: "任务命名") {
            SwitchRow(title: "用模型给任务起名", isOn: Binding(
                get: { enabled },
                set: { value in
                    enabled = value
                    debouncer.schedule { save() }
                }))

            Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 8) {
                FieldRow(label: "URL") {
                    TextField("URL", text: edit($url), prompt: Text("https://…/v1"))
                        .focused($focus, equals: .url)
                }
                FieldRow(label: "模型") {
                    TextField("模型", text: edit($modelName), prompt: Text("模型名"))
                        .focused($focus, equals: .model)
                }
                FieldRow(label: "Key") {
                    SecureField("Key", text: edit($key),
                                prompt: Text(summary.keySet ? "已保存（留空不变）" : "API Key"))
                        .focused($focus, equals: .key)
                }
            }
            .labelsHidden()

            HStack(spacing: 10) {
                Button {
                    debouncer.flush { save() }
                    let id = Cmd.newID("summary")
                    testID = id
                    actions.send(Cmd.testSummary(id: id))
                } label: {
                    Label("测试连接", systemImage: "bolt.horizontal")
                }
                .glassButtonStyle()
                testResult
            }

            NoteText(summary.envNote, color: Palette.warning)
        }
        .onAppear { seed(force: true) }
        .onChange(of: summary) { _, _ in seed(force: false) }
        .onChange(of: store.online) { _, online in
            if !online { testID = nil }
        }
        .onChange(of: focus) { _, _ in seed(force: false) }
        .onDisappear { debouncer.flush { save() } }
    }

    @ViewBuilder
    private var testResult: some View {
        if let testID {
            if let result = store.results[testID] {
                Text(result.text)
                    .font(.caption)
                    .foregroundStyle(result.ok ? Palette.positive : Palette.warning)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                ProgressView().controlSize(.small)
            }
        }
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
        enabled = summary.enabled
        url = summary.url
        modelName = summary.model
    }

    private func save() {
        let typedKey = key.trimmed
        actions.send(Cmd.setSummary(enabled: enabled, url: url.trimmed, model: modelName.trimmed,
                                    key: typedKey.isEmpty ? nil : typedKey))
    }
}
