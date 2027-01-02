# Teresis agent engine in Blood (experimental)

Run here on Linux x86-64 with the official anomalyco/blood v0.0.19 release
(5e13f0cd, archive SHA256 1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8).
The commands here expect it unpacked in ~/.cache/trblood19.

```sh
export PATH="$HOME/.cache/trblood19:$PATH"
blood check
blood test --release
blood build --release inspect.scan_main -o inspect
g++ -O3 -std=c++20 -ffunction-sections -Wl,--gc-sections reference.cpp ../../native/engine.cpp -o reference
python3 verify.py
printf TRAG0001 | ./inspect
```

The Blood filter buffers stdin and reports committed frame count and trailing
uncommitted bytes. A GRUP0001 frame counts once and uses one revision per
command. Its count, field lengths and exact end are checked. It checks TRAG0001 magic, sequential revisions, 64 MiB
limit, header and body CRC32C, base exclusion and COMMIT08. It prints
invalid for damage or other formats.
Read stdout for status. The inspector does not decode commands or repair files.
Use synthetic fixtures only. The C++ benchmark helper uses Journal::follow(false)
and ungroup from the engine, but its production constructor opens read/write
and can initialize an empty file. Only run it via the temporary fixture harness.

verify.py builds matched.cpp with g++ -O3 -std=c++20 in a temporary directory.
The native reference above remains a correctness oracle only. Both timed
scanners buffer stdin. matched.cpp uses table-driven CRC32C; inspect now uses
std.hash.crc32c, so their times no longer compare equal work. Each reads the same
10,000 frames on six newly written files. Cold means each scanner's first
run per file (six samples), warm its next three (18 samples). Order alternates
by file and repetition. Writes and verification can populate the OS cache.
No caches are flushed. Wall time includes opening stdin, launching a fresh
process, reading, scanning and collecting output. Compilation, fixture creation
and byte comparisons are excluded. Medians describe these builds and workload
only.

## Replay

replay is a second stdin program. It rebuilds the live values of a journal:

```sh
blood build --release inspect.replay_main -o replay
g++ -O2 -std=c++20 -pthread store_reference.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o store_reference
python3 verify_replay.py
./store_reference --make synthetic
./replay < synthetic
```

The first line gives the last revision and the torn tail in bytes. Each other
line is one live key: key in hex, value in hex, record ID and the revision
that set it, sorted by key bytes.

It applies observe, write, publish, ack, work, fork and merge commands with
the same checks as Store, including grouped commands (one revision each) and
input links. Replacing or erasing a key also removes everything built from its
old value, at any depth, in that branch only. A child starts with its parent's
values and no sessions. Merge refuses a key both sides changed and a value
whose inputs are stale or lost. Main is printed first, then every other branch,
merged ones too, in byte order, each after a line `branch HEX`.
It prints invalid for damage or a command Store would refuse.
Compacted files (TRAG0002) are read from their BASE0001 first frame: values,
record IDs, branches, sessions and expired request IDs carry on as in Store,
including commands appended after compaction. Revisions before the compaction
floor are expired, so a value set earlier is listed at the floor. test_base.py
compares these with the real Store, damaged bases included.
POST0001 and POST0002 checkpoints are read before the first command, as Store
does. Their postings are checked and only search uses them; a stored vector's
size replaces that of the command that made the record. test_checkpoints.py compares these
with the real Store.
Entry vectors and target model names are checked as Store checks them (finite,
not all zero, one dimension and one model per store) and are not kept or
printed. It stops at the first
problem, so damage after that point is not reported.

verify_replay.py compares replay with the real C++ Store on fixed cases and
2,000 seeded random journals. Pass a seed and count for others. The Store can
write beside a journal it opens, so the script only gives it temporary files.

## Search

search is a third stdin program. It answers text searches over a journal as
`Store::search` does with `expanded=false`: by words, by vector, or both:

```sh
blood build --release inspect.search_main -o search
g++ -O3 -std=c++20 -pthread search_reference.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o search_reference
python3 verify_search.py
```

