#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "reader.h"

namespace py = pybind11;
using namespace teresis::agent;

PYBIND11_MODULE(_cases, m) {
    py::class_<cases::Book>(m, "Book")
        .def(py::init<>())
        .def("note", &cases::Book::note)
        .def("seal", &cases::Book::seal)
        .def("bytes", &cases::Book::bytes)
        .def("quote", [](const cases::Book& book, const std::string& question,
                         std::vector<std::tuple<Id, std::string, std::size_t, std::size_t>> input) {
            // Check under the GIL. After seal() the book is immutable.
            if (!book.ready()) throw std::logic_error("seal examples before reading");
            std::vector<Passage> docs;
            for (auto& [id, text, offset, length] : input)
                docs.push_back({id, {}, std::move(text), offset, length});
            cases::Vote v;
            {
                py::gil_scoped_release release;
                v = book.quote(question, docs);
            }
            return py::dict(py::arg("value") = v.text, py::arg("id") = v.id, py::arg("offset") = v.offset,
                            py::arg("length") = v.length, py::arg("stable") = v.stable,
                            py::arg("anchors") = v.anchors, py::arg("terms") = v.terms,
                            py::arg("tie") = v.tie, py::arg("accepted") = v.accepted);
        });
}
