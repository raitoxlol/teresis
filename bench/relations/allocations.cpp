// Optional allocation probe. Compile separately, never into the library.
#include "store.h"
#include <cstdlib>
#include <iostream>
#include <new>
#include <stdexcept>
#include <string_view>

namespace {
struct Totals {
    std::size_t calls = 0, bytes = 0;
};
thread_local Totals allocated;
}

// Count calls and cumulative requested bytes on this thread. Excludes
// aligned allocations, malloc outside operator new, and Python.
void* operator new(std::size_t n) {
    ++allocated.calls;
    allocated.bytes += n;
    if (auto ptr = std::malloc(n ? n : 1)) return ptr;
    throw std::bad_alloc();
}
void operator delete(void* p) noexcept { std::free(p); }
void operator delete(void* p, std::size_t) noexcept { std::free(p); }

int main(int argc, char** argv) {
    using namespace teresis::agent;
    if (argc != 2) return 2;
    std::vector<std::string> names;
    for (std::string name; std::getline(std::cin, name); ) names.push_back(name);
    Store db(argv[1]);
    const std::vector<std::string> path{"built-from", "descriptor"};
    const auto warm = db.resolve_many("main", "sid/main", names, path);
    allocated = {};
    const auto rebuilt = db.resolve_many("main", "sid/main", names, path);
    const auto build = allocated;
    allocated = {};
    const auto same = db.refresh("main", warm);
    const auto refresh = allocated;
    if (names.size() != same.size() || rebuilt.size() != same.size())
        throw std::runtime_error("incomplete results");
    for (std::size_t i = 0; i < names.size(); ++i) {
        if (same.changed(i) || same.subject(i) != names[i] || same.value(i) != rebuilt.value(i) ||
            std::string_view(same.status(i)) != rebuilt.status(i))
            throw std::runtime_error("answers changed");
    }
    std::cout << names.size() << ' ' << build.calls << ' ' << build.bytes << ' '
              << refresh.calls << ' ' << refresh.bytes << '\n';
}