stdin is the journal as a length-prefixed field, then each query as mode, branch,
revision (0 is the latest), result count, text, vector (32-bit floats, may be
empty) and model, encoded as in the journal. Each
output line is one query's answer: record ID and the bits of its score for every
hit, or `refused` and why. A journal that replay rejects gives one line,
`invalid` or `unsupported`. Index build and query nanoseconds go to stderr.

Words are split as `tokenize` in native/engine.cpp splits them, with the C
library's `iswalnum_l` and `towlower_l`, so answers follow the libc of the
machine, as the C++ does. Scores use its `log`: with `std.f64.ln` about 3% of
scores differed in the last bit, which can swap two records that should tie.

Compacted and checkpointed journals are searched too. Records a checkpoint
covers take its postings instead of their text, as in restore_segment, also
where an old or damaged checkpoint disagrees with the text. An older revision
is the latest view with the later rows of the branch's log undone, and one
below the compaction floor is refused.

Mode 2 is `Store::recall` without a reader model (recall.blood): expanded ranking
and vector similarity above the background, support for lines near a strong
match, spreading over threads and the move of a follow-up line, with the same
records, order, scores and refusals. `python3 verify_recall.py` compares it on
fixed cases and 5,000 seeded random queries. A key has at most one visible
record in a view, so Blood looks neighbours up in the view instead of in each
key's version list. The cross-encoder and text encoder are not ported.

Mode 3 is `Store::suggest` (suggest.blood): the keys that `work` commands named
with one key, then with its directory and the directories above, with the same
keys, record IDs, latest revision, support, depth, exactness and weight. The
query's text is the key. A compacted file rebuilds these events from the `work`
receipts it keeps, and each value's identity from its tail. Its lines read ID,
latest, support, depth, exact, weight bits and the key in hex for every
suggestion. `python3 verify_suggest.py` compares them on fixed cases and 5,000
seeded random questions. `--time` asks 1,000 on 20,000 records with 200 `work`
commands: Blood built in 18 ms and answered in 9 ms, the C++ Store in 26 ms and
15 ms.

`python3 verify_recall.py --time` runs 200 queries on 20,000 records, medians
of nine runs on an 8-thread Linux machine. Above 16,384 vectors the C++ scans them on a second
thread, so it was also run with both programs on one core (`taskset -c 0`):

| queries | Blood | C++ Store, -O3 |
|---|---|---|
| words only | 453 ms | 282 ms |
| with vectors of 384 | 656 ms | 325 ms |
| with vectors of 384, one core | 667 ms | 450 ms |

Mode 1 is the expanded ranking of `Store::search` with `expanded=true`
(expanded.blood): Porter stems, query framing and stop words, feedback terms and
word pairs. Its scores also equal the C++ ones bit for bit. C++ adds them in
`std::unordered_map` iteration order. On Linux, Blood reproduces libstdc++'s
string hash and table sizes. On macOS, `platform_order.cpp` gets the order
from libc++, and Blood matches the fused multiply-adds emitted by Apple clang. The neighbour step of
the C++ ranking is left out: Store always answers it with no record.

`python3 verify_expanded.py` compares it on fixed cases and 5,000 seeded random
queries over text with threads, near-copies, long and short records, stop words,
Chinese and Japanese. `--time` measures 200 queries on 20,000 records, nine
alternating runs, medians on an 8-thread Linux machine at load average about 3.5:

| | build | queries |
|---|---|---|
| Blood | 107 ms | 438 ms |
| C++ Store, -O3 | 92 ms | 243 ms |

Vectors are quantized to one signed byte per dimension as Packed does, or taken
as a checkpoint or compacted file holds them, and scored in 32-bit floats as
the dot kernels do. Words plus a vector are fused by rank. Scores equal the
C++ ones bit for bit. A hand-made checkpoint may hold the byte -128, which
would saturate in the AVX2 kernel; search calls such a file unsupported.

