#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "store.h"

namespace py = pybind11;
using namespace teresis::agent;

void bind_agent(py::module_& m) {
    using Release = py::call_guard<py::gil_scoped_release>;
    py::class_<Report>(m, "AgentReport")
        .def(py::init<Id, std::string, std::string, std::size_t>(),
             py::arg("id"), py::arg("key"), py::arg("text"), py::arg("offset"))
        .def_readonly("id", &Report::id)
        .def_readonly("key", &Report::key)
        .def_readonly("text", &Report::text)
        .def_readonly("offset", &Report::offset);
    py::class_<Entry>(m, "AgentEntry")
        .def(py::init<std::string, std::string, std::vector<Id>, std::vector<float>, bool>(),
             py::arg("key"), py::arg("text") = "", py::arg("inputs") = py::tuple(),
             py::arg("vector") = py::tuple(), py::arg("erase") = false)
        .def_static("relation", &Entry::relation, py::arg("scope"), py::arg("subject"),
                    py::arg("relation"), py::arg("sources"))
        .def_static("quoted_relation", &Entry::quoted_relation, py::arg("scope"), py::arg("subject"),
                    py::arg("relation"), py::arg("quotes"))
        .def_readonly("key", &Entry::key)
        .def_readonly("text", &Entry::text)
        .def_readonly("inputs", &Entry::inputs)
        .def_readonly("erase", &Entry::erase)
        .def_property_readonly("has_vector", [](const Entry& e) { return !e.vector.empty(); });
    py::class_<Record>(m, "AgentRecord")
        .def("quote", &Record::quote, py::arg("value"), py::arg("offset") = py::none(), Release{})
        .def_readonly("id", &Record::id)
        .def_readonly("key", &Record::key)
        .def_readonly("text", &Record::text)
        .def_readonly("inputs", &Record::inputs)
        .def_readonly("score", &Record::score);
    py::class_<Passage>(m, "AgentPassage")
        .def("quote", &Passage::quote, py::arg("value"), py::arg("offset") = py::none(), Release{})
        .def_readonly("id", &Passage::id)
        .def_readonly("key", &Passage::key)
        .def_readonly("text", &Passage::text)
        .def_readonly("offset", &Passage::offset)
        .def_readonly("source_bytes", &Passage::source_bytes);
    py::class_<Step>(m, "AgentStep")
        .def_readonly("id", &Step::id)
        .def_readonly("key", &Step::key)
        .def_readonly("subject", &Step::subject)
        .def_readonly("relation", &Step::relation)
        .def_readonly("reports", &Step::reports);
    py::class_<Resolution>(m, "AgentResolution")
        .def_readonly("revision", &Resolution::revision)
        .def_readonly("status", &Resolution::status)
        .def_readonly("value", &Resolution::value)
        .def_readonly("keys", &Resolution::keys)
        .def_readonly("inputs", &Resolution::inputs)
        .def_readonly("steps", &Resolution::steps);
    auto decisions = [](const RelationBatch& batch, bool changes_only) {
        py::dict out;
        for (std::size_t i = 0; i < batch.size(); ++i)
            if (!changes_only || batch.changed(i))
                out[py::str(batch.subject(i))] = py::make_tuple(batch.status(i), batch.value(i));
        return out;
    };
    py::class_<RelationBatch>(m, "AgentRelationBatch")
        .def_property_readonly("revision", &RelationBatch::revision)
        .def_property_readonly("since", &RelationBatch::since)
        .def_property_readonly("answers", [decisions](const RelationBatch& batch) { return decisions(batch, false); })
        .def_property_readonly("changes", [decisions](const RelationBatch& batch) { return decisions(batch, true); });
    py::class_<Event>(m, "AgentEvent")
        .def_readonly("id", &Event::id)
        .def_readonly("key", &Event::key)
        .def_readonly("date", &Event::date);
    py::class_<Interval>(m, "AgentInterval")
        .def_readonly("revision", &Interval::revision)
        .def_readonly("start", &Interval::start)
        .def_readonly("end", &Interval::end)
        .def_readonly("days", &Interval::days);
    py::class_<EventChange>(m, "AgentEventChange")
        .def_readonly("before", &EventChange::before)
        .def_readonly("now", &EventChange::now);
    py::class_<EventDelta>(m, "AgentEventDelta")
        .def_readonly("since", &EventDelta::since)
        .def_readonly("added", &EventDelta::added)
        .def_readonly("removed", &EventDelta::removed)
        .def_readonly("corrected", &EventDelta::corrected)
        .def_readonly("changes", &EventDelta::changes);
    py::class_<Timeline>(m, "AgentTimeline")
        .def_readonly("revision", &Timeline::revision)
        .def_readonly("count", &Timeline::count)
        .def_readonly("first", &Timeline::first)
        .def_readonly("last", &Timeline::last)
        .def_readonly("days", &Timeline::days)
        .def_readonly("delta", &Timeline::delta)
        .def_readonly("events", &Timeline::events);
    py::class_<Suggestion>(m, "AgentSuggestion")
        .def_readonly("key", &Suggestion::key)
        .def_readonly("id", &Suggestion::id)
        .def_readonly("latest", &Suggestion::latest)
        .def_readonly("support", &Suggestion::support)
        .def_readonly("depth", &Suggestion::depth)
        .def_readonly("exact", &Suggestion::exact)
        .def_readonly("weight", &Suggestion::weight);
    py::class_<Result>(m, "AgentResult")
        .def_readonly("revision", &Result::revision)
        .def_readonly("ids", &Result::ids);
    py::class_<Cause>(m, "AgentCause")
        .def_readonly("before", &Cause::before)
        .def_readonly("now", &Cause::now);
    py::class_<Change>(m, "AgentChange")
        .def_readonly("key", &Change::key)
        .def_readonly("before", &Change::before)
        .def_readonly("now", &Change::now)
        .def_readonly("causes", &Change::causes);
    py::class_<Status>(m, "AgentStatus")
        .def_readonly("head", &Status::head)
        .def_readonly("receipt", &Status::receipt)
        .def_readonly("pending", &Status::pending);
    py::class_<Store>(m, "AgentEngine")
        .def(py::init<const std::string&>(), Release{})
        .def("commit", [](Store& store, std::string op, std::string request, std::string branch,
                          std::string session, std::string target, Revision expected,
                          std::vector<Entry> entries) {
            return store.commit({std::move(op), std::move(request), std::move(branch), std::move(session),
                                 std::move(target), expected, std::move(entries)});
        }, Release{})
        .def("prior", [](Store& store, std::string op, std::string request, std::string branch,
                         std::string session, std::string target, Revision expected, std::vector<Entry> entries) {
            return store.prior({std::move(op), std::move(request), std::move(branch), std::move(session),
                                std::move(target), expected, std::move(entries)});
        }, Release{})
        .def("compact", &Store::compact, Release{})
        .def("checkpoint", &Store::checkpoint, Release{})
        .def("get", &Store::get, Release{})
        .def("timeline", &Store::timeline, Release{})
        .def("resolve", &Store::resolve, Release{})
        .def("resolve_many", &Store::resolve_many, Release{})
        .def("refresh", &Store::refresh, Release{})
        .def("interval", &Store::interval, Release{})
        .def("conversation", &Store::conversation, py::arg("branch"), py::arg("query"), py::arg("k"),
             py::arg("budget"), py::arg("at"), py::arg("speaker_first") = false, Release{})
        .def("status", &Store::status, Release{})
        .def("suggest", &Store::suggest, Release{})
        .def("passages", &Store::passages, py::arg("branch"), py::arg("query"), py::arg("k"),
             py::arg("budget"), py::arg("at"), py::arg("prefer_complete") = false, Release{})
        .def("search", &Store::search, Release{});
}
