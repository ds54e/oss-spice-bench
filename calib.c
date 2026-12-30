// SPDX-License-Identifier: Apache-2.0
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define MIB (1024u * 1024u)
typedef struct Link { struct Link *next; } Link;
static Link *volatile sink;
static volatile double checksum;

static uint64_t now_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts)) {
        perror("clock_gettime");
        exit(EXIT_FAILURE);
    }
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static uint32_t random_word(void) {
    static uint32_t x = 0xb5ad4ec3;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    return x;
}

static void *allocate(size_t bytes) {
    void *p = malloc(bytes);
    if (!p) {
        perror("malloc");
        exit(EXIT_FAILURE);
    }
    return p;
}

static double chase(size_t bytes, unsigned iters) {
    size_t n = bytes / sizeof(Link);
    Link *list = allocate(n * sizeof(Link));
    for (size_t i = 0; i < n; ++i) list[i].next = &list[i];
    // Sattolo: each swap must use a strictly smaller index.
    for (size_t i = n - 1; i; --i) {
        size_t j = random_word() % i;
        Link tmp = list[i];
        list[i] = list[j];
        list[j] = tmp;
    }
    Link *p = list;
    for (size_t i = 0; i < n; ++i) p = p->next;
    sink = p;
    uint64_t start = now_ns();
    for (unsigned k = 0; k < iters; ++k)
        for (size_t i = 0; i < n; ++i) p = p->next;
    sink = p;
    double elapsed = (double)(now_ns() - start);
    free(list);
    return elapsed / n / iters;
}

static void stream_pass(double *restrict a, const double *restrict b,
                        const double *restrict c, size_t n) {
    for (size_t i = 0; i < n; ++i) a[i] = b[i] + 3.0 * c[i];
}

static double triad(size_t bytes, unsigned iters) {
    size_t n = bytes / (3 * sizeof(double));
    double *restrict a = allocate(n * sizeof(double));
    double *restrict b = allocate(n * sizeof(double));
    double *restrict c = allocate(n * sizeof(double));
    for (size_t i = 0; i < n; ++i) {
        b[i] = (double)i;
        c[i] = (double)(i % 97);
    }
    // A volatile function pointer prevents elimination of repeated stores
    // while leaving the inner loop available for vectorization.
    void (*volatile pass)(double *, const double *, const double *, size_t) = stream_pass;
    pass(a, b, c, n);
    uint64_t start = now_ns();
    for (unsigned k = 0; k < iters; ++k) pass(a, b, c, n);
    double elapsed = (double)(now_ns() - start);
    checksum = a[n / 2];
    free(a);
    free(b);
    free(c);
    return (3.0 * sizeof(double) * n * iters) / elapsed;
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
    double ns = chase((quick ? 1 : 16) * MIB, iters);
    double gb = triad((quick ? 16 : 256) * MIB, iters);
    printf("{\"pointer_chase_ns\":%.9g,\"stream_triad_gbs\":%.9g,\"quick\":%s}\n",
           ns, gb, quick ? "true" : "false");
    return 0;
usage:
    fprintf(stderr, "usage: calib [--quick] [--iters N]\n");
    return 2;
}
