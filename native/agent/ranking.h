#pragma once
#include "../engine.h"
#include "index.h"

namespace teresis::agent {
// The image groups original spellings by v1 stem. One set of frequency
// postings serves both literal BM25 and expanded retrieval.
std::vector<Hit> rank(const Index& index, const View& view,
                      const std::function<std::string_view(teresis::Id)>& content, std::string_view text, std::size_t k);
} // namespace teresis::agent
