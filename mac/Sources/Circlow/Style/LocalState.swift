import SwiftUI

/// `@State` through a typealias. The macOS 27 SDK also declares `State` as
/// a macro whose implementation (SwiftUIMacros) ships only with Xcode, so a
/// plain `@State` fails to compile with the Command Line Tools. A typealias
/// names the property-wrapper type itself and works with every SDK.
typealias LocalState = SwiftUI.State
