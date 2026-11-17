/* host_window: the ESP32's 5 s window on the PC, for check_window.py.
 *
 * stdin: one frame per line in hex (as on the wire), a line "--" ends a window.
 * stdout: per window one JSON line {"<machine>": {...values...}, ..., "heartbeat": {"mode": ...}}
 * exactly as firmware/esp32/node/main/window.c renders them. Frames are decoded with
 * firmware/common/uart_proto (bad frames are dropped, like on the board). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "uart_proto.h"
#include "window.h"

static win_node1 w1;
static win_node2 w2;
static const win_chiller_params CHILLER = {0.7, 1.0, 4186.0}; /* contract chiller_1 / meter_in_2 */

static void on_frame(const up_frame *f, void *ctx)
{
    (void)ctx;
    if (f->type == UP_TYPE_TLM_NODE1) {
        up_tlm_node1 t;
        if (up_unpack_node1(f->payload, f->len, &t)) win_node1_add(&w1, &t);
    } else if (f->type == UP_TYPE_TLM_NODE2) {
        up_tlm_node2 t;
        if (up_unpack_node2(f->payload, f->len, &t)) win_node2_add(&w2, &t);
    }
}

static void flush(void)
{
    win_machine m[WIN_MAX_MACHINES];
    size_t n = 0, dropped = 0;
    uint16_t frames = 0;
    uint8_t mode = 0;
    if (w1.frames) {
        n = win_node1_render(&w1, m, &dropped);
        frames = w1.frames;
        mode = w1.mode;
    } else if (w2.frames) {
        n = win_node2_render(&w2, &CHILLER, m, &dropped);
        frames = w2.frames;
        mode = w2.mode;
    }
    printf("{");
    for (size_t i = 0; i < n; i++) printf("%s\"%s\":%s", i ? "," : "", m[i].machine, m[i].json);
    char hb[48];
    if (win_heartbeat_json(frames, mode, hb, sizeof hb)) printf("%s\"heartbeat\":%s", n ? "," : "", hb);
    printf("}\n");
    if (dropped) fprintf(stderr, "window: %zu machine(s) did not fit WIN_JSON_MAX\n", dropped);
    win_node1_reset(&w1);
    win_node2_reset(&w2);
}

int main(void)
{
    up_decoder d;
    up_decoder_init(&d);
    win_node1_reset(&w1);
    win_node2_reset(&w2);
    char line[1024];
    uint8_t bytes[512];
    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "--", 2) == 0) { flush(); continue; }
        size_t n = 0;
        for (char *p = line; p[0] && p[1] && n < sizeof bytes;) {
            if (p[0] == ' ' || p[0] == '\n' || p[0] == '\r') { p++; continue; }
            char hex[3] = {p[0], p[1], 0};
            bytes[n++] = (uint8_t)strtoul(hex, NULL, 16);
            p += 2;
        }
        up_decoder_feed_buf(&d, bytes, n, on_frame, NULL);
    }
    return 0;
}
