#include "engine.h"

#include <pybind11/functional.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;
using namespace teresis;

PYBIND11_MODULE(_mmap_native, module) {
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
    // Arguments are converted before releasing the GIL. pybind11's Tool
    // trampoline reacquires it only while invoking the Python callback.
    py::class_<Engine>(module, "Engine")
        .def(py::init<const std::string&, bool>(), py::arg("path"), py::kw_only(),
             py::arg("read_only") = false, Release{})
        .def("__len__", &Engine::size, Release{})
        .def("checkpoint", &Engine::checkpoint, Release{})
        .def_property_readonly("quarantined_bytes", [](const Engine& engine) {
            py::gil_scoped_release release;
            return engine.quarantined_bytes();
        })
        .def("add", &Engine::add, py::arg("content"), py::arg("vectors") = Vectors{},
             py::kw_only(), py::arg("key") = "", py::arg("replaces") = Id{0},
             py::arg("evidence") = std::vector<Evidence>{}, py::arg("session") = "", py::arg("infer") = false,
             Release{})
        .def("get", &Engine::get, py::arg("id"), Release{})
        .def("lookup", &Engine::lookup, py::arg("key"), Release{})
        .def("compute", &Engine::compute, py::arg("key"), py::arg("inputs"), py::arg("tool"), Release{})
        .def("refresh", &Engine::refresh, py::arg("goals"), py::arg("tools"), py::arg("budget"),
             py::arg("limit") = 10000, Release{})
        .def("resume", &Engine::resume, py::arg("goals"), py::arg("limit") = 10000, Release{})
        .def("focus", &Engine::focus, py::arg("text"), py::arg("k") = 1, py::arg("limit") = 10000, Release{})
        .def("pending", &Engine::pending, py::arg("limit") = 10000, Release{})
        .def("derive", &Engine::derive, py::arg("content"), py::arg("inputs"), py::kw_only(),
             py::arg("key") = "", py::arg("repair") = Id{0}, py::arg("vectors") = Vectors{},
             py::arg("session") = "", Release{})
        .def("search", &Engine::search, py::arg("query"), py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false, Release{})
        .def("hybrid", &Engine::hybrid, py::arg("text"), py::arg("query") = Vectors{}, py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false, Release{})
        .def("context", &Engine::context, py::arg("content"), py::arg("session"), py::kw_only(),
             py::arg("key") = "", py::arg("replaces") = Id{0}, Release{})
        .def("walk", &Engine::walk, py::arg("start"), py::arg("depth") = 1,
             py::kw_only(), py::arg("incoming") = false, Release{});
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
