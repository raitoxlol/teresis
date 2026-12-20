// Reuse the native window selector on alternative lists of source ordinals.
// This is a benchmark helper. It never opens a journal or sees judgments.
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include "../native/agent/passages.h"

namespace py = pybind11;
namespace {
using namespace teresis::agent;

class Selector {
    std::vector<std::string> docs;
    Forms forms;
    teresis::experimental::Index index{tokenize, [this](const auto& word) { register_form(forms, word); }};
    std::size_t view;

public:
    explicit Selector(std::vector<std::string> texts) : docs(std::move(texts)) {
        std::vector<teresis::experimental::Index::Doc> ids;
        for (auto& doc : docs) ids.push_back(index.append(doc));
        view = index.fork(0, {}, ids);
    }

    auto windows(const std::string& query, const std::vector<std::size_t>& ids,
                 const std::vector<std::size_t>& limits) const {
        Focus focus(index, view, forms, query);
        std::vector<std::pair<std::size_t, std::size_t>> out;
        for (auto id : ids) out.push_back(focus.select(docs.at(id), limits.at(out.size())));
        return out;
    }
};
} // namespace

PYBIND11_MODULE(_coverage_focus, m) {
    py::class_<Selector>(m, "Selector")
        .def(py::init<std::vector<std::string>>())
        .def("windows", &Selector::windows);
}
