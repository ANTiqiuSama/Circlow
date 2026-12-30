import AppKit

// Writing to the engine after it died must fail with EPIPE, not kill the app.
signal(SIGPIPE, SIG_IGN)

// `Circlow --smoke` (CI): AppKit can make a status item here; no engine, no windows.
if CommandLine.arguments.contains("--smoke") {
    MainActor.assumeIsolated {
        NSApplication.shared.setActivationPolicy(.accessory)
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        let ok = item.button != nil && engineStateSmoke() && chartSmoke() && menuSmoke() && insightSmoke() && quotaPlanSmoke()
        NSStatusBar.system.removeStatusItem(item)
        print(ok ? "SwiftUI menu bar smoke passed" : "SwiftUI menu bar smoke failed")
        exit(ok ? 0 : 1)
    }
}

@MainActor
private func quotaPlanSmoke() -> Bool {
    let active = ChartSeries(JSON(any: ["key": "codex:weekly", "reset_at": 1500]))
    guard Burn.tag([active], now: 1000, planned: "codex") == nil,
          Burn.tag([active], now: 1000, planned: "claude") != nil else { return false }
    let short: [String: Any] = ["name": "5 小时", "value": "23", "fraction": 0.23, "reset_at": 1500,
                                "plan_label": "5h · 23:50 重置", "estimate": "预计 23:41 用完",
                                "estimate_short": "约 23:41 用完", "estimate_first": true]
    let week: [String: Any] = ["name": "每周", "value": "60", "fraction": 0.6, "reset_at": 2000,
                               "plan_label": "明天 08:00 前重置", "estimate": "重置时约剩 35%",
                               "plan_hint": "周额度 · 官方预告 明天 08:00 前重置", "estimate_short": "届时约剩 35%"]
    let panel = PanelModel(JSON(any: ["columns": [short, week], "quota_reset": "明天 08:00 前重置",
                                      "tps": ["label": "TPS", "value": "70", "delay": "首字 1.1 秒"]]))
    let columns = PanelTop.readings(panel).map(\.column)
    guard !panel.sharedReset, columns.map(\.planLabel) == ["5h · 23:50 重置", panel.quotaReset],
          columns.last?.planHint.contains("官方预告") == true,
          columns.map(\.estimateShort) == ["约 23:41 用完", "届时约剩 35%"],
          columns.map(\.estimate) == ["预计 23:41 用完", "重置时约剩 35%"],
          columns.map(\.estimateFirst) == [true, false], PanelTop.spareTPS(panel)?.delay == "首字 1.1 秒",
          QuotaRing.focus(columns, now: 1000)?.resetAt == 1500 else { return false }
    let both = PanelModel(JSON(any: ["columns": [["plan_label": "5h"], ["plan_label": "每周"]],
                                     "quota_reset": "23:50 前重置", "shared_reset": true]))
    guard both.sharedReset, both.quotaReset == "23:50 前重置",
          PanelTop.readings(both).map(\.column.planLabel) == ["5h", "每周"] else { return false }
    let card = PanelModel(JSON(any: ["columns": [["label": "2天18小时", "name": "每周", "tag": "重置卡", "plan_label": "",
                                                  "estimate": "重置时约剩 46%"]]]))
    guard let held = PanelTop.readings(card).first?.column, held.tag == "重置卡", held.planLabel.isEmpty,
          held.hasPlan else { return false }
    var low = columns[0]
    low.tone = "low"
    let regular = QuotaRing(columns: [low], grown: true)
    let notified = QuotaRing(columns: [low], grown: true, announcementColor: Palette.accent)
    guard regular.ringColor(low) == Palette.warning,
          notified.ringColor(low) == Palette.accent else { return false }
    var announced = panel
    announced.provider = "codex"
    guard announced.showsResetDuration, !card.showsResetDuration else { return false }
    announced.columns.removeLast()
    announced.columns[0].resetAt = 40000
    announced.columns[0].exhaustsAt = 27100
    let reading = AnnouncedResetView.reading(announced.columns[0], now: 1000)
    guard announced.showsResetDuration, reading.hours == 10, reading.minutes == 50,
          reading.compact == "10小时50分", reading.caption.hasSuffix("用完") else { return false }
    let nearlyEmpty = AnnouncedResetView.reading(announced.columns[0], now: 27090)
    guard nearlyEmpty.caption == "即将用完", nearlyEmpty.urgent, nearlyEmpty.compact == "3小时36分",
          AnnouncedResetView.reading(announced.columns[0], now: 27100).caption.isEmpty else { return false }
    announced.columns[0].exhaustsAt = 40000
    guard AnnouncedResetView.reading(announced.columns[0], now: 1000).caption.isEmpty else { return false }
    announced.columns[0].exhaustsAt = nil
    let unknown = AnnouncedResetView.reading(announced.columns[0], now: 1000)
    guard unknown.caption.isEmpty, unknown.compact == reading.compact else { return false }
    announced.columns[0].lastsUntilReset = true
    announced.columns[0].estimate = "重置时约剩 35%"
    let covered = AnnouncedResetView.reading(announced.columns[0], now: 1000)
    guard covered.caption == "重置时约剩 35%", covered.compact == reading.compact,
          AnnouncedResetView.reading(announced.columns[0], now: 36400).compact == "1小时",
          AnnouncedResetView.reading(announced.columns[0], now: 39999).compact == "1分钟",
          AnnouncedResetView.reading(announced.columns[0], now: 40000).message == "等待更新" else { return false }
    announced.columns[0].resetAt = nil
    guard AnnouncedResetView.reading(announced.columns[0], now: 1000).message == "尚未开始" else { return false }
    announced.columns[0].tag = "重置卡"
    guard !announced.showsResetDuration else { return false }
    announced.columns[0].tag = ""
    announced.tone = "stale"
    guard !announced.showsResetDuration else { return false }
    let legacy = PanelModel(JSON(any: ["columns": [["label": "3小时", "value": "48"]]]))
    return legacy.quotaReset.isEmpty && PanelTop.readings(legacy).first?.column.hasPlan == false
}

