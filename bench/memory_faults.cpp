// Linux only. Link wrappers affect this test executable, never the library.
#include "engine.h"

#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <sys/wait.h>
#include <unistd.h>

using teresis::Engine;
namespace fs = std::filesystem;

enum class Fault { none, short_full, marker_full, sync_body, sync_marker, kill_body, kill_marker, kill_ack };
static Fault fault = Fault::none;
static int writes, syncs;
static bool injected;

extern "C" ssize_t __real_pwrite(int, const void*, size_t, off_t);
extern "C" int __real_fdatasync(int);

extern "C" ssize_t __wrap_pwrite(int fd, const void* data, size_t size, off_t off) {
    if (fault != Fault::none) {
        ++writes;
        if (fault == Fault::short_full && writes == 1)
            return __real_pwrite(fd, data, size / 2, off);
        if ((fault == Fault::short_full || fault == Fault::marker_full) && writes == 2) {
            injected = true;
            errno = ENOSPC;
            return -1;
        }
    }
    return __real_pwrite(fd, data, size, off);
}

extern "C" int __wrap_fdatasync(int fd) {
    if (fault == Fault::none) return __real_fdatasync(fd);
    ++syncs;
    if ((fault == Fault::sync_body && syncs == 1) || (fault == Fault::sync_marker && syncs == 2)) {
        injected = true;
        errno = EIO;
        return -1;
    }
    const int result = __real_fdatasync(fd);
    if (!result && ((fault == Fault::kill_body && syncs == 1) ||
                    (fault == Fault::kill_marker && syncs == 2))) raise(SIGKILL);
    return result;
}

