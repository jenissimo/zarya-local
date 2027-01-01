// SPDX-License-Identifier: Apache-2.0
// Disposable Linux VM only: end-to-end loopback test for --allow-filter.
// Build as C11 with -Wall -Wextra -Werror -static; no Internet is needed.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <glob.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#define BODY_MAX (4u * 1024u * 1024u)

static int write_all(int fd, const void *data, size_t n) {
    const char *p = data;
    while (n) {
        ssize_t k = write(fd, p, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return 0;
        p += (size_t)k;
        n -= (size_t)k;
    }
    return 1;
}

static int make_file(const char *name, const void *data, size_t n) {
    int fd = open(name, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
    if (fd < 0) return 0;
    int ok = write_all(fd, data, n);
    if (close(fd)) ok = 0;
    return ok;
}

// Each response uses a complete SSE event and a single tool call. The JSON
// arguments are encoded as the tool protocol's JSON string, never as shell.
static const char *responses[] = {
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"wc-1\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"wc\\\",\\\"path\\\":\\\"lines.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\n"
    "data: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\n"
    "data: [DONE]\r\n\r\n",
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"cat-1\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"cat\\\",\\\"path\\\":\\\"ansi.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\n"
    "data: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\n"
    "data: [DONE]\r\n\r\n",
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"content\":\"FILTER-VM-COMPLETE\"},\"finish_reason\":null}]}\r\n\r\n"
    "data: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"stop\"}]}\r\n\r\n"
    "data: [DONE]\r\n\r\n"
};

static const char *extra_responses[] = {
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"forged-program\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"cat\\\",\\\"path\\\":\\\"lines.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\ndata: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\ndata: [DONE]\r\n\r\n",
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"forged-argv\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"wc\\\",\\\"path\\\":\\\"lines.txt\\\",\\\"argv\\\":[\\\"-c\\\"]}\"}}]},\"finish_reason\":null}]}\r\n\r\ndata: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\ndata: [DONE]\r\n\r\n",
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"write-first\",\"type\":\"function\",\"function\":{\"name\":\"write\",\"arguments\":\"{\\\"path\\\":\\\"must-not-exist.txt\\\",\\\"content\\\":\\\"bad\\\"}\"}},{\"index\":1,\"id\":\"filter-second\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"wc\\\",\\\"path\\\":\\\"lines.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\ndata: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\ndata: [DONE]\r\n\r\n",
    NULL,
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"old-filter\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"wc\\\",\\\"path\\\":\\\"lines.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\ndata: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\ndata: [DONE]\r\n\r\n",
    NULL,
    "data: {\"choices\":[{\"index\":0,\"delta\":{\"tool_calls\":[{\"index\":0,\"id\":\"new-filter\",\"type\":\"function\",\"function\":{\"name\":\"filter\",\"arguments\":\"{\\\"program\\\":\\\"wc\\\",\\\"path\\\":\\\"lines.txt\\\"}\"}}]},\"finish_reason\":null}]}\r\n\r\ndata: {\"choices\":[{\"index\":0,\"delta\":{},\"finish_reason\":\"tool_calls\"}]}\r\n\r\ndata: [DONE]\r\n\r\n"
};

static int serve_one(int listener, int step) {
    struct timeval tv = { .tv_sec = 10, .tv_usec = 0 };
    int fd = accept(listener, NULL, NULL);
    if (fd < 0) return 0;
    int ok = setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv) == 0;
    char *request = malloc(BODY_MAX + 1);
    if (!request) { close(fd); return 0; }
    size_t used = 0, header_size = 0, content_size = 0;
    while (ok && used < BODY_MAX) {
        ssize_t count = read(fd, request + used, BODY_MAX - used);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) { ok = 0; break; }
        used += (size_t)count;
        request[used] = 0;
        if (!header_size) {
            char *end = strstr(request, "\r\n\r\n");
            if (!end) continue;
            header_size = (size_t)(end + 4 - request);
            char *length = strcasestr(request, "\r\nContent-Length:");
            if (!length || length >= end) { ok = 0; break; }
            char *tail = NULL;
            errno = 0;
            unsigned long long parsed = strtoull(length + strlen("\r\nContent-Length:"), &tail, 10);
            if (errno || tail == length + strlen("\r\nContent-Length:") ||
                parsed > BODY_MAX - header_size) { ok = 0; break; }
            content_size = (size_t)parsed;
        }
        if (used >= header_size + content_size) break;
    }
    if (!header_size || used < header_size + content_size) ok = 0;
    if (ok) {
        request[header_size + content_size] = 0;
        const char *body = request + header_size;
        if (!strstr(request, "POST /v1/chat/completions ") || !strstr(body, "\"messages\"")) ok = 0;
        if (step == 0 && (!strstr(body, "\"filter\"") || !strstr(body, "check"))) ok = 0;
        if (step == 1 && (!strstr(body, "wc-1") ||
            !strstr(body, "exit=0\\nstdout:\\n3\\n\\nstderr:\\n"))) ok = 0;
        if (step == 2 && (!strstr(body, "cat-1") ||
            !strstr(body, "error: unsafe or non-text filter output"))) ok = 0;
        if (step == 2 && strstr(body, "\\u001b")) ok = 0;
        const char *schema = strstr(body, "],\"stream\":");
        if (!schema) ok = 0;
        if ((step == 3 || step == 4 || step == 5 || step == 7) &&
            (!schema || !strstr(schema, "\"name\":\"filter\""))) ok = 0;
        if (step == 6 && strstr(body, "\"tools\":")) ok = 0;
        if (step == 8 && (!strstr(body, "old-filter") ||
            !strstr(body, "exit=0\\nstdout:\\n3\\n\\nstderr:\\n"))) ok = 0;
        if (step == 9 && (!schema || strstr(schema, "\"name\":\"filter\"") ||
            !strstr(body, "old-filter") || !strstr(body, "try again"))) ok = 0;
    }
    if (!ok) fprintf(stderr, "filter VM: unexpected request %d\n", step);
    if (ok) {
        char header[256];
        const char *reply = step < 3 ? responses[step] : extra_responses[step - 3];
        if (!reply) reply = responses[2];
        size_t n = strlen(reply);
        int h = snprintf(header, sizeof header,
            "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n", n);
        ok = h > 0 && (size_t)h < sizeof header && write_all(fd, header, (size_t)h) && write_all(fd, reply, n);
    }
    free(request);
    if (close(fd)) ok = 0;
    return ok;
}


