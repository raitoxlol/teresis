/* LD_PRELOAD: at exit, write the user-space instructions the program ran,
   threads included, and its peak memory in KiB to the file INSTRUCTIONS names.
   perf is not needed. */
#define _GNU_SOURCE
#include <linux/perf_event.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <unistd.h>

static int counter = -1;

static void report(void) {
    uint64_t n = 0;
    const char *path = getenv("INSTRUCTIONS");
    if (counter < 0 || !path || read(counter, &n, sizeof n) != sizeof n) return;
    FILE *out = fopen(path, "w");
    if (!out) return;
    long peak = 0;
    char line[256];
    FILE *status = fopen("/proc/self/status", "r");
    while (status && fgets(line, sizeof line, status))
        if (sscanf(line, "VmHWM: %ld", &peak) == 1) break;
    if (status) fclose(status);
    fprintf(out, "%llu %ld\n", (unsigned long long)n, peak);
    fclose(out);
}

__attribute__((constructor)) static void start(void) {
    struct perf_event_attr event = {0};
    event.type = PERF_TYPE_HARDWARE;
    event.size = sizeof event;
    event.config = PERF_COUNT_HW_INSTRUCTIONS;
    event.exclude_kernel = 1;
    event.exclude_hv = 1;
    event.inherit = 1;
    counter = syscall(SYS_perf_event_open, &event, 0, -1, -1, 0);
    atexit(report);
}
