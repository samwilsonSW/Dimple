import CoreLocation

/// One coarse fix for sorting course search nearest-first. Asks for when-in-use
/// permission the first time; if it's denied, search simply isn't sorted.
@MainActor
final class LocationProvider {
    static let shared = LocationProvider()

    private(set) var location: CLLocation?
    private var task: Task<Void, Never>?

    func start() {
        guard task == nil, location == nil else { return }
        task = Task { [weak self] in
            let session = CLServiceSession(authorization: .whenInUse)
            defer { _ = session }
            do {
                for try await update in CLLocationUpdate.liveUpdates() {
                    if let loc = update.location {
                        self?.location = loc
                        break
                    }
                    if update.authorizationDenied || update.authorizationDeniedGlobally { break }
                }
            } catch {}
            self?.task = nil
        }
    }
}
