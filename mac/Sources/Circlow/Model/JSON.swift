import Foundation

/// A lenient JSON value. Every accessor has a default, so a missing or
/// mistyped field never fails a whole message (the engine drops empty
/// strings, nulls and empty containers, and either side may grow fields).
enum JSON: Equatable, Sendable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSON])
    case object([String: JSON])

    static func parse(_ data: Data) -> JSON? {
        guard let any = try? JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]) else {
            return nil
        }
        return JSON(any: any)
    }

    init(any: Any) {
        switch any {
        case let number as NSNumber:
            if CFGetTypeID(number) == CFBooleanGetTypeID() {
                self = .bool(number.boolValue)
            } else {
                self = .number(number.doubleValue)
            }
        case let string as String:
            self = .string(string)
        case let array as [Any]:
            self = .array(array.map(JSON.init(any:)))
        case let dict as [String: Any]:
            self = .object(dict.mapValues(JSON.init(any:)))
        default:
            self = .null
        }
    }

    subscript(key: String) -> JSON {
        if case .object(let object) = self { return object[key] ?? .null }
        return .null
    }

    subscript(index: Int) -> JSON {
        if case .array(let array) = self, array.indices.contains(index) { return array[index] }
        return .null
    }

    /// Display text. Numbers become text without a trailing ".0"; anything
    /// else that is not a string is empty.
    var string: String {
        switch self {
        case .string(let s):
            return s
        case .number(let d):
            if d.rounded() == d, abs(d) < 1e15 { return String(Int64(d)) }
            return String(d)
        default:
            return ""
        }
    }

    var double: Double? {
        switch self {
        case .number(let d): return d.isFinite ? d : nil
        case .string(let s): return Double(s.trimmingCharacters(in: .whitespaces))
        case .bool(let b): return b ? 1 : 0
        default: return nil
        }
    }

    var int: Int? {
        guard let d = double, abs(d) < Double(Int.max) else { return nil }
        return Int(d.rounded())
    }

    var bool: Bool { bool(default: false) }

    func bool(default fallback: Bool) -> Bool {
        switch self {
        case .bool(let b): return b
        case .number(let d): return d != 0
        case .string(let s): return ["true", "1", "yes", "on"].contains(s.lowercased())
        default: return fallback
        }
    }

    var array: [JSON] {
        if case .array(let array) = self { return array }
        return []
    }

    var objectValue: [String: JSON]? {
        if case .object(let object) = self { return object }
        return nil
    }

    var isObject: Bool { objectValue != nil }

    /// Non-empty strings of an array of strings.
    var strings: [String] { array.map(\.string).filter { !$0.isEmpty } }

    func has(_ key: String) -> Bool { objectValue?[key] != nil }
}

/// A model built from a JSON object.
protocol JSONModel {
    init(_ json: JSON)
}

/// A model that lives in a list; `id` is its position in that list, which
/// gives SwiftUI a stable identity even when keys are missing or repeated.
protocol ListModel: JSONModel, Identifiable where ID == Int {
    var id: Int { get set }
}

extension JSON {
    /// The objects of an array, decoded; non-objects are skipped.
    func list<T: ListModel>(_ type: T.Type = T.self) -> [T] {
        var out: [T] = []
        for element in array where element.isObject {
            var model = T(element)
            model.id = out.count
            out.append(model)
        }
        return out
    }

    /// The object decoded, or nil when the field is missing or not an object.
    func model<T: JSONModel>(_ type: T.Type = T.self) -> T? {
        isObject ? T(self) : nil
    }
}
