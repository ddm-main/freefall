import Foundation
import Security

public enum KeychainWrite {
    public static func save(update: () -> OSStatus, insert: () -> OSStatus) -> Bool {
        let status = update()
        if status == errSecItemNotFound { return insert() == errSecSuccess }
        return status == errSecSuccess
    }
}

/// API keys are stored in separate owner-only files under `<app-repo>/keys/<ACCOUNT>`
/// (mode 0600 inside a 0700 directory, gitignored) so rebuilds never trigger
/// macOS Keychain password prompts.
/// When `FREEFALL_KEYCHAIN_SERVICE` is set (tests), macOS Keychain is used instead.
public enum KeychainStore {
    public static var service = ProcessInfo.processInfo.environment["FREEFALL_KEYCHAIN_SERVICE"] ?? "ai.freefall.app"

    private static var useKeychain: Bool {
        ProcessInfo.processInfo.environment["FREEFALL_KEYCHAIN_SERVICE"] != nil
    }

    private static func isValidAccount(_ account: String) -> Bool {
        !account.isEmpty && account.count <= 64 && account.allSatisfy {
            ($0 >= "A" && $0 <= "Z") || ($0 >= "0" && $0 <= "9") || $0 == "_"
        }
    }

    /// Directory holding one file per API key (`keys/GEMINI_API_KEY`, `keys/NVIDIA_API_KEY`, ...).
    public static var keysDirectory: URL {
        if let override = ProcessInfo.processInfo.environment["FREEFALL_KEYS_DIR"], override.hasPrefix("/") {
            return URL(fileURLWithPath: override, isDirectory: true)
        }
        let bundleURL = Bundle.main.bundleURL
        let nearRoot = bundleURL.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        if FileManager.default.fileExists(atPath: nearRoot.appendingPathComponent("pyproject.toml").path) {
            return nearRoot.appendingPathComponent("keys", isDirectory: true)
        }
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Freefall/brain.json")
        if let data = try? Data(contentsOf: support),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let root = obj["root"] as? String, !root.isEmpty {
            return URL(fileURLWithPath: root, isDirectory: true).appendingPathComponent("keys", isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".freefall/keys", isDirectory: true)
    }

    private static func keyFile(account: String) -> URL? {
        guard isValidAccount(account) else { return nil }
        return keysDirectory.appendingPathComponent(account, isDirectory: false)
    }

    private static func ensurePrivateDir() -> Bool {
        let dir = keysDirectory
        do {
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: dir.path)
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    public static func save(_ value: String, account: String) -> Bool {
        if !useKeychain {
            let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty, let file = keyFile(account: account), ensurePrivateDir() else { return false }
            let data = Data(trimmed.utf8)
            do {
                try data.write(to: file, options: [.atomic])
                try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
                return true
            } catch {
                return false
            }
        }
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: service, kSecAttrAccount as String: account]
        let attributes: [String: Any] = [kSecValueData as String: Data(value.utf8),
                                         kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlocked]
        return KeychainWrite.save(
            update: { SecItemUpdate(query as CFDictionary, attributes as CFDictionary) },
            insert: { SecItemAdd(query.merging(attributes) { _, new in new } as CFDictionary, nil) }
        )
    }

    /// Only for handing the key to the brain process the app starts; never shown in the UI.
    public static func read(account: String) -> String? {
        if !useKeychain {
            guard let file = keyFile(account: account),
                  let data = try? Data(contentsOf: file),
                  let text = String(data: data, encoding: .utf8) else { return nil }
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return trimmed.isEmpty ? nil : trimmed
        }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account, kSecReturnData as String: true,
                                kSecMatchLimit as String: kSecMatchLimitOne]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
        return String(data: d, encoding: .utf8)
    }

    public static func has(account: String) -> Bool {
        if !useKeychain {
            return read(account: account) != nil
        }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account, kSecReturnAttributes as String: true]
        return SecItemCopyMatching(q as CFDictionary, nil) == errSecSuccess
    }

    @discardableResult
    public static func delete(account: String) -> Bool {
        if !useKeychain {
            guard let file = keyFile(account: account) else { return false }
            if !FileManager.default.fileExists(atPath: file.path) { return true }
            return (try? FileManager.default.removeItem(at: file)) != nil
        }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecAttrAccount as String: account]
        return SecItemDelete(q as CFDictionary) == errSecSuccess
    }

    /// The account names saved under this app's storage (never the values).
    public static func accounts() -> [String] {
        if !useKeychain {
            let dir = keysDirectory
            guard let items = try? FileManager.default.contentsOfDirectory(atPath: dir.path) else { return [] }
            return items.filter { isValidAccount($0) && has(account: $0) }.sorted()
        }
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service,
                                kSecReturnAttributes as String: true, kSecMatchLimit as String: kSecMatchLimitAll]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let items = out as? [[String: Any]] else { return [] }
        return items.compactMap { $0[kSecAttrAccount as String] as? String }.sorted()
    }

    /// The keys for `accounts` that are saved, as env var name -> value.
    public static func keys(for accounts: [String], read: (String) -> String? = KeychainStore.read) -> [String: String] {
        var out: [String: String] = [:]
        for a in accounts { if let v = read(a), !v.isEmpty { out[a] = v } }
        return out
    }
}
