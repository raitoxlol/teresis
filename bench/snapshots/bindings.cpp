#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "experimental/snapshots.h"

namespace py = pybind11;
using teresis::experimental::Index;

PYBIND11_MODULE(_snapshots, module) {
    py::class_<Index>(module, "Index")
        .def(py::init<>())
        .def("size", &Index::size)
        .def("append", &Index::append)
        .def("fork", [](Index& index, Index::Snapshot parent, const std::vector<Index::Doc>& remove,
                         const std::vector<Index::Doc>& add) {
            return index.fork(parent, remove, add);
        })
        .def("search", &Index::search);
}
