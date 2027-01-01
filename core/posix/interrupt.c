// SPDX-License-Identifier: Apache-2.0
// The single foreground client owns SIGINT only during a model transfer.
// No terminal I/O, allocation or socket work is safe inside this handler.
#define _POSIX_C_SOURCE 200809L
#include <signal.h>
#include <stdint.h>
#include <sys/ioctl.h>
#include <unistd.h>

uint64_t zarya_progress_width(void) {
    struct winsize size;
    if (ioctl(STDERR_FILENO, TIOCGWINSZ, &size)) return 0;
    return size.ws_col ? size.ws_col : 80;
}

static struct sigaction previous;
static volatile sig_atomic_t stopped;
static int active;

static void stop_request(int signo) {
    (void)signo;
    stopped = 1;
}

int32_t zarya_interrupt_begin(void) {
    if (active) return -1;
    struct sigaction action = {0};
    action.sa_handler = stop_request;
    stopped = 0;
    if (sigemptyset(&action.sa_mask) || sigaction(SIGINT, &action, &previous)) return -1;
    active = 1;
    return 0;
}

int32_t zarya_interrupt_poll(void) {
    return stopped != 0;
}

int32_t zarya_interrupt_end(void) {
    if (!active || sigaction(SIGINT, &previous, 0)) return -1;
    active = 0;
    return stopped != 0;
}
