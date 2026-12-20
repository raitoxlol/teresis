#pragma once
#include "store.h"
#include "../kernels.h"

#include <bit>
#include <cerrno>
#include <fcntl.h>
#include <limits>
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
    std::string text() {
        const auto n = number();
        if (n > bytes.size()) corrupt();
        std::string s(bytes.substr(0, n));
        bytes.remove_prefix(n);
        return s;
    }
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
inline Command decode(Bytes bytes) {
    Decoder in{bytes};
    Command c;
    c.op = in.text(); c.request = in.text(); c.branch = in.text();
    c.session = in.text(); c.target = in.text(); c.expected = in.number();
    c.entries.resize(in.number(max_items));
    for (auto& e : c.entries) {
        e.key = in.text(); e.text = in.text(); e.erase = in.number(1);
        e.inputs.resize(in.number(max_items));
        for (auto& id : e.inputs) id = in.number(UINT32_MAX);
        e.vector.resize(in.number(max_dimension));
        for (auto& x : e.vector) x = std::bit_cast<float>(in.small());
    }
    if (!in.bytes.empty()) corrupt();
    return c;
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

// One inode, no rename. A complete frame is a durable body followed by a
// commit marker. Only a short final frame is recoverable automatically.
class Journal {
    File file_;
    static constexpr Bytes magic = "TRAG0001";
    static constexpr Bytes marker = "COMMIT08";
    static constexpr std::size_t header = 32;
    off_t offset_ = magic.size();
    Revision sequence_ = 0;
    pid_t owner_ = getpid();

    void write(Bytes bytes, off_t offset) {
        while (!bytes.empty()) {
            const auto n = pwrite(file_.fd, bytes.data(), bytes.size(), offset);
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
        return st.st_size;
    }

public:
    explicit Journal(const std::string& path)
        : file_(open(path.c_str(), O_CREAT | O_RDWR | O_CLOEXEC | O_NOFOLLOW, 0600)) {
        auto lock = lease(true);
        if (!size()) {
            write(magic, 0);
            syscheck(fsync(file_.fd));
            auto pos = path.rfind('/');
            File parent(open(pos == std::string::npos ? "." : path.substr(0, pos + 1).c_str(),
                             O_RDONLY | O_DIRECTORY | O_CLOEXEC));
            syscheck(fsync(parent.fd));
        }
        if (read(0, magic.size()) != magic) throw std::runtime_error("unknown agent journal format");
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
    // Mapping lives only for the initial replay, under a shared file lease.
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
    };
    Mapping map() const { return Mapping(file_.fd, size()); }
    template<class Apply> void follow(bool writer, Apply apply, Bytes mapped = {}) {
        const auto end = size();
        if (end < offset_) corrupt();
        while (end - offset_ >= static_cast<off_t>(header)) {
            std::string scratch;
            if (mapped.empty()) scratch = read(offset_, header);
            Bytes h = mapped.empty() ? Bytes(scratch) : mapped.substr(offset_, header);
            Decoder in{h};
            const auto seq = in.number(), len = in.number(max_frame), sum = in.number();
            if (seq != sequence_ + 1 || in.number() != crc(Bytes(h).substr(0, 24))) corrupt();
            const off_t next = offset_ + header + len + marker.size();
            if (next > end) break;
            if (mapped.empty()) scratch = read(offset_ + header, len + marker.size());
            Bytes frame = mapped.empty() ? Bytes(scratch) : mapped.substr(offset_ + header, len + marker.size());
            const auto body = frame.substr(0, len);
            if (frame.substr(len) != marker || crc(body) != sum) corrupt();
            apply(seq, offset_ + header, body);
            offset_ = next;
            sequence_ = seq;
        }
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
        write(h.bytes, offset_);
        write(body, start);
        syscheck(fsync(file_.fd));
        write(marker, start + body.size());
        syscheck(fsync(file_.fd));
        offset_ = start + body.size() + marker.size();
        ++sequence_;
        return start;
    }
    void flush() { syscheck(fsync(file_.fd)); }
};
} // namespace teresis::agent
