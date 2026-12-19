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
/// it; another click on the item or a click elsewhere closes it. Hidden, the
/// card is empty: its looping animations would go on drawing unseen. The
/// store keeps the panel models, so opening it again still shows at once.
@MainActor
final class PanelController {
    /// The status item button of a key (nil when hidden or gone).
    var button: (String) -> NSStatusBarButton? = { _ in nil }
    /// Whether a screen point or local window belongs to a status item button.
    var containsStatusButton: (NSPoint, Int?) -> Bool = { _, _ in false }

    private let store: AppStore
    private let actions: AppActions
    private var panel: CirclowPanel?
    private var monitors: [Any] = []
    private var contentHeight: CGFloat = 200
    private var positionRetries = 0
    private var retryWork: DispatchWorkItem?
    private var closeAnimation: UUID?
    private var openingEventTime: TimeInterval = 0
    /// The panel is ordered in invisibly until its content reports its height.
    private var revealed = false
    private var revealAnimation: UUID?
    private var revealFallback: DispatchWorkItem?
    private var switchFallback: DispatchWorkItem?
    /// Where the card was last sent (its frame mid-animation differs).
    private var target: NSRect?
    private var measured: (key: String?, ready: Bool) = (nil, false)

    /// Development: `CIRCLOW_PIN=1` keeps the panel open (no outside-click close).
    private let pinned = ProcessInfo.processInfo.environment["CIRCLOW_PIN"] != nil
    private var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }

    private(set) var openKey: String?

    init(store: AppStore, actions: AppActions) {
        self.store = store
        self.actions = actions
    }

    func toggle(_ key: String, at timestamp: TimeInterval? = nil) {
        Log.debug("panel toggle \(key): open=\(openKey ?? "-")")
        if openKey == key {
            close()
        } else {
            open(key, at: timestamp)
        }
    }

    func open(_ key: String, at timestamp: TimeInterval? = nil) {
        guard button(key) != nil else { return }
        openingEventTime = timestamp ?? ProcessInfo.processInfo.systemUptime
        let panel = self.panel ?? makePanel()
        self.panel = panel
        if closeAnimation != nil {
            closeAnimation = nil
            if store.openPanelKey == key, let frame = targetFrame(for: key) {
                // Clicked again while fading out: fade straight back in.
                openKey = key
                target = frame
                store.panelOpened = Date()
                store.panelShown = true
                installMonitors()
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = reduceMotion ? 0 : 0.12
                    panel.animator().alphaValue = 1
                    panel.animator().setFrame(frame, display: true)
                }
                actions.send(Cmd.panel(key))
                return
            }
            hide(panel)
        }
        if !panel.isVisible { revealed = false }
        switchFallback?.cancel()
        switchFallback = nil
        let switching = revealed && store.openPanelKey != key
        if openKey != key { store.preparePanel(key) }
        openKey = key
        if switching && store.panels[key] == nil {
            // Keep the old card at full height until the matching reply.
            // Avoid a flash of the small loading card between two models.
            let fallback = DispatchWorkItem { [weak self] in
                MainActor.assumeIsolated { self?.finishSwitch(to: key) }
            }
            switchFallback = fallback
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.55, execute: fallback)
        } else if switching {
            finishSwitch(to: key)
        } else {
            store.openPanelKey = key
        }
        positionRetries = 0
        reposition()
        actions.send(Cmd.panel(key))
    }

    func panelArrived(_ key: String) {
        guard switchFallback != nil, store.panels[key] != nil else { return }
        finishSwitch(to: key)
    }

    private func finishSwitch(to key: String) {
        guard openKey == key, store.openPanelKey != key else { return }
        switchFallback?.cancel()
        switchFallback = nil
        // The new ring fades in already filled. Skip the launch animation.
        store.lastPanelKey = key
        store.panelOpened = Date()
        withAnimation(reduceMotion ? nil : Motion.page) { store.openPanelKey = key }
    }

    /// Fades out (0.14 s, drifting 4 pt up), then hides.
    func close() {
        guard openKey != nil else { return }
        openKey = nil
        switchFallback?.cancel()
        switchFallback = nil
        store.panelShown = false
        retryWork?.cancel()
        retryWork = nil
        removeMonitors()
        actions.send(Cmd.panel(nil))
        revealFallback?.cancel()
        revealFallback = nil
        revealAnimation = nil
        target = nil
        guard let panel, panel.isVisible, revealed else {
            if let panel { hide(panel) }
            return
        }
        let animation = UUID()
        closeAnimation = animation
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = reduceMotion ? 0 : 0.14
            panel.animator().alphaValue = 0
            panel.animator().setFrame(panel.frame.offsetBy(dx: 0, dy: reduceMotion ? 0 : 4), display: true)
        }, completionHandler: { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.closeAnimation == animation else { return }
                self.closeAnimation = nil
                self.hide(panel)
            }
        })
    }

    /// Takes the card off the screen and its views down with it.
    private func hide(_ panel: NSPanel) {
        panel.orderOut(nil)
        if let key = store.openPanelKey { store.lastPanelKey = key }
        store.openPanelKey = nil
        measured = (nil, false)
    }

    /// Items changed: close when the open item is gone or hidden, else
    /// follow its button (other items may have changed width).
    func itemsChanged() {
        guard let key = openKey else { return }
        if store.item(key)?.visible != true || store.item(key)?.panel != true || button(key) == nil {
            close()
        } else {
            reposition()
        }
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
            // Reported from inside a layout pass, often the one that orders the
            // window in. Resizing the window there adds the difference to the
            // content twice and pushes its top out of the card: wait for its end.
            DispatchQueue.main.async {
                MainActor.assumeIsolated { self?.contentHeightChanged(height, key: key, ready: ready) }
            }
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
        // Emptied or switched since: the next card reports its own height.
        guard key != nil, key == store.openPanelKey else { return }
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
    /// the visible frame of that screen, with its top edge fixed. Reveal it
    /// at the measured height. A new status item may need a short retry
    /// before it has a position.
    private func reposition() {
        guard let panel, let key = openKey else { return }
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
                reveal()
            } else {
                scheduleRevealFallback()
            }
        } else if frame != target {
            target = frame
            if revealAnimation != nil {
                // Still fading in: glide to the new frame instead of jumping.
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = reduceMotion ? 0 : 0.12
                    panel.animator().setFrame(frame, display: true)
                }
            } else if revealed, !reduceMotion,
                      abs(frame.height - panel.frame.height) > 1 || abs(frame.minX - panel.frame.minX) > 1 {
                // Glide between status items even when both cards are the
                // same height. The top stays pinned to the menu bar.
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
        guard let panel, let key = openKey, !revealed, let frame = targetFrame(for: key) else { return }
        revealed = true
        let animation = UUID()
        revealAnimation = animation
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
                guard let self, self.revealAnimation == animation else { return }
                self.revealAnimation = nil
                panel.invalidateShadow()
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

    /// Watch for outside presses in other apps and in our own windows.
    /// AppKit handles status button clicks. Keeping a button highlighted
    /// after its click can delay the next button action on newer macOS.
    private func installMonitors() {
        removeMonitors()
        guard !pinned else { return }
        let mouse: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mouse, handler: { [weak self] event in
            let usesStatusButton = event.type != .otherMouseDown
            let timestamp = event.timestamp
            let appKitLocation = event.locationInWindow
            let quartzLocation = event.cgEvent?.location
            MainActor.assumeIsolated {
                // Quartz reports global coordinates from the top of the primary display.
                let location = if let quartzLocation, let screen = NSScreen.screens.first {
                    NSPoint(x: quartzLocation.x, y: screen.frame.maxY - quartzLocation.y)
                } else {
                    appKitLocation
                }
                self?.pressed(at: location, timestamp: timestamp, usesStatusButton: usesStatusButton)
            }
        }) {
            monitors.append(global)
        }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mouse.union(.keyDown), handler: { [weak self] event in
            // Only plain values cross into the main-actor check.
            let type = event.type
            let keyCode = type == .keyDown ? event.keyCode : nil
            let timestamp = event.timestamp
            let windowNumber = event.windowNumber
            let location = event.window?.convertPoint(toScreen: event.locationInWindow) ?? event.locationInWindow
            let consumed = MainActor.assumeIsolated {
                self?.handleLocal(type: type, keyCode: keyCode, windowNumber: windowNumber,
                                  location: location, timestamp: timestamp) ?? false
            }
            return consumed ? nil : event
        }) {
            monitors.append(local)
        }
    }

    /// Returns true when the event is consumed (Esc).
    private func handleLocal(type: NSEvent.EventType, keyCode: UInt16?, windowNumber: Int,
                             location: NSPoint, timestamp: TimeInterval) -> Bool {
        if type == .keyDown {
            guard keyCode == 53 else { return false } // Esc
            close()
            return true
        }
        if let panel, windowNumber == panel.windowNumber {
            Log.debug("press in the card (\(type.rawValue)) at \(location)")
            return false
        }
        pressed(at: location, timestamp: timestamp, usesStatusButton: type != .otherMouseDown, windowNumber: windowNumber)
        return false
    }

    private func pressed(at location: NSPoint, timestamp: TimeInterval, usesStatusButton: Bool, windowNumber: Int? = nil) {
        // A monitor can receive the opening click's press after the button action.
        guard timestamp > openingEventTime else { return }
        if usesStatusButton, containsStatusButton(location, windowNumber) { return }
        if let panel, panel.isVisible, panel.frame.contains(location) { return }
        Log.debug("outside press at \(location), event \(timestamp), panel opened at \(openingEventTime)")
        close()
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
