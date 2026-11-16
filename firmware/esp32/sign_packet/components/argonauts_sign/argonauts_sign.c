/*
 * argonauts_sign.c - see include/argonauts_sign.h
 */
#include "argonauts_sign.h"

#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>

#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "nvs.h"
#include "sodium.h"

static const char *TAG = "argonauts_sign";
static const char *NVS_NS = "argonauts";

static unsigned char s_sk[crypto_sign_SECRETKEYBYTES];
static char s_kid[ARGONAUTS_KID_MAX + 1];
static char s_source[ARGONAUTS_SOURCE_MAX + 1];
static uint64_t s_seq;   /* last sequence number used */
static uint64_t s_resv;  /* highest sequence number covered by the NVS reservation */
static bool s_ready;
static SemaphoreHandle_t s_lock;

static bool valid_id(const char *s, size_t max, bool allow_dash)
{
    size_t n = 0;
    if (!s || !*s) return false;
    for (; s[n]; n++) {
        char c = s[n];
        bool ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || (allow_dash && c == '-');
        if (!ok || n >= max) return false;
    }
    return true;
}

static bool valid_source(const char *s)
{
    return s && (!strcmp(s, "measured") || !strcmp(s, "simulated"));
}

static esp_err_t persist_reservation(uint64_t resv)
{
    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READWRITE, &h);
    if (err != ESP_OK) return err;
    err = nvs_set_u64(h, "seq_resv", resv);
    if (err == ESP_OK) err = nvs_commit(h);
    nvs_close(h);
    return err;
}

esp_err_t argonauts_sign_init(void)
{
    if (s_ready) return ESP_OK;
    if (sodium_init() < 0) return ESP_FAIL;
    if (!s_lock) s_lock = xSemaphoreCreateMutex();
    if (!s_lock) return ESP_ERR_NO_MEM;

    nvs_handle_t h;
    esp_err_t err = nvs_open(NVS_NS, NVS_READONLY, &h);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "NVS namespace '%s' missing - device not provisioned", NVS_NS);
        return err;
    }
    size_t kid_len = sizeof(s_kid);
    size_t src_len = sizeof(s_source);
    unsigned char seed[crypto_sign_SEEDBYTES];
    size_t seed_len = sizeof(seed);
    uint64_t resv = 0;

    err = nvs_get_str(h, "kid", s_kid, &kid_len);
    if (err == ESP_OK) err = nvs_get_str(h, "source", s_source, &src_len);
    if (err == ESP_OK) err = nvs_get_blob(h, "seed", seed, &seed_len);
    if (err == ESP_OK && seed_len != sizeof(seed)) err = ESP_ERR_INVALID_SIZE;
    if (err == ESP_OK) {
        esp_err_t e2 = nvs_get_u64(h, "seq_resv", &resv);
        if (e2 != ESP_OK && e2 != ESP_ERR_NVS_NOT_FOUND) err = e2;
    }
    nvs_close(h);
    if (err != ESP_OK) {
        sodium_memzero(seed, sizeof(seed));
        ESP_LOGE(TAG, "provisioning data unreadable (kid/source/seed): %s", esp_err_to_name(err));
        return err;
    }
    if (!valid_id(s_kid, ARGONAUTS_KID_MAX, true) || !valid_source(s_source)) {
        sodium_memzero(seed, sizeof(seed));
        return ESP_ERR_INVALID_ARG;
    }

    unsigned char pk[crypto_sign_PUBLICKEYBYTES];
    crypto_sign_seed_keypair(pk, s_sk, seed);
    sodium_memzero(seed, sizeof(seed));

    /* Everything up to the old reservation may have been used before the reboot:
     * continue after it and reserve a fresh block before signing anything. */
    s_seq = resv;
    s_resv = resv + ARGONAUTS_SEQ_BLOCK;
    err = persist_reservation(s_resv);
    if (err != ESP_OK) {
        sodium_memzero(s_sk, sizeof(s_sk));
        return err;
    }
    s_ready = true;

    char pk_b64[sodium_base64_ENCODED_LEN(crypto_sign_PUBLICKEYBYTES, sodium_base64_VARIANT_ORIGINAL)];
    sodium_bin2base64(pk_b64, sizeof(pk_b64), pk, sizeof(pk), sodium_base64_VARIANT_ORIGINAL);
    ESP_LOGI(TAG, "kid=%s source=%s pubkey=%s next seq=%" PRIu64, s_kid, s_source, pk_b64, s_seq + 1);
    return ESP_OK;
}

const char *argonauts_sign_kid(void)
{
    return s_kid;
}

const char *argonauts_sign_source(void)
{
    return s_source;
}

/* JSON-escape src into dst (for embedding body as a JSON string). Returns bytes written
 * (excluding NUL) or -1 if dst is too small. */
