#pragma once
#include "journal.h"

#include <array>
#include <atomic>
#include <cmath>
#include <cstring>
#include <map>
#include <optional>
#include <span>
#include <type_traits>

// A derived image of a journal prefix, next to it on disk. Every process
// maps the same pages, so opening costs neither a replay nor a private copy.
// The journal stays the only source of truth: a missing, stale, damaged or
// foreign image is ignored and rebuilt. Bodies stay in the journal.
namespace teresis::agent {
static_assert(std::endian::native == std::endian::little, "images are little endian");

struct Str { std::uint64_t offset; Id length, extra; };
struct DocRow { std::uint64_t text; Id length, sum, id, identity, key_length, inputs; std::uint64_t key; Id input_count, children; };
struct Block { std::uint64_t mask; Id index, first; };
struct TermRow { Str word; std::uint64_t blocks, frequency; Id block_count, wide; };
struct FormRow { Str stem; std::uint64_t first; Id count, unused; };
struct LogRow { Revision revision; std::uint64_t end; };
struct BranchRow {
    Str name;
    Revision base;
    std::uint64_t log, changes, log_count, change_count, pages, page_count, words, length, keys, key_count;
    Id parent, merged, count, unused;
};
struct KeyRow { Str key; std::uint64_t history; Id count, branch; };
struct Version { Revision revision; Id id, unused; };
struct SessionRow { Str branch, name; Revision receipt; std::uint64_t seen, count; };
struct RequestRow { Str name; Revision revision; std::uint64_t offset, length, ids; Id count, sum; };
struct EventRow { Revision revision; std::uint64_t first; std::uint64_t count; };
using Page = std::array<std::uint64_t, 32>;

enum class Part : unsigned {
    strings, docs, inputs, children, lengths, ordinals, inverses, terms, term_slots, forms, form_slots,
    form_terms, branches, log, changes, directory, pages, keys, key_slots, history, sessions, seen,
    requests, request_slots, request_ids, events, members, work_keys,
    // Large parts are verified by the first operation that scans them.
    vectors, blocks, narrow, wide,
    count
};
constexpr auto parts = static_cast<unsigned>(Part::count);
// 0002: Chinese and Japanese are stored as pairs of characters.
constexpr Bytes image_magic = "TRIX0002";
constexpr std::size_t image_chunk = 1u << 20;

struct ImageHeader {
    char magic[8];
    std::uint64_t bytes, end, sequence, floor;
    Id high, dimension, checkpointed, unused;
    Str model;
    std::uint64_t mark_count;
    Mark marks[Marks::limit + 1];
    struct { std::uint64_t offset, bytes, sum; } part[parts];
    std::uint64_t sum;
};
static_assert(std::is_trivially_copyable_v<ImageHeader> && sizeof(ImageHeader) <= 4096);

inline std::uint64_t hash(Bytes s, std::uint64_t seed = 0) {
    std::uint64_t h = 1469598103934665603ull ^ (seed * 0x9E3779B97F4A7C15ull);
    for (unsigned char c : s) h = (h ^ c) * 1099511628211ull;
    h ^= h >> 32;
    h *= 0xD6E8FEB86659FD93ull;
    return h ^ (h >> 32);
}
inline std::vector<Id> slots(std::size_t rows, const std::function<std::uint64_t(std::size_t)>& of) {
    if (!rows) return {};
    std::vector<Id> table(std::bit_ceil(rows * 2));
    for (std::size_t i = 0; i < rows; ++i) {
        auto at = of(i) & (table.size() - 1);
        while (table[at]) at = (at + 1) & (table.size() - 1);
        table[at] = static_cast<Id>(i + 1);
    }
    return table;
}

// Large parts are summed in fixed chunks so they can be streamed out.
struct Sum {
    std::string sums, pending;
    void add(Bytes b) {
        while (!b.empty()) {
            if (pending.empty() && b.size() >= image_chunk) {
                note(b.substr(0, image_chunk));
                b.remove_prefix(image_chunk);
                continue;
            }
            const auto n = std::min(b.size(), image_chunk - pending.size());
            pending.append(b.substr(0, n));
            b.remove_prefix(n);
            if (pending.size() == image_chunk) { note(pending); pending.clear(); }
        }
    }
    std::uint64_t finish() {
        if (!pending.empty()) note(pending);
        pending.clear();
        return crc(sums);
    }
private:
    void note(Bytes b) {
        const auto value = crc(b);
        sums.append(reinterpret_cast<const char*>(&value), sizeof value);
    }
};

class ImageWriter {
    std::string path_, temp_;
    std::optional<File> file_;
    off_t at_ = 4096;
    std::string buffer_;
    Sum sum_;
    void drain() {
        write_all(file_->fd, buffer_, at_);
        at_ += buffer_.size();
        buffer_.clear();
    }
public:
    ImageHeader header{};
    std::string strings;
    explicit ImageWriter(const std::string& path) : path_(path), temp_(path + ".XXXXXX") {
        file_.emplace(mkstemp(temp_.data()));
        syscheck(fcntl(file_->fd, F_SETFD, FD_CLOEXEC));
    }
    ~ImageWriter() { if (!temp_.empty()) unlink(temp_.c_str()); }
    Str text(Bytes s) {
        Str out{strings.size(), static_cast<Id>(s.size()), 0};
        strings.append(s);
        return out;
    }
    template<class Fill> void stream(Part p, Fill fill) {
        auto& part = header.part[static_cast<unsigned>(p)];
        part.offset = at_ + buffer_.size();
        sum_ = {};
        fill([&](const void* data, std::size_t bytes) {
            const Bytes b{static_cast<const char*>(data), bytes};
            sum_.add(b);
            part.bytes += bytes;
            buffer_.append(b);
            if (buffer_.size() >= image_chunk) drain();
        });
        part.sum = sum_.finish();
        buffer_.append((64 - (at_ + buffer_.size()) % 64) % 64, '\0');
    }
    template<class T> void put(Part p, const std::vector<T>& rows) {
        static_assert(std::is_trivially_copyable_v<T>);
        stream(p, [&](auto emit) { if (!rows.empty()) emit(rows.data(), rows.size() * sizeof(T)); });
    }
    void finish() {
        stream(Part::strings, [&](auto emit) { emit(strings.data(), strings.size()); });
        drain();
        image_magic.copy(header.magic, sizeof header.magic);
        header.bytes = at_;
        header.sum = 0;
        header.sum = crc({reinterpret_cast<const char*>(&header), sizeof header});
        write_all(file_->fd, {reinterpret_cast<const char*>(&header), sizeof header}, 0);
        syscheck(ftruncate(file_->fd, at_));
        syscheck(fsync(file_->fd));
    }
    void install() {
        syscheck(rename(temp_.c_str(), path_.c_str()));
        temp_.clear();
    }
};

class Image {
    std::string path_;
    std::unique_ptr<Journal::Mapping> map_;
    ImageHeader header_{};
    mutable std::array<std::atomic<bool>, parts> checked_{};
    Bytes raw(Part p) const {
        const auto& part = header_.part[static_cast<unsigned>(p)];
        return map_->bytes().substr(part.offset, part.bytes);
    }
    bool sound(Part p) const {
        Sum sum;
        sum.add(raw(p));
        return sum.finish() == header_.part[static_cast<unsigned>(p)].sum;
    }
    Image() = default;
public:
    // Null when there is nothing usable. Never an error: the journal decides.
    static std::unique_ptr<Image> open(const std::string& path, bool owner_read = false) {
        const int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
        if (owner_read && fd < 0 && errno != ENOENT) syscheck(fd);
        if (fd < 0) return nullptr;
        File file(fd);
        if (owner_read) require_private_file(fd);
        struct stat st{};
        if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 4096) return nullptr;
        std::unique_ptr<Image> image(new Image);
        if (!owner_read) image->path_ = path;
        image->map_ = std::make_unique<Journal::Mapping>(fd, st.st_size);
        auto& h = image->header_;
        std::memcpy(&h, image->map_->bytes().data(), sizeof h);
        const auto sum = std::exchange(h.sum, 0);
        if (Bytes(h.magic, 8) != image_magic || crc({reinterpret_cast<const char*>(&h), sizeof h}) != sum ||
            h.bytes != static_cast<std::uint64_t>(st.st_size) || !h.mark_count || h.mark_count > std::size(h.marks))
            return nullptr;
        for (const auto& part : h.part)
            if (part.offset % 64 || part.offset > h.bytes || part.bytes > h.bytes - part.offset) return nullptr;
        for (unsigned p = 0; p < static_cast<unsigned>(Part::vectors); ++p)
            if (!image->sound(static_cast<Part>(p))) return nullptr;
        return image;
    }
    const ImageHeader& header() const { return header_; }
    void check(std::initializer_list<Part> list) const {
        for (auto p : list) {
            auto& done = checked_[static_cast<unsigned>(p)];
            if (done.load(std::memory_order_acquire)) continue;
            if (!sound(p)) {
                if (!path_.empty()) unlink(path_.c_str());
                throw std::runtime_error("damaged agent index, reopen store to rebuild it");
            }
            done.store(true, std::memory_order_release);
        }
    }
    template<class T> std::span<const T> rows(Part p) const {
        const auto b = raw(p);
        return {reinterpret_cast<const T*>(b.data()), b.size() / sizeof(T)};
    }
    template<class T> std::span<const T> rows(Part p, std::uint64_t first, std::uint64_t count) const {
        const auto all = rows<T>(p);
        if (first > all.size() || count > all.size() - first) corrupt();
        return all.subspan(first, count);
    }
    Bytes text(Str s) const {
        const auto all = raw(Part::strings);
        if (s.offset > all.size() || s.length > all.size() - s.offset) corrupt();
        return all.substr(s.offset, s.length);
    }
    template<class Row, class Same>
    const Row* find(Part table, Part index, std::uint64_t h, Same same) const {
        const auto slot = rows<Id>(index);
        if (slot.empty()) return nullptr;
        const auto all = rows<Row>(table);
        for (auto at = h & (slot.size() - 1); slot[at]; at = (at + 1) & (slot.size() - 1)) {
            if (slot[at] > all.size()) corrupt();
            const auto& row = all[slot[at] - 1];
            if (same(row)) return &row;
        }
        return nullptr;
    }
};

// Immutable rows from the image followed by the rows added since.
template<class T> struct Layered {
    std::span<const T> base;
    std::vector<T> tail;
    std::size_t size() const { return base.size() + tail.size(); }
    bool empty() const { return !size(); }
    const T& operator[](std::size_t i) const { return i < base.size() ? base[i] : tail[i - base.size()]; }
    const T& back() const { return tail.empty() ? base.back() : tail.back(); }
    void push_back(const T& value) { tail.push_back(value); }
    template<class Emit> void write(Emit emit) const {
        if (!base.empty()) emit(base.data(), base.size_bytes());
        if (!tail.empty()) emit(tail.data(), tail.size() * sizeof(T));
    }
};
} // namespace teresis::agent
