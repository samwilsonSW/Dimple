import SwiftUI

/// Search a course, pick tees, save as the home course. Presented as a sheet
/// from Profile; reuses the New Round flow's debounced search view model.
struct HomeCoursePickerView: View {
    var onSaved: () -> Void = {}

    @Environment(\.dismiss) private var dismiss
    @State private var vm = CourseSearchViewModel()

    var body: some View {
        NavigationStack {
            List {
                if vm.isLoading {
                    ProgressView().frame(maxWidth: .infinity)
                } else if let error = vm.errorMessage {
                    Text(error).font(.caption).foregroundStyle(.red)
                } else if vm.hasSearched && vm.courses.isEmpty {
                    Text("No courses found").foregroundStyle(Color(.secondaryLabel))
                }
                ForEach(vm.courses) { course in
                    NavigationLink(value: course) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(course.name).font(.body)
                            Text([course.location, course.distanceMiles.map { distanceText($0) }]
                                .compactMap { $0?.isEmpty == false ? $0 : nil }.joined(separator: " · "))
                                .font(.caption).foregroundStyle(Color(.secondaryLabel))
                        }
                    }
                }
            }
            .searchable(text: $vm.query, placement: .navigationBarDrawer(displayMode: .always), prompt: "Search courses")
            .onChange(of: vm.query) { _, _ in vm.queryChanged() }
            .scrollDismissesKeyboard(.immediately)
            .onAppear { LocationProvider.shared.start() }
            .navigationTitle("Home Course")
            .navigationBarTitleDisplayMode(.inline)
            .navigationDestination(for: Course.self) { course in
                TeePickerView(course: course) {
                    onSaved()
                    dismiss()
                }
            }
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            }
        }
    }
}

private struct TeePickerView: View {
    let course: Course
    var onSaved: () -> Void

    @State private var detail: CourseDetail?
    @State private var error: String?
    @State private var saving = false

    var body: some View {
        List {
            if let detail {
                Section("Choose your tees") {
                    ForEach(detail.tees) { tee in
                        Button { Task { await save(tee, detail: detail) } } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(tee.teeName + (tee.gender.map { " (\($0.capitalized))" } ?? ""))
                                    if let r = tee.rating, let s = tee.slope {
                                        Text("\(String(format: "%.1f", r)) / \(s)" + (tee.length.map { " · \($0) yds" } ?? ""))
                                            .font(.caption).foregroundStyle(Color(.secondaryLabel))
                                    }
                                }
                                Spacer()
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(saving)
                    }
                }
            } else if let error {
                Text(error).font(.caption).foregroundStyle(.red)
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .navigationTitle(course.name)
        .navigationBarTitleDisplayMode(.inline)
        .task {
            do { detail = try await CourseService.shared.details(courseId: course.id) }
            catch { self.error = error.localizedDescription }
        }
    }

    @MainActor private func save(_ tee: TeeBox, detail: CourseDetail) async {
        saving = true
        defer { saving = false }
        let par = tee.par ?? (detail.holes.isEmpty ? nil : detail.holes.reduce(0) { $0 + $1.par })
        let settings = ProfileSettings(
            homeCourseId: course.id, homeCourseName: course.name, homeTeeName: tee.teeName,
            homeTeeRating: tee.rating, homeTeeSlope: tee.slope, homeCoursePar: par
        )
        do {
            _ = try await ProfileService.shared.save(settings)
            onSaved()
        } catch {
            self.error = error.localizedDescription
        }
    }
}
