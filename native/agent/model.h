#pragma once
#include <memory>
#include <string>
#include <string_view>
#include <vector>

namespace teresis::agent {
// Runs a BERT encoder from a local Hugging Face folder: config.json, vocab.txt
// and model.safetensors in float32. Nothing is downloaded and no other library
// is used. Calls are thread safe.
class Model {
public:
    explicit Model(const std::string& folder);
    ~Model();
    // Changes when the weights or settings do. Names stored vectors.
    const std::string& name() const;
    std::size_t dimension() const;
    // True for a cross-encoder, which scores a passage against a question.
    bool reads() const;
    // False when the text is mostly Chinese or Japanese and the vocabulary is
    // not: the built-in English models know a few hundred of those characters,
    // while a model for these languages knows thousands.
    bool understands(std::string_view text) const;
    std::vector<std::vector<float>> encode(const std::vector<std::string>& texts, std::size_t threads = 0) const;
    std::vector<float> score(std::string_view query, const std::vector<std::string>& passages,
                             std::size_t threads = 0) const;
    std::vector<int> tokens(std::string_view text) const;
private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};
} // namespace teresis::agent
