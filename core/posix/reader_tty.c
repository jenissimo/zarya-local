// SPDX-License-Identifier: Apache-2.0
// The foreground reader owns stdin and the alternate screen on one thread.
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/ioctl.h>
#include <termios.h>
#include <unistd.h>

int32_t zarya_review_flush(void) { return tcflush(STDIN_FILENO, TCIFLUSH); }

enum { UP = 0x110000, DOWN, PGUP, PGDN, HOME, END, LEFT, RIGHT, RESIZE };
enum { ERROR_KEY = -1, TIMEOUT = -2, SKIP = -3 };

static struct termios original;
static struct winsize viewport;
static const int signals[] = { SIGINT, SIGTERM, SIGHUP, SIGQUIT, SIGTSTP };
static struct sigaction saved[sizeof signals / sizeof signals[0]];
static size_t installed;
static int raw, screen, registered, pending;
static volatile sig_atomic_t stopped;

static void interrupt_reader(int signo) {
    if (!stopped || stopped == SIGINT) stopped = signo;
}

static int set_mode(const struct termios *mode) {
    int rc;
    do { rc = tcsetattr(STDIN_FILENO, TCSANOW, mode); } while (rc && errno == EINTR);
    return rc;
}

static int sequence(const char *p, size_t n) {
    while (n) {
        struct pollfd fd = { STDOUT_FILENO, POLLOUT, 0 };
        if (poll(&fd, 1, 250) != 1 || !(fd.revents & POLLOUT)) return -1;
        ssize_t sent = write(fd.fd, p, n);
        if (sent <= 0) return -1;
        p += sent;
        n -= (size_t)sent;
    }
    return 0;
}

int32_t zarya_reader_close(void) {
    static const char leave[] = "\033[0m\033[?7h\033[?25h\033[?1049l";
    // Drop queued reader keystrokes before returning to a command prompt.
    // TCSAFLUSH can block waiting for output, so flush only the input queue.
    int flush_failed = raw && tcflush(STDIN_FILENO, TCIFLUSH);
    if (raw && !set_mode(&original)) raw = 0;
    if (screen && !sequence(leave, sizeof leave - 1)) screen = 0;
    if (raw) return -1;
    while (installed) {
        size_t i = installed - 1;
        if (sigaction(signals[i], &saved[i], NULL)) return -1;
        installed = i;
    }
    // Restore the caller's signal policy before delivering a deferred exit.
    int signo = stopped;
    stopped = 0;
    if (signo && signo != SIGINT) raise(signo);
    return (screen || flush_failed) ? -1 : 0;
}

static void cleanup(void) {
    (void)zarya_reader_close();
}

int32_t zarya_reader_open(void) {
    static const char enter[] = "\033[?1049h\033[?25l\033[?7l\033[2J\033[H";
    if (raw || screen || installed || !isatty(2) || tcgetattr(0, &original) ||
        ioctl(1, TIOCGWINSZ, &viewport)) return -1;
    if (!registered && atexit(cleanup)) return -1;
    registered = 1;
    pending = -1;
    struct sigaction action = {0};
    action.sa_handler = interrupt_reader;
    if (sigfillset(&action.sa_mask)) return -1;
    while (installed < sizeof signals / sizeof signals[0]) {
        if (sigaction(signals[installed], &action, &saved[installed])) goto fail;
        ++installed;
    }
    struct termios mode = original;
    mode.c_lflag &= ~(ICANON | ECHO | ECHONL | ISIG | IEXTEN);
    mode.c_iflag &= ~(ICRNL | INLCR | IGNCR | IXON | ISTRIP | PARMRK);
    mode.c_cc[VMIN] = 1;
    mode.c_cc[VTIME] = 0;
    raw = 1;
    if (set_mode(&mode)) goto fail;
    screen = 1;
    if (sequence(enter, sizeof enter - 1)) goto fail;
    return 0;
fail:
    return zarya_reader_close() ? 1 : -1;
}

int32_t zarya_reader_size(uint64_t *width, uint64_t *height) {
    if (!raw || !width || !height || ioctl(1, TIOCGWINSZ, &viewport)) return -1;
    *width = viewport.ws_col ? viewport.ws_col : 80;
    *height = viewport.ws_row ? viewport.ws_row : 24;
    return 0;
}

// A bounded poll also catches signals arriving just before the wait. Check
// size on idle ticks so resizing works even without a controlling terminal.
static int next_byte(int timeout) {
    if (pending >= 0) {
        int c = pending;
        pending = -1;
        return c;
    }
    struct pollfd fd = { STDIN_FILENO, POLLIN, 0 };
    int ready = poll(&fd, 1, timeout);
    if (!ready || (ready < 0 && errno == EINTR)) return TIMEOUT;
    if (ready < 0 || !(fd.revents & POLLIN)) return ERROR_KEY;
    unsigned char c;
    ssize_t n = read(fd.fd, &c, 1);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return TIMEOUT;
    return n == 1 ? c : ERROR_KEY;
}

static int escape_key(void) {
    int c = next_byte(50);
    if (c == TIMEOUT) return 27;
    if (c != '[' && c != 'O') {
        pending = c;
        return c < 0 ? ERROR_KEY : 27;
    }
    int first = 0, modifiers = 0;
    for (int i = 0; i < 16; ++i) {
        c = next_byte(50);
        if (c == TIMEOUT) return SKIP;
        if (c < 0 || c == 3) return c;
        if (c >= '0' && c <= '9') {
            if (!modifiers && first < 100) first = first * 10 + c - '0';
            continue;
        }
        if (c == ';') { modifiers = 1; continue; }
        switch (c) {
            case 'A': return UP;
            case 'B': return DOWN;
            case 'C': return RIGHT;
            case 'D': return LEFT;
            case 'H': return HOME;
            case 'F': return END;
            case '~':
                if (first == 1 || first == 7) return HOME;
                if (first == 4 || first == 8) return END;
                if (first == 5) return PGUP;
                if (first == 6) return PGDN;
                return SKIP;
            default: return SKIP;
        }
    }
    return SKIP;
}

static int scalar(int c) {
    if (c < 0xc2 || c > 0xf4) return SKIP;
    int remaining = c < 0xe0 ? 1 : c < 0xf0 ? 2 : 3;
    int minimum = remaining == 1 ? 0x80 : remaining == 2 ? 0x800 : 0x10000;
    int value = c & (0x3f >> remaining);
    while (remaining--) {
        c = next_byte(100);
        if (c == ERROR_KEY) return ERROR_KEY;
        if (c < 0x80 || c > 0xbf) { pending = c; return SKIP; }
        value = (value << 6) | (c & 63);
    }
    if (value < minimum || value > 0x10ffff || (value >= 0xd800 && value <= 0xdfff))
        return SKIP;
    return value;
}

int32_t zarya_reader_key(void) {
    while (raw) {
        if (stopped) return 3;
        int c = next_byte(200);
        if (c == TIMEOUT) {
            struct winsize now;
            if (ioctl(1, TIOCGWINSZ, &now)) return ERROR_KEY;
            if (now.ws_col != viewport.ws_col || now.ws_row != viewport.ws_row) return RESIZE;
            continue;
        }
        if (c == 27) c = escape_key();
        else if (c >= 128) c = scalar(c);
        else if (c == 127) c = 8;
        else if (c == '\n') c = 13;
        if (c != SKIP) return c;
    }
    return ERROR_KEY;
}
