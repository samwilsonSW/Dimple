import Foundation

/// `GET /api/v1/profile`. Decoded with `.convertFromSnakeCase`.
struct ProfileResponse: Decodable {
    let settings: ProfileSettings?
    let handicap: ProfileHandicap
    let roundsCount: Int
    let strokesGained: ProfileStrokesGained?
    let blowUps: ProfileBlowUps?
    let scoringByPar: [ParScoring]
}

struct ProfileSettings: Codable, Equatable {
    var homeCourseId: String?
    var homeCourseName: String?
    var homeTeeName: String?
    var homeTeeRating: Double?
    var homeTeeSlope: Int?
    var homeCoursePar: Int?

    var summary: String? {
        guard let name = homeCourseName else { return nil }
        guard let tee = homeTeeName else { return name }
        if let r = homeTeeRating, let s = homeTeeSlope {
            return "\(name) · \(tee) \(String(format: "%.1f", r))/\(s)"
        }
        return "\(name) · \(tee)"
    }
}

struct ProfileHandicap: Decodable {
    let index: Double?
    let source: String          // "computed" | "provided"
    let lowIndex: Double?
    let history: [IndexPoint]
    let nextTarget: NextTarget?

    var isComputed: Bool { source == "computed" }
}

struct IndexPoint: Decodable, Identifiable {
    let roundId: Int
    let roundDate: String
    let index: Double?
    var id: Int { roundId }
}

struct NextTarget: Decodable {
    let courseName: String?
    let teeName: String?
    let score: Int
    let newIndex: Double
}

struct ProfileStrokesGained: Decodable {
    let rounds: Int
    let driving: Double
    let approach: Double
    let short: Double
    let putting: Double
    let weakest: String

    /// Display order and labels for the four categories.
    var categories: [(key: String, label: String, value: Double)] {
        [("driving", "Driving", driving), ("approach", "Approach", approach),
         ("short", "Short game", short), ("putting", "Putting", putting)]
    }

    var weakestLabel: String { categories.first { $0.key == weakest }?.label ?? weakest.capitalized }
    var weakestValue: Double { categories.first { $0.key == weakest }?.value ?? 0 }
}

struct ProfileBlowUps: Decodable {
    let holes: Int
    let doubleOrWorse: Int
    let rate: Double
    let strokesBeyondDouble: Int
    let lastRound: LastRoundCap?
}

struct LastRoundCap: Decodable {
    let roundId: Int
    let roundDate: String
    let score: Int
    let cappedScore: Int
}

struct ParScoring: Decodable, Identifiable {
    let par: Int
    let holes: Int
    let avgToPar: Double
    var id: Int { par }
}
