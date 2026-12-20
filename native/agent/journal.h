#pragma once
#include "store.h"
#include "../kernels.h"

#include <bit>
#include <cerrno>
#include <fcntl.h>
#include <filesystem>
#include <limits>
#include <memory>
#include <utility>
#include <stdexcept>
#include <string_view>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <system_error>
#include <unistd.h>

namespace teresis::agent {
using Bytes = std::string_view;
constexpr std::size_t max_frame = 64u << 20;
constexpr std::size_t max_items = 65536;
constexpr std::size_t max_dimension = 16384;

inline std::uint32_t crc(Bytes s) {
    static auto checksum = kernels::select_crc32c();
    return checksum(s);
}
[[noreturn]] inline void corrupt() { throw std::runtime_error("damaged agent journal"); }

struct Encoder {
    std::string bytes;
    void number(Revision n) {
        for (int i = 0; i < 8; ++i) bytes.push_back(static_cast<char>(n >> (i * 8)));
    }
    void small(Id n) {
        for (int i = 0; i < 4; ++i) bytes.push_back(static_cast<char>(n >> (i * 8)));
    }
    void text(Bytes s) {
        if (s.size() > max_frame) throw std::length_error("field too large");
        number(s.size());
        bytes.append(s);
    }
};
struct Decoder {
    Bytes bytes;
    Revision number(Revision limit = std::numeric_limits<Revision>::max()) {
        if (bytes.size() < 8) corrupt();
        Revision n = 0;
        for (int i = 0; i < 8; ++i) n |= Revision(static_cast<unsigned char>(bytes[i])) << (i * 8);
        bytes.remove_prefix(8);
        if (n > limit) corrupt();
        return n;
    }
    Id small() {
        if (bytes.size() < 4) corrupt();
        Id n = 0;
        for (int i = 0; i < 4; ++i) n |= Id(static_cast<unsigned char>(bytes[i])) << (i * 8);
        bytes.remove_prefix(4);
        return n;
    }
    Bytes take(std::size_t n) {
        if (n > bytes.size()) corrupt();
        Bytes s = bytes.substr(0, n);
        bytes.remove_prefix(n);
        return s;
    }
    std::string text() { return std::string(take(number())); }
};

inline std::string encode(const Command& c) {
    Encoder out;
    out.text(c.op); out.text(c.request); out.text(c.branch); out.text(c.session); out.text(c.target);
    out.number(c.expected);
    if (c.entries.size() > max_items) throw std::length_error("too many entries");
    out.number(c.entries.size());
    for (const auto& e : c.entries) {
        if (e.inputs.size() > max_items || e.vector.size() > max_dimension)
            throw std::length_error("too many inputs or vector dimensions");
        out.text(e.key); out.text(e.text); out.number(e.erase);
        out.number(e.inputs.size());
        for (Id id : e.inputs) out.number(id);
        out.number(e.vector.size());
        for (float x : e.vector) out.small(std::bit_cast<Id>(x));
        if (out.bytes.size() > max_frame) throw std::length_error("transaction too large");
    }
    if (out.bytes.size() > max_frame) throw std::length_error("transaction too large");
    return std::move(out.bytes);
}
template<class Skip>
inline Command decode(Bytes bytes, Skip mapped) {
    Decoder in{bytes};
    Command c;
    c.op = in.text(); c.request = in.text(); c.branch = in.text();
    c.session = in.text(); c.target = in.text(); c.expected = in.number();
    c.entries.resize(in.number(max_items));
    for (auto& e : c.entries) {
        e.key = in.text(); e.text = in.text(); e.erase = in.number(1);
        e.inputs.resize(in.number(max_items));
        for (auto& id : e.inputs) id = in.number(UINT32_MAX);
        auto dim = in.number(max_dimension);
        if (mapped(e, dim)) {
            in.take(dim * sizeof(float));
            continue;
        }
        e.vector.resize(dim);
        for (auto& x : e.vector) x = std::bit_cast<float>(in.small());
    }
    if (!in.bytes.empty()) corrupt();
    return c;
}

inline Command decode(Bytes bytes) {
    return decode(bytes, [](const Entry&, std::size_t) { return false; });
}

inline void syscheck(int result) {
    if (result < 0) throw std::system_error(errno, std::generic_category(), "agent journal");
}
struct File {
    int fd;
    explicit File(int value) : fd(value) { syscheck(fd); }
    File(const File&) = delete;
    ~File() { ::close(fd); }
};
struct Lease {
    int fd;
    Lease(int value, int mode) : fd(value) { syscheck(flock(fd, mode)); }
    Lease(const Lease&) = delete;
    ~Lease() { flock(fd, LOCK_UN); }
};

// A complete frame is a durable body followed by a
// commit marker. Only a short final frame is recoverable automatically.
constexpr Bytes base_magic = "BASE0001";

class Journal {
    std::string path_;
    bool compacted_ = false;
    File file_;
    static constexpr Bytes magic = "TRAG0001";
    static constexpr Bytes new_magic = "TRAG0002";
    static constexpr Bytes marker = "COMMIT08";
    static constexpr std::size_t header = 32;
    off_t offset_ = magic.size();
    Revision sequence_ = 0;
    pid_t owner_ = getpid();

