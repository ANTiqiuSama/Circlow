# 环流 macOS: app ⇄ engine protocol

The macOS app is two processes in one bundle:

- **Circlow** (Swift, `mac/`): menu bar items, the click-to-open panel, the
  settings window, notifications. It knows nothing about quotas.
- **circlow-engine** (Python, `mac_engine.py`, the same code the Windows tray
  runs): reads every source, keeps the history, and tells the app what to show.

The app starts the engine as a child: `Contents/MacOS/circlow-engine --engine`
in the bundle; in development `CIRCLOW_ENGINE_CMD` (a shell command, e.g.
`python3 -X utf8 /path/mac_menu.py --engine`) overrides it. The engine quits
when its stdin closes (the app quit or crashed). If the engine exits
unexpectedly, the app starts it again after 2 s, 4 s, 8 s … (max 60 s).
Exit code 3 means another copy of 环流 is already running: the app quits
without restarting it. The engine writes its own log; its stderr can be
appended to `~/Library/Application Support/Circlow/engine-stderr.log`.

Both directions are **UTF-8 JSON, one object per line** (`\n`-terminated, no
pretty printing). Unknown fields and unknown `type`/`cmd` values are ignored,
so either side can grow. All text is display-ready Chinese: the app never
formats numbers itself except where a field says so. Colours are `"#rrggbb"`.
Times are Unix seconds (float).

## Engine → app (stdout)

| `type`    | when                                    | fields |
|-----------|-----------------------------------------|--------|
| `hello`   | first line                              | `version` (1), `pid` |
| `icon`    | an item's menu bar picture changed      | `key`, `png` (base64 PNG, template by default, original colors when the template flag is false), `scale` (pixels per point; the picture is `height/scale` = 16 pt tall) |
| `state`   | something visible changed (≤ 1 per s)   | see below |
| `notify`  | a notice to post                        | `title`, `body` |
| `result`  | reply to a command that carried an `id` | `id`, `ok` (bool), `text` |
| `restart` | the source switches changed             | — the app relaunches itself (`/usr/bin/open -n <bundle>` after 1 s) and quits |
| `quit`    | the engine is ending on purpose         | — the app quits |

### `state`

```jsonc
{
  "type": "state",
  "now": 1764660000.0,
  "items": [                        // left-to-right order in the menu bar
    {
      "key": "codex",               // stable id; NSStatusItem autosaveName "Circlow.<key>"
      "name": "Codex",
      "color": "#7aa2f7",           // the source's accent (dots, bars)
      "visible": true,              // false: keep the item but hide it
      "panel": true,                // a click opens the panel; false: a click opens the menu
      "tip": "",                    // tooltip; empty = none
      "menu": {                     // use compact as the menu heading, fall back to summary on older engines
        "summary": "Codex · 剩余 62%",
        "compact": "Codex · 5 小时 62% · 每周 80%",  // one-line context menu heading
        "lines": ["5 小时 剩余 62% · 2 小时后重置", "每周 剩余 80% · 周四 09:00 重置"],
        "speed": "最近 TPS 41.2",
        "updated": "更新 12-02 14:20 · 30 秒后刷新",
        "error": "",
        "sync": ""
      }
    }
  ],
  "panel": null,                    // the open panel's model (see below), only while the app says one is open
  "settings": null                  // the settings window's data (see below), only while it is open
}
```

### `panel`

The panel of the item the app reported with `{"cmd":"panel"}`. Hide every
empty string, empty list and null.

