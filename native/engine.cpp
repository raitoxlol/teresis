#include "engine.h"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <limits>
#include <queue>
#include <stdexcept>
#include <string_view>
#include <system_error>
#include <unordered_map>
#include <unordered_set>

#include <fcntl.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace teresis {
namespace {

constexpr std::string_view legacy_magic = "TERESIS1";
constexpr std::string_view magic = "TERESIS2";
constexpr std::string_view commit = "TRSCMIT1";
constexpr std::size_t max_payload = 64 * 1024 * 1024;
constexpr std::size_t max_dimension = 16384;
constexpr std::size_t max_vectors = 256;
constexpr std::size_t legacy_header = 2 * sizeof(std::uint32_t);
constexpr std::size_t checked_header = legacy_header + sizeof(std::uint32_t);
constexpr std::size_t payload_header = 5 * sizeof(std::uint32_t) + sizeof(Id);

[[noreturn]] void io_error(const char* operation) {
    throw std::system_error(errno, std::generic_category(), operation);
}

[[noreturn]] void corrupt() {
    throw std::runtime_error("invalid committed .teresis record");
}

struct File {
    int fd;
    explicit File(int descriptor) : fd(descriptor) {
        if (fd < 0) io_error("open");
    }
    ~File() { close(fd); }
    File(const File&) = delete;
    File& operator=(const File&) = delete;
};

void flush(int fd, bool directory = false) {
    while ((directory ? fsync(fd) : fdatasync(fd)) < 0) {
        if (errno != EINTR) io_error(directory ? "fsync directory" : "fdatasync");
    }
}

void write_at(int fd, std::string_view bytes, std::size_t offset) {
    while (!bytes.empty()) {
        const auto n = pwrite(fd, bytes.data(), bytes.size(), static_cast<off_t>(offset));
        if (n < 0) {
            if (errno == EINTR) continue;
            io_error("pwrite");
        }
        if (n == 0) throw std::runtime_error("short .teresis write");
        bytes.remove_prefix(n);
        offset += n;
    }
}

template <typename T>
void put(std::string& out, T value) {
    for (std::size_t i = 0; i < sizeof(T); ++i) {
        out.push_back(static_cast<char>(value & 255));
        value >>= 8;
    }
}

struct Reader {
    std::string_view rest;
    std::string_view take(std::size_t n) {
        if (n > rest.size()) corrupt();
        const auto result = rest.substr(0, n);
        rest.remove_prefix(n);
        return result;
    }
    template <typename T>
    T number() {
        T value = 0;
        const auto bytes = take(sizeof(T));
        for (std::size_t i = 0; i < sizeof(T); ++i) {
            value |= static_cast<T>(static_cast<unsigned char>(bytes[i])) << (8 * i);
        }
        return value;
    }
};

std::uint32_t checksum(std::string_view bytes) {
    static constexpr auto table = [] {
        std::array<std::uint32_t, 256> result{};
        for (std::uint32_t i = 0; i < result.size(); ++i) {
            auto x = i;
            for (int bit = 0; bit < 8; ++bit) x = (x >> 1) ^ (0xEDB88320u & (0u - (x & 1)));
            result[i] = x;
        }
        return result;
    }();
    std::uint32_t crc = ~0u;
    for (unsigned char c : bytes) crc = table[(crc ^ c) & 255] ^ (crc >> 8);
    return ~crc;
}

std::size_t payload_extent(std::string_view bytes) {
    if (bytes.size() < payload_header) return 0;
    Reader body{bytes};
    const auto text = body.number<std::uint32_t>();
    const auto key = body.number<std::uint32_t>();
    const auto count = body.number<std::uint32_t>();
    const auto dim = body.number<std::uint32_t>();
    const auto links = body.number<std::uint32_t>();
    if (!text || count > max_vectors || dim > max_dimension || (!count != !dim)) return 0;
    const auto size = payload_header + std::uint64_t{text} + key + count * dim +
                      std::uint64_t{links} * (sizeof(Id) + sizeof(std::uint32_t));
    return size <= max_payload ? size : 0;
}

bool valid_header(std::string_view bytes, std::size_t frame_header) {
    if (bytes.size() < frame_header) return false;
    if (frame_header == legacy_header) return true;
    Reader crc{bytes.substr(legacy_header, sizeof(std::uint32_t))};
    return checksum(bytes.substr(0, legacy_header)) == crc.number<std::uint32_t>();
}

bool incomplete_tail(std::string_view bytes, std::size_t frame_header) {
    const auto minimum_frame = frame_header + payload_header + 1 + commit.size();
    if (bytes.size() < minimum_frame) return true;
    Reader header{bytes.substr(0, legacy_header)};
    const auto declared = header.number<std::uint32_t>();
    const auto crc = header.number<std::uint32_t>();
    const auto payload = bytes.substr(frame_header);
    const auto size = payload_extent(payload);
    if (!size) return false;
    const auto trusted = valid_header(bytes, frame_header);
    if (payload.size() < size) return trusted && declared == size;
    if (checksum(payload.substr(0, size)) != crc) return false;
    const auto extent = frame_header + size + commit.size();
    if (bytes.size() < extent) return trusted && declared == size;

    // Only a boundary recovered from the checksummed payload can point to a successor.
    const auto next = bytes.substr(extent);
    if (next.size() >= minimum_frame && valid_header(next, frame_header)) {
        Reader candidate{next.substr(0, legacy_header)};
        const auto next_size = candidate.number<std::uint32_t>();
        const auto next_crc = candidate.number<std::uint32_t>();
        const auto body = next.substr(frame_header);
        if (next_size && next_size == payload_extent(body) &&
            body.size() >= next_size + commit.size() &&
            body.substr(next_size).starts_with(commit) &&
            checksum(body.substr(0, next_size)) == next_crc) corrupt();
    }
    return false;
}

using Quantized = std::vector<std::int8_t>;

Quantized quantize(const std::vector<float>& vector) {
    float scale = 0;
    for (float x : vector) {
        if (!std::isfinite(x)) throw std::invalid_argument("vector entries must be finite");
        scale = std::max(scale, std::abs(x));
    }
    if (scale == 0) throw std::invalid_argument("vectors must be nonzero");
    Quantized result;
    result.reserve(vector.size());
    for (float x : vector) result.push_back(static_cast<std::int8_t>(std::lround((x / scale) * 127)));
    return result;
}

float inverse_norm(const std::int8_t* data, std::size_t dim) {
    int norm = 0;
    for (std::size_t i = 0; i < dim; ++i) norm += data[i] * data[i];
    if (!norm) corrupt();
    return 1.0f / std::sqrt(static_cast<float>(norm));
}

std::size_t validate_vectors(const Vectors& vectors, std::size_t expected) {
    if (vectors.empty()) return 0;
    const auto dim = vectors.front().size();
    if (!dim || dim > max_dimension || (expected && dim != expected) || vectors.size() > max_vectors)
        throw std::invalid_argument("invalid vector count or dimension");
    for (const auto& vector : vectors)
        if (vector.size() != dim) throw std::invalid_argument("inconsistent vector dimensions");
    return dim;
}

bool evidence_type(Relation relation) {
    return relation == Relation::supports || relation == Relation::contradicts || relation == Relation::derives;
}

}  // namespace

