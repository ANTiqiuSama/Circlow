// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "Circlow",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "Circlow", targets: ["Circlow"])
    ],
    targets: [
        .executableTarget(
            name: "Circlow",
            path: "Sources/Circlow"
        )
    ],
    swiftLanguageModes: [.v5]
)