```jsonc
{
  "provider": "codex",
  "title": "Codex",
  "color": "#7aa2f7",
  "status": "2 个在工作",
  "tone": "live",                   // live | idle | stale | error | paid | blocked
  "tone_color": "#74d9ec",
  "tokens": "1.2B · $97.3",         // today's tokens and their cost beside the status
  "banner": "",                     // a notice line (Codex announcement, recent report or 24 h forecast of at least 50 %)
  "banner_alert": "",               // non-empty: the banner is highlighted, this is its badge
  "intel": [{"name": "GPT-5.5", "score": "71", "color": "#…", "running": true}],
                                    // the three best AA Intelligence Index scores among usable makers, one per maker
  "intel_note": "AA 智能",            // source (the panel shows a glyph, and "旧" after " · "), or status when scores are unavailable
  "quota_reset": "明天 08:00 前重置",  // an announced deadline replaces the generic notice
  "reset_announced": true,          // live official automatic Codex reset, even before its time is known
  "shared_reset": false,            // true only if two windows share one deadline beside the source title
  "columns": [                      // quota windows, at most 3, then TPS
    {"label": "2 小时 10 分", "name": "每周", "reset_at": 1764667800.0, "window_seconds": 604800,
     "value": "62", "unit": "%", "fraction": 0.62,
     "plan_label": "明天 08:00 前重置", "plan_hint": "周额度 · 官方预告 明天 08:00 前重置",
     "estimate": "重置时约剩 24%", "estimate_short": "届时约剩 24%", "estimate_first": false,
     "note": "", "color": "#…", "tone": ""}   // tone: "" | active | paid | blocked | warning | low | muted | scheduled
    // label: the countdown to the reset (or the window's name when none is known);
    // name: the window's own name, omitted when it equals label;
    // reset_at: when it resets, omitted when unknown. The ring prioritizes empty and low
    // windows and skips muted ones. Low, muted and scheduled bars show remaining balance directly.
    // For an announced automatic Codex reset, or Claude's dated reset card, reset_at uses the earlier of the
    // account reset and the announcement deadline. This does not change history.
    // plan_label replaces the usual caption (empty for a reset card: the countdown stays).
    // tag: "重置卡" when the countdown runs to a reset card's last moment; drawn on a rounded tint before the countdown.
    // With a shared reset it names the window instead.
    // Optional exhausts_at is a Unix timestamp only for depletion before reset_at.
    // The announced Codex reset panel uses it for the live usable duration.
    // lasts_until_reset is true only for a projected balance at reset.
    // When both fields are absent, never infer usable time from reset_at.
    // Other layouts can show estimate_short beside the amount.
    // plan_hint and estimate provide full hover and accessibility text. estimate_first marks
    // only the earliest projected runout, independent of the low balance threshold.
    // window_seconds: the window's length, omitted when unknown. The app compares `fraction` with the share of
    // the window still left: the bar's middle is an even pace, past it is to spare. No bar without both.
  ],
  "tps": {"label": "TPS", "value": "41.2", "unit": "tok/s", "note": "本机 5.1", "delay": "首字 1.1 秒"},   // or null
                                    // delay: how long recent replies waited for their first output, which the rate
                                    // leaves out (Claude Code); empty when unknown. Shown only where it fits
  "extra": {"label": "今日 token", "value": "12.4", "unit": "M", "note": "3.43B Credits"},   // or null
                                    // a model's score has "glyph": "scores", drawn for the dot; label is then the model, name says whose index
                                    // MiMo: the account's tokens today with their Credits as the note
                                    // ("今日 Credits" and no note while the tokens are unknown); Grok: its IQ
  "forecast": "按当前速度可用到重置", "forecast_tone": "ok", "forecast_color": "#…",
                                    // old figures are not announced; a signed-out source says so here
  "hints": [{"kind": "wait", "text": "…", "color": "#…"}],
  "bubbles": [{"key": "c1", "title": "重构设置页", "doing": "编辑 settings_view.py", "detail": "",
               "color": "#…", "live": true, "waiting": "", "count": 1, "focus": true}],
  "chart": {                        // remaining % over time, or null
    "start": 0, "end": 0, "now": 0,
    "order": ["codex", "codex:secondary"],      // picker order, stable across refreshes
    "alternatives": [ /* same fields as series, additional periods of each model */ ],
    "series": [{"key": "codex", "group": "Codex", "period": "5 小时", "window_minutes": 300,
                "stale": false, "label": "5 小时", "color": "#…", "idle": false,
                "points": [[1764650000.0, 80.0], [1764660000.0, 62.0]],
                "forecast": [[1764660000.0, 62.0], [1764670000.0, 40.0]],
                "rate": 11.0, "reset_at": 1764680000.0}]   // % per hour (null when idle or flat), next reset or null:
                                    // the app redraws the forecast when a hover widens the view (start/end are its opening span)
  }
}
```