struct Engine::Impl {
    struct Record {
        std::size_t text_offset = 0;
        std::size_t text_size = 0;
        std::string key;
        std::size_t vector_offset = 0;
        std::vector<float> norms;
        Id superseded_by = 0;
        std::uint32_t stale_hops = 0;
        std::vector<Edge> outgoing;
        std::vector<Edge> incoming;
    };

    struct Mapping {
        const char* data = nullptr;
        std::size_t capacity = 0;
        ~Mapping() { if (data) munmap(const_cast<char*>(data), capacity); }

        void grow(int fd, std::size_t required) {
            if (required <= capacity) return;
            const auto next = std::max(required, capacity ? capacity * 2 : std::size_t{65536});
            void* ptr = mmap(nullptr, next, PROT_READ, MAP_SHARED, fd, 0);
            if (ptr == MAP_FAILED) io_error("mmap");
            if (data) munmap(const_cast<char*>(data), capacity);
            data = static_cast<const char*>(ptr);
            capacity = next;
        }
    };

    File file;
    Mapping map;
    const pid_t owner = getpid();
    std::size_t end = magic.size();
    std::size_t frame_header = checked_header;
    std::size_t dimension = 0;
    std::size_t quarantined = 0;
    bool healthy = true;
    std::vector<Record> records{1};
    std::unordered_map<std::string, Id> keys;

