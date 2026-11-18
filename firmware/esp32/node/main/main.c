/*
 * ARGONAUTS node ESP32 (esp32-01 = site1 / esp32-02 = site2, chosen by the kid in NVS).
 *
 *   STM32 --UART2 115200 (GPIO16 RX, GPIO17 TX)--> uart_task: uart_proto decoder -> 5 s window
 *   window_task (every 5 s, on the SNTP clock): publish gate -> window.c values per machine
 *                 -> sign_packet() -> argonauts/<site>/<machine>/telemetry (QoS 1)
 *                 + heartbeat {"mode": ...} (QoS 0)
 *   MQTT argonauts/<site>/<actuator>/setpoint (keeper) -> node_logic.c validation
 *                 -> setpoint frame 0x20 to the STM32; its ack is logged
 *
 * Rules (docs/uart.md section 4.2, firmware/README.md): nothing is published before SNTP or
 * when no valid STM32 frame arrived for 3 s (the gateway then shows the node offline); the
 * ESP32 never interprets plans, the STM32 clips and keeps its interlocks. No offline buffer:
 * a window that cannot be published is dropped (seq numbers then simply jump; never re-signed).
 * All the logic is in the portable, host-tested files (uart_proto.c, window.c, node_logic.c).
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>

#include "app_config.h"
#include "argonauts_sign.h"
#include "driver/uart.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_netif_sntp.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "mqtt_client.h"
#include "node_logic.h"
#include "nvs_flash.h"
#include "uart_proto.h"
#include "window.h"

static const char *TAG = "node";

#define STM32_UART UART_NUM_2
#define STM32_TX_PIN 17 /* docs/uart.md section 1 */
#define STM32_RX_PIN 16
#define WINDOW_MS 5000

static app_config s_cfg;
static const node_info *s_node;
static esp_mqtt_client_handle_t s_mqtt;
static volatile bool s_mqtt_up;
static SemaphoreHandle_t s_lock; /* window, link state, decoder counters */
static win_node1 s_w1;
static win_node2 s_w2;
static link_state s_link;
static up_decoder s_dec;
static uint8_t s_tx_seq; /* ESP32 -> STM32 frame counter */
static EventGroupHandle_t s_net;
#define NET_UP BIT0

static uint32_t mono_ms(void) { return (uint32_t)(esp_timer_get_time() / 1000); }

static int64_t unix_ms(void)
{
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

/* ------------------------------------------------------------------ WiFi */
static void wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    (void)data;
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_net, NET_UP);
        ESP_LOGW(TAG, "WiFi lost, reconnecting");
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_net, NET_UP);
        ESP_LOGI(TAG, "WiFi up");
    }
}

static void wifi_start(void)
{
    s_net = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event, NULL, NULL));
    wifi_config_t wc = {0};
    strncpy((char *)wc.sta.ssid, s_cfg.wifi_ssid, sizeof wc.sta.ssid - 1);
    strncpy((char *)wc.sta.password, s_cfg.wifi_pass, sizeof wc.sta.password - 1);
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wc));
    ESP_ERROR_CHECK(esp_wifi_start());
}

/* ------------------------------------------------------------------ SNTP */
static void sntp_start_and_wait(void)
{
    esp_sntp_config_t sc = ESP_NETIF_SNTP_DEFAULT_CONFIG(s_cfg.ntp);
    esp_netif_sntp_init(&sc);
    while (unix_ms() / 1000 < MIN_VALID_UNIX_S) { /* never publish before a real clock */
        if (esp_netif_sntp_sync_wait(pdMS_TO_TICKS(10000)) != ESP_OK)
            ESP_LOGW(TAG, "waiting for SNTP (%s)...", s_cfg.ntp);
    }
    ESP_LOGI(TAG, "clock synced: %" PRId64 " ms", unix_ms());
}

/* ------------------------------------------------------------------ setpoints (MQTT -> STM32) */
static void on_setpoint(const char *topic, int topic_len, const char *data, int data_len)
{
    /* topic: argonauts/<site>/<machine>/setpoint */
    char t[96], machine[40] = {0};
    int n = topic_len < (int)sizeof t - 1 ? topic_len : (int)sizeof t - 1;
    memcpy(t, topic, (size_t)n);
    t[n] = 0;
    char *p1 = strchr(t, '/'), *p2 = p1 ? strchr(p1 + 1, '/') : NULL, *p3 = p2 ? strchr(p2 + 1, '/') : NULL;
    if (!p3 || strcmp(p3 + 1, "setpoint") != 0) return;
    size_t mlen = (size_t)(p3 - p2 - 1);
    if (mlen >= sizeof machine) return;
    memcpy(machine, p2 + 1, mlen);

    up_setpoint sp;
    sp_result r = setpoint_from_json(s_node, machine, data, (size_t)data_len, unix_ms(), &sp);
    if (r != SP_OK) {
        ESP_LOGW(TAG, "setpoint on %s refused: %s", machine, sp_result_name(r));
        return;
    }
    uint8_t payload[UP_LEN_SETPOINT], frame[UP_MAX_FRAME];
    xSemaphoreTake(s_lock, portMAX_DELAY);
    size_t len = up_frame_build(UP_TYPE_SETPOINT, s_tx_seq++, payload, (uint8_t)up_pack_setpoint(&sp, payload),
                                frame, sizeof frame);
    xSemaphoreGive(s_lock);
    uart_write_bytes(STM32_UART, frame, len);
    ESP_LOGI(TAG, "setpoint %s = %.4f (id %u) -> STM32", machine, sp.value / UP_SCALE_RATIO, sp.setpoint_id);
}

