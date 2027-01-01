// SPDX-License-Identifier: Apache-2.0
// calib_version: 3 — CPU-pinned, MADV_NOHUGEPAGE host stability probe (CPU compute + STREAM triad + L3/DRAM chase).
#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#define KIB (1024u)
#define MIB (1024u * 1024u)
#define ALIGN_2MIB (2u * MIB)

typedef struct Link {
    struct Link *next;
    uint8_t pad[64 - sizeof(struct Link *)];
} Link;

_Static_assert(sizeof(Link) == 64, "Link must be exactly one 64-byte cache line");

static Link *volatile sink;
static volatile double checksum;
static volatile double cpu_seed = 1.0000001192092896;

static uint64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) {
        perror("clock_gettime");
        exit(EXIT_FAILURE);
    }
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static uint32_t random_word(void) {
    static uint32_t x = 0xb5ad4ec3u;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return x;
}

static int pin_to_lowest_allowed_cpu(void) {
    cpu_set_t allowed;
    CPU_ZERO(&allowed);
    if (sched_getaffinity(0, sizeof(allowed), &allowed) != 0) {
        perror("sched_getaffinity");
        exit(EXIT_FAILURE);
    }
    int chosen = -1;
    for (int cpu = 0; cpu < CPU_SETSIZE; ++cpu) {
        if (CPU_ISSET(cpu, &allowed)) {
            chosen = cpu;
            break;
        }
    }
    if (chosen < 0) {
        fprintf(stderr, "calib: empty allowed cpu set\n");
        exit(EXIT_FAILURE);
    }
    cpu_set_t pin;
    CPU_ZERO(&pin);
    CPU_SET(chosen, &pin);
    if (sched_setaffinity(0, sizeof(pin), &pin) != 0) {
        perror("sched_setaffinity");
        exit(EXIT_FAILURE);
    }
    int cur = sched_getcpu();
    if (cur >= 0 && cur != chosen) {
        fprintf(stderr, "calib: pinned cpu mismatch (expected %d, got %d)\n", chosen, cur);
        exit(EXIT_FAILURE);
    }
    return chosen;
}

static void *allocate_nohuge(size_t bytes, size_t *out_sz) {
    size_t sz = ((bytes + ALIGN_2MIB - 1) / ALIGN_2MIB) * ALIGN_2MIB;
    void *p = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (p == MAP_FAILED) {
        perror("mmap");
        exit(EXIT_FAILURE);
    }
#ifdef MADV_NOHUGEPAGE
    if (madvise(p, sz, MADV_NOHUGEPAGE) != 0 && errno != EINVAL) {
        perror("madvise(MADV_NOHUGEPAGE)");
        exit(EXIT_FAILURE);
    }
#endif
    *out_sz = sz;
    return p;
}

static long read_anon_hugepages_kb(void) {
    FILE *f = fopen("/proc/self/smaps_rollup", "r");
    if (!f) f = fopen("/proc/self/smaps", "r");
    if (!f) return -1;
    long total_kb = 0;
    int found = 0;
    char line[256];
    while (fgets(line, sizeof(line), f)) {
        if (strncmp(line, "AnonHugePages:", 14) == 0) {
            long v = 0;
            if (sscanf(line + 14, "%ld", &v) == 1) {
                total_kb += v;
                found = 1;
            }
        }
    }
    fclose(f);
    return found ? total_kb : -1;
}

