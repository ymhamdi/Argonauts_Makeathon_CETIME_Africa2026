/*
 * argonauts_sign - Ed25519 signed envelopes for the ARGONAUTS trust layer.
 *
 * Produces exactly the format in contract/README.md:
 *   {"v":1,"kid":"esp32-01","body":"<escaped JSON body>","sig":"<base64 Ed25519(body)>"}
 * body = {"device":"<kid>","machine":"<machine>","seq":<n>,"ts":<unix ms>,"values":<values_json>}
 *
 * The private seed and kid are read from NVS namespace "argonauts" (keys "seed", "kid"),
 * provisioned with security/keytool.py nvs <kid>.  The sequence counter is persisted in
 * the same namespace ("seq_resv") in blocks, so it never goes backwards after a reboot.
 */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Persist the seq reservation every ARGONAUTS_SEQ_BLOCK messages (flash wear vs. skipped
 * numbers after a reboot; skipping is harmless, going backwards is not). */
#ifndef ARGONAUTS_SEQ_BLOCK
#define ARGONAUTS_SEQ_BLOCK 100
#endif

#define ARGONAUTS_KID_MAX      32
#define ARGONAUTS_MACHINE_MAX  32
#define ARGONAUTS_BODY_MAX     1024
/* worst case: every body char escaped as \u00XX (6x) + base64 sig + overhead */
#define ARGONAUTS_ENVELOPE_MAX (ARGONAUTS_BODY_MAX * 2 + 256)

/* Call once after nvs_flash_init(). Loads kid + seed, derives the key pair, wipes the
 * seed from RAM, restores the seq counter. Returns ESP_ERR_NVS_NOT_FOUND if the device
 * has not been provisioned. */
esp_err_t argonauts_sign_init(void);

/* Build and sign one envelope.
 *   machine      machine id from site.json, e.g. "heater_1" ([a-z0-9_] only)
 *   ts_ms        Unix time in milliseconds (SNTP-synced)
 *   values_json  a JSON object, e.g. "{\"T_out\":54.2,\"P_el\":301.5}"; "{}" for heartbeats.
 *                Formatted however you like: the signature covers the exact bytes.
 *   out/out_len  output buffer (use ARGONAUTS_ENVELOPE_MAX)
 *   seq_out      optional, receives the sequence number used
 * Thread-safe. Never reuses a sequence number: if NVS cannot persist a new reservation
 * the call fails and nothing is signed. */
esp_err_t sign_packet(const char *machine, int64_t ts_ms, const char *values_json,
                      char *out, size_t out_len, uint64_t *seq_out);

/* The kid loaded from NVS (valid after argonauts_sign_init). */
const char *argonauts_sign_kid(void);

#ifdef __cplusplus
}
#endif
