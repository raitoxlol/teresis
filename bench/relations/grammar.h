#pragma once
#include <algorithm>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <unordered_map>
#include <vector>

namespace teresis::agent::relations {
// Read-only grammatical information. There are no definitions, example
// sentences or substitutions. A missing entry simply supplies no hint.
class Grammar {
    struct Tags {
        std::string pos;
        std::vector<unsigned> senses, parents;
    };
    std::unordered_map<std::string, Tags> tags_;
public:
    explicit Grammar(const std::string& path = {}) {
        if (path.empty()) return;
        std::ifstream file(path);
        std::string line;
        while (std::getline(file, line)) {
            std::istringstream row(line);
            std::string word;
            Tags t;
            std::size_t count;
            if (!(row >> word >> t.pos >> count)) throw std::invalid_argument("invalid grammar");
            unsigned id;
            while (row >> id) (t.senses.size() < count ? t.senses : t.parents).push_back(id);
            if (!row.eof() || t.senses.size() != count || !tags_.emplace(word, std::move(t)).second)
                throw std::invalid_argument("invalid dictionary entry");
        }
        if (!file.eof() || tags_.empty()) throw std::invalid_argument("cannot read dictionary");
    }

    bool has(const std::string& word, char tag) const {
        auto it = tags_.find(word);
        return it != tags_.end() && it->second.pos.find(tag) != std::string::npos;
    }

    bool is_a(const std::string& word, const std::string& type) const {
        auto child = tags_.find(word), parent = tags_.find(type);
        if (child == tags_.end() || parent == tags_.end()) return false;
        const auto& links = child->second.parents;
        for (auto id : parent->second.senses)
            if (std::find(links.begin(), links.end(), id) != links.end()) return true;
        return false;
    }
};
} // namespace teresis::agent::relations
