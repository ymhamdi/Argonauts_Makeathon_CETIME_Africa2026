/*
 * app_config - the ESP32 node's network settings, read from NVS namespace "net" (provisioned
 * with tools/make_net_nvs_csv.py, never compiled in, never in git). The signing identity (kid,
 * source, seed) is separate: namespace "argonauts", security/keytool.py nvs <kid>.
 */
#pragma once

#include <stdbool.h>
#include "esp_err.h"

#define CFG_SSID_MAX 33
#define CFG_PASS_MAX 65
#define CFG_URI_MAX 96
#define CFG_CA_MAX 2048
#define CFG_NTP_MAX 64

typedef struct {
    char wifi_ssid[CFG_SSID_MAX];
    char wifi_pass[CFG_PASS_MAX];
    char mqtt_uri[CFG_URI_MAX];  /* mqtts://<laptop IP>:8883 */
    char mqtt_pass[CFG_PASS_MAX]; /* NATS_PASS_ESP32_0x of the laptop's infra/.env */
    char ca_pem[CFG_CA_MAX];     /* infra/nats/certs/ca.pem (public) */
    char ntp[CFG_NTP_MAX];       /* SNTP server; default pool.ntp.org (the laptop at the venue) */
    double cop_nominal;          /* chiller_1.COP_nominal for COP_used (node 2), default 0.7 */
} app_config;

/* ESP_ERR_NVS_NOT_FOUND if a required key is missing (wifi_ssid, wifi_pass, mqtt_uri, mqtt_pass,
 * ca_pem). Never logs a secret. */
esp_err_t app_config_load(app_config *c);
