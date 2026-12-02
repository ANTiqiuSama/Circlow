import AppKit
import SwiftUI

enum PanelMetrics {
    static let width: CGFloat = 420
    static let radius: CGFloat = 26
    /// Gap between the menu bar and the panel's top edge.
    static let gap: CGFloat = 6
    static let screenMargin: CGFloat = 8
}

/// A borderless, non-activating panel that keeps the frame it is given.
/// It never becomes key: Liquid Glass in a key window is drawn lighter, and
/// the card should be as dark as LumaCenter's.
final class CirclowPanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }

    /// Whether the press of the click under way reached the card.
    private var pressSeen = false
    /// The last release, to tell the same one handed over twice.
    private var lastRelease: TimeInterval = -1

    /// On macOS 26 and later the press of a click on the card often never
    /// arrives (while the status item shows pressed, the menu bar seems to
    /// keep it), only the release does, sometimes twice. A release without
    /// its press gets the press put back in front of it, so the gear and the
    /// card's other controls see a whole click.
    override func sendEvent(_ event: NSEvent) {
        switch event.type {
        case .leftMouseDown:
            pressSeen = true
        case .leftMouseUp:
            let repeated = abs(event.timestamp - lastRelease) < 0.001
            lastRelease = event.timestamp
            if !pressSeen, !repeated,
               let press = NSEvent.mouseEvent(with: .leftMouseDown, location: event.locationInWindow,
                                              modifierFlags: event.modifierFlags, timestamp: event.timestamp,
                                              windowNumber: windowNumber, context: nil,
                                              eventNumber: event.eventNumber, clickCount: max(event.clickCount, 1),
                                              pressure: 1) {
                Log.debug("card: a release without its press at \(convertPoint(toScreen: event.locationInWindow)), press put back")
                super.sendEvent(press)
            }
            pressSeen = false
            if repeated { return }
        default:
            break
        }
        super.sendEvent(event)
    }
}

/// The click-to-open card under a status item. A click on the item opens
/// it; another click on the item or a click anywhere else closes it and the
/// item returns to its normal, unpressed look. The card keeps its content
/// while hidden, so opening it again shows at once.
@MainActor
final class PanelController {
    /// The status item button of a key (nil when hidden or gone).
    var button: (String) -> NSStatusBarButton? = { _ in nil }
    /// Which of our status items the pointer is over, if any.
    var itemUnderPointer: () -> String? = { nil }

    private let store: AppStore
    private let actions: AppActions
    private var panel: CirclowPanel?
    private var monitors: [Any] = []
    private var contentHeight: CGFloat = 200
    private var positionRetries = 0
    private var retryWork: DispatchWorkItem?
    private var closing = false
    private var highlighted: NSStatusBarButton?
    /// The last press on an item that was acted on, by the click watching
    /// or by the item's own click: the other one, for the same press, then
    /// does nothing (either can come first). Also covers a click the menu
    /// bar held back arriving together with the next one.
    private var acted: (key: String, at: TimeInterval)?
    /// An item whose press the click watching acted on, while its own click
    /// has not come yet: the menu bar may hold it back and hand it over at
    /// the next click anywhere, which is then not a click on the item.
    private var held: String?
    /// The card a press outside it closed, and when: the item's own click
    /// that follows (on mouse-up) is that same press, not a new one.
    private var pressClosed: (key: String, at: TimeInterval)?
    /// The panel is ordered in invisibly first, so SwiftUI lays it out; it
    /// fades in once the open source's content has reported its height.
    private var revealed = false
    private var revealing = false
    private var revealFallback: DispatchWorkItem?
    /// Where the card was last sent (its frame mid-animation differs).
    private var target: NSRect?
    /// The last height report: which source it measured, and whether that
    /// source's panel (not the placeholder) was in it.
    private var measured: (key: String?, ready: Bool) = (nil, false)

    /// Development: `CIRCLOW_PIN=1` keeps the panel open (no outside-click close).
    private let pinned = ProcessInfo.processInfo.environment["CIRCLOW_PIN"] != nil
    private var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    private(set) var openKey: String?

