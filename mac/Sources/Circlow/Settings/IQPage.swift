import SwiftUI

/// 模型智商: the API key, a manual read, and the score table.
struct IQPage: View {
    let model: IQModel
    @Environment(\.appActions) private var actions
    @LocalState private var key = ""
    @Environment(AppStore.self) private var store
    @LocalState private var submission: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageTitle("模型智商")
            if let submission, let reply = store.results[submission], !reply.ok {
                NoteText(reply.text, color: Palette.warning)
            }

            SectionCard(title: "API Key") {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 10) { keyField; buttons }
                    VStack(alignment: .leading, spacing: 10) { keyField; buttons }
                }
                NoteText(model.info, color: Palette.text2)
                NoteText(model.pick)
            }

            if !model.models.isEmpty {
                SectionCard(title: "模型分数") {
                    IQTable(rows: model.models)
                }
            } else if !model.empty.isEmpty {
                Text(model.empty)
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.text3)
                    .frame(maxWidth: .infinity, minHeight: 80)
                    .glassCard(radius: 16)
            }
        }
        .onChange(of: submission.flatMap { store.results[$0] }) { _, reply in
            if reply?.ok == true { key = ""; submission = nil }
        }
    }

    private var keyField: some View {
        SecureField("API Key", text: $key, prompt: Text(model.keySet ? "已保存（留空不变）" : "填写 API Key"))
            .fieldWell()
            .frame(minWidth: 220, maxWidth: 420)
            .onSubmit(saveKey)
            .onChange(of: key) { _, _ in submission = nil }
    }

    private var buttons: some View {
        HStack(spacing: 8) {
            Button("保存", action: saveKey)
                .glassButtonStyle()
                .disabled(key.trimmed.isEmpty)
            Button {
                saveKey()
                actions.send(Cmd.refreshIQ)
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
        let id = Cmd.newID("iq")
        submission = id
        var command = Cmd.setIQKey(value)
        command["id"] = id
        actions.send(command)
    }
}

private struct IQTable: View {
    let rows: [IQRow]

    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 0) {
            GridRow {
                header("#")
                header("模型")
                header("厂商")
                header("分数").gridColumnAlignment(.trailing)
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