verify_search.py compares search with the real C++ Store on fixed cases and
5,000 seeded random queries, many on files the real Store::compact and
Store::checkpoint wrote, and needs exactly equal scores. Pass a seed and
query count for others.

`python3 verify_search.py --time` builds two synthetic corpora, each in under
256 commands so the Store saves no image, and runs queries with k=10 in both
programs nine times, alternating. One run on an 8-thread Linux machine (load average about 4),
medians:

| | build | queries |
|---|---|---|
| 22,000 records, 1,000 word queries: Blood | 106 ms | 121 ms |
| the same: C++ Store, -O3 | 123 ms | 178 ms |
| 20,000 vectors of 384, 200 vector queries: Blood | 275 ms | 201 ms |
| the same: C++ Store, -O3 | 169 ms | 139 ms |

Blood's build is replay, tokenizing, postings, quantizing and each branch's
view, from a journal already in memory. The C++ build is the Store constructor
on a cached file: reading, checking, replaying and indexing, plus bookkeeping
for writes that Blood does not keep. Query time is the search alone, without
reading or printing; a vector query includes quantizing its vector. The C++
call also takes a lock, checks the file for new frames and copies each hit's
key and text. Blood's dot product is a plain loop, the C++ one uses AVX2. So
these do not show that one language is faster.

replay of a compacted file, one key per command, median whole runs on an 8-thread Linux machine:
9 ms at 3,000 keys and 58 ms at 20,000. Its revision listing used to step back
through the branch's log one row at a time for every key (366 ms and 18.0 s);
it now jumps to the last row that touched the record.

damaged/ keeps three forged compacted bases with valid checksums. The C++ Store
in 0.8.5 listed a value in one and refused a merge in another that Blood's state
cannot follow, and crashed on the third. Both engines now refuse
one whose key history names another key's record or a record not yet made, or is
empty: C++ as damaged, Blood as unsupported.
`python3 verify_reachable.py` checks that bases the Store itself writes
are never refused, and `verify_shared_record.py` checks the forged ones, with
`0`, `1` and `2` searching for more, a third each.

Known gap: of 21,082 bases with one byte changed and the checksum made right
again, Blood treats 75 differently from the C++. It refuses 28 that the C++
opens, opens 18 that the C++ refuses, and lists a value the C++ does not in 29.
Accidental damage fails the checksum in both. The search fails if this grows.

`python3 verify_session.py` sends the same MCP sessions through both servers,
and `--plant` shows that planted bugs make it fail.

## Write

write appends one command to a journal, in the order the engine does it:

```sh
blood build --release inspect.write_main -o write
./write DIR NAME write REQUEST [KEY TEXT INPUTS]...
./write DIR NAME observe REQUEST SESSION EXPECTED KEY...
./write DIR NAME publish REQUEST SESSION EXPECTED [KEY TEXT INPUTS]...
```

DIR is a disposable test directory and NAME one file in it. INPUTS is `-` or
record IDs such as `1,2`, and an empty TEXT erases the key. It prints
`revision N ids ...`, with one ID per entry. write itself only takes branch
main, with no vectors.

It opens NAME inside DIR without following links, takes an exclusive flock,
checks that NAME still is that file, replays it with replay.blood's checks, cuts
a torn tail, checks the command, writes header and body, fsync, `COMMIT08`,
fsync, then answers. A repeated request ID with the same arguments returns the
saved answer and appends nothing. One that compaction retired is refused as
expired. Compacted and checkpointed journals are appended to as Store does.
Damaged journals are refused unchanged.

```sh
blood build --release inspect.replay_main -o replay
g++ -O2 -std=c++20 -pthread store_reference.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o store_reference
g++ -O2 -std=c++20 -pthread write_reference.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o write_reference
gcc -shared -fPIC -O2 -o write_shim.so write_shim.c -ldl
python3 verify_write.py          # about a minute
python3 verify_write.py --plant  # builds one broken copy per bug; much longer
```

