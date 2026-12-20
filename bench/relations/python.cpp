// Benchmark binding. No dataset, IDs of gold records, answers or grades.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "read.h"

namespace py = pybind11;
using namespace teresis::agent;

PYBIND11_MODULE(_relations, m) {
    py::class_<relations::Grammar>(m, "Grammar").def(py::init<const std::string&>());
    m.def("read", [](const std::string& question, const std::string& day,
                     std::vector<std::tuple<Id, std::string, std::string, std::size_t, std::size_t>> rows,
                     const relations::Grammar& grammar) {
        std::vector<Passage> input;
        for (auto& [id, key, text, start, size] : rows)
            input.push_back({id, std::move(key), std::move(text), start, size});
        relations::Result result;
        {
            py::gil_scoped_release release;
            result = relations::read(question, day, input, grammar);
        }
        py::list evidence;
        for (auto c : result.evidence) {
            auto it = std::find_if(input.begin(), input.end(), [&](const auto& row) { return c.id == row.id; });
            if (it == input.end() || c.offset < it->offset || c.offset - it->offset > it->text.size() ||
                !c.length || c.length > it->text.size() - (c.offset - it->offset))
                throw std::logic_error("citation outside visible evidence");
            evidence.append(py::make_tuple(c.id, c.offset, c.length, it->text.substr(c.offset - it->offset, c.length)));
        }
        py::object proposal = result.proposal.empty() ? py::none() : py::cast(result.proposal);
        return py::dict(py::arg("kind") = result.kind, py::arg("reason") = result.reason,
                        py::arg("value") = result.reason.empty() ? proposal : py::none(),
                        py::arg("proposal") = proposal, py::arg("operation") = result.operation,
                        py::arg("evidence") = evidence);
    }, py::arg("question"), py::arg("day"), py::arg("rows"), py::arg("grammar") = relations::Grammar{});
}