static void require(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

static void trial(const fs::path& path, Fault mode, bool checkpoint) {
    {
        Engine writer(path.string());
        writer.add("original", {}, "state");
        writer.checkpoint();
        writer.add("acknowledged", {}, "state");
    }
    Engine observer(path.string(), true);
    const auto pid = fork();
    require(pid >= 0, "fork failed");
    if (!pid) {
        try {
            Engine writer(path.string());
            fault = mode;
            if (checkpoint) writer.checkpoint();
            else writer.add("candidate", {}, "state");
            if (mode == Fault::kill_ack) raise(SIGKILL);
            _exit(10);  // missed injection or incorrectly acknowledged a failure
        } catch (const std::exception&) {
            _exit(injected ? 0 : 11);
        }
    }
    int status = 0;
    require(waitpid(pid, &status, 0) == pid, "waitpid failed");
    const bool killed = mode == Fault::kill_body || mode == Fault::kill_marker || mode == Fault::kill_ack;
    require(killed ? WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL
                   : WIFEXITED(status) && WEXITSTATUS(status) == 0, "wrong child outcome");
    Engine recovered(path.string());
    const auto size = recovered.size();
    // After writing a marker but before returning, either complete state is legal.
    const bool ambiguous = !checkpoint && (mode == Fault::sync_marker || mode == Fault::kill_marker);
    const auto expected = !checkpoint && mode == Fault::kill_ack ? 3u : 2u;
    require(size == expected || (ambiguous && size == 3), "unexpected recovered length");
    for (Engine* store : {&recovered, &observer}) {
        require(store->size() == size && store->get(1).content == "original" &&
                store->get(2).content == "acknowledged" && store->lookup("state") == size &&
                (size != 3 || store->get(3).content == "candidate"), "reader divergence or lost prefix");
    }
    require(recovered.add("continued", {}) == size + 1 && observer.get(size + 1).content == "continued",
            "could not continue after recovery");
}

// Enumerate crash images, not real power cuts. Retain the complete durable
// prefix, then expose every possible proper prefix of one more frame.
static void torn_tail(const fs::path& path) {
    std::uintmax_t prefix;
    {
        Engine writer(path.string());
        writer.add("confirmed", {}, "current");
        writer.checkpoint();
        prefix = fs::file_size(path);
        writer.add("unconfirmed", {}, "current");
    }
    std::ifstream input(path, std::ios::binary);
    std::string image((std::istreambuf_iterator<char>(input)), {});
    require(image.size() > prefix + 20, "missing last frame");
    const auto copy = path.string() + ".image";
    for (auto n = prefix; n < image.size(); ++n) {
        std::ofstream file(copy, std::ios::binary | std::ios::trunc);
        file.exceptions(std::ios::badbit | std::ios::failbit);
        file.write(image.data(), static_cast<std::streamsize>(n));
        file.close();
        Engine reader(copy, true);
        require(reader.size() == 1 && reader.lookup("current") == 1 && reader.get(1).content == "confirmed",
                "torn frame changed the visible prefix");
    }
    // Simulate a persisted marker with an unwritten body region. Unlike a
    // torn tail this must be detected as committed corruption, not discarded.
    image[image.size() - 9] = '\0';
    std::ofstream file(copy, std::ios::binary | std::ios::trunc);
    file.exceptions(std::ios::badbit | std::ios::failbit);
    file.write(image.data(), static_cast<std::streamsize>(image.size()));
    file.close();
    bool refused = false;
    try { Engine reader(copy, true); (void)reader.size(); }
    catch (const std::runtime_error&) { refused = true; }
    require(refused, "marker masked missing body bytes");
}

static void corruption(const fs::path& path) {
    std::uintmax_t end;
    {
        Engine writer(path.string());
        writer.add("irreplaceable evidence", {});
        end = fs::file_size(path);
        writer.checkpoint();
        writer.add("later acknowledgment", {});
    }
    const auto flip = [&](std::streamoff at) {
        std::fstream file(path, std::ios::in | std::ios::out | std::ios::binary);
        file.exceptions(std::ios::badbit | std::ios::failbit);
        file.seekg(at);
        const auto byte = file.get();
        file.seekp(at);
        file.put(static_cast<char>(byte ^ 1));
        file.close();
    };
    flip(end + 32);  // first byte of index, not the log
    {
        Engine reader(path.string(), true);
        require(reader.get(1).content == "irreplaceable evidence" && reader.get(2).content == "later acknowledgment",
                "lost log during index fallback");
    }
    flip(end + 32);
    flip(end - 9);  // payload damage with intact commit marker
    bool refused = false;
    try { Engine reader(path.string(), true); (void)reader.get(1); }
    catch (const std::runtime_error&) { refused = true; }
    require(refused, "accepted damaged committed payload");
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    auto pattern = (fs::path(argv[1]) / "memory-faults-XXXXXX").string();
    if (!mkdtemp(pattern.data())) return 2;
    const fs::path root(pattern);
    int failed = 0;
    const auto run = [&](const std::string& name, auto check) {
        try {
            check(root / name);
            std::cout << name << " PASS\n";
        } catch (const std::exception&) {
            ++failed;
            std::cout << name << " FAIL\n";
        }
    };
    for (const auto& [name, mode] : {
             std::pair{"short_enospc", Fault::short_full}, {"marker_enospc", Fault::marker_full},
             {"sync1_eio", Fault::sync_body}, {"sync2_eio", Fault::sync_marker},
             {"kill_sync1", Fault::kill_body}, {"kill_sync2", Fault::kill_marker}, {"kill_ack", Fault::kill_ack}}) {
        run(std::string("append_") + name, [&](auto path) { trial(path, mode, false); });
        if (mode == Fault::short_full || mode == Fault::sync_body || mode == Fault::kill_body || mode == Fault::kill_ack)
            run(std::string("checkpoint_") + name, [&](auto path) { trial(path, mode, true); });
    }
    run("torn_tail_and_reordered_marker", torn_tail);
    run("index_fallback_and_committed_corruption", corruption);
    fs::remove_all(root);
    return failed ? 1 : 0;
}
