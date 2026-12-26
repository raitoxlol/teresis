#include <pybind11/functional.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

#include "engine.h"
#include "trigrams.h"

#include <bit>
#include <cstring>
#include <stdexcept>
#include <string>
#include <string_view>
#include <tuple>
#include <vector>

#if defined(__linux__)
#include <fcntl.h>
#include <linux/fs.h>
#include <sys/syscall.h>
#include <unistd.h>
#elif defined(__APPLE__)
#include <stdio.h>
#endif

namespace py = pybind11;
using namespace teresis;

namespace {

inline std::string_view as_string_view(py::handle obj, const char* name) {
    if (PyUnicode_Check(obj.ptr())) {
        Py_ssize_t len = 0;
        const char* data = PyUnicode_AsUTF8AndSize(obj.ptr(), &len);
        if (!data) throw py::error_already_set();
        return {data, static_cast<std::size_t>(len)};
    }
    if (PyBytes_Check(obj.ptr())) {
        char* data = nullptr;
        Py_ssize_t len = 0;
        if (PyBytes_AsStringAndSize(obj.ptr(), &data, &len) < 0) throw py::error_already_set();
        return {data, static_cast<std::size_t>(len)};
    }
    throw py::type_error(std::string(name) + " must be str");
}

// Extracts a contiguous float32 view with zero copies for 2D float32 buffers
// (NumPy arrays, memoryviews) and a single flat buffer for Python sequences.
// Must be constructed and destroyed while holding the GIL.
class BorrowedVectors {
public:
    explicit BorrowedVectors(py::handle obj) {
        if (obj.is_none()) throw py::type_error("vectors must be a sequence of float sequences");
        if (PyUnicode_Check(obj.ptr()) || PyBytes_Check(obj.ptr()) || PyByteArray_Check(obj.ptr()))
            throw py::type_error("vectors must be a sequence of float sequences");

        if (PyObject_CheckBuffer(obj.ptr())) {
            if (PyObject_GetBuffer(obj.ptr(), &buf_, PyBUF_FORMAT | PyBUF_C_CONTIGUOUS | PyBUF_ND) == 0) {
                if (buf_.ndim == 2 && buf_.shape) {
                    const auto rows = static_cast<std::size_t>(buf_.shape[0]);
                    const auto cols = static_cast<std::size_t>(buf_.shape[1]);
                    if (rows == 0) {
                        PyBuffer_Release(&buf_);
                        view_ = {nullptr, 0, 0};
                        return;
                    }
                    if (buf_.format && std::strcmp(buf_.format, "f") == 0) {
                        has_buf_ = true;
                        view_ = {static_cast<const float*>(buf_.buf), rows, cols};
                        return;
                    }
                    if (buf_.format && std::strcmp(buf_.format, "d") == 0) {
                        const auto total = rows * cols;
                        owned_.resize(total);
                        const auto* src = static_cast<const double*>(buf_.buf);
                        for (std::size_t i = 0; i < total; ++i) owned_[i] = static_cast<float>(src[i]);
                        PyBuffer_Release(&buf_);
                        view_ = {owned_.data(), rows, cols};
                        return;
                    }
                }
                PyBuffer_Release(&buf_);
            } else {
                PyErr_Clear();
            }
        }

        PyObject* fast_ptr = PySequence_Fast(obj.ptr(), "vectors must be a sequence of float sequences");
        if (!fast_ptr) throw py::error_already_set();
        const auto fast = py::reinterpret_steal<py::object>(fast_ptr);
        const auto rows = static_cast<std::size_t>(PySequence_Fast_GET_SIZE(fast.ptr()));
        if (rows == 0) {
            view_ = {nullptr, 0, 0};
            return;
        }
        PyObject** row_items = PySequence_Fast_ITEMS(fast.ptr());
        std::size_t dim = 0;
        for (std::size_t r = 0; r < rows; ++r) {
            PyObject* row = row_items[r];
            if (PyUnicode_Check(row) || PyBytes_Check(row) || PyByteArray_Check(row))
                throw py::type_error("vector entries must be float sequences");

            if (PyObject_CheckBuffer(row)) {
                Py_buffer rbuf{};
                if (PyObject_GetBuffer(row, &rbuf, PyBUF_FORMAT | PyBUF_C_CONTIGUOUS | PyBUF_ND) == 0) {
                    if (rbuf.ndim == 1 && rbuf.shape && rbuf.format &&
                        (std::strcmp(rbuf.format, "f") == 0 || std::strcmp(rbuf.format, "d") == 0)) {
                        const auto cols = static_cast<std::size_t>(rbuf.shape[0]);
                        if (r == 0) {
                            dim = cols;
                            owned_.reserve(rows * dim);
                        } else if (cols != dim) {
                            PyBuffer_Release(&rbuf);
                            throw std::invalid_argument("inconsistent vector dimensions");
                        }
                        const auto base = owned_.size();
                        owned_.resize(base + cols);
                        if (std::strcmp(rbuf.format, "f") == 0) {
                            if (cols) std::memcpy(owned_.data() + base, rbuf.buf, cols * sizeof(float));
                        } else {
                            const auto* src = static_cast<const double*>(rbuf.buf);
                            for (std::size_t c = 0; c < cols; ++c) owned_[base + c] = static_cast<float>(src[c]);
                        }
                        PyBuffer_Release(&rbuf);
                        continue;
                    }
                    PyBuffer_Release(&rbuf);
                } else {
                    PyErr_Clear();
                }
            }

            PyObject* rfast_ptr = PySequence_Fast(row, "vector entries must be float sequences");
            if (!rfast_ptr) throw py::error_already_set();
            const auto rfast = py::reinterpret_steal<py::object>(rfast_ptr);
            const auto cols = static_cast<std::size_t>(PySequence_Fast_GET_SIZE(rfast.ptr()));
            if (r == 0) {
                dim = cols;
                owned_.reserve(rows * dim);
            } else if (cols != dim) {
                throw std::invalid_argument("inconsistent vector dimensions");
            }
            PyObject** col_items = PySequence_Fast_ITEMS(rfast.ptr());
            for (std::size_t c = 0; c < cols; ++c) {
                PyObject* item = col_items[c];
                double val = 0.0;
                if (PyFloat_CheckExact(item)) {
                    val = PyFloat_AS_DOUBLE(item);
                } else if (PyLong_CheckExact(item)) {
                    val = PyLong_AsDouble(item);
                    if (val == -1.0 && PyErr_Occurred()) throw py::error_already_set();
                } else {
                    val = PyFloat_AsDouble(item);
                    if (val == -1.0 && PyErr_Occurred()) throw py::error_already_set();
                }
                owned_.push_back(static_cast<float>(val));
            }
        }
        view_ = {owned_.empty() ? nullptr : owned_.data(), rows, dim};
    }

