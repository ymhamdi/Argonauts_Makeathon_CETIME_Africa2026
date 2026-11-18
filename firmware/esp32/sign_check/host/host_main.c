/*
 * host_main.c - runs firmware/esp32/sign_check/main/sign_check.c (unchanged) on a PC: the
 * same program, the same argonauts_sign component and the same vectors as on the ESP32,
 * compiled by the host C compiler with libsodium instead of the ESP-IDF toolchain. It proves
 * the program and the component agree with the Python reference before a board is at hand;
 * the run on the chip (Xtensa build, its libsodium port) is still the one that counts.
 */
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <time.h>

#include "esp_timer.h"
#include "freertos/task.h"

void app_main(void);

int64_t esp_timer_get_time(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000 + ts.tv_nsec / 1000;
}

void vTaskDelay(TickType_t ticks)
{
    struct timespec ts = {(time_t)(ticks / 1000), (long)(ticks % 1000) * 1000000L};
    nanosleep(&ts, NULL);
}

int main(void)
{
    app_main();
    return 0;
}
