import Foundation
import Supabase

/// Profile analytics and settings. Same pattern as the other services: shared
/// singleton, authenticated session for the bearer token + lowercased user_id.
final class ProfileService {
    static let shared = ProfileService()
    private let baseURL = "https://dimple-api.chokepointmonitor.com"

    private var decoder: JSONDecoder {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }

    func fetch() async throws -> ProfileResponse {
        let session = try await supabase.auth.session
        var components = URLComponents(string: "\(baseURL)/api/v1/profile")!
        components.queryItems = [URLQueryItem(name: "user_id", value: session.user.id.uuidString.lowercased())]
        var request = URLRequest(url: components.url!)
        request.setValue("Bearer \(session.accessToken)", forHTTPHeaderField: "Authorization")
        let (data, response) = try await URLSession.shared.data(for: request)
        try Self.check(response, data)
        return try decoder.decode(ProfileResponse.self, from: data)
    }

    /// Saves every field of `settings` (nil clears it).
    func save(_ settings: ProfileSettings) async throws -> ProfileSettings? {
        let session = try await supabase.auth.session
        var request = URLRequest(url: URL(string: "\(baseURL)/api/v1/profile")!)
        request.httpMethod = "PUT"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("Bearer \(session.accessToken)", forHTTPHeaderField: "Authorization")

        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        var body = try JSONSerialization.jsonObject(with: encoder.encode(settings)) as? [String: Any] ?? [:]
        // Explicit nulls so a cleared field is cleared server-side, not left alone.
        for key in ["home_course_id", "home_course_name", "home_tee_name",
                    "home_tee_rating", "home_tee_slope", "home_course_par"] where body[key] == nil {
            body[key] = NSNull()
        }
        body["user_id"] = session.user.id.uuidString.lowercased()
        request.httpBody = try JSONSerialization.data(withJSONObject: body)

        let (data, response) = try await URLSession.shared.data(for: request)
        try Self.check(response, data)
        struct Saved: Decodable { let settings: ProfileSettings? }
        return try decoder.decode(Saved.self, from: data).settings
    }

    private static func check(_ response: URLResponse, _ data: Data) throws {
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            let body = String(data: data, encoding: .utf8) ?? "unknown error"
            throw URLError(.badServerResponse, userInfo: [NSLocalizedDescriptionKey: body])
        }
    }
}