verify_write.py checks write against the real Store on synthetic files. Kills
are SIGKILL at each file call, which keeps the page cache: **this is not a power
cut**. No test here would lose data for a missing fsync; only the check of the
call order notices one. strace is not installed on an 8-thread Linux machine, so write_shim.so logs
the libc calls instead and would not see a raw system call. A kill between
writing the 8 magic bytes of a new file in two parts leaves a file neither engine
opens; the test forces that with a short write.

## Serve

serve is write kept open: it reads one command per line from stdin, answers each
on one line, and keeps the replayed journal in memory.

```sh
blood build --release inspect.serve_main -o serve
./serve DIR NAME
```

```
OP REQUEST SESSION EXPECTED TARGET BRANCH [KEY TEXT INPUTS]...
dump
reopen
```

Fields are split by single spaces. OP is write, observe, publish, ack, work,
fork or merge. REQUEST, SESSION, TARGET, BRANCH, KEY and TEXT are hex, or `-`
for empty. EXPECTED is decimal and INPUTS is `-` or record IDs such as `1,2`.
ack, fork and merge have no entries; observe and work give an empty TEXT and
`-` for INPUTS. An empty TEXT erases the key in a write or publish. There are no
vectors. `write 7231 - 0 - 6d61696e 61 6f6e65 -` sets `a` to `one` on main.

Answers are `revision N ids ...` as write prints them, `refused: why`, or
`broken: why`. dump catches up under the shared lock and prints the whole state
on one line, for tests.

Before each command serve takes the lock, opens the file again if its name now
points elsewhere (compaction), reads what others appended, and cuts a torn tail
only under the writer lock. A command is checked (check.blood) before anything
changes, so a refusal costs nothing and leaves memory as it was. After a failed read, write or flush, or on a
damaged file, it answers `broken` until `reopen`.

```sh
g++ -O2 -std=c++20 -c ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp
python3 verify_serve.py          # about a minute
python3 verify_serve.py --time   # appends beside the Store
python3 verify_serve.py --plant    # one broken copy per bug, three at a time
```

One run on an 8-thread Linux machine, medians of one-key commands through a pipe, both engines
flushing twice per append:

| | Blood | C++ Store |
|---|---|---|
| append, btrfs, empty or 20,000 keys | 6.2 ms | 6.1 to 6.4 ms |
| append, tmpfs (flushes cost nothing) | 51 to 53 us | 42 to 52 us |
| refusal, empty file | 0.8 ms | 0.05 ms |
| refusal, 20,000 keys | 30 to 34 ms | 0.05 ms |

## JSON, guard and server

teresis-agent is native/agent/main.cpp: the MCP line protocol and the tools.

```sh
python3 build_shared.py --check
blood build --release inspect.json_main -o json_check
g++ -O2 -std=c++20 json_reference.cpp -o json_reference
python3 verify_json.py
blood build --release inspect.guard_main -o guard_check
g++ -O2 -std=c++20 guard_reference.cpp -o guard_reference
python3 verify_guard.py
blood build --release inspect.main -o teresis-agent
g++ -O3 -std=c++20 -pthread ../../native/agent/main.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o agent_reference
python3 verify_server.py          # needs search_reference too, from Search above
```

shared.blood holds the rules, tool list and texts of shared.h. It is generated:
run build_shared.py after scripts/build_agent_guard.py changes.

The tools answer as the C++ does. writer.blood holds the journal and
check.blood refuses a command before anything changes. Like the C++, a running
server does not reopen a file another process compacted. Restart those sessions.

### Compact a journal

Use a backup and test on a disposable copy first. Compaction permanently retires
old revisions. The experimental source build accepts the same command as C++.

```sh
./teresis-agent compact --db example.agent --keep-revisions 100
```

Blood holds the writer lock, replays the whole journal, stages and checks the
replacement in the same directory, removes the derived index, then renames and
syncs the directory. It needs memory for both histories during verification.
An interrupted process can leave a private `.compact.*` file beside the journal.
Keep those files as private as the original. An error after replacement can
mean the directory sync failed. Reopen the journal before retrying.

