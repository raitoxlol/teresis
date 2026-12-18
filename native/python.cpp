#include "engine.h"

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
    py::class_<Engine>(module, "Engine")
        .def(py::init<const std::string&>())
        .def("__len__", &Engine::size)
        .def("checkpoint", &Engine::checkpoint)
        .def_property_readonly("quarantined_bytes", &Engine::quarantined_bytes)
        .def("add", &Engine::add, py::arg("content"), py::arg("vectors") = Vectors{},
             py::kw_only(), py::arg("key") = "", py::arg("replaces") = Id{0},
             py::arg("evidence") = std::vector<Evidence>{}, py::arg("session") = "", py::arg("infer") = false)
        .def("get", &Engine::get, py::arg("id"))
        .def("search", &Engine::search, py::arg("query"), py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false)
        .def("hybrid", &Engine::hybrid, py::arg("text"), py::arg("query") = Vectors{}, py::arg("k") = 5,
             py::kw_only(), py::arg("include_stale") = false)
        .def("context", &Engine::context, py::arg("content"), py::arg("session"), py::kw_only(),
             py::arg("key") = "", py::arg("replaces") = Id{0})
        .def("walk", &Engine::walk, py::arg("start"), py::arg("depth") = 1,
             py::kw_only(), py::arg("incoming") = false);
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