static int json_escape(char *dst, size_t cap, const char *src)
{
    static const char hex[] = "0123456789abcdef";
    size_t o = 0;
    for (const unsigned char *p = (const unsigned char *)src; *p; p++) {
        unsigned char c = *p;
        if (c == '"' || c == '\\') {
            if (o + 2 >= cap) return -1;
            dst[o++] = '\\';
            dst[o++] = (char)c;
        } else if (c < 0x20) {
            if (o + 6 >= cap) return -1;
            dst[o++] = '\\'; dst[o++] = 'u'; dst[o++] = '0'; dst[o++] = '0';
            dst[o++] = hex[c >> 4]; dst[o++] = hex[c & 0xf];
        } else {
            if (o + 1 >= cap) return -1;
            dst[o++] = (char)c;
        }
    }
    dst[o] = '\0';
    return (int)o;
}

esp_err_t argonauts_build_envelope(const unsigned char sk[64], const char *kid, const char *machine,
                                   uint64_t seq, int64_t ts_ms, const char *source,
                                   const char *values_json, char *out, size_t out_len)
{
    if (!sk || !valid_id(kid, ARGONAUTS_KID_MAX, true) || !valid_id(machine, ARGONAUTS_MACHINE_MAX, false)
        || !valid_source(source) || !values_json || !out)
        return ESP_ERR_INVALID_ARG;
    size_t vlen = strlen(values_json);
    if (vlen < 2 || values_json[0] != '{' || values_json[vlen - 1] != '}')
        return ESP_ERR_INVALID_ARG;

    /* -- body: same key order as argosec.envelope.make_body() -- */
    char body[ARGONAUTS_BODY_MAX];
    int blen = snprintf(body, sizeof(body),
                        "{\"device\":\"%s\",\"machine\":\"%s\",\"seq\":%" PRIu64 ",\"ts\":%" PRId64
                        ",\"source\":\"%s\",\"values\":%s}",
                        kid, machine, seq, ts_ms, source, values_json);
    if (blen < 0 || (size_t)blen >= sizeof(body)) return ESP_ERR_INVALID_SIZE;

    /* -- signature over the exact body bytes -- */
    unsigned char sig[crypto_sign_BYTES];
    crypto_sign_detached(sig, NULL, (const unsigned char *)body, (unsigned long long)blen, sk);
    char sig_b64[sodium_base64_ENCODED_LEN(crypto_sign_BYTES, sodium_base64_VARIANT_ORIGINAL)];
    sodium_bin2base64(sig_b64, sizeof(sig_b64), sig, sizeof(sig), sodium_base64_VARIANT_ORIGINAL);

    /* -- envelope, body escaped straight into `out` (no big intermediate buffer) -- */
    int n = snprintf(out, out_len, "{\"v\":1,\"kid\":\"%s\",\"body\":\"", kid);
    if (n < 0 || (size_t)n >= out_len) return ESP_ERR_INVALID_SIZE;
    int e = json_escape(out + n, out_len - (size_t)n, body);
    if (e < 0) return ESP_ERR_INVALID_SIZE;
    n += e;
    int t = snprintf(out + n, out_len - (size_t)n, "\",\"sig\":\"%s\"}", sig_b64);
    if (t < 0 || (size_t)(n + t) >= out_len) return ESP_ERR_INVALID_SIZE;
    return ESP_OK;
}

esp_err_t sign_packet(const char *machine, int64_t ts_ms, const char *values_json,
                      char *out, size_t out_len, uint64_t *seq_out)
{
    if (!s_ready) return ESP_ERR_INVALID_STATE;
    if (!valid_id(machine, ARGONAUTS_MACHINE_MAX, false) || !values_json || !out)
        return ESP_ERR_INVALID_ARG;
    size_t vlen = strlen(values_json);
    if (vlen < 2 || values_json[0] != '{' || values_json[vlen - 1] != '}')
        return ESP_ERR_INVALID_ARG;

    /* -- take the next sequence number (persist a new block first if needed) -- */
    xSemaphoreTake(s_lock, portMAX_DELAY);
    uint64_t seq = s_seq + 1;
    if (seq > s_resv) {
        esp_err_t err = persist_reservation(s_resv + ARGONAUTS_SEQ_BLOCK);
        if (err != ESP_OK) {
            xSemaphoreGive(s_lock);
            ESP_LOGE(TAG, "cannot persist seq reservation: %s", esp_err_to_name(err));
            return err;
        }
        s_resv += ARGONAUTS_SEQ_BLOCK;
    }
    s_seq = seq;
    xSemaphoreGive(s_lock);
    if (seq_out) *seq_out = seq;

    return argonauts_build_envelope(s_sk, s_kid, machine, seq, ts_ms, s_source, values_json, out, out_len);
}