// Run one further client against the same local listener; no invocation can
// inherit the preceding invocation's permissions or session environment.
static int run_case(int listener, const char *url, const char *home, int output, int error,
                    char *const args[], const char *input, const int *steps, size_t nsteps,
                    int expected_success) {
    int pipefd[2];
    if (pipe(pipefd) || ftruncate(output, 0) || lseek(output, 0, SEEK_SET) < 0 ||
        ftruncate(error, 0) || lseek(error, 0, SEEK_SET) < 0) return 0;
    pid_t child = fork();
    if (child < 0) { close(pipefd[0]); close(pipefd[1]); return 0; }
    if (!child) {
        close(pipefd[1]);
        if (dup2(pipefd[0], STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
            dup2(error, STDERR_FILENO) < 0 || clearenv() || setenv("HOME", "/fixture-home", 1) ||
            setenv("PATH", "/usr/bin:/bin", 1) || setenv("ZARYA_URL", url, 1) ||
            (home && setenv("ZARYA_HOME", home, 1))) _exit(120);
        close(pipefd[0]); close(listener); close(output); close(error);
        execv(args[0], args);
        _exit(121);
    }
    close(pipefd[0]);
    int ok = !input || write_all(pipefd[1], input, strlen(input));
    if (close(pipefd[1])) ok = 0;
    for (size_t i = 0; ok && i < nsteps; i++) if (!serve_one(listener, steps[i])) ok = 0;
    if (!ok) (void)kill(child, SIGKILL);
    int status = 0;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) ||
        (expected_success ? WEXITSTATUS(status) != 0 : WEXITSTATUS(status) == 0)) ok = 0;
    struct pollfd poller = { .fd = listener, .events = POLLIN };
    if (poll(&poller, 1, 50) != 0) ok = 0;
    if (!ok && lseek(error, 0, SEEK_SET) >= 0) {
        char message[8192];
        ssize_t n = read(error, message, sizeof message - 1);
        if (n > 0) { message[n] = 0; fprintf(stderr, "case stderr: %s\n", message); }
    }
    return ok;
}


