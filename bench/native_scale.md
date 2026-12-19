# Native engine at up to one million records

## Reproduce

```sh
mkdir -p build
c++ -std=c++20 -O3 -Wall -Wextra -Werror -I native \
  native/engine.cpp bench/native_scale.cpp -o build/native_scale
c++ -std=c++20 -O3 -Wall -Wextra -Werror -I native \
  native/engine.cpp bench/native_kernels.cpp -o build/native_kernels
for records in 50000 250000 500000 1000000; do
  build/native_scale "$records" /path/to/scratch
done
build/native_kernels
```

Use a scratch directory with at least 2 GiB free. Each process creates and
removes a fresh store. It inserts deterministic text and two signed, seeded
384-dimensional vectors per record using ordinary durable writes. It times a
replay open, appends a checkpoint and times the checkpointed open. The file
cache is warm; these are not cold-disk timings. Each recall method runs one
warm-up and 21 measured top-10 queries. The harness checks that the matching
record ranks first. Peak RSS is for the entire process, including fixture
creation, replay and checkpoint construction. Ingest is not timed.

For a base comparison, compile the same `native_scale.cpp` against the base
revision's `native/engine.cpp` and `native/engine.h`. The standalone kernel
benchmark compares checksums of the same unaligned 32 MiB buffer and both
int8 dot kernels on the same batch of 384-dimensional vectors. The scalar
reference is compiled at `-O3` and can use compiler auto-vectorization.

## Measured: Linux x86-64

Base `c09f490` → this change. Linux x86-64, 4 cores / 8 logical CPUs, GCC 16,
`-O3`, pinned to one logical CPU per trial, stores on tmpfs. One trial per size;
these are synthetic, warm-cache results on a shared machine, not production
latency targets. No ARM hardware scale measurements are included here.

| Records | Dense p50/p95 (ms) | Hybrid p50/p95 (ms) | Lexical p50/p95 (ms) |
| ---: | ---: | ---: | ---: |
| 50,000 | 12.32/14.57 → 10.90/16.48 | 15.30/17.95 → 14.21/20.04 | 1.76/2.89 → 1.79/2.23 |
| 250,000 | 58.45/62.30 → 60.03/63.73 | 72.60/77.73 → 74.62/81.08 | 9.33/10.40 → 10.60/12.30 |
| 500,000 | 120.76/132.19 → 105.72/113.58 | 148.27/182.29 → 134.45/153.24 | 17.80/21.05 → 18.26/22.87 |
| 1,000,000 | 243.65/283.28 → 230.89/273.00 | 306.91/363.82 → 303.61/346.84 | 39.14/56.43 → 41.54/52.48 |

| Records | Replay open (ms) | Checkpoint (ms) | Checkpointed open (ms) | Peak RSS (MiB) |
| ---: | ---: | ---: | ---: | ---: |
| 50,000 | 226.48 → 244.11 | 53.37 → 69.80 | 8.67 → 11.31 | 84.26 → 84.26 |
| 250,000 | 1191.03 → 1267.83 | 260.56 → 301.29 | 43.33 → 44.13 | 381.78 → 381.89 |
| 500,000 | 2452.98 → 2766.65 | 616.85 → 806.16 | 90.62 → 93.17 | 728.27 → 728.28 |
| 1,000,000 | 5356.44 → 5017.41 | 1295.82 → 1391.92 | 178.44 → 189.67 | 1422.16 → 1422.14 |

| Kernel | Reference | Accelerated |
| --- | ---: | ---: |
| int8 dot at 384 dimensions | 81.80 ns (scalar) | 56.46 ns (AVX2) |
| CRC32C on base | 383.05 MiB/s (table) | 8290.83 MiB/s (SSE4.2) |
| CRC32C on this change | 359.79 MiB/s (table) | 7752.69 MiB/s (SSE4.2) |

Dense scoring is faster in isolation, but open and recall also touch the mapped
index and process candidates. The end-to-end gains are smaller and not uniform;
checkpoint and several latency samples were slower. x86 already used hardware
CRC32C before this change, and the x86 hardware checksum loop is unchanged.
