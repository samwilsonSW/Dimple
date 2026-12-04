import Charts
import SwiftUI

// MARK: - View Model

@Observable
final class ProfileViewModel {
    enum State {
        case loading
        case error(String)
        case loaded(ProfileResponse)
    }

    var state: State = .loading
    private var hasLoaded = false

    @MainActor func appear() async { await fetch(showSkeleton: !hasLoaded) }
    @MainActor func refresh() async { await fetch(showSkeleton: false) }

    @MainActor private func fetch(showSkeleton: Bool) async {
        if showSkeleton { state = .loading }
        do {
            let profile = try await ProfileService.shared.fetch()
            hasLoaded = true
            // The server owns the index now; keep Round Setup's pre-fill in step.
            if profile.handicap.isComputed, let index = profile.handicap.index {
                HandicapStore.shared.save(index)
            }
            withAnimation(.easeInOut(duration: 0.2)) { state = .loaded(profile) }
        } catch {
            if case .loaded = state, !showSkeleton { return }
            state = .error(error.localizedDescription)
        }
    }
}

// MARK: - Profile View

struct ProfileView: View {
    @State private var vm = ProfileViewModel()
    @State private var pickingHomeCourse = false

    var body: some View {
        NavigationStack {
            ScrollView {
                switch vm.state {
                case .loading:
                    ProgressView().frame(maxWidth: .infinity, minHeight: 440)
                case .error(let message):
                    errorState(message).frame(maxWidth: .infinity, minHeight: 440)
                case .loaded(let profile):
                    content(profile)
                }
            }
            .refreshable { await vm.refresh() }
            .navigationTitle("Profile")
            .sheet(isPresented: $pickingHomeCourse) {
                HomeCoursePickerView { Task { await vm.refresh() } }
            }
        }
        .task { await vm.appear() }
    }

    private func content(_ p: ProfileResponse) -> some View {
        VStack(spacing: 12) {
            HandicapCard(handicap: p.handicap, roundsCount: p.roundsCount)
            if let sg = p.strokesGained { StrokesGainedCard(sg: sg) }
            if let b = p.blowUps { BlowUpCard(blowUps: b) }
            if !p.scoringByPar.isEmpty { ScoringByParCard(rows: p.scoringByPar) }
            settingsCard(p.settings)
        }
        .padding()
    }

    private func settingsCard(_ settings: ProfileSettings?) -> some View {
        Button { pickingHomeCourse = true } label: {
            HStack(spacing: 12) {
                Image(systemName: "house.fill").foregroundStyle(Color.forestGreen)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Home course").font(.subheadline).fontWeight(.semibold)
                    Text(settings?.summary ?? "Not set — sets your next-round target")
                        .font(.caption).foregroundStyle(Color(.secondaryLabel)).lineLimit(2)
                }
                Spacer()
                Image(systemName: "chevron.right").font(.caption).fontWeight(.semibold)
                    .foregroundStyle(Color(.tertiaryLabel))
            }
            .profileCard()
        }
        .buttonStyle(.plain)
    }

    private func errorState(_ message: String) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle").font(.largeTitle).foregroundStyle(Color(.secondaryLabel))
            Text("Couldn't load your profile").font(.headline)
            Text(message).font(.caption).foregroundStyle(Color(.secondaryLabel)).multilineTextAlignment(.center)
            Button("Try Again") { Task { await vm.refresh() } }.buttonStyle(.borderedProminent).tint(.forestGreen)
        }
        .padding()
    }
}

// MARK: - Cards

private struct HandicapCard: View {
    let handicap: ProfileHandicap
    let roundsCount: Int

    private var points: [(Int, Double)] {
        handicap.history.enumerated().compactMap { i, p in p.index.map { (i, $0) } }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("HANDICAP INDEX").font(.caption).fontWeight(.semibold).foregroundStyle(Color(.secondaryLabel))
            HStack(alignment: .firstTextBaseline) {
                Text(handicap.index.map { String(format: "%.1f", $0) } ?? "—")
                    .font(.system(size: 44, weight: .bold, design: .rounded)).monospacedDigit()
                Spacer()
                if let low = handicap.lowIndex {
                    VStack(alignment: .trailing) {
                        Text("Low").font(.caption).foregroundStyle(Color(.secondaryLabel))
                        Text(String(format: "%.1f", low)).font(.headline).monospacedDigit()
                    }
                }
            }
            Text(handicap.isComputed
                 ? "Calculated by Dimple from your rounds"
                 : "Your entered handicap — Dimple calculates it after 3 rounds with tee ratings")
                .font(.caption).foregroundStyle(Color(.secondaryLabel))

            if points.count >= 2 {
                Chart(points, id: \.0) { point in
                    LineMark(x: .value("Round", point.0), y: .value("Index", point.1))
                        .interpolationMethod(.monotone)
                        .foregroundStyle(Color.forestGreen)
                    PointMark(x: .value("Round", point.0), y: .value("Index", point.1))
                        .foregroundStyle(Color.forestGreen)
                }
                .chartXAxis(.hidden)
                .chartYScale(domain: .automatic(includesZero: false))
                .frame(height: 80)
            }

            if let t = handicap.nextTarget {
                Divider()
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: "target").foregroundStyle(Color.champagneGold)
                    Text("Shoot **\(t.score)** or better\(targetPlace(t)) and your index drops to **\(String(format: "%.1f", t.newIndex))**.")
                        .font(.subheadline)
                }
            }
        }
        .profileCard()
    }

    private func targetPlace(_ t: NextTarget) -> String {
        switch (t.courseName, t.teeName) {
        case let (c?, tee?): return " at \(c) (\(tee))"
        case let (c?, nil): return " at \(c)"
        default: return ""
        }
    }
}