@MainActor
private func insightSmoke() -> Bool {
    var panel = PanelModel(JSON(any: [
        "banner": "Codex 重置", "banner_alert": "官方预告", "forecast": "预计剩余 1%",
        "hints": [["kind": "stuck", "text": "等待确认"]],
        "intel_note": "AA 智能 · 旧",
        "intel": [["name": "Astra", "score": "61"], ["name": "Gemini", "score": "59"], ["name": "Grok", "score": "34"]]
    ]))
    let rows = Insight.list(panel)
    guard rows.count == 3, rows.first?.id == "banner", rows[1].urgent, rows[2].id == "iq",
          rows[2].badge == "旧", rows[2].text.hasPrefix("AA 智能"), rows[2].scores.map(\.score) == ["61", "59", "34"] else { return false }
    panel.intel = []
    panel.intelNote = "设置 AA API Key"
    guard Insight.list(panel).last?.badge == panel.intelNote else { return false }
    panel.intelNote = ""
    guard Insight.list(panel).count == 2 else { return false }
    let iq = IQModel(JSON(any: ["aa_key_set": true, "aa_info": "AA", "aa_models": [["name": "Astra", "score": "79 / 85"]]]))
    guard iq.aaKeySet, !iq.keySet, iq.aaInfo == "AA", iq.aaModels.first?.score == "79 / 85", iq.models.isEmpty
    else { return false }
    let refresh = Cmd.refreshIQ(.aa, key: "example")
    let clear = Cmd.setIQKey("", source: .aa)
    return refresh["cmd"] as? String == "refresh_aa" && refresh["key"] as? String == "example"
        && Cmd.refreshIQ(.aa)["key"] == nil && Cmd.refreshIQ(.asl)["cmd"] as? String == "refresh_iq"
        && clear["cmd"] as? String == "set_aa_key" && clear["key"] as? String == ""
}

@MainActor
private func menuSmoke() -> Bool {
    let actions = AppActions()
    let controller = StatusBarController(store: AppStore(), actions: actions)
    let model = StatusItemModel(JSON(any: ["key": "codex", "menu": [
        "compact": "Codex · 每周 1%", "summary": "old", "lines": ["quota"], "error": "diagnostic"
    ]]))
    let menu = controller.buildMenu(key: "codex", model: model)
    let rows = menu.items.filter { !$0.isSeparatorItem }
    guard rows.map(\.title) == ["Codex · 每周 1%", "额度详情…", "立即刷新", "打开来源", "设置…", "退出环流"],
          !rows[0].isEnabled, rows.dropFirst().allSatisfy({ $0.isEnabled && $0.representedObject as? String == "codex" })
    else { return false }
    var detail: String?
    actions.openSettingsHandler = { _, key in detail = key }
    menu.performActionForItem(at: menu.index(of: rows[1]))
    return detail == "codex" && MenuInfo(JSON(any: ["summary": "legacy"])).compact == "legacy"
}