### `settings`

Sent only while the window is open. `page` echoes what the app asked for.

```jsonc
{
  "page": "overview",
  "notice": "",                                       // e.g. "✓ 已自动保存", shown briefly in the footer
  "overview": {
    "metrics": [{"title": "预计用尽", "value": "约 2 小时后用完", "caption": "Codex · 每周 · …", "color": "#…", "key": "codex"}],
                                    // no "in use" tile: the source cards' chips say which one works
    "hidden": "",                                     // e.g. "菜单栏隐藏了 1 个来源图标"
    "sources": [                                      // 剩余额度, one row per source
      {"key": "codex", "name": "Codex", "color": "#…", "working": true,
       "note": "使用中", "warn": false,
       "rows": [{"label": "5 小时", "tag": "", "value": "62%", "fraction": 0.62, "warn": false,
                 "reset_at": 1764667800.0, "window_seconds": 18000}]}   // both omitted when unknown
    ],
    "activity": {                                     // output tokens, stacked by source
      "range": 30, "ranges": [[30, "30 分钟"], [180, "3 小时"], [1440, "24 小时"]],
      "step": 60,                                     // seconds per bucket
      "start": 0, "end": 0,
      "series": [{"key": "codex", "name": "Codex", "color": "#…", "values": [0, 12, 40]}],
      "total": "近 30 分钟 82K tokens"
    },
    "burn": {…},                                      // the panel's `chart` (every model's remaining quota and
                                                      //   its pace), under the 额度变化 / 预计用尽 figures; or null
    "daily": {                                        // every token per day, stacked by source, 14 days
      "note": "近 14 天 · 本机",
      "days": [{"date": "12-02", "label": "今天", "total": "1.2B", "values": {"codex": 123456}}],
      "series": [{"key": "codex", "name": "Codex", "color": "#…"}]
    }
  },
  "detail": {                                         // the source the app asked for, or null
    "key": "codex", "name": "Codex", "color": "#…",
    "status": "正常", "status_color": "#…",
    "options": [["codex", "Codex"], ["claude", "Claude"]],     // switcher
    "windows": [{"title": "5 小时", "value": "62%", "fraction": 0.62, "reset": "12-02 16:30 重置 · 2 小时后", "warn": false}],
    "forecast": "", "forecast_color": "#…",
    "metrics": [{"title": "今日输出 · 本机", "value": "1.2M tokens", "caption": ""}],
    "groups": [{"title": "读取", "rows": [{"label": "自动刷新", "value": "30 秒后", "warn": false}]}]
  },
  "sources": {
    "env_note": "",                                   // CIRCLOW_PROVIDERS warning
    "switches": [{"key": "mimo", "name": "小米 MiMo", "color": "#…", "enabled": true, "state": "已登录 · 套餐 …"}],
    "menu_bar": [{"key": "codex", "name": "Codex", "on": true}],   // only enabled sources
    "mimo": {"logged_in": true, "login_running": false, "result": "", "can_login": true,
             "manual": {"total": "60B", "end": "2026-12-31", "used": "", "name": ""}},
    "health": [{"name": "Codex", "value": "正常 · 30 秒前读取", "warn": false}]
  },
  "iq": {
    "key_set": true,                                  // never the key itself
    "info": "AI Stupid Level · …",
    "aa_key_set": true,
    "aa_info": "本机已配置 · …",
    "aa_models": [{"rank": "1", "name": "Model Max", "vendor": "…", "score": "— / 61"}],
    "models": [{"rank": "1", "name": "GPT-5.5", "vendor": "OpenAI", "score": "71"}],
    "empty": "正在等待读取编程榜…"
  },
  "tasks": {
    "herdr": true, "herdr_text": "状态：… · 3 个窗格 …",
    "summary": {"enabled": false, "url": "", "key_set": false, "model": "", "env_note": ""},
    "agents": [{"name": "…", "detail": "…", "color": "#…", "live": true}]
  },
  "general": {
    "startup": true,
    "cadence": [{"key": "codex", "name": "Codex", "color": "#…", "idle": "5 分钟", "active": "1 分钟", "hover": "20 秒", "next": "30 秒后"}],
    "cadence_note": "…",
    "sync": "未开启",
    "codex": {"rows": [{"label": "Codex App", "value": "26.1209.22210"}, {"label": "本地桥接", "value": "正常", "warn": false}],
              "busy": false, "pending": false, "note": "…"}      // codex_upkeep; omitted without Codex
  }
}
```

