#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "store.h"

namespace py = pybind11;
using namespace teresis::agent;

void bind_agent(py::module_& m) {
    using Release = py::call_guard<py::gil_scoped_release>;
    py::class_<Entry>(m, "AgentEntry")
        .def(py::init<std::string, std::string, std::vector<Id>, std::vector<float>, bool>(),
             py::arg("key"), py::arg("text") = "", py::arg("inputs") = py::tuple(),
             py::arg("vector") = py::tuple(), py::arg("erase") = false)
        .def_readonly("key", &Entry::key)
        .def_readonly("text", &Entry::text)
        .def_readonly("inputs", &Entry::inputs)
        .def_readonly("erase", &Entry::erase)
        .def_property_readonly("has_vector", [](const Entry& e) { return !e.vector.empty(); });
    py::class_<Record>(m, "AgentRecord")
        .def_readonly("id", &Record::id)
        .def_readonly("key", &Record::key)
        .def_readonly("text", &Record::text)
        .def_readonly("inputs", &Record::inputs)
        .def_readonly("score", &Record::score);
    py::class_<Passage>(m, "AgentPassage")
        .def_readonly("id", &Passage::id)
        .def_readonly("key", &Passage::key)
        .def_readonly("text", &Passage::text)
        .def_readonly("offset", &Passage::offset)
        .def_readonly("source_bytes", &Passage::source_bytes);
    py::class_<Answer>(m, "AgentAnswer")
        .def_readonly("revision", &Answer::revision)
        .def_readonly("value", &Answer::value)
        .def_readonly("operation", &Answer::operation)
        .def_readonly("reason", &Answer::reason)
        .def_readonly("operands", &Answer::operands)
        .def_readonly("citations", &Answer::citations)
        .def_readonly("passages", &Answer::passages)
        .def_property_readonly("evidence", [](const Answer& a) {
            std::vector<Passage> out;
            for (auto id : a.citations)
                for (const auto& p : a.passages)
                    if (p.id == id) out.push_back(p);
            return out;
        });
    py::class_<Event>(m, "AgentEvent")
        .def_readonly("id", &Event::id)
        .def_readonly("key", &Event::key)
        .def_readonly("date", &Event::date);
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
        .def("answer", &Store::answer, Release{})
        .def("status", &Store::status, Release{})
        .def("suggest", &Store::suggest, Release{})
        .def("passages", &Store::passages, py::arg("branch"), py::arg("query"), py::arg("k"),
             py::arg("budget"), py::arg("at"), py::arg("prefer_complete") = false, Release{})
        .def("search", &Store::search, Release{});
}
