#include "../../native/agent/journal.h"
#include <iostream>
using namespace teresis::agent;
int main(int argc, char** argv) {
    if (argc != 2) return 2;
    try {
        Journal journal(argv[1]);
        auto mapping = journal.map();
        size_t count = 0, end = 8;
        journal.follow(false, [&](Revision, auto offset, Bytes body) {
            ++count;
            end = offset + body.size() + 8;
            return ungroup(body).size();
        }, mapping->bytes());
        std::cout << count << " " << mapping->bytes().size() - end << "\n";
    } catch (const std::runtime_error&) {
        std::cout << "invalid\n";
    }
}
