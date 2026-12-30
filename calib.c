// SPDX-License-Identifier: Apache-2.0
// calib_version: 2 — Diagnostic-only host L3/DRAM calibration probe (2 MiB aligned, raw samples + medians).
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

#define MIB (1024u * 1024u)
#define ALIGN_2MIB (2u * MIB)
typedef struct Link { struct Link *next; } Link;
static Link *volatile sink;
static volatile double checksum;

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

static void *allocate_aligned(size_t bytes) {
    void *p = NULL;
    size_t sz = ((bytes + ALIGN_2MIB - 1) / ALIGN_2MIB) * ALIGN_2MIB;
    if (posix_memalign(&p, ALIGN_2MIB, sz) != 0 || !p) {
        perror("posix_memalign");
        exit(EXIT_FAILURE);
    }
#ifdef MADV_HUGEPAGE
    (void)madvise(p, sz, MADV_HUGEPAGE);
#endif
    return p;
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

static double chase_samples(size_t bytes, unsigned iters, double *samples) {
    size_t n = bytes / sizeof(Link);
    Link *list = allocate_aligned(n * sizeof(Link));
    for (size_t i = 0; i < n; ++i) list[i].next = &list[i];
    for (size_t i = n - 1; i; --i) {
        size_t j = random_word() % i;
        Link tmp = list[i];
        list[i] = list[j];
        list[j] = tmp;
    }
    Link *p = list;
    for (size_t i = 0; i < n; ++i) p = p->next;
    sink = p;
    for (unsigned k = 0; k < iters; ++k) {
        uint64_t start = now_ns();
        for (size_t i = 0; i < n; ++i) p = p->next;
        double elapsed = (double)(now_ns() - start);
        samples[k] = elapsed / (double)n;
    }
    sink = p;
    free(list);
    return median_of(samples, iters);
}

static void stream_pass(double *restrict a, const double *restrict b,
                        const double *restrict c, size_t n) {
    for (size_t i = 0; i < n; ++i) a[i] = b[i] + 3.0 * c[i];
}

static double triad_samples(size_t bytes, unsigned iters, double *samples) {
    size_t n = bytes / (3 * sizeof(double));
    double *restrict a = allocate_aligned(n * sizeof(double));
    double *restrict b = allocate_aligned(n * sizeof(double));
    double *restrict c = allocate_aligned(n * sizeof(double));
    for (size_t i = 0; i < n; ++i) {
        b[i] = (double)i;
        c[i] = (double)(i % 97);
    }
    void (*volatile pass)(double *, const double *, const double *, size_t) = stream_pass;
    pass(a, b, c, n);
    for (unsigned k = 0; k < iters; ++k) {
        uint64_t start = now_ns();
        pass(a, b, c, n);
        double elapsed = (double)(now_ns() - start);
        samples[k] = (3.0 * sizeof(double) * (double)n) / elapsed;
    }
    checksum = a[n / 2];
    free(a);
    free(b);
    free(c);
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
    unsigned iters = 3;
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
    double *s_l3 = malloc(iters * sizeof(double));
    double *s_dram = malloc(iters * sizeof(double));
    double *s_triad = malloc(iters * sizeof(double));
    if (!s_l3 || !s_dram || !s_triad) exit(EXIT_FAILURE);

    double l3_ns = chase_samples((quick ? 1 : 16) * MIB, iters, s_l3);
    double dram_ns = chase_samples((quick ? 4 : 256) * MIB, iters, s_dram);
    double gb = triad_samples((quick ? 16 : 256) * MIB, iters, s_triad);
    char thp[32];
    read_thp_mode(thp, sizeof(thp));

    printf("{\"calib_version\":2,\"pointer_chase_ns\":%.9g,\"l3_chase_ns\":%.9g,"
           "\"dram_chase_ns\":%.9g,\"stream_triad_gbs\":%.9g,\"thp\":\"%s\",\"quick\":%s,"
           "\"l3_samples_ns\":",
           l3_ns, l3_ns, dram_ns, gb, thp, quick ? "true" : "false");
    print_array(s_l3, iters);
    printf(",\"dram_samples_ns\":");
    print_array(s_dram, iters);
    printf(",\"triad_samples_gbs\":");
    print_array(s_triad, iters);
    printf("}\n");

    free(s_l3);
    free(s_dram);
    free(s_triad);
    return 0;
usage:
    fprintf(stderr, "usage: calib [--quick] [--iters N]\n");
    return 2;
}
