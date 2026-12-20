#include <pybind11/pybind11.h>
#include <pybind11/stl.h>
#include <map>
#include "agent/work.h"
#include "experience.h"
#include <cmath>
#include <string>

namespace py = pybind11;
using namespace teresis::agent;

static std::string clean(std::string s) {
    std::string out;
    for (unsigned char c : s) {
        if (c >= 'A' && c <= 'Z') c += 'a'-'A';
        if (c < 128 && !(c >= 'a' && c <= 'z') && !(c >= '0' && c <= '9')) {
            if (out.empty() || out.back() == ' ') continue;
            c = ' ';
        }
        out.push_back(c);
    }
    return out;
}

// Compile a question into copy instructions. A document can supply any
// non-overlapping set of query fragments. The dynamic program chooses
// the splice boundaries independently for every source.
class Copies {
    std::vector<std::string> sources;
public:
    explicit Copies(std::vector<std::string> data) {
        for (auto& text : data) sources.push_back(clean(std::move(text)));
    }
    std::vector<std::size_t> predict(std::string question, std::size_t k) const {
        auto q = clean(std::move(question));
        std::size_t n = q.size();
        if (n < 3) return {};
        std::vector<int> head(65536, -1), prev(n);
        auto hash = [](const char* p) -> unsigned {
            return ((static_cast<unsigned char>(p[0])*257u + static_cast<unsigned char>(p[1]))*257u
                    + static_cast<unsigned char>(p[2])) & 65535;
        };
        for (std::size_t i=0; i+3<=n; ++i) {
            auto& a = head[hash(q.data()+i)];
            prev[i] = a;
            a = static_cast<int>(i);
        }
        std::vector<unsigned> lengths(n * sources.size()), counts(n);
        for (std::size_t id=0; id<sources.size(); ++id) {
            auto& s = sources[id];
            auto* row = lengths.data() + n*id;
            for (std::size_t j=0; j+3<=s.size(); ++j) {
                for (int i=head[hash(s.data()+j)]; i>=0; i=prev[i]) {
                    if (q.compare(i,3,s,j,3) != 0) continue;
                    if (!row[i]) ++counts[i];
                    unsigned len = 3;
                    while (i+len<n && j+len<s.size() && q[i+len]==s[j+len]) ++len;
                    row[i] = std::max(row[i],len);
                }
            }
        }
        std::vector<double> bits(n+1), best(n+1);
        for (std::size_t i=0; i<n; ++i)
            bits[i+1] = bits[i] + std::log2((sources.size()+1.0)/(counts[i]+1.0));
        std::vector<std::pair<double,std::size_t>> scores;
        for (std::size_t id=0; id<sources.size(); ++id) {
            const double address = std::log2(sources[id].size()+1);
            for (std::size_t i=n; i--;) {
                best[i] = best[i+1];
                for (unsigned len=3; len<=lengths[n*id+i]; ++len) {
                    double gain = bits[i+len-2]-bits[i] - address;
                    best[i] = std::max(best[i], gain + best[i+len]);
                }
            }
            if (best[0]>0) scores.emplace_back(-best[0], id);
        }
        k = std::min(k, scores.size());
        std::partial_sort(scores.begin(), scores.begin()+k, scores.end());
        std::vector<std::size_t> result;
        for (std::size_t i=0; i<k; ++i) result.push_back(scores[i].second);
        return result;
    }
};

PYBIND11_MODULE(_prototype, m) {
    py::class_<WorkHistory>(m, "WorkHistory").def(py::init<>())
        .def("learn", [](WorkHistory& h, Revision rev, const std::map<Id, std::string>& keys) {
            std::vector<Id> members;
            for (auto& [id, key] : keys) members.push_back(id);
            h.learn(rev, std::move(members), [&](Id id) -> const auto& { return keys.at(id); });
        })
        .def("predict", [](const WorkHistory& h, const std::string& key, Id cue, std::size_t k) {
            std::vector<Id> out;
            for (auto p : h.predict(key, cue, k, [](auto) {return true;}, [](auto) {return true;}))
                out.push_back(p.identity);
            return out;
        });
    py::class_<Copies>(m, "Copies").def(py::init<std::vector<std::string>>()).def("predict", &Copies::predict);
    py::class_<Experience>(m, "Experience").def(py::init<>()).def("learn", &Experience::learn)
        .def("predict", [](const Experience& e, Token t, std::size_t k) {
            std::vector<Token> out;
            for (auto p : e.predict(std::span(&t,1), k, [](auto) {return true;}, [](auto) {return true;}))
                out.push_back(p.token);
            return out;
        });
}
