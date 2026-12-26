// Diagnostic only. Emit all eligible coordinates before scoring.
// This interface takes no labels and cannot report a preferred answer.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "features.h"

namespace py = pybind11;
using namespace teresis::agent;

PYBIND11_MODULE(_eligible, m) {
    m.def("spans", [](const std::string& q, std::vector<std::tuple<Id, std::string, std::size_t, std::size_t>> input) {
        std::vector<Passage> hits;
        for (auto& [id, text, offset, n] : input) hits.push_back({id, {}, std::move(text), offset, n});
        std::vector<std::tuple<Id, std::size_t, std::size_t>> spans;
        transfer::positions(q, hits, [&](transfer::Location p, const auto&) {
            spans.emplace_back(p.id, p.offset, p.text.size());
        });
        return spans;
    }, py::call_guard<py::gil_scoped_release>());
}
