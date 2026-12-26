# Run in the job's empty scratch directory. Build independent translation
# units in parallel, then link each executable as its inputs become ready.
src := $(GITHUB_WORKSPACE)/native
flags := -std=c++20 -O3 -Wall -Wextra -Werror
agent := store.o model.o engine.o

.PHONY: all
all: test_engine test_snapshots test_agent teresis-agent
ifeq ($(RUNNER_OS),Linux)
all: memory_faults
endif
ifeq ($(RUNNER_ARCH),ARM64)
all: native_kernels
endif

engine.o: $(src)/engine.cpp
	$(CXX) $(flags) -c $< -o $@

store.o model.o test_store.o main.o: %.o: $(src)/agent/%.cpp
	$(CXX) $(flags) -pthread -c $< -o $@

test_engine.o: $(src)/test_engine.cpp
	$(CXX) $(flags) -c $< -o $@

test_engine: test_engine.o engine.o
	$(CXX) $(flags) $^ -o $@

test_snapshots: $(src)/experimental/test_snapshots.cpp
	$(CXX) $(flags) $< -o $@

test_agent: test_store.o $(agent)
	$(CXX) $(flags) -pthread $^ -o $@

teresis-agent: main.o $(agent)
	$(CXX) $(flags) -pthread $^ -o $@

memory_faults: $(GITHUB_WORKSPACE)/bench/memory_faults.cpp engine.o
	$(CXX) -std=c++20 -O2 -Wall -Wextra -Werror -pthread -I $(src) $^ \
	    -Wl,--wrap=pwrite,--wrap=fdatasync -o $@

native_kernels: $(GITHUB_WORKSPACE)/bench/native_kernels.cpp engine.o
	$(CXX) $(flags) -I $(src) $^ -o $@