    static void write(int fd, Bytes bytes, off_t offset) {
        while (!bytes.empty()) {
            const auto n = pwrite(fd, bytes.data(), bytes.size(), offset);
            if (n < 0 && errno == EINTR) continue;
            syscheck(n);
            if (!n) throw std::runtime_error("short journal write");
            bytes.remove_prefix(n);
            offset += n;
        }
    }
    off_t size() const {
        struct stat st{};
        syscheck(fstat(file_.fd, &st));
        if (!S_ISREG(st.st_mode)) throw std::runtime_error("expected regular journal file");
        if (!st.st_nlink) throw std::runtime_error("journal replaced, reopen store");
        return st.st_size;
    }

public:
    explicit Journal(const std::string& path)
        : path_(std::filesystem::absolute(path).string()),
          file_(open(path_.c_str(), O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0600)) {
        auto lock = lease(true);
        if (!size()) {
            write(file_.fd, magic, 0);
            syscheck(fsync(file_.fd));
            auto pos = path.rfind('/');
            File parent(open(pos == std::string::npos ? "." : path.substr(0, pos + 1).c_str(),
                             O_RDONLY | O_DIRECTORY | O_CLOEXEC));
            syscheck(fsync(parent.fd));
        }
        auto format = read(0, magic.size());
        compacted_ = format == new_magic;
        if (!compacted_ && format != magic) throw std::runtime_error("unknown agent journal format");
    }
    void check_owner() const {
        if (getpid() != owner_) throw std::runtime_error("reopen store after fork");
    }
    bool current() const { return size() == offset_; }
    Lease lease(bool writer) const {
        check_owner();
        return Lease(file_.fd, writer ? LOCK_EX : LOCK_SH);
    }
    std::string read(off_t offset, std::size_t count) const {
        std::string data(count, '\0');
        std::size_t used = 0;
        while (used < count) {
            const auto n = pread(file_.fd, data.data() + used, count - used, offset + used);
            if (n < 0 && errno == EINTR) continue;
            syscheck(n);
            if (!n) corrupt();
            used += n;
        }
        return data;
    }
    // Committed bytes stay immutable for the lifetime of this inode.
    // No pointer may escape into a possible torn tail.
    struct Mapping {
        void* data;
        std::size_t length;
        Mapping(int fd, std::size_t length)
            : data(mmap(nullptr, length, PROT_READ, MAP_PRIVATE, fd, 0)), length(length) {
            if (data == MAP_FAILED) syscheck(-1);
        }
        Mapping(const Mapping&) = delete;
        ~Mapping() { munmap(data, length); }
        Bytes bytes() const { return {static_cast<const char*>(data), length}; }
        // Hint only. Drop whole read-only command pages between validation
        // and replay, then again after decoding. Leave shared edges alone.
        void release(Bytes body) const {
#ifdef MADV_DONTNEED
            static const auto page = static_cast<std::size_t>(sysconf(_SC_PAGESIZE));
            if (body.size() < page) return;
            const auto offset = static_cast<std::size_t>(body.data() - bytes().data());
            const auto first = (offset + page - 1) / page * page;
            const auto last = (offset + body.size()) / page * page;
            if (first < last) madvise(static_cast<char*>(data) + first, last - first, MADV_DONTNEED);
#else
            (void)body;
#endif
        }
    };
    std::unique_ptr<Mapping> map() const {
        return std::make_unique<Mapping>(file_.fd, size());
    }
    template<class Apply> void follow(bool writer, Apply apply, Bytes mapped = {}) {
        const auto end = size();
        if (end < offset_) corrupt();
        while (end - offset_ >= static_cast<off_t>(header)) {
            std::string scratch;
            if (mapped.empty()) scratch = read(offset_, header);
            Bytes h = mapped.empty() ? Bytes(scratch) : mapped.substr(offset_, header);
            Decoder in{h};
            const bool base = compacted_ && !sequence_;
            const auto seq = in.number(), len = in.number(base ? end : max_frame), sum = in.number();
            if (!seq || (!base && seq != sequence_ + 1) || in.number() != crc(h.substr(0, 24))) corrupt();
            const off_t next = offset_ + header + len + marker.size();
            if (next > end) break;
            if (mapped.empty()) scratch = read(offset_ + header, len + marker.size());
            Bytes frame = mapped.empty() ? Bytes(scratch) : mapped.substr(offset_ + header, len + marker.size());
            const auto body = frame.substr(0, len);
            if (frame.substr(len) != marker || crc(body) != sum) corrupt();
            if (base != body.starts_with(base_magic)) corrupt();
            apply(seq, offset_ + header, body);
            offset_ = next;
            sequence_ = seq;
        }
        if (compacted_ && !sequence_) corrupt();
        if (writer && end != offset_) {
            syscheck(ftruncate(file_.fd, offset_));
            syscheck(fsync(file_.fd));
        }
    }
    Revision next() const { return sequence_ + 1; }
    off_t append(Bytes body) {
        Encoder h;
        h.number(next()); h.number(body.size()); h.number(crc(body)); h.number(crc(h.bytes));
        const auto start = offset_ + header;
        write(file_.fd, h.bytes, offset_);
        write(file_.fd, body, start);
        syscheck(fsync(file_.fd));
        write(file_.fd, marker, start + body.size());
        syscheck(fsync(file_.fd));
        offset_ = start + body.size() + marker.size();
        ++sequence_;
        return start;
    }
    // Called with the old inode exclusively leased. Concurrent opens and
    // stale writers reject the unlinked inode before reading or appending.
    void replace(Bytes body) {
        struct stat old{}, current{};
        syscheck(fstat(file_.fd, &old));
        syscheck(lstat(path_.c_str(), &current));
        if (old.st_nlink != 1 || old.st_dev != current.st_dev || old.st_ino != current.st_ino)
            throw std::runtime_error("compaction requires one stable journal path");
        File directory(open(std::filesystem::path(path_).parent_path().c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
        auto temp = path_ + ".XXXXXX";
        File staged(mkstemp(temp.data()));
        try {
            syscheck(fcntl(staged.fd, F_SETFD, FD_CLOEXEC));
            Encoder h;
            h.number(sequence_); h.number(body.size()); h.number(crc(body)); h.number(crc(h.bytes));
            write(staged.fd, new_magic, 0);
            write(staged.fd, h.bytes, new_magic.size());
            const off_t start = new_magic.size() + h.bytes.size();
            write(staged.fd, body, start);
            write(staged.fd, marker, start + body.size());
            syscheck(fsync(staged.fd));
            syscheck(rename(temp.c_str(), path_.c_str()));
        } catch (...) {
            unlink(temp.c_str());
            throw;
        }
        syscheck(fsync(directory.fd));
    }
    void flush() { syscheck(fsync(file_.fd)); }
};
} // namespace teresis::agent