private struct StrokesGainedCard: View {
    let sg: ProfileStrokesGained

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("BIGGEST LEAK").font(.caption).fontWeight(.semibold).foregroundStyle(Color(.secondaryLabel))
            Text("\(sg.weakestLabel): \(signed(sg.weakestValue)) strokes per round")
                .font(.title3).fontWeight(.bold)
            SGBars(categories: sg.categories)
            Text("Strokes gained per 18, last \(sg.rounds) round\(sg.rounds == 1 ? "" : "s"). Compared against golfers up to a 25 handicap.")
                .font(.caption).foregroundStyle(Color(.secondaryLabel))
        }
        .profileCard()
    }

    private func signed(_ v: Double) -> String { String(format: v > 0 ? "+%.1f" : "%.1f", v) }
}

private struct BlowUpCard: View {
    let blowUps: ProfileBlowUps

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("BLOW-UP HOLES").font(.caption).fontWeight(.semibold).foregroundStyle(Color(.secondaryLabel))
            Text("\(Int((blowUps.rate * 100).rounded()))% of holes were double bogey or worse")
                .font(.title3).fontWeight(.bold)
            Text("\(blowUps.doubleOrWorse) of \(blowUps.holes) holes · \(blowUps.strokesBeyondDouble) strokes lost beyond double")
                .font(.caption).foregroundStyle(Color(.secondaryLabel))
            if let last = blowUps.lastRound, last.cappedScore < last.score {
                Divider()
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: "scissors").foregroundStyle(Color.forestGreen)
                    Text("Capping every hole at double bogey would have made your last round a **\(last.cappedScore)**, not \(last.score).")
                        .font(.subheadline)
                }
            }
        }
        .profileCard()
    }
}

private struct ScoringByParCard: View {
    let rows: [ParScoring]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("SCORING BY PAR").font(.caption).fontWeight(.semibold).foregroundStyle(Color(.secondaryLabel))
            HStack {
                ForEach(rows) { row in
                    VStack(spacing: 4) {
                        Text("Par \(row.par)").font(.caption).foregroundStyle(Color(.secondaryLabel))
                        Text(String(format: row.avgToPar > 0 ? "+%.1f" : "%.1f", row.avgToPar))
                            .font(.title2).fontWeight(.bold).monospacedDigit()
                        Text("\(row.holes) holes").font(.caption2).foregroundStyle(Color(.tertiaryLabel))
                    }
                    .frame(maxWidth: .infinity)
                }
            }
            Text("Average strokes over par per hole.").font(.caption).foregroundStyle(Color(.secondaryLabel))
        }
        .profileCard()
    }
}

/// One row per category: label and value on top, a bar from the centre line
/// underneath. Plain views, not Swift Charts — the chart's axis labels sat on
/// top of the bars.
private struct SGBars: View {
    let categories: [(key: String, label: String, value: Double)]

    private var maxMagnitude: Double { max(categories.map { abs($0.value) }.max() ?? 1, 1) }

    var body: some View {
        VStack(spacing: 10) {
            ForEach(categories, id: \.key) { c in
                VStack(spacing: 4) {
                    HStack {
                        Text(c.label).font(.subheadline)
                        Spacer()
                        Text(String(format: c.value > 0 ? "+%.1f" : "%.1f", c.value))
                            .font(.subheadline).fontWeight(.semibold).monospacedDigit()
                            .foregroundStyle(c.value < 0 ? Color.red : Color.sageGreen)
                    }
                    GeometryReader { geo in
                        let half = geo.size.width / 2
                        let w = max(half * abs(c.value) / maxMagnitude, 3)
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color(.tertiarySystemFill)).frame(height: 8)
                            Capsule()
                                .fill(c.value < 0 ? Color.red.opacity(0.75) : Color.sageGreen)
                                .frame(width: w, height: 8)
                                .offset(x: c.value < 0 ? half - w : half)
                            Rectangle().fill(Color(.separator)).frame(width: 1, height: 14).offset(x: half)
                        }
                    }
                    .frame(height: 14)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel("\(c.label) \(String(format: "%+.1f", c.value)) strokes")
            }
        }
    }
}

// MARK: - Card style

private extension View {
    func profileCard() -> some View {
        padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color(.secondarySystemBackground))
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}
