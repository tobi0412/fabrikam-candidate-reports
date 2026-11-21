#define _GNU_SOURCE
#include <fcntl.h>
#include <linux/landlock.h>
#include <seccomp.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifndef LANDLOCK_ACCESS_FS_TRUNCATE
#define LANDLOCK_ACCESS_FS_TRUNCATE (1ULL << 14)
#endif

static int allow_path(int ruleset, const char *path, uint64_t access) {
    int fd = open(path, O_PATH | O_CLOEXEC);
    if (fd < 0)
        return -1;
    struct landlock_path_beneath_attr rule = {.allowed_access = access, .parent_fd = fd};
    int result = syscall(SYS_landlock_add_rule, ruleset, LANDLOCK_RULE_PATH_BENEATH, &rule, 0);
    close(fd);
    return result;
}

int main(int argc, char **argv) {
    if (argc != 3 || syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION) < 3)
        return 1;

    const uint64_t read_tree = LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR;
    const uint64_t execute_tree = read_tree | LANDLOCK_ACCESS_FS_EXECUTE;
    /* ABI 3 covers all file operations through TRUNCATE. */
    struct landlock_ruleset_attr attr = {.handled_access_fs = (1ULL << 15) - 1};
    int ruleset = syscall(SYS_landlock_create_ruleset, &attr, sizeof(attr), 0);
    if (ruleset < 0)
        return 1;
    const char *executables[] = {"/usr/bin", "/usr/lib", "/usr/local/bin", "/usr/local/lib", "/app/.venv"};
    for (size_t i = 0; i < sizeof(executables) / sizeof(*executables); i++)
        if (allow_path(ruleset, executables[i], execute_tree))
            return 1;
    const char *resources[] = {"/usr/share", "/etc/fonts", "/etc/libreoffice", "/var/cache/fontconfig"};
    for (size_t i = 0; i < sizeof(resources) / sizeof(*resources); i++)
        if (allow_path(ruleset, resources[i], read_tree))
            return 1;
    uint64_t work_access = read_tree | LANDLOCK_ACCESS_FS_WRITE_FILE |
        LANDLOCK_ACCESS_FS_MAKE_DIR | LANDLOCK_ACCESS_FS_MAKE_REG |
        LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REMOVE_FILE |
        LANDLOCK_ACCESS_FS_REFER | LANDLOCK_ACCESS_FS_TRUNCATE;
    if (allow_path(ruleset, argv[1], work_access) ||
        allow_path(ruleset, argv[2], LANDLOCK_ACCESS_FS_READ_FILE) ||
        allow_path(ruleset, "/dev/null", LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_WRITE_FILE) ||
        allow_path(ruleset, "/dev/urandom", LANDLOCK_ACCESS_FS_READ_FILE) ||
        prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) ||
        syscall(SYS_landlock_restrict_self, ruleset, 0))
        return 1;
    close(ruleset);

    scmp_filter_ctx filter = seccomp_init(SCMP_ACT_ALLOW);
    if (!filter ||
        seccomp_rule_add(filter, SCMP_ACT_ERRNO(1), SCMP_SYS(socket), 0) ||
        seccomp_rule_add(filter, SCMP_ACT_ERRNO(1), SCMP_SYS(io_uring_setup), 0) ||
        seccomp_rule_add(filter, SCMP_ACT_ERRNO(1), SCMP_SYS(ptrace), 0) ||
        seccomp_rule_add(filter, SCMP_ACT_ERRNO(1), SCMP_SYS(process_vm_readv), 0) ||
        seccomp_rule_add(filter, SCMP_ACT_ERRNO(1), SCMP_SYS(process_vm_writev), 0) ||
        seccomp_load(filter))
        return 1;
    seccomp_release(filter);

    struct rlimit memory = {1024ULL * 1024 * 1024, 1024ULL * 1024 * 1024};
    struct rlimit file = {32ULL * 1024 * 1024, 32ULL * 1024 * 1024};
    struct rlimit cpu = {12, 12};
    struct rlimit core = {0, 0};
    if (setrlimit(RLIMIT_CORE, &core) || setrlimit(RLIMIT_AS, &memory) || setrlimit(RLIMIT_FSIZE, &file) ||
        setrlimit(RLIMIT_CPU, &cpu) || chdir(argv[1]))
        return 1;
    execl("/app/.venv/bin/python", "/app/.venv/bin/python", "-I", "-B", argv[2], (char *)NULL);
    return 1;
}
