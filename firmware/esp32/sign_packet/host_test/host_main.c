/* Host test driver: argonauts_sign_init() then N x sign_packet(), one envelope per line.
 *   ARGO_NVS=nvs.txt ./host_sign heater_1 3
 * The last packet's values contain a quote and a backslash in a key name to exercise
 * escaping of the embedded body string. */
#include <stdio.h>
#include <stdlib.h>

#include "argonauts_sign.h"

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: %s <machine> <count>\n", argv[0]);
        return 2;
    }
    if (argonauts_sign_init() != ESP_OK) return 1;
    int count = atoi(argv[2]);
    static char out[ARGONAUTS_ENVELOPE_MAX];
    for (int i = 0; i < count; i++) {
        const char *values = (i == count - 1)
            ? "{\"P_heater\":301.5,\"duty\":0.85,\"cutoff_tripped\":true,\"we\\\"ird\\\\\":1e-3}"
            : "{\"P_heater\":3.015e2,\"duty\":8.50e-1,\"cutoff_tripped\":false}";
        uint64_t seq = 0;
        esp_err_t err = sign_packet(argv[1], 1763028000123LL + i * 5000, values, out, sizeof(out), &seq);
        if (err != ESP_OK) {
            fprintf(stderr, "sign_packet failed: %d\n", err);
            return 1;
        }
        puts(out);
    }
    /* invalid machine id must be refused */
    if (sign_packet("Heater-1", 0, "{}", out, sizeof(out), NULL) != ESP_ERR_INVALID_ARG) return 3;
    return 0;
}