With the C++ objects, `store_reference`, `agent_reference`, `teresis-agent` and
`write_shim.so` built as above, run `python3 verify_compact.py` in this folder.
It checks disposable histories against C++ and simulates process interruptions
and I/O failures. It does not simulate loss of power.

Differences from the C++ program:

- A damaged journal is refused with the same exit code and fewer words.

## Models

`--models` and `--fast` work as in the C++ program, with the same files from
`teresis agent-models`. math.blood is the arithmetic, model.blood reads the
files, splits words and runs the network, and unicode.blood is generated from
`native/agent/unicode.h` by build_unicode.py.

```sh
python3 build_unicode.py --check
blood build --release inspect.model_main -o model_check
clang++ -O2 -std=c++20 -c ../../native/agent/model.cpp
g++ -O2 -std=c++20 -pthread model_reference.cpp model.o ../../native/agent/store.cpp ../../native/engine.cpp -o model_reference
g++ -O2 -std=c++20 -pthread ../../native/agent/main.cpp model.o ../../native/agent/store.cpp ../../native/engine.cpp -o agent_reference
python3 verify_model.py                                        # about a minute
python3 verify_model.py 2 --models ~/.cache/teresis/agent-models  # the real ones too
python3 verify_model.py --plant                                # one broken copy per bug
```

verify_model.py uses small made-up models, broken model folders and whole MCP
sessions in which each program goes on from the other's journal and index.
Tokens, errors, answers, journals, indexes and every bit of a vector or score
must be equal. They are when Clang builds model.cpp. GCC rounds in other places
in softmax, GELU and normalization, so vectors from a GCC build differ in the
last digits and can swap two results that are almost tied.

The program's entry must be a function called `main` for it to start threads,
so the server is `inspect.main` and the scanner is `inspect.scan_main`.

### macOS and the journal writer

Use `clang++` in the commands above on macOS. The alternate Blood
entries read raw arguments through `platform_arguments()`: Darwin's
`_NSGetArgv` on macOS and `/proc/self/cmdline` on Linux.

The fault shim builds there with `clang -shared -fPIC -O2 -o write_shim.so write_shim.c`.

