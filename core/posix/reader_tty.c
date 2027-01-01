// SPDX-License-Identifier: Apache-2.0
// The foreground reader owns stdin and the alternate screen on one thread.
#define _XOPEN_SOURCE 700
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

enum { UP = 0x110000, DOWN, PGUP, PGDN, HOME, END, LEFT, RIGHT, RESIZE, DELETE };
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
                if (first == 3) return DELETE;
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

// Interactive line editor. It reads exactly one line and never consumes input
// belonging to a later prompt. Redirected input does not use this interface.
#include <locale.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

enum { EDIT_LIMIT = 4096, EDIT_HISTORY = 32 };
struct edit_history { uint32_t text[EDIT_HISTORY][EDIT_LIMIT]; size_t len[EDIT_HISTORY], count; };
static struct edit_history edit_project, edit_private;
static int edit_private_mode;
static struct termios edit_saved_mode;
static struct sigaction edit_saved_signals[sizeof signals / sizeof signals[0]];
static size_t edit_installed;
static int edit_raw, edit_registered;
static volatile sig_atomic_t edit_signal;

static void edit_on_signal(int sig) { if (!edit_signal || edit_signal == SIGINT) edit_signal = sig; }
static int edit_restore(void) {
    int failed = 0;
    if (edit_raw) { if (set_mode(&edit_saved_mode)) failed = 1; else edit_raw = 0; }
    while (edit_installed) {
        size_t i = edit_installed - 1;
        if (sigaction(signals[i], &edit_saved_signals[i], NULL)) { failed = 1; break; }
        edit_installed = i;
    }
    return failed ? -1 : 0;
}
static void edit_cleanup(void) { (void)edit_restore(); }
void zarya_editor_private(int32_t enabled) {
    if (!enabled) memset(&edit_private, 0, sizeof edit_private);
    edit_private_mode = enabled != 0;
}
static int edit_write(const char *s, size_t n) {
    while (n) {
        ssize_t written = write(STDERR_FILENO, s, n);
        if (written < 0 && errno == EINTR && !edit_signal) continue;
        if (written <= 0) return -1;
        s += written; n -= (size_t)written;
    }
    return 0;
}
static size_t edit_utf8(uint32_t c, char out[4]) {
    if (c < 0x80) { out[0] = (char)c; return 1; }
    if (c < 0x800) { out[0] = (char)(0xc0 | (c >> 6)); out[1] = (char)(0x80 | (c & 63)); return 2; }
    if (c < 0x10000) { out[0] = (char)(0xe0 | (c >> 12)); out[1] = (char)(0x80 | ((c >> 6) & 63)); out[2] = (char)(0x80 | (c & 63)); return 3; }
    out[0] = (char)(0xf0 | (c >> 18)); out[1] = (char)(0x80 | ((c >> 12) & 63));
    out[2] = (char)(0x80 | ((c >> 6) & 63)); out[3] = (char)(0x80 | (c & 63)); return 4;
}
static int edit_width(uint32_t c) { int n = wcwidth((wchar_t)c); return n < 0 ? 1 : n; }
static int edit_safe(uint32_t c) {
    return c >= 32 && !(c >= 127 && c <= 159) && c != 0x061c && c != 0x200e && c != 0x200f &&
        !(c >= 0x2028 && c <= 0x202e) && !(c >= 0x2066 && c <= 0x2069);
}
static int edit_draw(const uint32_t *text, size_t len, size_t cursor) {
    struct winsize size;
    unsigned width = ioctl(STDERR_FILENO, TIOCGWINSZ, &size) || size.ws_col < 8 ? 80 : size.ws_col;
    // Reserve one column to avoid the terminal's automatic wrap.
    unsigned room = width - 3, used = 0;
    size_t left = cursor;
    while (left && used + (unsigned)edit_width(text[left - 1]) <= room) used += (unsigned)edit_width(text[--left]);
    size_t end = left; used = 0;
    while (end < len && used + (unsigned)edit_width(text[end]) <= room) used += (unsigned)edit_width(text[end++]);
    char output[EDIT_LIMIT * 4 + 64];
    size_t length = 0;
    memcpy(output, "\r\033[2K> ", 7); length = 7;
    for (size_t i = left; i < end; i++) length += edit_utf8(text[i], output + length);
    unsigned back = 0;
    for (size_t i = cursor; i < end; i++) back += (unsigned)edit_width(text[i]);
    if (back) {
        int n = snprintf(output + length, sizeof output - length, "\033[%uD", back);
        if (n < 0 || (size_t)n >= sizeof output - length) return -1;
        length += (size_t)n;
    }
    return edit_write(output, length);
}
int64_t zarya_editor_read(uint8_t *out, uint64_t cap) {
    const char *term = getenv("TERM");
    if (!isatty(0) || !isatty(2) || (term && !strcmp(term, "dumb"))) return -3;
    if (!out || cap < 4 || raw || edit_raw || !isatty(0) || !isatty(2) || tcgetattr(0, &edit_saved_mode)) return -1;
    if (!edit_registered && atexit(edit_cleanup)) return -1;
    edit_registered = 1; edit_signal = 0; pending = -1;
    struct sigaction action = {0}; action.sa_handler = edit_on_signal;
    if (sigfillset(&action.sa_mask)) return -1;
    while (edit_installed < sizeof signals / sizeof signals[0]) {
        if (sigaction(signals[edit_installed], &action, &edit_saved_signals[edit_installed])) goto failed;
        ++edit_installed;
    }
    struct termios mode = edit_saved_mode;
    mode.c_lflag &= ~(ICANON | ECHO | ECHONL | ISIG | IEXTEN);
    mode.c_iflag &= ~(ICRNL | INLCR | IGNCR | IXON | ISTRIP | PARMRK);
    mode.c_cc[VMIN] = 1; mode.c_cc[VTIME] = 0;
    edit_raw = 1; if (set_mode(&mode)) goto failed;
    locale_t loc = newlocale(LC_CTYPE_MASK, "", (locale_t)0), old = (locale_t)0;
    if (loc) { old = uselocale(loc); if (!old) { freelocale(loc); loc = (locale_t)0; } }
    struct edit_history *history = edit_private_mode ? &edit_private : &edit_project;
    uint32_t text[EDIT_LIMIT], draft[EDIT_LIMIT];
    size_t len = 0, cursor = 0, draft_len = 0, index = history->count;
    int overflow = 0;
    int64_t result = -1;
    if (edit_draw(text, len, cursor)) goto done;
    for (;;) {
        if (edit_signal) { if (edit_signal == SIGINT) { (void)tcflush(0, TCIFLUSH); (void)edit_write("^C\r\n", 4); result = 0; } break; }
        int c = next_byte(200);
        if (c == TIMEOUT) continue;
        if (c == ERROR_KEY) break;
        if (c == 27) c = escape_key();
        else if (c >= 128) c = scalar(c);
        if (c == SKIP || c == TIMEOUT) continue;
        if (c == 3) { (void)tcflush(0, TCIFLUSH); (void)edit_write("^C\r\n", 4); result = 0; break; }
        if (c == 26) { edit_signal = SIGTSTP; break; }
        if (c == '\r' || c == '\n') {
            // Once an inserted character was lost, later edits cannot recover
            // the original request. Discard it rather than submitting or
            // recording a silently truncated line.
            if (overflow) {
                static const char notice[] = "\r\nInput too long; line discarded.\r\n";
                if (edit_write(notice, sizeof notice - 1)) goto done;
                result = 0;
                break;
            }
            uint64_t bytes = 0;
            for (size_t i = 0; i < len; i++) { char b[4]; size_t n = edit_utf8(text[i], b); if (bytes + n >= cap) goto done; memcpy(out + bytes, b, n); bytes += n; }
            if (len && (history->count == 0 || history->len[history->count - 1] != len || memcmp(history->text[history->count - 1], text, len * sizeof *text))) {
                if (history->count == EDIT_HISTORY) { memmove(history->text, history->text + 1, (EDIT_HISTORY - 1) * sizeof history->text[0]); memmove(history->len, history->len + 1, (EDIT_HISTORY - 1) * sizeof history->len[0]); --history->count; }
                memcpy(history->text[history->count], text, len * sizeof *text); history->len[history->count++] = len;
            }
            if (edit_write("\r\n", 2)) goto done;
            result = (int64_t)bytes; break;
        }
        if (c == 4 && !len) { result = -2; break; }
        if (c == LEFT && cursor) --cursor;
        else if (c == RIGHT && cursor < len) ++cursor;
        else if (c == HOME || c == 1) cursor = 0;
        else if (c == END || c == 5) cursor = len;
        else if ((c == 127 || c == 8) && cursor) { memmove(text + cursor - 1, text + cursor, (len - cursor) * sizeof *text); --cursor; --len; }
        else if ((c == 4 || c == DELETE) && cursor < len) { memmove(text + cursor, text + cursor + 1, (len - cursor - 1) * sizeof *text); --len; }
        else if (c == UP && index) { if (index == history->count) { memcpy(draft, text, len * sizeof *text); draft_len = len; } --index; len = history->len[index]; memcpy(text, history->text[index], len * sizeof *text); cursor = len; }
        else if (c == DOWN && index < history->count) { ++index; len = index == history->count ? draft_len : history->len[index]; memcpy(text, index == history->count ? draft : history->text[index], len * sizeof *text); cursor = len; }
        else if (c >= 0 && c <= 0x10ffff && edit_safe((uint32_t)c) && len < EDIT_LIMIT) { memmove(text + cursor + 1, text + cursor, (len - cursor) * sizeof *text); text[cursor++] = (uint32_t)c; ++len; }
        else if (c >= 0 && c <= 0x10ffff && edit_safe((uint32_t)c) && len == EDIT_LIMIT) { overflow = 1; if (edit_write("\a", 1)) break; }
        if (edit_draw(text, len, cursor)) break;
    }
done:
    if (loc) { uselocale(old); freelocale(loc); }
    { int failed_restore = edit_restore(); int sig = edit_signal; edit_signal = 0; if (sig && sig != SIGINT) raise(sig); if (failed_restore) return -1; }
    return result;
failed:
    (void)edit_restore();
    { int sig = edit_signal; edit_signal = 0; if (sig && sig != SIGINT) raise(sig); }
    return -1;
}
