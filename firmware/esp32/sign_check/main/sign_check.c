/*
 * sign_check - run the C <-> Python signing vectors ON THE ESP32.
 *
 * For every vector of firmware/esp32/sign_packet/test_vectors/vectors.h (generated from the
 * Python reference security/argosec/envelope.py) derive the key pair from the TEST-ONLY seed,
 * rebuild the envelope with argonauts_build_envelope() (the deterministic core of
 * sign_packet(), component used unchanged) and compare it byte for byte with the Python
 * output. Same check as host_test/host_vectors.c, but compiled by the ESP-IDF toolchain and
 * run on the chip: if one byte differs, the gateway would reject every packet (bad_sig).
 *
 * Serial output (idf.py monitor):
 *   PASS <name> (<us> us)  /  FAIL <name> + expected / got
 *   SIGN_CHECK RESULT: 11/11 vectors match the Python reference
 * No NVS, no WiFi, no real key: the seeds are test-only and never provisioned.
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "argonauts_sign.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "sodium.h"
#include "vectors.h"

static char s_out[ARGONAUTS_ENVELOPE_MAX];

void app_main(void)
{
    vTaskDelay(pdMS_TO_TICKS(500)); /* let the monitor attach */
    if (sodium_init() < 0) {
        printf("SIGN_CHECK RESULT: sodium_init failed\n");
        return;
    }
    int fails = 0;
    int64_t worst_us = 0;
    for (size_t i = 0; i < ARGO_VECTOR_COUNT; i++) {
        const argo_vector_t *v = &ARGO_VECTORS[i];
        unsigned char seed[crypto_sign_SEEDBYTES], pk[crypto_sign_PUBLICKEYBYTES], sk[crypto_sign_SECRETKEYBYTES];
        size_t n = 0;
        if (sodium_hex2bin(seed, sizeof seed, v->seed_hex, strlen(v->seed_hex), NULL, &n, NULL) != 0 ||
            n != sizeof seed) {
            printf("FAIL %s (bad seed)\n", v->name);
            fails++;
            continue;
        }
        crypto_sign_seed_keypair(pk, sk, seed);
        int64_t t0 = esp_timer_get_time();
        esp_err_t err = argonauts_build_envelope(sk, v->kid, v->machine, v->seq, v->ts_ms, v->source,
                                                 v->values_json, s_out, sizeof s_out);
        int64_t us = esp_timer_get_time() - t0;
        if (us > worst_us) worst_us = us;
        int ok = err == ESP_OK && strcmp(s_out, v->envelope) == 0;
        printf("%s %s (%" PRId64 " us)\n", ok ? "PASS" : "FAIL", v->name, us);
        if (!ok) {
            printf("  err %d\n  expected %s\n  got      %s\n", (int)err, v->envelope, err == ESP_OK ? s_out : "");
            fails++;
        }
        sodium_memzero(sk, sizeof sk);
        sodium_memzero(seed, sizeof seed);
    }
    printf("SIGN_CHECK RESULT: %d/%d vectors match the Python reference (slowest signature %" PRId64 " us)\n",
           (int)ARGO_VECTOR_COUNT - fails, (int)ARGO_VECTOR_COUNT, worst_us);
}
