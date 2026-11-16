/* C side of the C <-> Python test vectors.
 *
 * For every vector of ../test_vectors/vectors.h (generated from the Python reference)
 * derive the key from the test seed, rebuild the envelope with
 * argonauts_build_envelope() and compare it byte for byte with the Python output.
 * Prints "PASS <name>" / "FAIL <name>" and then "ENV <envelope>" per vector.
 * Exit code 0 only if every vector matches.
 */
#include <stdio.h>
#include <string.h>

#include "argonauts_sign.h"
#include "sodium.h"
#include "../test_vectors/vectors.h"

int main(void)
{
    if (sodium_init() < 0) return 2;
    static char out[ARGONAUTS_ENVELOPE_MAX];
    int fails = 0;
    for (size_t i = 0; i < ARGO_VECTOR_COUNT; i++) {
        const argo_vector_t *v = &ARGO_VECTORS[i];
        unsigned char seed[crypto_sign_SEEDBYTES], pk[crypto_sign_PUBLICKEYBYTES], sk[crypto_sign_SECRETKEYBYTES];
        size_t n = 0;
        if (sodium_hex2bin(seed, sizeof seed, v->seed_hex, strlen(v->seed_hex), NULL, &n, NULL) != 0
            || n != sizeof seed) {
            printf("FAIL %s (bad seed)\n", v->name);
            fails++;
            continue;
        }
        crypto_sign_seed_keypair(pk, sk, seed);
        esp_err_t err = argonauts_build_envelope(sk, v->kid, v->machine, v->seq, v->ts_ms, v->source,
                                                 v->values_json, out, sizeof out);
        int ok = err == ESP_OK && strcmp(out, v->envelope) == 0;
        printf("%s %s\n", ok ? "PASS" : "FAIL", v->name);
        printf("ENV %s\n", err == ESP_OK ? out : "");
        if (!ok) {
            fprintf(stderr, "  expected %s\n  got      %s (err %d)\n", v->envelope, out, err);
            fails++;
        }
        sodium_memzero(sk, sizeof sk);
    }
    printf("%d/%d vectors match the Python reference\n", (int)ARGO_VECTOR_COUNT - fails, (int)ARGO_VECTOR_COUNT);
    return fails ? 1 : 0;
}