static int cmp_double(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

static double median_of(const double *vals, unsigned n) {
    double *tmp = malloc(n * sizeof(double));
    if (!tmp) exit(EXIT_FAILURE);
    memcpy(tmp, vals, n * sizeof(double));
    qsort(tmp, n, sizeof(double), cmp_double);
    double m = (n % 2) ? tmp[n / 2] : 0.5 * (tmp[n / 2 - 1] + tmp[n / 2]);
    free(tmp);
    return m;
}

// Deterministic L1-resident FP64 FMA/div/sqrt + indexed gather kernel (zero DRAM/TLB dependence).
static double cpu_kernel_pass(double *lut, size_t n_iters) {
    double acc = cpu_seed;
    double y = 0.7319283746512345;
    uint32_t idx = 0x13579bdfu;
    for (size_t i = 0; i < n_iters; ++i) {
        idx = idx * 1664525u + 1013904223u;
        double v = lut[idx & 511u];
        acc = acc * 0.9999997 + v * y + 1e-7;
        y = 1.0 / (1.0 + fabs(acc));
        if ((i & 31u) == 0u) {
            acc = sqrt(acc * acc + 0.25) - 0.125;
        }
        lut[(idx >> 9) & 511u] = acc * 0.5 + v * 0.5;
    }
    return acc + y;
}

static double cpu_compute_samples(size_t n_iters, unsigned iters, double *samples) {
    double lut[512];
    for (size_t i = 0; i < 512; ++i) {
        lut[i] = 0.5 + (double)(i + 1) * 1e-3;
    }
    double (*volatile pass)(double *, size_t) = cpu_kernel_pass;
    // One discarded warmup pass
    checksum += pass(lut, n_iters);
    for (unsigned k = 0; k < iters; ++k) {
        uint64_t start = now_ns();
        double res = pass(lut, n_iters);
        double elapsed = (double)(now_ns() - start);
        checksum += res;
        samples[k] = elapsed / (double)n_iters;
    }
    return median_of(samples, iters);
}

static double chase_samples(size_t bytes, unsigned iters, double *samples, long *out_anon_hp_kb) {
    size_t n = bytes / sizeof(Link);
    size_t map_sz = 0;
    Link *list = allocate_nohuge(n * sizeof(Link), &map_sz);
    for (size_t i = 0; i < n; ++i) list[i].next = &list[i];
    for (size_t i = n - 1; i; --i) {
        size_t j = random_word() % i;
        Link tmp = list[i];
        list[i] = list[j];
        list[j] = tmp;
    }
    // One discarded warmup pass
    Link *p = list;
    for (size_t i = 0; i < n; ++i) p = p->next;
    sink = p;
    if (out_anon_hp_kb) {
        *out_anon_hp_kb = read_anon_hugepages_kb();
    }
    for (unsigned k = 0; k < iters; ++k) {
        uint64_t start = now_ns();
        for (size_t i = 0; i < n; ++i) p = p->next;
        double elapsed = (double)(now_ns() - start);
        samples[k] = elapsed / (double)n;
    }
    sink = p;
    munmap(list, map_sz);
    return median_of(samples, iters);
}

static void stream_pass(double *restrict a, const double *restrict b,
                        const double *restrict c, size_t n) {
    for (size_t i = 0; i < n; ++i) a[i] = b[i] + 3.0 * c[i];
}

static double triad_samples(size_t bytes, unsigned passes_per_sample, unsigned iters, double *samples) {
    size_t n = bytes / (3 * sizeof(double));
    size_t sz_a = 0, sz_b = 0, sz_c = 0;
    double *restrict a = allocate_nohuge(n * sizeof(double), &sz_a);
    double *restrict b = allocate_nohuge(n * sizeof(double), &sz_b);
    double *restrict c = allocate_nohuge(n * sizeof(double), &sz_c);
    for (size_t i = 0; i < n; ++i) {
        b[i] = (double)i;
        c[i] = (double)(i % 97);
    }
    void (*volatile pass)(double *, const double *, const double *, size_t) = stream_pass;
    // One discarded warmup pass
    pass(a, b, c, n);
    for (unsigned k = 0; k < iters; ++k) {
        uint64_t start = now_ns();
        for (unsigned r = 0; r < passes_per_sample; ++r) {
            pass(a, b, c, n);
        }
        double elapsed = (double)(now_ns() - start);
        samples[k] = (3.0 * sizeof(double) * (double)n * (double)passes_per_sample) / elapsed;
    }
    checksum += a[n / 2];
    munmap(a, sz_a);
    munmap(b, sz_b);
    munmap(c, sz_c);
    return median_of(samples, iters);
}

static void read_thp_mode(char *buf, size_t cap) {
    strncpy(buf, "unknown", cap - 1);
    buf[cap - 1] = '\0';
    FILE *f = fopen("/sys/kernel/mm/transparent_hugepage/enabled", "r");
    if (!f) return;
    char line[256];
    if (fgets(line, sizeof(line), f)) {
        char *l = strchr(line, '[');
        char *r = l ? strchr(l + 1, ']') : NULL;
        if (l && r && (size_t)(r - l - 1) < cap) {
            memcpy(buf, l + 1, (size_t)(r - l - 1));
            buf[r - l - 1] = '\0';
        }
    }
    fclose(f);
}

static void print_array(const double *vals, unsigned n) {
    putchar('[');
    for (unsigned i = 0; i < n; ++i) {
        if (i) putchar(',');
        printf("%.9g", vals[i]);
    }
    putchar(']');
}

int main(int argc, char **argv) {
    int quick = 0;
    unsigned iters = 5;
    for (int i = 1; i < argc; ++i) {
        if (!strcmp(argv[i], "--quick")) quick = 1;
        else if (!strcmp(argv[i], "--iters") && ++i < argc) {
            char *end;
            errno = 0;
            unsigned long value = strtoul(argv[i], &end, 10);
            if (errno || *end || value == 0 || value > 1000000) goto usage;
            iters = (unsigned)value;
        } else goto usage;
    }

    int pinned_cpu = pin_to_lowest_allowed_cpu();

    double *s_cpu = malloc(iters * sizeof(double));
    double *s_l3 = malloc(iters * sizeof(double));
    double *s_dram = malloc(iters * sizeof(double));
    double *s_triad = malloc(iters * sizeof(double));
    if (!s_cpu || !s_l3 || !s_dram || !s_triad) exit(EXIT_FAILURE);

    long anon_hp_kb = -1;
    double cpu_ns = cpu_compute_samples(quick ? 500000u : 25000000u, iters, s_cpu);
    double l3_ns = chase_samples((quick ? 1 : 16) * MIB, iters, s_l3, NULL);
    double dram_ns = chase_samples((quick ? 4 : 256) * MIB, iters, s_dram, &anon_hp_kb);
    double gb = triad_samples((quick ? 16 : 256) * MIB, quick ? 2u : 16u, iters, s_triad);

    int after_cpu = sched_getcpu();
    if (after_cpu >= 0 && after_cpu != pinned_cpu) {
        fprintf(stderr, "calib: cpu migrated during probe (%d -> %d)\n", pinned_cpu, after_cpu);
        exit(EXIT_FAILURE);
    }

    char thp[32];
    read_thp_mode(thp, sizeof(thp));

    printf("{\"calib_version\":3,\"pinned_cpu\":%d,\"anon_hugepages_kb\":%ld,"
           "\"iters\":%u,\"cpu_compute_ns\":%.9g,\"pointer_chase_ns\":%.9g,"
           "\"l3_chase_ns\":%.9g,\"dram_chase_ns\":%.9g,\"stream_triad_gbs\":%.9g,"
           "\"thp\":\"%s\",\"quick\":%s,\"cpu_samples_ns\":",
           pinned_cpu, anon_hp_kb, iters, cpu_ns, l3_ns, l3_ns, dram_ns, gb, thp,
           quick ? "true" : "false");
    print_array(s_cpu, iters);
    printf(",\"l3_samples_ns\":");
    print_array(s_l3, iters);
    printf(",\"dram_samples_ns\":");
    print_array(s_dram, iters);
    printf(",\"triad_samples_gbs\":");
    print_array(s_triad, iters);
    printf("}\n");

    free(s_cpu);
    free(s_l3);
    free(s_dram);
    free(s_triad);
    return 0;
usage:
    fprintf(stderr, "usage: calib [--quick] [--iters N]\n");
    return 2;
}
