/* host-test stub (single-threaded) */
#pragma once
typedef void *SemaphoreHandle_t;
#define xSemaphoreCreateMutex() ((SemaphoreHandle_t)1)
#define xSemaphoreTake(s, t) ((void)(s), (void)(t), 1)
#define xSemaphoreGive(s) ((void)(s), 1)