In `write.blood`, use the same helper with the `DarwinArgs` service and
convert each returned vector with `std.bytes.Bytes.from_vec` if needed. Remove
the local flag constants. Use `std.os.AT_FDCWD`, `platform_directory()` and
`platform_no_follow()`. Keep the std errno names, `AT_SYMLINK_NOFOLLOW` and
`std.sys.CStat` accessors. The macOS SDK gives -2, 1048576 and 256 for
`AT_FDCWD`, `O_DIRECTORY` and `O_NOFOLLOW`. Linux gives -100, then 65536
and 131072 on x86-64 or 16384 and 32768 on
[AArch64](https://sourceware.org/git/?p=glibc.git;a=blob;f=sysdeps/unix/sysv/linux/aarch64/bits/fcntl.h),
with `AT_FDCWD` from the
[shared Linux header](https://sourceware.org/git/?p=glibc.git;a=blob;f=sysdeps/unix/sysv/linux/bits/fcntl-linux.h).

Match `native/agent/journal.h`: keep `fsync` before and after writing the
commit marker and for directory syncs. On macOS `fsync` hands data to the drive.
`F_FULLFSYNC` also asks the drive to flush its cache. The main engine in
`native/engine.cpp` uses it for data files. The agent journal uses plain
`fsync` and has the same durability limit on the Mac.

The Apple Silicon checks used Blood 0.0.19 and Apple clang 21. All 11
requested scripts passed with the native references built on that Mac.
Blood also emitted LLVM IR for the server and search entries for x86-64 and
AArch64 Linux. The Linux IR retains `/proc/self/cmdline` for the server and
excludes the Darwin calls. Linux linking and runtime tests remain pending.

## Keeping the index up to date

`reindex` in writer.blood adds the records and actions committed by this process
or replayed from another writer. Before find, context or suggest, the server
then calls `refresh` in search.blood. The first call builds a view of the served
branch. Later calls walk the branch log since the previous search and update
visibility, word counts and the record held for each changed key. This includes
records retired because their inputs changed.

Committed bytes stay in place while the journal keeps its name. A replacement
requires a restart, as in C++. `verify_catchup.py` checks a long-lived reader
against C++ and a freshly opened Blood reader.

## The C++ index image

`image.blood` maps the `<journal>-index` file native/agent saves and accepts it
on the same terms: header and part checksums, and the journal marks that tie it
to a prefix of this journal. Anything else is left unused.

```sh
blood build --release inspect.image_main -o image_dump
g++ -O2 -std=c++20 -pthread image_reference.cpp ../../native/agent/store.cpp ../../native/agent/model.cpp ../../native/engine.cpp -o image_reference
python3 verify_image.py          # needs write_reference and agent_reference
```

When the server opens a journal with a usable image, its state comes from the
image (`image_state.blood`) and only the frames after it are replayed. Keys are
stored once in first-seen order. A store with just the main branch reads its
current versions directly from the checked history spans. Other stores also
resolve inherited versions and merge tips. After compaction, an optional
record ID lookup table costs at most eight bytes per retained record. Very
sparse IDs still use binary search.

The word index sits on the image too. `index_on` in search.blood starts with
the image's words and adds records appended since. If the loader cannot place
an entry, or a posting part is damaged, Blood falls back to full replay.
C++ can refuse one call upon discovering damaged postings. `image_dump JOURNAL
image|replay` prints either state for verify_image.py to compare.

The server writes an image on open at the same thresholds as C++. The
revision threshold is one sixteenth of the covered revisions, bounded
between 256 and 2,048. Bulk imports can also trigger a save at 16,384 new
records or one sixteenth of the mapped records, whichever is larger. Only
records beyond the existing image count toward this second threshold.
Each part is written to the file as it is finished, through one
MiB buffer. The file is the one `save_image` in store.cpp writes, byte for byte:
the old image, or a compacted file's base, plus what was replayed since, with
rows and strings in the order the C++ maps and sets would give. It goes to a
temporary file, is flushed, and is renamed only while the journal still has its
name. A failure changes nothing but the next session's speed. Two things the
writer needs are kept by replay: the keys each command touched (`Row.keyed`),
and old checkpoint pieces in byte order. The C++ map order is computed for
libstdc++ (`linked_order`), and asked of libc++ through platform_order.cpp on
macOS; verify_image_write.py passes on both.

```
gcc -shared -fPIC -O2 -o write_shim.so write_shim.c -ldl
python3 verify_image_write.py           # bytes, kills, failures, races
python3 verify_image_write.py --plant   # rebuilds teresis-agent; run in a copy
```

## Opt-in download

`teresis-agent-blood` is an experimental MCP agent that reads and writes the
same `.agent` journals as `teresis-agent`. The published `blood-v0.8.5` build
lacks both `compact` and `--models`. The commands above require a source build.
For measurements of startup, writes, searches and reopening with an existing
index, see [the session benchmarks](SESSION_BENCHMARKS.md). C++ still opens
large indexed journals faster.
The C++ `teresis-agent` remains the default. To switch back, set your MCP
command to `teresis-agent` and keep the same journal and session arguments.

The workflow produces archives and checksum files as workflow artifacts.
To build locally, use Python 3.12 or newer, Clang 16 or newer, and a C++20
compiler. Run `python3 scripts/package_agent_blood.py --out dist`. The
packager sets the macOS deployment target to 15.0 and checks for
system libraries and glibc 2.39 or older symbol requirements on Linux.
Verify and unpack the download before trying it on a disposable journal:

```sh
shasum -a 256 -c teresis-agent-blood-*.tar.gz.sha256
tar xzf teresis-agent-blood-*.tar.gz --strip-components 1
./teresis-agent-blood --db example.agent --session trial
```
