import MapKit

/// A golf course near the player, found with Apple Maps — not the course API,
/// which can only search by name and allows 50 requests a day.
struct NearbyCourse: Identifiable, Hashable {
    let name: String
    let city: String?
    let miles: Double
    var id: String { name }

    /// The distinctive part of the name, for the course-API name search:
    /// "Shadow Hills Golf Course" → "Shadow Hills". Generic words would only
    /// make the API's name match stricter.
    var searchName: String {
        let generic = ["golf course", "golf club", "country club", "golf complex", "golf links",
                       "golf & country club", "golf and country club", "golf center", "golf resort"]
        var name = self.name
        for word in generic {
            if let range = name.range(of: word, options: [.caseInsensitive, .backwards]) {
                name.removeSubrange(range)
            }
        }
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines.union(.punctuationCharacters))
        return trimmed.count >= 2 ? trimmed : self.name
    }
}

enum NearbyCourseFinder {
    /// Apple's golf category also returns golf shops, disc golf and the like.
    /// Keep names that read like a course, drop the known lookalikes.
    static func looksLikeCourse(_ name: String) -> Bool {
        let n = name.lowercased()
        let excluded = ["disc", "mini", "putt-putt", "putt putt", "miniature", "topgolf", "driving range",
                        "simulator", "shop", "store", "supply", "bag", "repair", "academy", "outlet"]
        if excluded.contains(where: n.contains) { return false }
        let courseWords = ["course", "club", "links", "country", "municipal", "muni", "golf complex",
                           "golf resort", "national", " gc", " cc", "greens"]
        return courseWords.contains(where: n.contains)
    }

    /// The closest `count` golf courses within ~30 miles, nearest first.
    static func nearest(to location: CLLocation, count: Int = 3) async -> [NearbyCourse] {
        let request = MKLocalSearch.Request()
        request.naturalLanguageQuery = "golf course"
        request.region = MKCoordinateRegion(center: location.coordinate,
                                            latitudinalMeters: 100_000, longitudinalMeters: 100_000)
        request.regionPriority = .required
        request.resultTypes = .pointOfInterest
        request.pointOfInterestFilter = MKPointOfInterestFilter(including: [.golf])

        guard let response = try? await MKLocalSearch(request: request).start() else { return [] }
        var seen = Set<String>()
        return response.mapItems
            .compactMap { item -> NearbyCourse? in
                guard let name = item.name else { return nil }
                return NearbyCourse(name: name,
                                    city: item.addressRepresentations?.cityName,
                                    miles: item.location.distance(from: location) / 1609.344)
            }
            .filter { $0.miles <= 30 && looksLikeCourse($0.name) }
            .sorted { $0.miles < $1.miles }
            .filter { seen.insert($0.name.lowercased()).inserted }
            .prefix(count)
            .map { $0 }
    }
}