static void mqtt_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    (void)base;
    esp_mqtt_event_handle_t e = data;
    switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED: {
        s_mqtt_up = true;
        for (uint8_t i = 0; i < s_node->n_machines; i++) {
            if (!node_is_actuator(s_node, s_node->machines[i])) continue;
            char topic[96];
            if (topic_for(s_node->site, s_node->machines[i], "setpoint", topic, sizeof topic))
                esp_mqtt_client_subscribe(s_mqtt, topic, 0);
        }
        ESP_LOGI(TAG, "MQTT connected, setpoints subscribed");
        break;
    }
    case MQTT_EVENT_DISCONNECTED:
        s_mqtt_up = false;
        ESP_LOGW(TAG, "MQTT disconnected");
        break;
    case MQTT_EVENT_DATA:
        if (e->current_data_offset == 0 && e->data_len == e->total_data_len) /* setpoints are small */
            on_setpoint(e->topic, e->topic_len, e->data, e->data_len);
        break;
    default:
        break;
    }
}

static void mqtt_start(void)
{
    esp_mqtt_client_config_t mc = {
        .broker.address.uri = s_cfg.mqtt_uri,
        .broker.verification.certificate = s_cfg.ca_pem,
        .credentials.username = argonauts_sign_kid(),
        .credentials.client_id = argonauts_sign_kid(),
        .credentials.authentication.password = s_cfg.mqtt_pass,
        .session.keepalive = 30,
    };
    s_mqtt = esp_mqtt_client_init(&mc);
    esp_mqtt_client_register_event(s_mqtt, ESP_EVENT_ANY_ID, mqtt_event, NULL);
    esp_mqtt_client_start(s_mqtt);
}