    ~BorrowedVectors() {
        if (has_buf_) PyBuffer_Release(&buf_);
    }

    BorrowedVectors(const BorrowedVectors&) = delete;
    BorrowedVectors& operator=(const BorrowedVectors&) = delete;

    VectorView view() const noexcept { return view_; }

private:
    Py_buffer buf_{};
    bool has_buf_ = false;
    std::vector<float> owned_;
    VectorView view_{};
};

inline std::vector<Evidence> extract_evidence(py::handle obj) {
    if (obj.is_none()) throw py::type_error("evidence must be a sequence of Evidence");
    PyObject* fast_ptr = PySequence_Fast(obj.ptr(), "evidence must be a sequence of Evidence");
    if (!fast_ptr) throw py::error_already_set();
    const auto fast = py::reinterpret_steal<py::object>(fast_ptr);
    const auto n = static_cast<std::size_t>(PySequence_Fast_GET_SIZE(fast.ptr()));
    std::vector<Evidence> out;
    if (!n) return out;
    out.reserve(n);
    PyObject** items = PySequence_Fast_ITEMS(fast.ptr());
    for (std::size_t i = 0; i < n; ++i) out.push_back(py::cast<const Evidence&>(py::handle(items[i])));
    return out;
}

using ToldRow = std::tuple<Id, bool, Id>;
using WatchRow = std::tuple<std::string, std::size_t, std::size_t, std::size_t, std::vector<float>>;
using BriefingRow = std::tuple<Id, Id, std::uint32_t, std::vector<ToldRow>, std::vector<std::string>,
                               std::vector<WatchRow>>;

BriefingRow export_state(const Briefing& briefing) {
    const auto state = [&] {
        py::gil_scoped_release release;
        return briefing.state();
    }();
    BriefingRow row{state.synced, state.watched, state.fingerprint, {}, {state.absent.begin(), state.absent.end()}, {}};
    for (const auto& [id, told] : state.told) std::get<3>(row).emplace_back(id, told.undercut, told.seen);
    for (const auto& watch : state.watches)
        std::get<5>(row).emplace_back(watch.text, watch.k, watch.count, watch.dim, watch.vectors);
    return row;
}

Briefing::State import_state(const BriefingRow& row) {
    Briefing::State state;
    std::tie(state.synced, state.watched, state.fingerprint) =
        std::tuple{std::get<0>(row), std::get<1>(row), std::get<2>(row)};
    for (const auto& [id, undercut, seen] : std::get<3>(row)) state.told[id] = {undercut, seen};
    state.absent.insert(std::get<4>(row).begin(), std::get<4>(row).end());
    for (const auto& [text, k, count, dim, vectors] : std::get<5>(row))
        state.watches.push_back({text, vectors, count, dim, k});
    return state;
}

}  // namespace

