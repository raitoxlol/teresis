#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "model.h"
#include "store.h"

namespace py = pybind11;
using namespace teresis::agent;

namespace {
// Text that is not valid Unicode raises a ValueError, where pybind11 alone
// would report a TypeError.
std::string utf8(const py::handle& value) {
    if (PyBytes_Check(value.ptr())) return value.cast<std::string>();
    if (!PyUnicode_Check(value.ptr())) throw py::type_error("expected text");
    Py_ssize_t size = 0;
    const char* data = PyUnicode_AsUTF8AndSize(value.ptr(), &size);
    if (!data) throw py::error_already_set();
    return {data, static_cast<std::size_t>(size)};
}
std::vector<std::string> utf8(const std::vector<py::object>& values) {
    std::vector<std::string> out;
    out.reserve(values.size());
    for (const auto& value : values) out.push_back(utf8(value));
    return out;
}
} // namespace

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
        if (changes_only && batch.unchanged()) return out;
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
    py::class_<Model>(m, "AgentModel")
        .def(py::init([](const py::object& folder) {
            // Folder names are bytes, not always UTF-8.
            const auto path = py::module_::import("os").attr("fsencode")(folder).cast<std::string>();
            py::gil_scoped_release release;
            return std::make_unique<Model>(path);
        }))
        .def_property_readonly("name", &Model::name)
        .def_property_readonly("dimension", &Model::dimension)
        .def_property_readonly("reads", &Model::reads)
        .def("understands", [](const Model& model, const py::object& text) { return model.understands(utf8(text)); })
        .def("tokens", [](const Model& model, const py::object& text) {
            const auto given = utf8(text);
            py::gil_scoped_release release;
            return model.tokens(given);
        })
        .def("encode", [](const Model& model, const std::vector<py::object>& texts, std::size_t threads) {
            const auto given = utf8(texts);
            py::gil_scoped_release release;
            return model.encode(given, threads);
        }, py::arg("texts"), py::arg("threads") = 0)
        .def("score", [](const Model& model, const py::object& query, const std::vector<py::object>& passages,
                         std::size_t threads) {
            const auto asked = utf8(query);
            const auto given = utf8(passages);
            py::gil_scoped_release release;
            return model.score(asked, given, threads);
        }, py::arg("query"), py::arg("passages"), py::arg("threads") = 0);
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
        .def("index", &Store::index, Release{})
        .def("verify", &Store::verify, Release{})
        .def_static("verify_file", [](const std::string& path) {
            if (path.find('\0') != std::string::npos) throw std::invalid_argument("invalid journal path");
            return Store::verify_file(path);
        }, py::arg("path"), Release{})
        .def("get", &Store::get, Release{})
        .def("by_id", &Store::by_id, Release{})
        .def("find_exact", &Store::find_exact, Release{})
        .def("browse", &Store::browse, Release{})
        .def("history", &Store::history, Release{})
        .def("replace", [](Store& store, std::string request, std::string branch, std::string model,
                           Entry entry, Id expected_id, std::optional<Revision> expected_head,
                           std::optional<ExactMatch> match) {
            return store.commit({"write", std::move(request), std::move(branch), {}, std::move(model),
                                 0, {std::move(entry)}}, expected_id, expected_head, std::move(match)).ids.at(0);
        }, py::arg("request"), py::arg("branch"), py::arg("model"), py::arg("entry"),
           py::arg("expected_id"), py::arg("expected_head") = py::none(), py::arg("match") = py::none(), Release{})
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
        .def("search", &Store::search, py::arg("branch"), py::arg("text"), py::arg("vector"), py::arg("k"),
             py::arg("at"), py::arg("expanded"), py::arg("model"), py::arg("prefer_key") = false, Release{})
        .def("recall", &Store::recall, py::arg("branch"), py::arg("text"), py::arg("vector"), py::arg("k"),
             py::arg("as_of") = 0, py::arg("model") = "", py::arg("reader") = nullptr, py::arg("threads") = 0,
             Release{});
}