int main(void) {
    if (getuid() != 1000 || getgid() != 1000) {
        fprintf(stderr, "filter VM: expected isolated uid/gid 1000\n");
        return 1;
    }
    (void)signal(SIGPIPE, SIG_IGN);
    (void)alarm(100);
    char project[] = "/tmp/zarya-filter-vm-XXXXXX";
    if (!mkdtemp(project) || chdir(project) ||
        !make_file("lines.txt", "one\ntwo\nthree\n", 14) ||
        !make_file("ansi.txt", "private\033[31mred\n", 16)) {
        perror("filter VM project");
        return 1;
    }
    int listener = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_in address;
    memset(&address, 0, sizeof address);
    address.sin_family = AF_INET;
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    socklen_t address_len = sizeof address;
    struct timeval timeout = { .tv_sec = 12, .tv_usec = 0 };
    if (listener < 0 || setsockopt(listener, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout) ||
        bind(listener, (struct sockaddr *)&address, sizeof address) || listen(listener, 4) ||
        getsockname(listener, (struct sockaddr *)&address, &address_len)) {
        perror("filter VM listener");
        if (listener >= 0) close(listener);
        return 1;
    }
    char url[128];
    int url_len = snprintf(url, sizeof url, "http://127.0.0.1:%u/v1", (unsigned)ntohs(address.sin_port));
    if (url_len <= 0 || (size_t)url_len >= sizeof url) { close(listener); return 1; }
    int output = open("client.stdout", O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC, 0600);
    int error = open("client.stderr", O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC, 0600);
    if (output < 0 || error < 0) { perror("filter VM output"); return 1; }
    pid_t child = fork();
    if (child < 0) { perror("filter VM fork"); return 1; }
    if (!child) {
        if (dup2(output, STDOUT_FILENO) < 0 || dup2(error, STDERR_FILENO) < 0 ||
            clearenv() || setenv("HOME", "/fixture-home", 1) || setenv("PATH", "/usr/bin:/bin", 1) ||
            setenv("ZARYA_URL", url, 1) || setenv("ZARYA_NO_SESSION", "1", 1)) _exit(120);
        close(listener); close(output); close(error);
        char *const args[] = {"/zarya-posix", "--read-only", "--allow-filter", "/usr/bin/wc",
                              "--filter-arg", "-l", "--allow-filter", "/usr/bin/cat",
                              "--json", "-p", "check", NULL};
        execv(args[0], args);
        _exit(121);
    }
    int ok = 1;
    for (int step = 0; step < 3; step++) {
        if (!serve_one(listener, step)) { ok = 0; break; }
    }
    if (!ok) (void)kill(child, SIGKILL);
    int status = 0;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        fprintf(stderr, "filter VM: client failed status=%d\n", status);
        ok = 0;
    }
    char buf[8192];
    if (lseek(output, 0, SEEK_SET) < 0) ok = 0;
    ssize_t count = read(output, buf, sizeof buf - 1);
    if (count < 0) ok = 0;
    else {
        buf[count] = 0;
        if (!strstr(buf, "FILTER-VM-COMPLETE") || strstr(buf, "\033[31m") ||
            !strstr(buf, "\"bad\":false,\"exit\":0,") ||
            !strstr(buf, "\"bad\":true,\"exit\":null,") ||
            !strstr(buf, "\"trouble\":null,\"type\":\"end\"")) ok = 0;
    }
    if (!ok && lseek(error, 0, SEEK_SET) >= 0) {
        ssize_t n = read(error, buf, sizeof buf - 1);
        if (n > 0) { buf[n] = 0; fprintf(stderr, "fixture stderr: %s\n", buf); }
    }
    if (ok) {
        char *const rejected[] = {"/zarya-posix", "--read-only", "--allow-filter", "/usr/bin/wc",
                                  "--filter-arg", "-l", "-p", "check", NULL};
        int step = 3;
        ok = run_case(listener, url, NULL, output, error, rejected, NULL, &step, 1, 0);
        step = 4;
        if (ok) ok = run_case(listener, url, NULL, output, error, rejected, NULL, &step, 1, 0);
        char *const mixed[] = {"/zarya-posix", "--allow-write", "must-not-exist.txt", "--allow-filter",
                               "/usr/bin/wc", "--filter-arg", "-l", "-p", "check", NULL};
        step = 5;
        if (ok) ok = run_case(listener, url, NULL, output, error, mixed, NULL, &step, 1, 0);
        if (access("must-not-exist.txt", F_OK) == 0 || errno != ENOENT) ok = 0;
        char *const private_args[] = {"/zarya-posix", "--read-only", "--allow-filter", "/usr/bin/wc",
                                      "--filter-arg", "-l", "--interactive", NULL};
        step = 6;
        if (ok) ok = run_case(listener, url, NULL, output, error, private_args,
                              "/private\nprivate question\n/back\n/exit\n", &step, 1, 1);
    }
    // Persist and replay a real filtered turn; the new invocation does not
    // receive a filter grant, even though its journal contains a filter call.
    char session_home[] = "/tmp/zarya-filter-state-XXXXXX";
    if (ok && !mkdtemp(session_home)) ok = 0;
    if (ok) {
        char *const save[] = {"/zarya-posix", "--read-only", "--save-session", "filterfixture",
                              "--allow-filter", "/usr/bin/wc", "--filter-arg", "-l",
                              "-p", "save original", NULL};
        const int steps[] = {7, 8};
        ok = run_case(listener, url, session_home, output, error, save, NULL, steps, 2, 1);
        char pattern[512];
        int n = snprintf(pattern, sizeof pattern, "%s/sessions/*/filterfixture.jsonl", session_home);
        glob_t found = {0};
        if (n <= 0 || (size_t)n >= sizeof pattern || glob(pattern, 0, NULL, &found) || found.gl_pathc != 1) ok = 0;
        struct stat before, after;
        unsigned char *saved = NULL;
        size_t saved_len = 0;
        if (ok) {
            int fd = open(found.gl_pathv[0], O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            if (fd < 0 || fstat(fd, &before) || before.st_size <= 0 || before.st_size > 1048576) ok = 0;
            if (ok) {
                saved_len = (size_t)before.st_size;
                saved = malloc(saved_len);
                if (!saved) ok = 0;
                size_t got = 0;
                while (ok && got < saved_len) {
                    ssize_t nread = read(fd, saved + got, saved_len - got);
                    if (nread <= 0) ok = 0;
                    else got += (size_t)nread;
                }
            }
            if (fd >= 0) close(fd);
        }
        char *const resume[] = {"/zarya-posix", "--read-only", "--resume", "filterfixture",
                                "-p", "try again", NULL};
        int step = 9;
        if (ok) ok = run_case(listener, url, session_home, output, error, resume, NULL, &step, 1, 0);
        if (ok) {
            int fd = open(found.gl_pathv[0], O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            if (fd < 0 || fstat(fd, &after) || before.st_size != after.st_size) ok = 0;
            unsigned char chunk[4096];
            size_t pos = 0;
            while (ok && pos < saved_len) {
                size_t need = saved_len - pos < sizeof chunk ? saved_len - pos : sizeof chunk;
                ssize_t nread = read(fd, chunk, need);
                if (nread <= 0 || memcmp(chunk, saved + pos, (size_t)nread)) ok = 0;
                else pos += (size_t)nread;
            }
            if (fd >= 0) close(fd);
        }
        free(saved);
        if (found.gl_pathc == 1) {
            char folder[512];
            int len = snprintf(folder, sizeof folder, "%s", found.gl_pathv[0]);
            if (len > 0 && (size_t)len < sizeof folder) {
                char *slash = strrchr(folder, '/');
                if (slash) { *slash = 0; (void)unlink(found.gl_pathv[0]); (void)rmdir(folder); }
            }
        }
        globfree(&found);
        char sessions[512];
        int len = snprintf(sessions, sizeof sessions, "%s/sessions", session_home);
        if (len > 0 && (size_t)len < sizeof sessions) (void)rmdir(sessions);
        (void)rmdir(session_home);
    }
    close(listener);
    close(output); close(error);
    if (unlink("lines.txt") || unlink("ansi.txt") || unlink("client.stdout") || unlink("client.stderr") ||
        chdir("/tmp") || rmdir(project)) ok = 0;
    puts(ok ? "ZARYA_FILTER_VM_OK" : "ZARYA_FILTER_VM_FAILED");
    return ok ? 0 : 1;
}
