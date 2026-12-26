// The image of a journal as the C++ reads it, printed as image_dump.blood does.
#include "../../native/agent/image.h"
#include <cmath>
#include <cstdio>
#include <iostream>
using namespace teresis::agent;

static std::string out;
static void say(const char* label, std::initializer_list<std::uint64_t> values) {
    out += label;
    for (auto v : values) out += " " + std::to_string(v);
}
static void spell(Bytes word) {
    out += " ";
    for (unsigned char c : word) out += "0123456789abcdef"[c >> 4], out += "0123456789abcdef"[c & 15];
}
template<class Rows> static void numbers(const Rows& rows) {
    for (auto v : rows) out += " " + std::to_string(v);
}

static void dump(const Image& image) {
    const auto& h = image.header();
    say("image", {h.end, h.sequence, h.floor, h.high, h.dimension, h.checkpointed});
    spell(image.text(h.model));
    out += "\n";
    const auto docs = image.rows<DocRow>(Part::docs);
    const auto children = image.rows<Id>(Part::children);
    for (std::size_t i = 0; i < docs.size(); ++i) {
        const auto& r = docs[i];
        say("doc", {r.text, r.length, r.sum, r.id, r.identity});
        spell(image.text({r.key, r.key_length, 0}));
        out += " inputs";
        numbers(image.rows<Id>(Part::inputs, r.inputs, r.input_count));
        out += " children";
        const std::uint64_t next = i + 1 < docs.size() ? docs[i + 1].children : children.size();
        if (next < r.children) corrupt();
        numbers(image.rows<Id>(Part::children, r.children, next - r.children));
        out += "\n";
    }
    out += "lengths";
    numbers(image.rows<Id>(Part::lengths));
    out += "\nordinals";
    numbers(image.rows<Id>(Part::ordinals));
    out += "\ninverses";
    numbers(image.rows<Id>(Part::inverses));
    const auto vectors = image.rows<char>(Part::vectors);
    say("\nvectors", {crc({vectors.data(), vectors.size()})});
    out += "\n";
    const auto terms = image.rows<TermRow>(Part::terms);
    for (const auto& r : terms) {
        const auto word = image.text(r.word);
        const auto* found = image.find<TermRow>(Part::terms, Part::term_slots, hash(word),
            [&](const TermRow& t) { return image.text(t.word) == word; });
        say("term", {found ? std::uint64_t(found - terms.data()) : terms.size()});
        spell(word);
        for (const auto& b : image.rows<Block>(Part::blocks, r.blocks, r.block_count)) {
            std::uint64_t at = r.frequency + b.first;
            for (auto mask = b.mask; mask; mask &= mask - 1, ++at) {
                const std::uint64_t tf = r.wide ? image.rows<Id>(Part::wide, at, 1)[0]
                    : image.rows<std::uint8_t>(Part::narrow, at, 1)[0];
                say("", {b.index * 64ull + std::countr_zero(mask), tf});
            }
        }
        out += "\n";
    }
    const auto forms = image.rows<FormRow>(Part::forms);
    for (const auto& r : forms) {
        const auto stem = image.text(r.stem);
        const auto* found = image.find<FormRow>(Part::forms, Part::form_slots, hash(stem),
            [&](const FormRow& f) { return image.text(f.stem) == stem; });
        say("form", {found ? std::uint64_t(found - forms.data()) : forms.size()});
        spell(stem);
        numbers(image.rows<Id>(Part::form_terms, r.first, r.count));
        out += "\n";
    }
    const auto branches = image.rows<BranchRow>(Part::branches);
    const auto keys = image.rows<KeyRow>(Part::keys);
    const auto pages = image.rows<Page>(Part::pages);
    for (std::size_t b = 0; b < branches.size(); ++b) {
        const auto& r = branches[b];
        say("branch", {r.base, r.parent, r.merged, r.count, r.words, r.length});
        spell(image.text(r.name));
        out += "\nlog";
        for (const auto& row : image.rows<LogRow>(Part::log, r.log, r.log_count)) say("", {row.revision, row.end});
        out += "\nchanges";
        numbers(image.rows<Id>(Part::changes, r.changes, r.change_count));
        out += "\nlive";
        const auto directory = image.rows<Id>(Part::directory, r.pages, r.page_count);
        for (std::uint64_t w = 0; w < r.words; ++w) {
            const Id page = directory[w / 32];
            if (page > pages.size()) corrupt();
            say("", {page ? pages[page - 1][w % 32] : 0});
        }
        out += "\n";
        for (const auto& k : image.rows<KeyRow>(Part::keys, r.keys, r.key_count)) {
            const auto key = image.text(k.key);
            const auto* found = image.find<KeyRow>(Part::keys, Part::key_slots, hash(key, b),
                [&](const KeyRow& x) { return x.branch == b && image.text(x.key) == key; });
            say("key", {found ? std::uint64_t(found - keys.data()) : keys.size(), k.branch});
            spell(key);
            for (const auto& v : image.rows<Version>(Part::history, k.history, k.count)) say("", {v.revision, v.id});
            out += "\n";
        }
    }
    for (const auto& r : image.rows<SessionRow>(Part::sessions)) {
        say("session", {r.receipt});
        spell(image.text(r.branch));
        spell(image.text(r.name));
        for (const auto& s : image.rows<Str>(Part::seen, r.seen, r.count)) spell(image.text(s)), say("", {s.extra});
        out += "\n";
    }
    const auto requests = image.rows<RequestRow>(Part::requests);
    for (const auto& r : requests) {
        const auto name = image.text(r.name);
        const auto* found = image.find<RequestRow>(Part::requests, Part::request_slots, hash(name),
            [&](const RequestRow& q) { return image.text(q.name) == name; });
        say("request", {found ? std::uint64_t(found - requests.data()) : requests.size(), r.revision, r.offset,
                        r.length, r.sum});
        spell(name);
        numbers(image.rows<Id>(Part::request_ids, r.ids, r.count));
        out += "\n";
    }
    for (const auto& e : image.rows<EventRow>(Part::events)) {
        say("event", {e.revision});
        numbers(image.rows<Id>(Part::members, e.first, e.count));
        out += "\n";
    }
    for (const auto& s : image.rows<Str>(Part::work_keys)) say("work", {s.extra}), spell(image.text(s)), out += "\n";
}

