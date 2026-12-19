import SwiftUI

/// Only the AA Intelligence Index feeds the hover panel.
struct IQPage: View {
    let model: IQModel

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageTitle("模型智商")

            SectionCard(title: "Artificial Analysis（AA）") {
                NoteText("悬停面板只显示 AA 智能指数。AA API Key 保存在本机的登录钥匙串中。", color: Palette.text2,
                         font: .system(size: 13))
                HStack(spacing: 16) {
                    Link("AA 数据来源", destination: URL(string: "https://artificialanalysis.ai/data-api")!)
                    Link("获取免费 AA API Key ↗", destination: URL(string: "https://artificialanalysis.ai/api-key-management-redirect")!)
                }
                .font(.system(size: 12, weight: .medium))
                .tint(Palette.accent)
                IQKeyForm(source: .aa, keySet: model.aaKeySet)
                NoteText(model.aaInfo, color: Palette.text2)
                if !model.aaModels.isEmpty {
                    DisclosureGroup("AA 编程 / 智能 · 前 \(model.aaModels.count) 个模型") {
                        IQTable(rows: model.aaModels, scoreTitle: "编程 / 智能")
                            .padding(.top, 10)
                    }
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(Palette.text)
                }
            }

            SectionCard {
                DisclosureGroup("ASL 编程榜（可选）") {
                    VStack(alignment: .leading, spacing: 12) {
                        NoteText("仅在此页查看，不影响悬停面板。", color: Palette.text2)
                        HStack(spacing: 16) {
                            Link("AI Stupid Level", destination: URL(string: "https://aistupidlevel.info/")!)
                            Link("获取 ASL Key ↗", destination: URL(string: "https://aistupidlevel.info/router/data-keys")!)
                        }
                        .font(.system(size: 12, weight: .medium))
                        .tint(Palette.accent)
                        IQKeyForm(source: .asl, keySet: model.keySet)
                        NoteText(model.info, color: Palette.text2)
                        if !model.models.isEmpty {
                            IQTable(rows: model.models, scoreTitle: "编程分")
                        } else {
                            NoteText(model.empty)
                        }
                    }
                    .padding(.top, 10)
                }
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(Palette.text)
            }
        }
    }
}

/// Each source owns a masked draft and a reply ID. Saving one must never
/// clear another source's draft or move its error to a different field.
private struct IQKeyForm: View {
    let source: Cmd.ScoreSource
    let keySet: Bool
    @Environment(\.appActions) private var actions
    @Environment(AppStore.self) private var store
    @LocalState private var key = ""
    @LocalState private var submission: String?
    @LocalState private var confirmingClear = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) { keyField; buttons }
                VStack(alignment: .leading, spacing: 10) { keyField; buttons }
            }
            if let submission, let reply = store.results[submission], !reply.ok {
                NoteText("\(source.rawValue) · \(reply.text)", color: Palette.warning)
            }
        }
        .disabled(!store.online)
        .alert("从登录钥匙串清除 AA API Key？", isPresented: $confirmingClear) {
            Button("取消", role: .cancel) {}
            Button("清除", role: .destructive) { send(Cmd.setIQKey("", source: .aa)) }
        }
        .onChange(of: submission.flatMap { store.results[$0] }) { _, reply in
            if reply?.ok == true { key = ""; submission = nil }
        }
        .onDisappear { key = "" }
    }

    private var keyField: some View {
        let name = source == .aa ? "AA API Key" : "ASL 订阅 Key"
        return SecureField(name, text: $key, prompt: Text(name + (keySet ? "（已保存）" : "")))
            .fieldWell()
            .frame(minWidth: 190, maxWidth: 420)
            .onSubmit(saveKey)
            .onChange(of: key) { _, _ in submission = nil }
    }

    private var buttons: some View {
        HStack(spacing: 8) {
            if source == .aa && keySet {
                Button("清除") { confirmingClear = true }
                    .glassButtonStyle()
                    .help("从登录钥匙串清除 AA API Key")
            }
            Button("保存", action: saveKey)
                .glassButtonStyle()
                .disabled(key.trimmed.isEmpty)
            Button {
                send(Cmd.refreshIQ(source, key: key.trimmed))
            } label: {
                Label("立即读取", systemImage: "arrow.clockwise")
            }
            .glassButtonStyle(prominent: true)
        }
        .fixedSize()
    }

    /// Sends the key only when a new one was typed.
    private func saveKey() {
        let value = key.trimmed
        guard !value.isEmpty else { return }
        send(Cmd.setIQKey(value, source: source))
    }

    private func send(_ request: Cmd.Payload) {
        let id = Cmd.newID(source.rawValue.lowercased())
        submission = id
        var command = request
        command["id"] = id
        actions.send(command)
    }
}

private struct IQTable: View {
    let rows: [IQRow]
    let scoreTitle: String

    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 0) {
            GridRow {
                header("#")
                header("模型")
                header("厂商")
                header(scoreTitle).gridColumnAlignment(.trailing)
            }
            .padding(.bottom, 6)
            ForEach(rows) { row in
                Hairline()
                GridRow {
                    Text(row.rank)
                        .font(.system(size: 12.5).monospacedDigit())
                        .foregroundStyle(Palette.text3)
                    Text(row.name)
                        .foregroundStyle(Palette.text)
                        .lineLimit(1)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Text(row.vendor)
                        .foregroundStyle(Palette.text2)
                        .lineLimit(1)
                    Text(row.score)
                        .font(.figure(14))
                        .foregroundStyle(Palette.text)
                        .fixedSize()
                }
                .font(.system(size: 13))
                .padding(.vertical, 7)
            }
        }
    }

    private func header(_ text: String) -> some View {
        Text(text).font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.text3)
    }
}
