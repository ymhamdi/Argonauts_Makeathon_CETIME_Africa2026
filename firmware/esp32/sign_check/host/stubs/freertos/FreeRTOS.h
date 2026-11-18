/* host stub of ESP-IDF freertos/FreeRTOS.h for sign_check (searched before ../../sign_packet/host_test/stubs) */
#pragma once
#include <stdint.h>
typedef uint32_t TickType_t;
#define portMAX_DELAY 0xffffffffu
#define pdMS_TO_TICKS(ms) ((TickType_t)(ms))