    explicit Impl(const std::string& path) : file(open(path.c_str(), O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600)) {
        if (flock(file.fd, LOCK_EX | LOCK_NB) < 0) io_error("lock .teresis");
        struct stat info{};
        if (fstat(file.fd, &info) < 0) io_error("fstat");
        if (!S_ISREG(info.st_mode)) throw std::invalid_argument(".teresis requires a regular file");
        auto length = static_cast<std::size_t>(info.st_size);
        if (length < magic.size()) {
            if (length) {
                map.grow(file.fd, length);
                const std::string_view prefix(map.data, length);
                if (!magic.starts_with(prefix) && !legacy_magic.starts_with(prefix)) corrupt();
            }
            write_at(file.fd, magic, 0);
            length = magic.size();
        }
        map.grow(file.fd, length);
        const std::string_view signature(map.data, magic.size());
        if (signature == legacy_magic) frame_header = legacy_header;
        else if (signature != magic) corrupt();
        while (length - end >= frame_header) {
            const std::string_view bytes(map.data + end, frame_header);
            if (!valid_header(bytes, frame_header)) break;
            Reader header{bytes};
            const auto size = header.number<std::uint32_t>();
            const auto crc = header.number<std::uint32_t>();
            if (size > max_payload || length - end - frame_header < size + commit.size()) break;
            const auto body = end + frame_header;
            if (std::string_view(map.data + body + size, commit.size()) != commit) break;
            if (checksum({map.data + body, size}) != crc) corrupt();
            replay(body, size);
            end = body + size + commit.size();
        }
        auto parent = std::filesystem::path(path).parent_path();
        File directory(open(parent.empty() ? "." : parent.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
        if (length != end) {
            const std::string_view suffix(map.data + end, length - end);
            if (incomplete_tail(suffix, frame_header)) {
                if (ftruncate(file.fd, static_cast<off_t>(end)) < 0) io_error("recover .teresis");
            } else {
                quarantine(path, suffix);
                quarantined = suffix.size();
            }
        }
        flush(file.fd);
        flush(directory.fd, true);
    }

    void check() const {
        if (getpid() != owner) throw std::runtime_error("cannot use an inherited .teresis handle after fork");
        if (!healthy) throw std::runtime_error(".teresis write failed; close and reopen");
    }

    static void quarantine(const std::string& path, std::string_view suffix) {
        const auto saved_path = path + ".recovery";
        const auto descriptor = open(saved_path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
        if (descriptor >= 0) {
            File saved(descriptor);
            struct stat info{};
            if (fstat(saved.fd, &info) < 0) io_error("fstat .teresis recovery file");
            if (!S_ISREG(info.st_mode) || static_cast<std::size_t>(info.st_size) != suffix.size())
                throw std::runtime_error("existing .teresis recovery file does not match the damaged suffix");
            Mapping copy;
            copy.grow(saved.fd, suffix.size());
            if (std::string_view(copy.data, suffix.size()) != suffix)
                throw std::runtime_error("existing .teresis recovery file does not match the damaged suffix");
            return;
        }
        if (errno != ENOENT) io_error("open .teresis recovery file");
        auto temporary = saved_path + "-XXXXXX";
        File recovery(mkostemp(temporary.data(), O_CLOEXEC));
        try {
            write_at(recovery.fd, suffix, 0);
            flush(recovery.fd);
            if (link(temporary.c_str(), saved_path.c_str()) < 0) io_error("publish .teresis recovery file");
        } catch (...) {
            unlink(temporary.c_str());
            throw;
        }
        if (unlink(temporary.c_str()) < 0) io_error("remove temporary .teresis recovery file");
    }

    const Record& get(Id id) const {
        check();
        if (!id || id >= records.size()) throw std::out_of_range("unknown node id");
        return records[id];
    }

    void add_edge(Id source, Id target, Relation relation) {
        const Edge edge{source, target, relation};
        records[source].outgoing.push_back(edge);
        records[target].incoming.push_back(edge);
    }

    void revise(Id id, Id by) {
        records[id].superseded_by = by;
        add_edge(id, by, Relation::supersedes);
        std::queue<std::pair<Id, std::uint32_t>> pending;
        pending.emplace(id, 0);
        while (!pending.empty()) {
            const auto [source, hops] = pending.front();
            pending.pop();
            for (const auto& edge : records[source].outgoing) {
                if (edge.relation != Relation::derives) continue;
                auto& dest = records[edge.target];
                if (dest.superseded_by || (dest.stale_hops && dest.stale_hops <= hops + 1)) continue;
                dest.stale_hops = hops + 1;
                pending.emplace(edge.target, hops + 1);
            }
        }
    }

    void replay(std::size_t body, std::size_t size) {
        Reader input{{map.data + body, size}};
        const auto text_size = input.number<std::uint32_t>();
        const auto key_size = input.number<std::uint32_t>();
        const auto count = input.number<std::uint32_t>();
        const auto dim = input.number<std::uint32_t>();
        const auto links = input.number<std::uint32_t>();
        const auto replaces = input.number<Id>();
        const Id id = records.size();
        if (!text_size || count > max_vectors || dim > max_dimension || (!count != !dim) ||
            (dim && dimension && dim != dimension) || replaces >= id ||
            (replaces && records[replaces].superseded_by)) corrupt();
        Record record;
        record.text_offset = input.take(text_size).data() - map.data;
        record.text_size = text_size;
        record.key = input.take(key_size);
        if (!record.key.empty()) {
            const auto old = keys.find(record.key);
            if (old != keys.end() && !records[old->second].superseded_by && old->second != replaces) corrupt();
        }
        const auto packed = input.take(count * dim);
        record.vector_offset = packed.data() - map.data;
        for (std::size_t i = 0; i < count; ++i)
            record.norms.push_back(inverse_norm(reinterpret_cast<const std::int8_t*>(packed.data()) + i * dim, dim));
        if (input.rest.size() != static_cast<std::size_t>(links) * (sizeof(Id) + sizeof(std::uint32_t))) corrupt();
        records.push_back(std::move(record));
        for (std::uint32_t i = 0; i < links; ++i) {
            const auto source = input.number<Id>();
            const auto relation = static_cast<Relation>(input.number<std::uint32_t>());
            if (!source || source >= id || !evidence_type(relation)) corrupt();
            add_edge(source, id, relation);
            if (relation != Relation::derives) continue;
            const auto& parent = records[source];
            auto& hops = records[id].stale_hops;
            const auto candidate = parent.superseded_by ? 1 : parent.stale_hops ? parent.stale_hops + 1 : 0;
            if (candidate && (!hops || candidate < hops)) hops = candidate;
        }
        if (!records[id].key.empty()) keys[records[id].key] = id;
        if (replaces) revise(replaces, id);
        if (dim) dimension = dim;
    }
};

Engine::Engine(const std::string& path) : impl_(std::make_unique<Impl>(path)) {}
Engine::~Engine() = default;

std::size_t Engine::size() const {
    impl_->check();
    return impl_->records.size() - 1;
}

std::size_t Engine::quarantined_bytes() const {
    impl_->check();
    return impl_->quarantined;
}

Id Engine::add(const std::string& content, const Vectors& vectors, const std::string& key, Id replaces,
               const std::vector<Evidence>& evidence) {
    auto& s = *impl_;
    s.check();
    if (s.quarantined) throw std::runtime_error(".teresis store is read-only after quarantine");
    const auto dim = validate_vectors(vectors, s.dimension);
    if (!key.empty()) {
        const auto old = s.keys.find(key);
        if (old != s.keys.end() && !s.records[old->second].superseded_by) {
            if (replaces && replaces != old->second) throw std::invalid_argument("conflicting replacement ids");
            replaces = old->second;
        }
    }
    if (replaces && s.get(replaces).superseded_by) throw std::invalid_argument("node already superseded");
    constexpr std::size_t link_size = sizeof(Id) + sizeof(std::uint32_t);
    if (content.empty() || content.size() > max_payload || key.size() > max_payload ||
        evidence.size() > max_payload / link_size ||
        content.size() + key.size() + dim * vectors.size() + evidence.size() * link_size + payload_header > max_payload)
        throw std::invalid_argument("empty content or .teresis record too large");
    for (const auto& edge : evidence) {
        s.get(edge.source);
        if (!evidence_type(edge.relation)) throw std::invalid_argument("invalid evidence relation");
    }

    std::string body;
    put(body, static_cast<std::uint32_t>(content.size()));
    put(body, static_cast<std::uint32_t>(key.size()));
    put(body, static_cast<std::uint32_t>(vectors.size()));
    put(body, static_cast<std::uint32_t>(dim));
    put(body, static_cast<std::uint32_t>(evidence.size()));
    put(body, replaces);
    body += content;
    body += key;
    for (const auto& vector : vectors) {
        const auto packed = quantize(vector);
        body.append(reinterpret_cast<const char*>(packed.data()), packed.size());
    }
    for (const auto& edge : evidence) {
        put(body, edge.source);
        put(body, static_cast<std::uint32_t>(edge.relation));
    }

    std::string frame;
    put(frame, static_cast<std::uint32_t>(body.size()));
    put(frame, checksum(body));
    if (s.frame_header == checked_header) put(frame, checksum(frame));
    frame += body;
    if (s.end > static_cast<std::size_t>(std::numeric_limits<off_t>::max()) - frame.size() - commit.size())
        throw std::overflow_error(".teresis file offset overflow");
    const auto next = s.end + frame.size() + commit.size();
    s.map.grow(s.file.fd, next);
    const Id id = s.records.size();
    s.healthy = false;
    write_at(s.file.fd, frame, s.end);
    flush(s.file.fd);
    write_at(s.file.fd, commit, s.end + frame.size());
    flush(s.file.fd);
    s.replay(s.end + s.frame_header, body.size());
    s.end = next;
    s.healthy = true;
    return id;
}

Node Engine::get(Id id) const {
    const auto& s = *impl_;
    const auto& record = s.get(id);
    return {id, std::string(s.map.data + record.text_offset, record.text_size), record.key,
            record.superseded_by, record.stale_hops};
}

std::vector<Hit> Engine::search(const Vectors& query, std::size_t k, bool include_stale) const {
    const auto& s = *impl_;
    s.check();
    const auto dim = validate_vectors(query, s.dimension);
    if (!k || !dim || !s.dimension) return {};
    std::vector<Quantized> packed;
    std::vector<float> norms;
    for (const auto& vector : query) {
        packed.push_back(quantize(vector));
        norms.push_back(inverse_norm(packed.back().data(), dim));
    }

    const auto better = [](const Hit& a, const Hit& b) {
        return a.score != b.score ? a.score > b.score : a.id > b.id;
    };
    std::priority_queue<Hit, std::vector<Hit>, decltype(better)> top(better);
    for (Id id = 1; id < s.records.size(); ++id) {
        const auto& record = s.records[id];
        if (record.superseded_by || (!include_stale && record.stale_hops) || record.norms.empty()) continue;
        const auto* base = reinterpret_cast<const std::int8_t*>(s.map.data + record.vector_offset);
        float sum = 0;
        for (std::size_t q = 0; q < packed.size(); ++q) {
            float best = -1;
            const auto* a = packed[q].data();
            for (std::size_t v = 0; v < record.norms.size(); ++v) {
                const auto* b = base + v * dim;
                int dot = 0;
                for (std::size_t j = 0; j < dim; ++j) dot += a[j] * b[j];
                best = std::max(best, std::clamp(dot * norms[q] * record.norms[v], -1.0f, 1.0f));
            }
            sum += best;
        }
        const Hit candidate{id, sum};
        if (top.size() == k && better(candidate, top.top())) top.pop();
        if (top.size() < k) top.push(candidate);
    }
    std::vector<Hit> result(top.size());
    for (auto it = result.rbegin(); it != result.rend(); ++it) {
        *it = top.top();
        top.pop();
    }
    return result;
}

std::vector<Edge> Engine::walk(Id start, std::uint32_t depth, bool incoming) const {
    const auto& s = *impl_;
    s.get(start);
    std::queue<std::pair<Id, std::uint32_t>> pending;
    std::unordered_set<Id> visited{start};
    pending.emplace(start, 0);
    std::vector<Edge> result;
    while (!pending.empty()) {
        const auto [id, hops] = pending.front();
        pending.pop();
        if (hops == depth) continue;
        const auto& edges = incoming ? s.records[id].incoming : s.records[id].outgoing;
        for (const auto& edge : edges) {
            result.push_back(edge);
            const auto next = incoming ? edge.source : edge.target;
            if (visited.insert(next).second) pending.emplace(next, hops + 1);
        }
    }
    return result;
}

}  // namespace teresis