void bind_agent(py::module_&);

PYBIND11_MODULE(_mmap_native, module) {
    bind_agent(module);
    module.def("_rename_exclusive", [](const std::string& src, const std::string& dst) {
        if (src.find('\0') != std::string::npos || dst.find('\0') != std::string::npos)
            throw std::invalid_argument("invalid migration path");
#if defined(__linux__) && defined(SYS_renameat2)
        if (syscall(SYS_renameat2, AT_FDCWD, src.c_str(), AT_FDCWD, dst.c_str(), RENAME_NOREPLACE) == 0) return;
#elif defined(__APPLE__)
        if (renamex_np(src.c_str(), dst.c_str(), RENAME_EXCL) == 0) return;
#else
        errno = ENOTSUP;
#endif
        PyErr_SetFromErrnoWithFilename(PyExc_OSError, dst.c_str());
        throw py::error_already_set();
    });
    module.def("_stage_migration_log", [](const std::string& directory, py::iterable rows) {
        auto it = rows.begin();
        const auto end = rows.end();
        py::gil_scoped_release release;
        stage_migration_log(directory, [&](std::string& content, std::string& key) {
            py::gil_scoped_acquire acquire;
            if (PyErr_CheckSignals() != 0) throw py::error_already_set();
            if (it == end) return false;
            std::tie(content, key) = (*it).cast<std::pair<std::string, std::string>>();
            ++it;
            return true;
        });
    });
    // Build missing vote columns together in one pass over already scoped rows.
    module.def("_trigram_columns", [](const py::list& rows, const std::vector<std::string>& grams) {
        const AsciiTrigrams query(grams);
        std::vector<std::string> columns(grams.size(), std::string(rows.size(), '\0'));
        std::size_t row = 0;
        for (const auto& item : rows) {
            if (!PyTuple_Check(item.ptr()) || row >= columns.front().size()) throw py::value_error("invalid row");
            const auto pair = py::reinterpret_borrow<py::tuple>(item);
            if (pair.size() != 2) throw py::value_error("expected a row and its text");
            auto bits = query.matches(as_string_view(pair[1], "content"));
            while (bits) {
                columns[std::countr_zero(bits)][row] = 1;
                bits &= bits - 1;
            }
            ++row;
        }
        py::list result;
        for (const auto& column : columns) result.append(py::bytes(column));
        return result;
    });
    py::enum_<Relation>(module, "Relation")
        .value("SUPPORTS", Relation::supports)
        .value("CONTRADICTS", Relation::contradicts)
        .value("DERIVES", Relation::derives)
        .value("SUPERSEDES", Relation::supersedes);
    py::class_<Evidence>(module, "Evidence")
        .def(py::init<Id, Relation>(), py::arg("source"), py::arg("relation"))
        .def_readonly("source", &Evidence::source)
        .def_readonly("relation", &Evidence::relation);
    py::class_<Edge>(module, "Edge")
        .def_readonly("source", &Edge::source)
        .def_readonly("target", &Edge::target)
        .def_readonly("relation", &Edge::relation);
    py::class_<Node>(module, "Node")
        .def_readonly("id", &Node::id)
        .def_readonly("content", &Node::content)
        .def_readonly("key", &Node::key)
        .def_readonly("superseded_by", &Node::superseded_by)
        .def_readonly("stale_hops", &Node::stale_hops);
    py::class_<Hit>(module, "Hit")
        .def(py::init<Id, float>(), py::arg("id"), py::arg("score"))
        .def_readonly("id", &Hit::id)
        .def_readonly("score", &Hit::score);
    py::enum_<StepState>(module, "StepState")
        .value("CURRENT", StepState::current)
        .value("READY", StepState::ready)
        .value("WAITING", StepState::waiting)
        .value("BLOCKED", StepState::blocked)
        .value("UNRESOLVED", StepState::unresolved);
    py::class_<PlanStep>(module, "PlanStep")
        .def_readonly("id", &PlanStep::id)
        .def_readonly("state", &PlanStep::state)
        .def_readonly("inputs", &PlanStep::inputs)
        .def_readonly("conflicts", &PlanStep::conflicts);
    py::class_<Plan>(module, "Plan")
        .def_readonly("goals", &Plan::goals)
        .def_readonly("steps", &Plan::steps);
    using Release = py::call_guard<py::gil_scoped_release>;
    // Arguments are converted (or borrowed via buffer/UTF-8 views) before
    // releasing the GIL. pybind11's Tool trampoline reacquires it only while
    // invoking the Python callback.
    py::class_<Engine>(module, "Engine")
        .def(py::init<const std::string&, bool, Id>(), py::arg("path"), py::kw_only(),
             py::arg("read_only") = false, py::arg("horizon") = Id{0}, Release{})
        .def("__len__", &Engine::size, Release{})
        .def("checkpoint", &Engine::checkpoint, Release{})
        .def_property_readonly("quarantined_bytes", [](const Engine& engine) {
            py::gil_scoped_release release;
            return engine.quarantined_bytes();
        })
        .def("add",
             [](Engine& engine, py::object content_obj, py::object vectors_obj,
                py::object key_obj, Id replaces, py::object evidence_obj,
                py::object session_obj, bool infer) {
                 const auto content = as_string_view(content_obj, "content");
                 const auto key = as_string_view(key_obj, "key");
                 const auto session = as_string_view(session_obj, "session");
                 const BorrowedVectors vecs(vectors_obj);
                 const auto evidence = extract_evidence(evidence_obj);
                 py::gil_scoped_release release;
                 return engine.add_view(content, vecs.view(), key, replaces, evidence, session, infer);
             },
             py::arg("content"), py::arg("vectors") = py::tuple(),
             py::kw_only(), py::arg("key") = "", py::arg("replaces") = Id{0},
             py::arg("evidence") = py::tuple(), py::arg("session") = "", py::arg("infer") = false)
        .def("trigram_search", &Engine::trigram_search, py::arg("grams"), py::arg("k"), Release{})
        .def("_literal_search", &Engine::literal_search, py::arg("text"), py::arg("k"), Release{})
        .def("get", &Engine::get, py::arg("id"), Release{})
        .def("get_many", [](const Engine& engine, const std::vector<Id>& ids) {
            return engine.get_many(ids);
        }, py::arg("ids"), Release{})
        .def("lookup",
             [](const Engine& engine, py::object key_obj) {
                 const auto key = as_string_view(key_obj, "key");
                 py::gil_scoped_release release;
                 return engine.lookup_view(key);
             },
             py::arg("key"))
        .def("compute", &Engine::compute, py::arg("key"), py::arg("inputs"), py::arg("tool"), Release{})
        .def("refresh", &Engine::refresh, py::arg("goals"), py::arg("tools"), py::arg("budget"),
             py::arg("limit") = 10000, Release{})
        .def("resume", &Engine::resume, py::arg("goals"), py::arg("limit") = 10000, Release{})
        .def("focus", &Engine::focus, py::arg("text"), py::arg("k") = 1, py::arg("limit") = 10000, Release{})
        .def("pending", &Engine::pending, py::arg("limit") = 10000, Release{})
        .def("derive",
             [](Engine& engine, py::object content_obj, const std::vector<Id>& inputs,
                py::object key_obj, Id repair, py::object vectors_obj, py::object session_obj) {
                 const auto content = as_string_view(content_obj, "content");
                 const auto key = as_string_view(key_obj, "key");
                 const auto session = as_string_view(session_obj, "session");
                 const BorrowedVectors vecs(vectors_obj);
                 py::gil_scoped_release release;
                 return engine.derive_view(content, inputs, key, repair, vecs.view(), session);
             },
             py::arg("content"), py::arg("inputs"), py::kw_only(),
             py::arg("key") = "", py::arg("repair") = Id{0}, py::arg("vectors") = py::tuple(),
             py::arg("session") = "")
        .def("search",
             [](const Engine& engine, py::object query_obj, std::size_t k, bool include_stale) {
                 const BorrowedVectors query(query_obj);
                 py::gil_scoped_release release;
                 return engine.search_view(query.view(), k, include_stale);
             },
             py::arg("query"), py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false)
        .def("hybrid",
             [](const Engine& engine, py::object text_obj, py::object query_obj, std::size_t k,
                bool include_stale) {
                 const auto text = as_string_view(text_obj, "text");
                 const BorrowedVectors query(query_obj);
                 py::gil_scoped_release release;
                 return engine.hybrid_view(text, query.view(), k, include_stale);
             },
             py::arg("text"), py::arg("query") = py::tuple(), py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false)
        .def("context",
             [](const Engine& engine, py::object content_obj, py::object session_obj,
                py::object key_obj, Id replaces) {
                 const auto content = as_string_view(content_obj, "content");
                 const auto session = as_string_view(session_obj, "session");
                 const auto key = as_string_view(key_obj, "key");
                 py::gil_scoped_release release;
                 return engine.context_view(content, session, key, replaces);
             },
             py::arg("content"), py::arg("session"), py::kw_only(),
             py::arg("key") = "", py::arg("replaces") = Id{0})
        .def("walk", &Engine::walk, py::arg("start"), py::arg("depth") = 1,
             py::kw_only(), py::arg("incoming") = false, Release{});
    py::enum_<Change>(module, "Change")
        .value("REPLACED", Change::replaced)
        .value("UNDERCUT", Change::undercut)
        .value("DISPUTED", Change::disputed);
    py::class_<Correction>(module, "Correction")
        .def_readonly("change", &Correction::change)
        .def_readonly("told", &Correction::told)
        .def_readonly("cause", &Correction::cause)
        .def_readonly("now", &Correction::now);
    py::class_<Update>(module, "Update")
        .def_readonly("horizon", &Update::horizon)
        .def_readonly("written", &Update::written)
        .def_readonly("corrections", &Update::corrections)
        .def_readonly("fresh", &Update::fresh)
        .def_readonly("known", &Update::known);
    py::class_<Briefing>(module, "Briefing")
        .def(py::init<Engine&>(), py::arg("engine"), py::keep_alive<1, 2>())
        .def(py::init([](Engine& engine, const BriefingRow& row) {
            auto state = import_state(row);
            py::gil_scoped_release release;
            return std::make_unique<Briefing>(engine, std::move(state));
        }), py::arg("engine"), py::arg("state"), py::keep_alive<1, 2>())
        .def("ask",
             [](Briefing& briefing, py::object text_obj, py::object query_obj, std::size_t k, bool watch) {
                 const auto text = as_string_view(text_obj, "text");
                 const BorrowedVectors query(query_obj);
                 py::gil_scoped_release release;
                 return briefing.ask(text, query.view(), k, watch);
             },
             py::arg("text"), py::arg("query") = py::tuple(), py::arg("k") = 5, py::kw_only(),
             py::arg("watch") = false)
        .def("look",
             [](Briefing& briefing, py::object key_obj) {
                 const auto key = as_string_view(key_obj, "key");
                 py::gil_scoped_release release;
                 return briefing.look(key);
             },
             py::arg("key"))
        .def("sync", &Briefing::sync, Release{})
        .def("add",
             [](Briefing& briefing, py::object content_obj, py::object vectors_obj, py::object key_obj,
                Id replaces, py::object evidence_obj, py::object session_obj) {
                 const auto content = as_string_view(content_obj, "content");
                 const auto key = as_string_view(key_obj, "key");
                 const auto session = as_string_view(session_obj, "session");
                 const BorrowedVectors vecs(vectors_obj);
                 const auto evidence = extract_evidence(evidence_obj);
                 py::gil_scoped_release release;
                 return briefing.add(content, vecs.view(), key, replaces, evidence, session);
             },
             py::arg("content"), py::arg("vectors") = py::tuple(), py::kw_only(), py::arg("key") = "",
             py::arg("replaces") = Id{0}, py::arg("evidence") = py::tuple(), py::arg("session") = "")
        .def("derive",
             [](Briefing& briefing, py::object content_obj, const std::vector<Id>& inputs, py::object key_obj,
                Id repair, py::object vectors_obj, py::object session_obj) {
                 const auto content = as_string_view(content_obj, "content");
                 const auto key = as_string_view(key_obj, "key");
                 const auto session = as_string_view(session_obj, "session");
                 const BorrowedVectors vecs(vectors_obj);
                 py::gil_scoped_release release;
                 return briefing.derive(content, inputs, key, repair, vecs.view(), session);
             },
             py::arg("content"), py::arg("inputs"), py::kw_only(), py::arg("key") = "", py::arg("repair") = Id{0},
             py::arg("vectors") = py::tuple(), py::arg("session") = "")
        .def("forget", [](Briefing& briefing, const std::vector<Id>& ids) { briefing.forget(ids); },
             py::arg("ids"), Release{})
        .def("reset", &Briefing::reset, Release{})
        .def("state", &export_state);
    py::enum_<AnchorKind>(module, "AnchorKind")
        .value("ENTITY", AnchorKind::entity)
        .value("TEMPORAL", AnchorKind::temporal)
        .value("SESSION", AnchorKind::session)
        .value("EVIDENCE", AnchorKind::evidence);
    py::class_<EpisodicEngine>(module, "EpisodicEngine")
        .def(py::init<const std::string&>())
        .def("__len__", &EpisodicEngine::size)
        .def("add", &EpisodicEngine::add, py::arg("content"), py::kw_only(),
             py::arg("key") = "", py::arg("replaces") = Id{0}, py::arg("evidence") = std::vector<Evidence>{},
             py::arg("session") = "", py::arg("entities") = std::vector<std::string>{},
             py::arg("temporal") = std::vector<std::string>{})
        .def("get", &EpisodicEngine::get, py::arg("id"))
        .def("anchors", &EpisodicEngine::anchors, py::arg("id"))
        .def("search", &EpisodicEngine::search, py::arg("query"), py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false, py::arg("graph") = true);
}