/// Replay replies from a disconnected engine without running providers or writing settings.
@MainActor
private func engineStateSmoke() -> Bool {
    let state = AppStore()
    let update = JSON(any: ["items": [["key": "codex"]]])
    state.applyState(update)
    let first = state.beginWrite("iq-1")
    state.disconnected(retry: 2)
    guard !state.online, state.pendingWrites.isEmpty, state.results[first]?.ok == false else { return false }
    state.applyState(update)
    state.applyResult(JSON(any: ["id": first, "ok": true]))
    guard state.online, state.results[first]?.ok == false, !state.commandWarning.isEmpty else { return false }
    let a = state.beginWrite(nil), b = state.beginWrite(nil)
    state.applyResult(JSON(any: ["id": a, "ok": false, "text": "test"]))
    state.applyResult(JSON(any: ["id": b, "ok": true]))
    guard state.commandWarning.contains("test") else { return false }
    let retry = state.beginWrite("iq-2")
    state.applyResult(JSON(any: ["id": retry, "ok": true]))
    state.disconnected(retry: 2)
    return state.commandWarning.isEmpty && state.results[retry]?.ok == true && state.pendingWrites.isEmpty
}

@MainActor
private func chartSmoke() -> Bool {
    let short: [String: Any] = ["key": "short", "group": "X", "period": "5h", "window_minutes": 300, "points": [[20000, 14]]]
    let week: [String: Any] = ["key": "week", "group": "X", "period": "7d", "window_minutes": 10080,
                               "points": [[19000, 0], [19000, 100], [20000, 98]], "idle": true, "rate": 5]
    let chart = PanelChart(JSON(any: ["series": [short], "alternatives": [week], "order": ["week", "short"]]))
    guard chart.options.map(\.key) == ["week", "short"], chart.choices(selected: "").first?.key == "short",
          chart.choices(selected: "week").first?.key == "week", chart.inspected("missing") == nil,
          let selected = chart.inspected("week"), !selected.idle, selected.rate == nil else { return false }
    let comparison = chart.comparison(selected)
    guard comparison.map(\.key) == ["week", "short"], comparison.last?.companion == true,
          comparison.first?.color != comparison.last?.color else { return false }
    let view = Burn.View(start: 21000, end: 25000, now: 24000)
    let close = Burn.View(start: 19400, end: 20060, now: 20000)
    for (elapsed, minutes) in [(0.0, 10.0), (1.3, 30), (3, 30), (5, 120), (9, 300)] {
        let compared = Burn.comparisonView(close, options: chart.options, rested: elapsed)
        let overview = Burn.dwell(close, rested: elapsed, lines: chart.series)
        guard compared.comparing, compared.start == overview.start, compared.end == overview.end,
              compared.now - compared.start == minutes * 60, compared.axis?.top == 100 else { return false }
    }
    let weekly = ChartSeries(JSON(any: ["key": "codex:weekly", "points": [[19400, 64], [20010, 53]], "rate": 2]))
    let detail = Burn.focusedView(close, line: weekly, rested: 0)
    let recorded = Burn.points(weekly, in: detail)
    guard detail.now == 20010, detail.end == detail.now, detail.now - detail.start == 600,
          recorded.history.last?.value == 53, recorded.projection.isEmpty, recorded.exhausts == nil,
          let scale = detail.axis, Burn.ticks(scale, values: []) == [65, 60, 55, 50],
          scale.position(65) == 0, scale.position(50) == 1,
          Burn.focusedView(close, line: selected, rested: 9).axis?.top == 100 else { return false }
    let middle = Burn.comparisonView(close, options: chart.options, rested: 0.6)
    guard middle.start < close.start, middle.start > 18200, middle.axis != nil else { return false }
    let opened = Date(timeIntervalSince1970: 20000)
    let shown = Burn.comparisonView(close, options: chart.options, rested: 2)
    var zoom = Burn.Zoom()
    zoom.inspect(1300 / 1980, in: shown, at: opened.addingTimeInterval(2))
    guard zoom.paused, zoom.frozen == shown, zoom.sampleTime == 19500,
          zoom.elapsed(since: opened, at: opened.addingTimeInterval(12)) == 2 else { return false }
    zoom.inspect(800 / 1980, in: middle, at: opened.addingTimeInterval(12))
    guard zoom.sampleTime == 19000 else { return false }
    zoom.resume(at: opened.addingTimeInterval(12))
    return !zoom.paused && zoom.sampleTime == nil && zoom.frozen == nil
        && zoom.elapsed(since: opened, at: opened.addingTimeInterval(13)) == 3
        && selected.points.last(where: { $0.time <= 19000 })?.value == 100
        && Burn.points(selected, in: view).history.isEmpty
}

// Text selections are graphite, not system blue (this app's own defaults
// domain; read by AppKit when the application starts). The accent itself
// stays the system's: a graphite accent (AppleAccentColor -1) also turns
// the window's traffic lights grey. Earlier builds wrote it, so clear it.
UserDefaults.standard.removeObject(forKey: "AppleAccentColor")
UserDefaults.standard.set("0.847059 0.847059 0.862745 Graphite", forKey: "AppleHighlightColor")

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.delegate = delegate
    app.setActivationPolicy(.accessory)
    // NSApplication keeps only a weak reference to its delegate.
    withExtendedLifetime(delegate) {
        app.run()
    }
}
