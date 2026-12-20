// Benchmark only. A reader never receives the journal or an answer label.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "spans.h"

namespace py = pybind11;
using namespace teresis::agent;

PYBIND11_MODULE(_readers, m) {
    m.def("read", [](const std::string& query, const std::string& reference,
                     std::vector<std::tuple<Id, std::string, std::size_t, std::size_t>> windows, bool spans) {
        std::optional<calendar::Day> day;
        if (!reference.empty()) day = calendar::require_day(reference);
        reader::Answer answer;
        for (auto& [id, text, offset, size] : windows) {
            if (offset > size || text.size() > size - offset) throw std::invalid_argument("invalid window");
            answer.passages.push_back({id, {}, std::move(text), offset, size});
        }
        (spans ? reader::spans : reader::solve)(query, day, answer);
        return py::dict(py::arg("value") = answer.value, py::arg("operation") = answer.operation,
                        py::arg("reason") = answer.reason, py::arg("operands") = answer.operands,
                        py::arg("citations") = answer.citations);
    });
}