    init(store: AppStore, actions: AppActions) {
        self.store = store
        self.actions = actions
    }

    func toggle(_ key: String) {
        Log.debug("panel toggle \(key): open=\(openKey ?? "-") closing=\(closing)")
        let now = ProcessInfo.processInfo.systemUptime
        // A press on the open card's own item that was not recognised as
        // one (it closed the card as a press outside it): its click must
        // not open the card again.
        if let closed = pressClosed, closed.key == key, now - closed.at < 1.0 {
            pressClosed = nil
            return
        }
        pressClosed = nil
        if held == key {
            held = nil
            if itemUnderPointer() != key { return }
        }
        if let acted, acted.key == key, now - acted.at < 0.6 { return }
        acted = (key, now)
        if openKey == key && !closing {
            close()
        } else {
            open(key)
        }
    }

    func open(_ key: String) {
        guard button(key) != nil else { return }
        let panel = self.panel ?? makePanel()
        self.panel = panel
        if closing {
            closing = false
            if store.openPanelKey == key, let frame = targetFrame(for: key) {
                // Clicked again while fading out: fade straight back in.
                openKey = key
                target = frame
                store.panelOpened = Date()
                store.panelShown = true
                setHighlight(button(key))
                installMonitors()
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = reduceMotion ? 0 : 0.12
                    panel.animator().alphaValue = 1
                    panel.animator().setFrame(frame, display: true)
                }
                actions.send(Cmd.panel(key))
                return
            }
            panel.orderOut(nil)
        }
        if !panel.isVisible { revealed = false }
        // Another source while the card is up cross-fades; otherwise no motion inside.
        let switching = revealed && store.openPanelKey != key
        openKey = key
        if switching {
            withAnimation(Motion.page) { store.openPanelKey = key }
        } else {
            store.openPanelKey = key
        }
        positionRetries = 0
        setHighlight(button(key))
        reposition()
        actions.send(Cmd.panel(key))
    }

    /// Fades out (0.14 s, drifting 4 pt up), then hides.
    func close() {
        guard openKey != nil, !closing else { return }
        openKey = nil
        store.panelShown = false
        retryWork?.cancel()
        retryWork = nil
        removeMonitors()
        setHighlight(nil)
        actions.send(Cmd.panel(nil))
        revealFallback?.cancel()
        revealFallback = nil
        target = nil
        guard let panel, panel.isVisible, revealed else {
            panel?.orderOut(nil)
            return
        }
        closing = true
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = reduceMotion ? 0 : 0.14
            panel.animator().alphaValue = 0
            panel.animator().setFrame(panel.frame.offsetBy(dx: 0, dy: reduceMotion ? 0 : 4), display: true)
        }, completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.closing else { return }
                self.closing = false
                panel.orderOut(nil)
            }
        })
    }

    /// Items changed: close when the open item is gone or hidden, else
    /// follow its button (other items may have changed width).
    func itemsChanged() {
        guard let key = openKey else { return }
        if store.item(key)?.visible != true || button(key) == nil {
            close()
        } else {
            setHighlight(button(key))
            reposition()
        }
    }

    /// Highlights once per change, as LumaCenter does.
    private func setHighlight(_ button: NSStatusBarButton?) {
        guard highlighted !== button else { return }
        highlighted?.highlight(false)
        highlighted = button
        button?.highlight(true)
    }

    // MARK: Window

    private func makePanel() -> CirclowPanel {
        let panel = CirclowPanel(
            contentRect: NSRect(x: 0, y: 0, width: PanelMetrics.width, height: contentHeight),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: true)
        panel.isFloatingPanel = true
        panel.level = .statusBar
        panel.becomesKeyOnlyIfNeeded = true
        panel.hidesOnDeactivate = false
        panel.isMovable = false
        panel.isReleasedWhenClosed = false
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.animationBehavior = .none
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.appearance = NSAppearance(named: .darkAqua)

        let root = PanelRoot(onHeight: { [weak self] height, key, ready in
            self?.contentHeightChanged(height, key: key, ready: ready)
        })
        .environment(store)
        .environment(\.appActions, actions)

        let hosting = FirstMouseHostingView(rootView: root)
        // The controller sizes the window itself (anchored at its top edge).
        hosting.sizingOptions = []
        hosting.frame = NSRect(x: 0, y: 0, width: PanelMetrics.width, height: contentHeight)
        panel.contentView = PanelBackdrop.make(content: hosting, radius: PanelMetrics.radius)
        return panel
    }

    private func contentHeightChanged(_ height: CGFloat, key: String?, ready: Bool) {
        let rounded = height.rounded(.up)
        let changed = abs(rounded - contentHeight) >= 0.5
        if changed { contentHeight = rounded }
        measured = (key, ready)
        if !revealed, ready, key != nil, key == openKey, panel?.isVisible == true {
            reveal()
        } else if changed {
            reposition()
        }
    }

    /// Places the panel centred under the open item's button, clamped to
    /// the visible frame of that screen, with its top edge fixed. The first
    /// time, it is ordered in invisibly and revealed once its content has
    /// its real height (so it never shows half-sized first). A status item
    /// created a moment ago has no position yet: then try again shortly.
    private func reposition() {
        guard let panel, let key = openKey, !closing else { return }
        guard let frame = targetFrame(for: key) else {
            scheduleRetry()
            return
        }
        if !panel.isVisible {
            target = frame
            panel.alphaValue = 0
            panel.ignoresMouseEvents = true
            panel.setFrame(frame, display: true)
            panel.orderFrontRegardless()
            installMonitors()
            if measured.key == key && measured.ready {
                // Laid out for this source before (re-opened): its height is known.
                reveal()
            } else {
                scheduleRevealFallback()
            }
        } else if frame != target {
            target = frame
            if revealing {
                // Still fading in: glide to the new frame instead of jumping.
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = reduceMotion ? 0 : 0.12
                    panel.animator().setFrame(frame, display: true)
                }
            } else if revealed, !reduceMotion, abs(frame.height - panel.frame.height) > 1 {
                // Rows coming or going (the task rows once read): the bottom
                // edge glides, the top stays under the menu bar.
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = 0.2
                    context.timingFunction = CAMediaTimingFunction(name: .easeOut)
                    panel.animator().setFrame(frame, display: true)
                } completionHandler: {
                    panel.invalidateShadow()
                }
            } else {
                panel.setFrame(frame, display: true)
                if revealed { panel.invalidateShadow() }
            }
        }
    }

    /// Fades in (0.2 s, rising 10 pt) at the measured height.
    private func reveal() {
        guard let panel, let key = openKey, !closing, !revealed, let frame = targetFrame(for: key) else { return }
        revealed = true
        revealing = true
        target = frame
        store.panelOpened = Date()
        store.panelShown = true
        revealFallback?.cancel()
        revealFallback = nil
        panel.ignoresMouseEvents = false
        panel.setFrame(reduceMotion ? frame : frame.offsetBy(dx: 0, dy: -10), display: true)
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = reduceMotion ? 0 : 0.2
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.33, 1, 0.68, 1)
            panel.animator().alphaValue = 1
            panel.animator().setFrame(frame, display: true)
        }, completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                self?.revealing = false
                self?.panel?.invalidateShadow()
            }
        })
    }

    /// The source's panel has not arrived in time: show the placeholder.
    private func scheduleRevealFallback() {
        revealFallback?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.revealFallback = nil
                self?.reveal()
            }
        }
        revealFallback = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.6, execute: work)
    }

    private func targetFrame(for key: String) -> NSRect? {
        guard let button = button(key), let buttonWindow = button.window,
              buttonWindow.frame.width > 0 else { return nil }
        let anchor = buttonWindow.convertToScreen(button.convert(button.bounds, to: nil))
        guard let screen = buttonWindow.screen ?? NSScreen.screens.first(where: { $0.frame.intersects(anchor) })
        else { return nil }
        let visible = screen.visibleFrame
        let margin = PanelMetrics.screenMargin
        let width = PanelMetrics.width
        let top = min(anchor.minY, visible.maxY) - PanelMetrics.gap
        let available = top - visible.minY - margin
        guard anchor.width > 0, available >= 120 else { return nil }
        let height = min(max(contentHeight, 60), available)
        var x = anchor.midX - width / 2
        x = min(max(x, visible.minX + margin), visible.maxX - width - margin)
        return NSRect(x: x.rounded(), y: (top - height).rounded(), width: width, height: height.rounded())
    }

    private func scheduleRetry() {
        let limit = pinned ? 200 : 20
        guard positionRetries < limit, retryWork == nil else {
            if positionRetries >= limit { close() }
            return
        }
        positionRetries += 1
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.retryWork = nil
                self?.reposition()
            }
        }
        retryWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05, execute: work)
    }

    // MARK: Closing on outside clicks (and Esc while the app is active)

    /// As LumaCenter's: a press anywhere but the card closes it, in other
    /// apps (global monitor) and in our own windows (local monitor). A press
    /// on one of our items is acted on here too (closing the card, or
    /// switching to that item's), since the item's own click may come late.
    private func installMonitors() {
        removeMonitors()
        guard !pinned else { return }
        let mouse: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mouse, handler: { [weak self] event in
            let right = event.type == .rightMouseDown
            // Another app's press has no window here: its location is on screen.
            let location = event.locationInWindow
            MainActor.assumeIsolated { self?.pressed(right: right, at: location, elsewhere: true) }
        }) {
            monitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mouse.union(.keyDown), handler: { [weak self] event in
            // Only plain values cross into the main-actor check.
            let type = event.type
            let keyCode = event.keyCode
            let windowNumber = event.windowNumber
            let location = event.window?.convertPoint(toScreen: event.locationInWindow) ?? event.locationInWindow
            let consumed = MainActor.assumeIsolated {
                self?.handleLocal(type: type, keyCode: keyCode, windowNumber: windowNumber, location: location) ?? false
            }
            return consumed ? nil : event
        }) {
            monitors.append(local)
        }
    }

    /// Returns true when the event is consumed (Esc).
    private func handleLocal(type: NSEvent.EventType, keyCode: UInt16, windowNumber: Int, location: NSPoint) -> Bool {
        if type == .keyDown {
            guard keyCode == 53 else { return false } // Esc
            close()
            return true
        }
        if let panel, windowNumber == panel.windowNumber {
            Log.debug("press in the card (\(type.rawValue)) at \(location)")
            return false
        }
        pressed(right: type == .rightMouseDown, at: location, elsewhere: false)
        return false
    }

    /// A press outside the card: on the open item it closes the card, on
    /// another of our items it switches to that one, elsewhere it closes.
    /// A right press on an item is left to its menu.
    ///
    /// A press inside the card's frame that arrives here was meant for the
    /// card (the window server handed it to what lies under it): it does
    /// not close the card.
    private func pressed(right: Bool, at location: NSPoint, elsewhere: Bool) {
        guard let openKey, !closing else { return }
        let item = itemUnderPointer()
        let onCard = panel.map { $0.isVisible && $0.frame.contains(location) } ?? false
        Log.debug("press \(elsewhere ? "in another app" : "in another window") on \(item ?? "-") at \(location)\(onCard ? " over the card" : "")")
        if item == nil, onCard { return }
        guard let item else {
            // Up in the menu bar, this may be the press on the open card's
            // own item, not recognised as one: its click follows.
            if let bar = button(openKey)?.window?.frame, location.y >= bar.minY - 2 {
                pressClosed = (openKey, ProcessInfo.processInfo.systemUptime)
            }
            close()
            return
        }
        if right { return }
        let now = ProcessInfo.processInfo.systemUptime
        if let acted, acted.key == item, now - acted.at < 0.6 { return }
        acted = (item, now)
        held = item
        if item == openKey {
            close()
        } else {
            open(item)
        }
    }

    private func removeMonitors() {
        for monitor in monitors { NSEvent.removeMonitor(monitor) }
        monitors = []
    }
}

/// Takes the first click even while the panel is not key.
private final class FirstMouseHostingView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}
