#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "rank.h"

namespace py = pybind11;
using namespace teresis::agent;
using transfer::Ranker;

PYBIND11_MODULE(_transfer, m) {
    py::class_<Ranker>(m, "Ranker")
        .def(py::init<>())
        .def("note", [](Ranker& r, const std::string& q, const std::string& text, std::size_t start, std::size_t n) {
            return r.note(q, Passage{1, {}, text, 0, text.size()}, start, n);
        })
        .def("rows", &Ranker::rows)
        .def("fit", &Ranker::fit)
        .def("bytes", &Ranker::bytes)
        .def("quote", [](const Ranker& r, const std::string& q,
                         std::vector<std::tuple<Id, std::string, std::size_t, std::size_t>> input) {
            if (!r.ready()) throw std::logic_error("fit before reading");
            std::vector<Passage> hits;
            for (auto& [id, text, offset, n] : input) hits.push_back({id, {}, std::move(text), offset, n});
            transfer::Prediction x;
            {
                py::gil_scoped_release release;
                x = r.predict(q, hits);
            }
            return py::dict(py::arg("id") = x.id, py::arg("offset") = x.offset, py::arg("value") = x.text,
                            py::arg("length") = x.text.size(), py::arg("tie") = x.tie,
                            py::arg("points") = x.points, py::arg("runner_up") = x.runner_up);
        });
}
