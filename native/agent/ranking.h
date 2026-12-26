#pragma once
#include "../engine.h"
#include "index.h"

namespace teresis::agent {
// Minimum number of candidates scored by the expanded ranker before truncation.
inline constexpr std::size_t ranking_pool = 50;

using TermVisitor = std::function<void(std::string, std::size_t, std::size_t)>;
void scan_terms(std::string_view text, const TermVisitor& visit);
std::vector<std::string> query_stems(std::string_view query);

// The image groups original spellings by v1 stem. One set of frequency
// postings serves both literal BM25 and expanded retrieval.
std::vector<Hit> rank(const Index& index, const View& view,
                      const std::function<std::string_view(teresis::Id)>& content, std::string_view text, std::size_t k);
} // namespace teresis::agent
