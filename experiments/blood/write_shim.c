// LD_PRELOAD (DYLD_INSERT_LIBRARIES on macOS) for verify_write.py: log the file calls of one process, and fail,
// shorten or kill at one of them.
//   SHIM_LOG=path     one line per call
//   SHIM_AT=n         the call to disturb, counted from 1
//   SHIM_DO=          eintr, fail, short, kill (before), after (kill after),
//                     half (write half, then kill), stop (until SIGCONT)
//   SHIM_NOISY=1      every call is interrupted once and every transfer is short
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

// On Linux a wrapper takes the call's name and finds the next one. On macOS it has
// its own name and an interpose entry, and calls made in this file stay real.
#ifdef __APPLE__
#define WRAP(name) shim_##name
#define NEXT(name) ((void*)name)
#define INTERPOSE(name) \
    __attribute__((used, section("__DATA,__interpose"))) static struct { const void *shim, *real; } \
    interpose_##name = {(const void*)shim_##name, (const void*)name};
#else
#define WRAP(name) name
#define NEXT(name) dlsym(RTLD_NEXT, #name)
#define INTERPOSE(name)
#endif

static int calls, noisy_turn;

static const char* plan(const char* name, int fd, size_t count) {
    static ssize_t (*real)(int, const void*, size_t);
    if (!real) real = NEXT(write);
    ++calls;
    const char* log = getenv("SHIM_LOG");
    if (log) {
        char line[128];
        int n = snprintf(line, sizeof line, "%d %s %d %zu\n", calls, name, fd, count);
        // open is not wrapped, so the log does not count itself.
        int out = open(log, O_WRONLY | O_APPEND | O_CREAT, 0600);
        if (out >= 0) {
            real(out, line, n);
            close(out);
        }
    }
    const char* at = getenv("SHIM_AT");
    if (at && atoi(at) == calls) return getenv("SHIM_DO");
    // fsync and stat calls are not retried, so noise leaves them alone.
    if (getenv("SHIM_NOISY") && strncmp(name, "fs", 2)) return ++noisy_turn % 2 ? "eintr" : "short";
    return "";
}

// Returns from the wrapper with the planned outcome, or falls through.
#define DISTURB(what, fail_errno)                       \
    if (!strcmp(what, "kill")) raise(SIGKILL);          \
    if (!strcmp(what, "stop")) raise(SIGSTOP);          \
    if (!strcmp(what, "eintr")) { errno = EINTR; return -1; } \
    if (!strcmp(what, "fail")) { errno = fail_errno; return -1; }
#define AFTER(what) if (!strcmp(what, "after")) raise(SIGKILL);
// The real type matters: Apple silicon passes variadic arguments differently.
#define REAL(name) \
    static __typeof__(&name) real; \
    if (!real) real = NEXT(name);

int WRAP(openat)(int dir, const char* path, int flags, ...) {
    va_list ap;
    va_start(ap, flags);
    mode_t mode = va_arg(ap, int);
    va_end(ap);
    REAL(openat)
    const char* what = plan("openat", dir, 0);
    DISTURB(what, EACCES)
    int out = real(dir, path, flags, mode);
    AFTER(what)
    return out;
}
#define PLAIN(name, error, params, args)                \
    int WRAP(name) params {                             \
        REAL(name)                                      \
        const char* what = plan(#name, fd, 0);          \
        DISTURB(what, error)                            \
        int out = real args;                            \
        AFTER(what)                                     \
        return out;                                     \
    }
PLAIN(flock, ENOLCK, (int fd, int op), (fd, op))
PLAIN(fstat, EIO, (int fd, struct stat* st), (fd, st))
PLAIN(fstatat, EIO, (int fd, const char* path, struct stat* st, int flags), (fd, path, st, flags))
PLAIN(fsync, EIO, (int fd), (fd))
PLAIN(ftruncate, EIO, (int fd, off_t length), (fd, length))

int WRAP(rename)(const char* from, const char* to) {
    REAL(rename)
    const char* what = plan("rename", -1, 0);
    DISTURB(what, EACCES)
    int out = real(from, to);
    AFTER(what)
    return out;
}
int WRAP(unlink)(const char* path) {
    REAL(unlink)
    const char* what = plan("unlink", -1, 0);
    DISTURB(what, EACCES)
    int out = real(path);
    AFTER(what)
    return out;
}

#define TRANSFER(name, error, params, types, args, shortened, count)  \
    ssize_t WRAP(name) params {                                \
        static ssize_t (*real) types;                          \
        if (!real) real = NEXT(name);             \
        const char* what = plan(#name, fd, count);             \
        DISTURB(what, error)                                   \
        if (!strcmp(what, "short") && count > 1) return real shortened; \
        if (!strcmp(what, "half")) {                           \
            real shortened;                                    \
            raise(SIGKILL);                                    \
        }                                                      \
        ssize_t out = real args;                               \
        AFTER(what)                                            \
        return out;                                            \
    }
TRANSFER(pread, EIO, (int fd, void* b, size_t n, off_t o), (int, void*, size_t, off_t), (fd, b, n, o), (fd, b, (n + 1) / 2, o), n)
TRANSFER(pwrite, ENOSPC, (int fd, const void* b, size_t n, off_t o), (int, const void*, size_t, off_t), (fd, b, n, o), (fd, b, (n + 1) / 2, o), n)
TRANSFER(read, EIO, (int fd, void* b, size_t n), (int, void*, size_t), (fd, b, n), (fd, b, (n + 1) / 2), n)
TRANSFER(write, EPIPE, (int fd, const void* b, size_t n), (int, const void*, size_t), (fd, b, n), (fd, b, (n + 1) / 2), n)

INTERPOSE(openat)
INTERPOSE(flock)
INTERPOSE(fstat)
INTERPOSE(fstatat)
INTERPOSE(fsync)
INTERPOSE(ftruncate)
INTERPOSE(pread)
INTERPOSE(pwrite)
INTERPOSE(read)
INTERPOSE(write)
INTERPOSE(rename)
INTERPOSE(unlink)
