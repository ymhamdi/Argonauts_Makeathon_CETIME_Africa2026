/* Host-test implementations of the ESP-IDF stubs.  NVS file format (text):
 *   kid=<kid>\nsource=<measured|simulated>\nseed=<64 hex chars>\nseq_resv=<u64>\n
 */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "esp_err.h"
#include "nvs.h"

static char g_kid[64];
static char g_source[32];
static unsigned char g_seed[32];
static int g_have_seed;
static uint64_t g_resv;
static int g_have_resv;

const char *esp_err_to_name(esp_err_t e)
{
    static char buf[32];
    snprintf(buf, sizeof(buf), "err 0x%x", e);
    return buf;
}

static const char *path(void)
{
    const char *p = getenv("ARGO_NVS");
    return p ? p : "nvs.txt";
}

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

esp_err_t nvs_open(const char *ns, nvs_open_mode_t mode, nvs_handle_t *h)
{
    (void)ns; (void)mode;
    FILE *f = fopen(path(), "r");
    if (!f) return ESP_ERR_NVS_NOT_FOUND;
    char line[256];
    g_kid[0] = 0; g_source[0] = 0; g_have_seed = 0; g_have_resv = 0;
    while (fgets(line, sizeof(line), f)) {
        line[strcspn(line, "\r\n")] = 0;
        if (!strncmp(line, "kid=", 4)) {
            snprintf(g_kid, sizeof(g_kid), "%.*s", (int)sizeof(g_kid) - 1, line + 4);
        } else if (!strncmp(line, "source=", 7)) {
            snprintf(g_source, sizeof(g_source), "%.*s", (int)sizeof(g_source) - 1, line + 7);
        } else if (!strncmp(line, "seed=", 5) && strlen(line + 5) == 64) {
            for (int i = 0; i < 32; i++)
                g_seed[i] = (unsigned char)(hexval(line[5 + 2 * i]) << 4 | hexval(line[6 + 2 * i]));
            g_have_seed = 1;
        } else if (!strncmp(line, "seq_resv=", 9)) {
            g_resv = strtoull(line + 9, NULL, 10);
            g_have_resv = 1;
        }
    }
    fclose(f);
    *h = 1;
    return ESP_OK;
}

void nvs_close(nvs_handle_t h) { (void)h; }

esp_err_t nvs_get_str(nvs_handle_t h, const char *key, char *out, size_t *len)
{
    (void)h;
    const char *v = !strcmp(key, "kid") ? g_kid : !strcmp(key, "source") ? g_source : NULL;
    if (!v || !v[0]) return ESP_ERR_NVS_NOT_FOUND;
    if (strlen(v) + 1 > *len) return ESP_ERR_INVALID_SIZE;
    strcpy(out, v);
    *len = strlen(v) + 1;
    return ESP_OK;
}

esp_err_t nvs_get_blob(nvs_handle_t h, const char *key, void *out, size_t *len)
{
    (void)h;
    if (strcmp(key, "seed") || !g_have_seed) return ESP_ERR_NVS_NOT_FOUND;
    if (*len < 32) return ESP_ERR_INVALID_SIZE;
    memcpy(out, g_seed, 32);
    *len = 32;
    return ESP_OK;
}

esp_err_t nvs_get_u64(nvs_handle_t h, const char *key, uint64_t *out)
{
    (void)h;
    if (strcmp(key, "seq_resv") || !g_have_resv) return ESP_ERR_NVS_NOT_FOUND;
    *out = g_resv;
    return ESP_OK;
}

esp_err_t nvs_set_u64(nvs_handle_t h, const char *key, uint64_t v)
{
    (void)h;
    if (strcmp(key, "seq_resv")) return ESP_ERR_INVALID_ARG;
    g_resv = v;
    g_have_resv = 1;
    return ESP_OK;
}

esp_err_t nvs_commit(nvs_handle_t h)
{
    (void)h;
    FILE *f = fopen(path(), "w");
    if (!f) return ESP_FAIL;
    fprintf(f, "kid=%s\nsource=%s\nseed=", g_kid, g_source);
    for (int i = 0; i < 32; i++) fprintf(f, "%02x", g_seed[i]);
    fprintf(f, "\nseq_resv=%" PRIu64 "\n", g_resv);
    fclose(f);
    return ESP_OK;
}
