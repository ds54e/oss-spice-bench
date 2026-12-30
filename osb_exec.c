// SPDX-License-Identifier: Apache-2.0
// Host-owned RO-mounted static C exec wrapper:
// - Opens meta_fd PRE-FORK with O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC (child cannot inherit/tamper)
// - Sets PR_SET_DUMPABLE=0 to prevent ptrace/proc-fd snooping
// - Reads cgroup v2 cpu.stat, memory.peak, and memory.events (oom_kill) BEFORE PID 1 exits
// - Preserves exact child exit code / POSIX signal exit (128 + WTERMSIG)
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static uint64_t mono_ns(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        perror("clock_gettime");
        exit(126);
    }
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static long long read_cgroup_kv(const char *path, const char *target) {
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    char key[64];
    long long val = -1;
    while (fscanf(f, "%63s %lld", key, &val) == 2) {
        if (strcmp(key, target) == 0) {
            fclose(f);
            return val;
        }
    }
    fclose(f);
    return -1;
}

static long long read_cgroup_single(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    long long val = -1;
    if (fscanf(f, "%lld", &val) != 1) val = -1;
    fclose(f);
    return val;
}

int main(int argc, char **argv) {
    if (argc < 4 || strcmp(argv[1], "--meta") != 0) {
        fprintf(stderr, "usage: osb-exec --meta <json_path> <cmd> [args...]\n");
        return 2;
    }
    const char *meta_path = argv[2];
    char **child_argv = &argv[3];

    prctl(PR_SET_DUMPABLE, 0, 0, 0, 0);

    // Open meta file BEFORE fork with O_CLOEXEC|O_NOFOLLOW|O_CREAT|O_EXCL so child never inherits FD
    // and cannot pre-plant a symlink or race-replace the target inode.
    int meta_fd = open(meta_path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (meta_fd < 0) {
        perror("open(meta_path)");
        return 126;
    }

    long long cpu_before = read_cgroup_kv("/sys/fs/cgroup/cpu.stat", "usage_usec");
    uint64_t t0 = mono_ns();
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        close(meta_fd);
        return 126;
    }
    if (pid == 0) {
        execvp(child_argv[0], child_argv);
        perror("execvp");
        _exit(127);
    }

    int status = 0;
    struct rusage ru;
    memset(&ru, 0, sizeof(ru));
    while (wait4(pid, &status, 0, &ru) < 0) {
        if (errno != EINTR) {
            perror("wait4");
            close(meta_fd);
            return 126;
        }
    }
    uint64_t t1 = mono_ns();
    long long cpu_after = read_cgroup_kv("/sys/fs/cgroup/cpu.stat", "usage_usec");
    long long mem_peak = read_cgroup_single("/sys/fs/cgroup/memory.peak");
    long long oom_kill = read_cgroup_kv("/sys/fs/cgroup/memory.events", "oom_kill");

    double wall_s = (double)(t1 - t0) / 1e9;
    double ru_cpu_s = (double)ru.ru_utime.tv_sec + (double)ru.ru_utime.tv_usec / 1e6
                    + (double)ru.ru_stime.tv_sec + (double)ru.ru_stime.tv_usec / 1e6;
    double cpu_s = (cpu_before >= 0 && cpu_after >= cpu_before)
                 ? (double)(cpu_after - cpu_before) / 1e6
                 : ru_cpu_s;
    long long ru_rss_bytes = (long long)ru.ru_maxrss * 1024LL;
    long long peak_bytes = (mem_peak >= 0) ? mem_peak : ru_rss_bytes;

    int exit_code = 1;
    if (WIFEXITED(status)) {
        exit_code = WEXITSTATUS(status);
    } else if (WIFSIGNALED(status)) {
        exit_code = 128 + WTERMSIG(status);
    }

    char buf[512];
    int n = snprintf(
        buf, sizeof(buf),
        "{\"exec_wall_s\":%.9f,\"cpu_s\":%.9f,\"ru_cpu_s\":%.9f,"
        "\"peak_rss_bytes\":%lld,\"cgroup_memory_peak\":%lld,"
        "\"cgroup_oom_kill\":%lld,\"ru_maxrss_bytes\":%lld,\"exit_code\":%d}\n",
        wall_s, cpu_s, ru_cpu_s, peak_bytes, mem_peak, oom_kill, ru_rss_bytes, exit_code);
    if (n <= 0 || (size_t)n >= sizeof(buf)) {
        close(meta_fd);
        return 126;
    }
    ssize_t off = 0;
    while (off < n) {
        ssize_t w = write(meta_fd, buf + off, (size_t)(n - off));
        if (w < 0) {
            if (errno == EINTR) continue;
            perror("write(meta_fd)");
            close(meta_fd);
            return 126;
        }
        off += w;
    }
    if (fsync(meta_fd) != 0 || close(meta_fd) != 0) {
        perror("fsync/close(meta_fd)");
        return 126;
    }
    return exit_code;
}