/* ------------------------------------------------------------------ UART (STM32 -> ESP32) */
static void uart_start(void)
{
    uart_config_t uc = {
        .baud_rate = 115200,
        .data_bits = UART_DATA_8_BITS,
        .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1,
        .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT,
    };
    ESP_ERROR_CHECK(uart_driver_install(STM32_UART, 2048, 512, 0, NULL, 0));
    ESP_ERROR_CHECK(uart_param_config(STM32_UART, &uc));
    ESP_ERROR_CHECK(uart_set_pin(STM32_UART, STM32_TX_PIN, STM32_RX_PIN, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
}

static void uart_task(void *arg)
{
    (void)arg;
    uint8_t buf[128];
    up_frame f;
    for (;;) {
        int n = uart_read_bytes(STM32_UART, buf, sizeof buf, pdMS_TO_TICKS(100));
        if (n <= 0) continue;
        xSemaphoreTake(s_lock, portMAX_DELAY);
        for (int i = 0; i < n; i++) up_decoder_push(&s_dec, buf[i]);
        while (up_decoder_pop(&s_dec, &f)) {
            if (f.type == s_node->telemetry_type) {
                bool ok = false;
                if (f.type == UP_TYPE_TLM_NODE1) {
                    up_tlm_node1 t;
                    if ((ok = up_unpack_node1(f.payload, f.len, &t))) win_node1_add(&s_w1, &t);
                } else {
                    up_tlm_node2 t;
                    if ((ok = up_unpack_node2(f.payload, f.len, &t))) win_node2_add(&s_w2, &t);
                }
                if (ok) link_on_frame(&s_link, mono_ms());
            } else if (f.type == UP_TYPE_ACK) {
                up_ack a;
                if (up_unpack_ack(f.payload, f.len, &a))
                    ESP_LOGI(TAG, "ack setpoint %u: status %u, applied %.4f", a.setpoint_id, a.status,
                             a.applied / UP_SCALE_RATIO);
            }
        }
        xSemaphoreGive(s_lock);
    }
}

/* ------------------------------------------------------------------ 5 s window -> signed packets */
static void publish_window(const win_machine *m, size_t n, const char *hb, int64_t ts_ms)
{
    static char env[ARGONAUTS_ENVELOPE_MAX];
    char topic[96];
    /* heartbeats (the mode) FIRST: the gateway must know the node is in local_fallback before it
     * compares this window's duty with the twin (one connection keeps the order) */
    for (uint8_t i = 0; i < s_node->n_machines; i++) { /* heartbeat of every machine of the node */
        const char *machine = s_node->machines[i];
        if (sign_packet(machine, ts_ms, hb, env, sizeof env, NULL) == ESP_OK &&
            topic_for(s_node->site, machine, "heartbeat", topic, sizeof topic))
            esp_mqtt_client_publish(s_mqtt, topic, env, 0, 0, 0);
    }
    for (size_t i = 0; i < n; i++) {
        if (sign_packet(m[i].machine, ts_ms, m[i].json, env, sizeof env, NULL) == ESP_OK &&
            topic_for(s_node->site, m[i].machine, "telemetry", topic, sizeof topic))
            esp_mqtt_client_publish(s_mqtt, topic, env, 0, 1, 0);
    }
}

static void window_task(void *arg)
{
    (void)arg;
    const win_chiller_params chiller = {s_cfg.cop_nominal, 1.0, 4186.0}; /* meter_in_2 rho, c_p */
    static win_machine m[WIN_MAX_MACHINES];
    uint32_t last_counters = mono_ms();
    for (;;) {
        int64_t now = unix_ms(); /* sleep to the next 5 s boundary of the wall clock */
        vTaskDelay(pdMS_TO_TICKS(WINDOW_MS - (uint32_t)(now % WINDOW_MS)));
        int64_t ts = unix_ms();
        size_t n = 0, dropped = 0;
        char hb[48] = "";
        xSemaphoreTake(s_lock, portMAX_DELAY);
        uint16_t frames = s_node->telemetry_type == UP_TYPE_TLM_NODE1 ? s_w1.frames : s_w2.frames;
        uint8_t mode = s_node->telemetry_type == UP_TYPE_TLM_NODE1 ? s_w1.mode : s_w2.mode;
        pub_gate g = publish_gate(&s_link, mono_ms(), ts / 1000, frames);
        if (g == PUB_OK) {
            n = s_node->telemetry_type == UP_TYPE_TLM_NODE1 ? win_node1_render(&s_w1, m, &dropped)
                                                            : win_node2_render(&s_w2, &chiller, m, &dropped);
            win_heartbeat_json(frames, mode, hb, sizeof hb);
        }
        win_node1_reset(&s_w1);
        win_node2_reset(&s_w2);
        up_counters c = s_dec.c;
        xSemaphoreGive(s_lock);
        if (dropped) ESP_LOGE(TAG, "%u machine(s) did not fit WIN_JSON_MAX: not published", (unsigned)dropped);
        if (g == PUB_OK && s_mqtt_up) publish_window(m, n, hb, ts);
        else if (g != PUB_OK) ESP_LOGW(TAG, "window not published: %s", g == PUB_LINK_DOWN ? "no STM32 frame for 3 s"
                                                                        : g == PUB_NO_CLOCK ? "no SNTP" : "no frame");
        if (mono_ms() - last_counters >= 60000) {
            last_counters = mono_ms();
            ESP_LOGI(TAG, "uart: %" PRIu32 " ok, %" PRIu32 " bad CRC, %" PRIu32 " v3 rejected, %" PRIu32 " seq gaps",
                     c.frames_ok, c.bad_crc, c.v3_rejected, c.seq_gaps);
        }
    }
}

/* ------------------------------------------------------------------ main */
void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_LOGE(TAG, "NVS partition unusable (%s): re-provision it, refusing to erase the key", esp_err_to_name(err));
        return;
    }
    ESP_ERROR_CHECK(err);
    if (argonauts_sign_init() != ESP_OK) return; /* kid, source, key: security/keytool.py nvs <kid> */
    s_node = node_by_kid(argonauts_sign_kid());
    if (!s_node || strcmp(argonauts_sign_source(), "measured") != 0) {
        ESP_LOGE(TAG, "kid %s / source %s is not a real node (esp32-01 / esp32-02, measured): stopping",
                 argonauts_sign_kid(), argonauts_sign_source());
        return;
    }
    if (app_config_load(&s_cfg) != ESP_OK) return;
    ESP_LOGI(TAG, "%s on %s", argonauts_sign_kid(), s_node->site);

    s_lock = xSemaphoreCreateMutex();
    up_decoder_init(&s_dec);
    win_node1_reset(&s_w1);
    win_node2_reset(&s_w2);
    uart_start(); /* frames are collected (and the link tracked) even before the network is up */
    xTaskCreate(uart_task, "uart", 4096, NULL, 6, NULL);

    wifi_start();
    xEventGroupWaitBits(s_net, NET_UP, pdFALSE, pdTRUE, portMAX_DELAY);
    sntp_start_and_wait();
    mqtt_start();
    xTaskCreate(window_task, "window", 8192, NULL, 5, NULL);
}
