/*
 * fuzz_setpoint - the ESP32's setpoint JSON parser (node_logic.c, setpoint_from_json) on
 * mutated copies of real keeper messages. Each input sits in a heap buffer of exactly its
 * length, so AddressSanitizer catches a read one byte past the end. Every accepted
 * message must be a valid setpoint for the topic's machine: duty 0..1, ttl_s 60, the
 * heater's machine_idx. Half the inputs see a known SNTP clock, half an unknown one (0).
 *
 *   built by build.sh (plain), or by hand under the sanitizers:
 *   gcc -std=gnu11 -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all \
 *       -I../../common/uart_proto -I../../esp32/node/main fuzz_setpoint.c \
 *       ../../esp32/node/main/node_logic.c ../../common/uart_proto/uart_proto.c -lm -o fuzz_setpoint
 *   ./fuzz_setpoint [iterations, default 300000] [seed, default 12345]
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "node_logic.h"

static const char *SEEDS[] = {
    /* as gateway/argogw/keeper.py publishes it */
    "{\"v\": 1, \"machine\": \"heater_1\", \"var\": \"duty\", \"value\": 0.72, \"ttl_s\": 60, \"setpoint_id\": 9, "
    "\"plan_id\": \"demo-plan-103820\", \"valid_until\": 1794822800891, \"mirror_of\": null, \"ts\": 1794821941456}",
    "{\"v\":1,\"machine\":\"pump_1\",\"var\":\"duty\",\"value\":1,\"setpoint_id\":65535,\"mirror_of\":null}",
    "{\"a\":\"\\\\\\\"x\",\"b\":-1e-3,\"c\":true,\"d\":false}",
};
/* bytes the mutations insert: JSON syntax, digits, escapes, control and high bytes */
static const char ALPH[] = "{}[]\":,\\ 0123456789.-+eEnulltruefalsdy_\x01\xff";

static unsigned long rng = 12345;
static unsigned next(void)
{
    rng = rng * 6364136223846793005UL + 1442695040888963407UL; /* 64-bit LCG, deterministic */
    return (unsigned)(rng >> 33);
}

int main(int argc, char **argv)
{
    unsigned long iters = argc > 1 ? strtoul(argv[1], NULL, 10) : 300000UL;
    if (argc > 2) rng = strtoul(argv[2], NULL, 10);
    const node_info *n = node_by_kid("esp32-01");
    if (!n) return 2;
    unsigned long ok = 0;
    char buf[512];
    for (unsigned long it = 0; it < iters; it++) {
        const char *s = SEEDS[it % (sizeof SEEDS / sizeof SEEDS[0])];
        size_t len = strlen(s);
        memcpy(buf, s, len);
        unsigned muts = 1 + next() % 8;
        for (unsigned m = 0; m < muts; m++) {
            unsigned op = next() % 4;
            size_t pos = len ? next() % len : 0;
            char c = ALPH[next() % (sizeof ALPH - 1)];
            if (op == 0 && len) buf[pos] = c;
            else if (op == 1 && len < sizeof buf - 1) {
                memmove(buf + pos + 1, buf + pos, len - pos);
                buf[pos] = c;
                len++;
            } else if (op == 2 && len) {
                memmove(buf + pos, buf + pos + 1, len - pos - 1);
                len--;
            } else if (op == 3) {
                len = pos;
            }
        }
        char *heap = malloc(len ? len : 1);
        if (!heap) return 2;
        memcpy(heap, buf, len);
        up_setpoint sp;
        int64_t now = (it % 2) ? 1794822000000LL : 0; /* SNTP known / unknown */
        if (setpoint_from_json(n, "heater_1", heap, len, now, &sp) == SP_OK) {
            ok++;
            if (sp.value > 10000 || sp.ttl_s != SP_FRAME_TTL_S || sp.machine_idx != UP_IDX_HEATER_OR_CHILLER ||
                sp.var != UP_VAR_DUTY) {
                printf("fuzz_setpoint: accepted an invalid setpoint at iteration %lu -> FAIL\n", it);
                free(heap);
                return 1;
            }
        }
        free(heap);
    }
    printf("fuzz_setpoint: %lu inputs, %lu accepted, all valid -> PASS\n", iters, ok);
    return 0;
}
