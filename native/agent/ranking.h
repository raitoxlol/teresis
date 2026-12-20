#pragma once
#include "../engine.h"
#include "../experimental/snapshots.h"

namespace teresis::agent {
// Minimum number of candidates scored by the expanded ranker before truncation.
inline constexpr std::size_t ranking_pool = 50;

// Map the original spellings to v1 stems once per distinct word. One set
// of frequency postings serves both literal BM25 and expanded retrieval.
using Forms = std::unordered_map<std::string, std::vector<std::string>>;
using TermVisitor = std::function<void(std::string, std::size_t, std::size_t)>;
void scan_terms(std::string_view text, const TermVisitor& visit);
std::vector<std::string> query_stems(std::string_view query);
void register_form(Forms& forms, const std::string& word);
std::vector<std::string> tokenize(std::string_view text);
std::vector<Hit> rank(const experimental::Index& index, std::size_t view, const Forms& forms,
                      const std::function<std::string_view(teresis::Id)>& content, std::string_view text, std::size_t k);
} // namespace teresis::agent
