import Foundation
import Testing
@testable import FreefallApp

@Test func historyDetailIgnoresASelectionHiddenBySearch() {
    let date = Date(timeIntervalSince1970: 0)
    let unrelated = TaskRecord(id: "1", title: "Shopping", state: "done", started: date, mode: "dryRun")
    let matching = TaskRecord(id: "2", title: "Draft notes", state: "done", started: date, mode: "dryRun")

    #expect(HistoryView.detailTask(from: [unrelated, matching], matching: "NOTES", selection: unrelated.id)?.id == matching.id)
    #expect(HistoryView.detailTask(from: [unrelated], matching: "notes", selection: unrelated.id) == nil)
    #expect(HistoryView.detailTask(from: [unrelated, matching], matching: "", selection: unrelated.id)?.id == unrelated.id)
}

@Test func historySearchIgnoresLeadingAndTrailingWhitespace() {
    let date = Date(timeIntervalSince1970: 0)
    let unrelated = TaskRecord(id: "1", title: "Shopping", state: "done", started: date, mode: "dryRun")
    let matching = TaskRecord(id: "2", title: "Draft notes", state: "done", started: date, mode: "dryRun")
    let tasks = [unrelated, matching]

    #expect(HistoryView.filter(tasks, matching: "  draft notes\n") == [matching])
    #expect(HistoryView.detailTask(from: tasks, matching: "\t \n", selection: unrelated.id)?.id == unrelated.id)
    #expect(HistoryView.filter(tasks, matching: "draft  notes").isEmpty)
}
