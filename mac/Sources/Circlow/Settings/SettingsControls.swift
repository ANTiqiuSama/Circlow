import SwiftUI

/// A row: optional colour dot, title and caption on the left, a native
/// switch on the right.
struct SwitchRow: View {
    var title: String
    var caption: String = ""
    var color: Color?
    var isOn: Binding<Bool>
    var disabled = false

    var body: some View {
        HStack(alignment: .center, spacing: 10) {
            if let color {
                ColorDot(color: color, size: 8)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.system(size: 13))
                    .foregroundStyle(Palette.text)
                    .lineLimit(1)
                if !caption.isEmpty {
                    Text(caption)
                        .font(.system(size: 11.5))
                        .foregroundStyle(Palette.text3)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .layoutPriority(1)
            Spacer(minLength: 12)
            Toggle(title, isOn: isOn)
                .toggleStyle(CirclowSwitchStyle())
                .labelsHidden()
                .disabled(disabled)
        }
        .padding(.vertical, 7)
    }
}

/// A switch that shows the user's choice at once and falls back to the
/// engine's value when the engine confirms it (or after a few seconds if
/// it never does).
struct OptimisticSwitchRow: View {
    var title: String
    var caption: String = ""
    var color: Color?
    var remote: Bool
    var onChange: (Bool) -> Void

    @LocalState private var pending: Bool?
    @LocalState private var expiry: Task<Void, Never>?

    var body: some View {
        SwitchRow(title: title, caption: caption, color: color, isOn: Binding(
            get: { pending ?? remote },
            set: { value in
                pending = value
                onChange(value)
                expiry?.cancel()
                expiry = Task { @MainActor in
                    try? await Task.sleep(nanoseconds: 4_000_000_000)
                    guard !Task.isCancelled else { return }
                    pending = nil
                }
            }))
        .onChange(of: remote) { _, value in
            if pending == value { pending = nil }
        }
    }
}

/// Runs an action after the input has been quiet for a while.
@MainActor
final class Debouncer {
    private var task: Task<Void, Never>?
    private let delay: UInt64

    init(seconds: Double) {
        delay = UInt64(seconds * 1_000_000_000)
    }

    var isPending: Bool { task != nil }

    func schedule(_ action: @escaping @MainActor () -> Void) {
        task?.cancel()
        task = Task { @MainActor [delay] in
            try? await Task.sleep(nanoseconds: delay)
            guard !Task.isCancelled else { return }
            self.task = nil
            action()
        }
    }

    /// Runs a pending action now.
    func flush(_ action: @MainActor () -> Void) {
        guard task != nil else { return }
        task?.cancel()
        task = nil
        action()
    }

    func cancel() {
        task?.cancel()
        task = nil
    }
}

/// A text field in the settings look.
struct FieldRow<Field: View>: View {
    var label: String
    @ViewBuilder var field: Field

    var body: some View {
        GridRow(alignment: .firstTextBaseline) {
            Text(label)
                .font(.system(size: 12.5))
                .foregroundStyle(Palette.text2)
                .gridColumnAlignment(.trailing)
                .lineLimit(1)
            field
                .fieldWell()
                .frame(maxWidth: 420)
        }
    }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}