## App → engine (stdin)

Any command may carry `"id"`; the engine then answers with a `result`.

| `cmd`             | fields | effect |
|-------------------|--------|--------|
| `panel`           | `provider` (string or null) | the panel shown (null: closed); that source reads at the fastest tier |
| `menu`            | `provider`, `open` (bool) | an item's menu opened/closed; same as above |
| `settings`        | `open` (bool), `page`, `detail` (source or null), `range` (minutes) | the window opened/closed/changed page; `settings` is sent while open |
| `refresh`         | `providers` (list or null = all) | read now |
| `open_source`     | `provider` | open the source's app / CLI |
| `open_session`    | `key` (a bubble's) | open that task's session where the user can answer (herdr pane, Codex thread, Claude desktop session) |
| `merge`           | `first`, `second` (bubble keys) | one bubble dropped on another: they become one task |
| `split`           | `key` | a merged bubble goes back to separate ones (only when `count` > 1) |
| `set_sources`     | `changes` ({key: bool}) | save switches; the engine answers `restart` |
| `set_menu_bar`    | `keys` (list) | which enabled sources get an icon |
| `set_startup`     | `on` | open at login (LaunchAgent) |
| `set_herdr`       | `on` | herdr adapter |
| `set_summary`     | `enabled`, `url`, `model`, `key` (string; omitted or null = keep the saved key) | task naming |
| `test_summary`    | — (`id` expected) | tests the saved task-naming endpoint; `result.text` says how it went |
| `set_iq_key`      | `key` | the model-IQ API key |
| `refresh_iq`      | optional `key` | save a new ASL key if supplied and refresh coding scores |
| `set_aa_key`      | `key` | save in the login Keychain, empty string explicitly removes it |
| `refresh_aa`      | optional `key` | save if supplied, read Artificial Analysis and reply asynchronously |
| `mimo_login`      | — | opens the MiMo login browser window |
| `mimo_logout`     | — | forgets the MiMo session |
| `save_mimo_manual`| `total`, `end`, `used`, `name` | manual MiMo plan |
| `test_notify`     | — | posts a test notice (comes back as `notify`) |
| `open_data_folder`| — | reveals the data folder in Finder |
| `codex_update`    | — | update Codex now (codex_upkeep: app, its app-server daemon, the bridge) |
| `quit`            | — | the engine saves, sends `quit` and exits |

## Connection and preferences

The optional boolean field `template` on icon messages defaults to true. The client sends `codex_options` with one or more boolean fields from `discover`, `auto_update`, `follow_model` and `snooze` (one hour). The general settings reply carries the first three fields. Automatic updates and model changes default to off. Writes can carry a request id. A missing acknowledgement is not success. After reconnect only request the open surfaces again.

The sources page receives a boolean `pinned` on each menu bar item. Send `set_pin` with `provider` and a boolean `on` to keep a chosen icon visible when quota runs out.