// --vectors FILE COUNT writes records that carry vectors, which the Store takes
// only from a program that has a model.
static void add_vectors(const char* path, int count) {
    Store store(path);
    for (int i = 0; i < count; ++i) {
        Command c{"write", "v" + std::to_string(i), "main", "", "test-model", 0, {}};
        Entry e;
        e.key = "vector/" + std::to_string(i % 70);
        e.text = "deploy lunch " + std::to_string(i);
        for (int d = 0; d < 8; ++d) e.vector.push_back(std::sin(float(i * 8 + d + 1)));
        c.entries.push_back(std::move(e));
        store.commit(c);
    }
}

int main(int, char** argv) {
    if (std::string(argv[1]) == "--vectors") return add_vectors(argv[2], std::atoi(argv[3])), 0;
    try {
        Journal journal(argv[1]);
        const auto image = Image::open(std::string(argv[1]) + "-index");
        const auto* h = image ? &image->header() : nullptr;
        if (!h || !journal.resume(h->marks, h->mark_count, h->end, h->sequence)) throw std::runtime_error("unusable");
        const auto docs = image->rows<DocRow>(Part::docs).size();
        const auto vectors = image->rows<Id>(Part::ordinals).size();
        image->check({Part::vectors, Part::blocks, Part::narrow, Part::wide});
        if (image->rows<Id>(Part::lengths).size() != docs + 1 || image->rows<float>(Part::inverses).size() != vectors ||
            h->high < docs || image->rows<std::int8_t>(Part::vectors).size() != vectors * h->dimension) corrupt();
        dump(*image);
        std::fputs(out.c_str(), stdout);
    } catch (const std::exception& why) {
        if (std::getenv("WHY")) std::fprintf(stderr, "%s\n", why.what());
        std::puts("unusable");
    }
}
