/*
 * app_config.c - see app_config.h.
 */
#include "app_config.h"

#include <stdlib.h>
#include <string.h>

#include "esp_log.h"
#include "nvs.h"

static const char *TAG = "app_config";

static esp_err_t get_str(nvs_handle_t h, const char *key, char *out, size_t cap, bool required)
{
    size_t len = cap;
    esp_err_t err = nvs_get_str(h, key, out, &len);
    if (err != ESP_OK) {
        out[0] = 0;
        if (required) ESP_LOGE(TAG, "NVS net/%s missing (%s): provision it (tools/make_net_nvs_csv.py)", key,
                               esp_err_to_name(err));
        return required ? err : ESP_OK;
    }
    return ESP_OK;
}

esp_err_t app_config_load(app_config *c)
{
    memset(c, 0, sizeof *c);
    nvs_handle_t h;
    esp_err_t err = nvs_open("net", NVS_READONLY, &h);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "NVS namespace 'net' missing: provision it (tools/make_net_nvs_csv.py)");
        return err;
    }
    char cop[16] = {0};
    err = get_str(h, "wifi_ssid", c->wifi_ssid, sizeof c->wifi_ssid, true);
    if (err == ESP_OK) err = get_str(h, "wifi_pass", c->wifi_pass, sizeof c->wifi_pass, true);
    if (err == ESP_OK) err = get_str(h, "mqtt_uri", c->mqtt_uri, sizeof c->mqtt_uri, true);
    if (err == ESP_OK) err = get_str(h, "mqtt_pass", c->mqtt_pass, sizeof c->mqtt_pass, true);
    if (err == ESP_OK) err = get_str(h, "ca_pem", c->ca_pem, sizeof c->ca_pem, true);
    if (err == ESP_OK) get_str(h, "ntp", c->ntp, sizeof c->ntp, false);
    if (err == ESP_OK) get_str(h, "cop", cop, sizeof cop, false);
    nvs_close(h);
    if (err != ESP_OK) return err;
    if (!c->ntp[0]) strcpy(c->ntp, "pool.ntp.org");
    c->cop_nominal = cop[0] ? strtod(cop, NULL) : 0.7;
    if (!(c->cop_nominal > 0.0)) c->cop_nominal = 0.7;
    ESP_LOGI(TAG, "net config: ssid '%s', broker %s, ntp %s, COP %.3f (passwords and CA not logged)", c->wifi_ssid,
             c->mqtt_uri, c->ntp, c->cop_nominal);
    return ESP_OK;
}
