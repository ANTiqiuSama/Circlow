import SwiftUI

/// 常规: open at login, refresh cadence, sync, tools, quit.
struct GeneralPage: View {
    let model: GeneralModel
    @Environment(\.appActions) private var actions

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            PageTitle("常规")
            let info = Bundle.main.infoDictionary ?? [:]
            let version = info["CFBundleShortVersionString"] as? String ?? "开发版"
            let build = info["CFBundleVersion"] as? String ?? "local"
            let commit = info["CirclowCommit"] as? String ?? "local"
            NoteText("环流 " + version + "  ·  " + build + "  ·  " + commit)

            SectionCard {
                OptimisticSwitchRow(title: "开机自启", remote: model.startup) { on in
                    actions.send(Cmd.setStartup(on))
                }
                if !model.sync.isEmpty {
                    Hairline()
                    LabeledValueRow(row: syncRow)
                }
            }

            if !model.cadence.isEmpty || !model.cadenceNote.isEmpty {
                SectionCard(title: "刷新节奏") {
                    if !model.cadence.isEmpty {
                        CadenceTable(rows: model.cadence)
                    }
                    NoteText(model.cadenceNote)
                }
            }

            if let codex = model.codex {
                SectionCard(title: "Codex") {
                    ForEach(codex.rows) { row in
                        if row.id > 0 { Hairline() }
                        LabeledValueRow(row: row)
                    }
                    OptimisticSwitchRow(title: "发现其他设备的新模型", remote: codex.discover) { on in
                        actions.send(["cmd": "codex_options", "discover": on])
                    }
                    OptimisticSwitchRow(title: "空闲后自动更新并重启 Codex", remote: codex.automatic) { on in
                        actions.send(["cmd": "codex_options", "auto_update": on])
                    }.disabled(!codex.discover)
                    OptimisticSwitchRow(title: "自动跟随新的 Astra 默认模型", remote: codex.follow) { on in
                        actions.send(["cmd": "codex_options", "follow_model": on])
                    }
                    if codex.pending && codex.automatic && !codex.busy {
                        Button("推迟一小时") { actions.send(["cmd": "codex_options", "snooze": true]) }
                    }
                    if codex.pending || codex.busy {
                        Button {
                            actions.send(Cmd.codexUpdate)
                        } label: {
                            Label(codex.busy ? "正在更新…" : "立即更新", systemImage: "arrow.down.circle")
                        }
                        .glassButtonStyle()
                        .disabled(codex.busy)
                    }
                    NoteText(codex.note)
                }
            }

            SectionCard(title: "工具") {
                FlowLayout(spacing: 10, lineSpacing: 10) {
                    Button {
                        actions.send(Cmd.testNotify)
                    } label: {
                        Label("测试通知", systemImage: "bell.badge")
                    }
                    .glassButtonStyle()
                    Button {
                        actions.send(Cmd.openDataFolder)
                    } label: {
                        Label("打开数据文件夹", systemImage: "folder")
                    }
                    .glassButtonStyle()
                    Button {
                        actions.send(Cmd.refresh(nil))
                    } label: {
                        Label("立即刷新全部", systemImage: "arrow.clockwise")
                    }
                    .glassButtonStyle()
                }
            }

            HStack {
                Spacer()
                Button(role: .destructive) {
                    actions.quitAll()
                } label: {
                    Label("退出全部", systemImage: "power")
                }
                .circlowButton(.danger)
            }
        }
    }

    private var syncRow: LabeledValue {
        var row = LabeledValue(.null)
        row.label = "同步"
        row.value = model.sync
        return row
    }
}

/// The cadence per source: a table when it fits, stacked rows otherwise.
private struct CadenceTable: View {
    let rows: [CadenceRow]

    var body: some View {
        ViewThatFits(in: .horizontal) {
            table
            stacked
        }
    }

    private var table: some View {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 0) {
            GridRow {
                header("来源")
                header("空闲")
                header("使用中")
                header("打开时")
                header("下次")
            }
            .padding(.bottom, 6)
            ForEach(rows) { row in
                Hairline()
                GridRow {
                    HStack(spacing: 7) {
                        ColorDot(color: .hex(row.color), size: 7)
                        Text(row.name).foregroundStyle(Palette.text).lineLimit(1)
                    }
                    figure(row.idle)
                    figure(row.active)
                    figure(row.hover)
                    Text(row.next).foregroundStyle(Palette.text2).lineLimit(1)
                }
                .font(.system(size: 13))
                .padding(.vertical, 7)
            }
        }
        .fixedSize(horizontal: true, vertical: false)
    }

    private var stacked: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(rows) { row in
                if row.id > 0 { Hairline() }
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 7) {
                        ColorDot(color: .hex(row.color), size: 7)
                        Text(row.name).foregroundStyle(Palette.text).lineLimit(1)
                    }
                    Text(stackedLine(row))
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(Palette.text2)
                        .fixedSize(horizontal: false, vertical: true)
                    NoteText(row.next)
                }
                .padding(.vertical, 7)
            }
        }
    }

    private func stackedLine(_ row: CadenceRow) -> String {
        [("空闲", row.idle), ("使用中", row.active), ("打开时", row.hover)]
            .filter { !$0.1.isEmpty }
            .map { "\($0.0) \($0.1)" }
            .joined(separator: " · ")
    }

    private func header(_ text: String) -> some View {
        Text(text).font(.system(size: 11, weight: .semibold)).foregroundStyle(Palette.text3)
    }

    private func figure(_ text: String) -> some View {
        Text(text.isEmpty ? "—" : text)
            .font(.system(size: 13).monospacedDigit())
            .foregroundStyle(Palette.text)
            .lineLimit(1)
    }
}
