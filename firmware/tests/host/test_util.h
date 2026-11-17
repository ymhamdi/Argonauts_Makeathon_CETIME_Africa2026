/* Minimal test helpers for the host tests: no framework, plain C, exit code = failures. */
#pragma once
#include <stdio.h>
#include <string.h>

static int g_checks, g_failures;

#define CHECK(cond)                                                                                \
    do {                                                                                           \
        g_checks++;                                                                                \
        if (!(cond)) {                                                                             \
            g_failures++;                                                                          \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);                                \
        }                                                                                          \
    } while (0)

#define CHECK_EQ_INT(a, b)                                                                         \
    do {                                                                                           \
        long long _a = (long long)(a), _b = (long long)(b);                                       \
        g_checks++;                                                                                \
        if (_a != _b) {                                                                            \
            g_failures++;                                                                          \
            printf("FAIL %s:%d: %s == %s (%lld != %lld)\n", __FILE__, __LINE__, #a, #b, _a, _b); \
        }                                                                                          \
    } while (0)

#define CHECK_EQ_STR(a, b)                                                                         \
    do {                                                                                           \
        const char *_a = (a), *_b = (b);                                                          \
        g_checks++;                                                                                \
        if (strcmp(_a, _b) != 0) {                                                                 \
            g_failures++;                                                                          \
            printf("FAIL %s:%d: %s\n  got:      %s\n  expected: %s\n", __FILE__, __LINE__, #a, _a, _b); \
        }                                                                                          \
    } while (0)

static int test_summary(const char *name)
{
    printf("%s: %d checks, %d failed -> %s\n", name, g_checks, g_failures, g_failures ? "FAIL" : "PASS");
    return g_failures ? 1 : 0;
}
