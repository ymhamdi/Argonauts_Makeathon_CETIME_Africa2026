/*
 * probes.cpp - see probes.h.
 */
#include "probes.h"

#include <OneWire.h>
#include <string.h>

#include "pins.h"
#include "sensors.h"

#if ARGO_NODE == 1
#include "board_config_node1.h"
#define TABLE NODE1_DS18B20
#define COUNT NODE1_DS18B20_COUNT
#else
#include "board_config_node2.h"
#define TABLE NODE2_DS18B20
#define COUNT NODE2_DS18B20_COUNT
#endif

#define NBUS 1 /* one bus per node (board_config.h); BUS[] takes a second one if a node needs it */
static OneWire bus_a(arduino_pin(BOARD_ONEWIRE));
static OneWire *const BUS[NBUS] = {&bus_a};
static const char *const BUS_NAME[NBUS] = {"PA0 (A0)"};

static int8_t where[PROBES_MAX];      /* bus index of each position, -1 = not found / unassigned */
static bool bus_has_devices[NBUS];
static bool conversion_started;

static bool assigned(const uint8_t rom[8])
{
    for (int i = 0; i < 8; i++)
        if (rom[i]) return true;
    return false;
}

static void print_rom(Print &log, const uint8_t rom[8])
{
    for (int i = 0; i < 8; i++) {
        if (rom[i] < 16) log.print('0');
        log.print(rom[i], HEX);
        if (i < 7) log.print('-');
    }
}

int probes_count(void) { return COUNT; }
const char *probes_name(int i) { return (i >= 0 && i < COUNT) ? TABLE[i].position : "?"; }

int probes_index(const char *position)
{
    for (int i = 0; i < COUNT; i++)
        if (!strcmp(TABLE[i].position, position)) return i;
    return -1;
}

void probes_begin(Print &log)
{
    for (int i = 0; i < PROBES_MAX; i++) where[i] = -1;
    for (int b = 0; b < NBUS; b++) {
        OneWire &w = *BUS[b];
        uint8_t rom[8];
        int found = 0;
        w.reset_search();
        while (w.search(rom) && found < 16) {
            found++;
            log.print("1-Wire ");
            log.print(BUS_NAME[b]);
            log.print(": ");
            print_rom(log, rom);
            if (!ds_rom_valid(rom)) {
                log.println("  (not a valid DS18B20 ROM: ignored)");
                continue;
            }
            bus_has_devices[b] = true;
            int pos = -1;
            for (int i = 0; i < COUNT; i++)
                if (!memcmp(TABLE[i].rom, rom, 8)) pos = i;
            if (pos >= 0) {
                where[pos] = (int8_t)b;
                log.print("  -> ");
                log.println(TABLE[pos].position);
            } else {
                log.println("  -> not assigned: copy it into board_config_nodeN.h (firmware/HARDWARE.md \"DS18B20 positions\")");
            }
        }
        if (!found) {
            log.print("1-Wire ");
            log.print(BUS_NAME[b]);
            log.println(": no device");
        }
    }
    for (int i = 0; i < COUNT; i++) {
        if (where[i] >= 0) continue;
        log.print("probe ");
        log.print(TABLE[i].position);
        log.println(assigned(TABLE[i].rom) ? ": assigned ROM not found on the bus -> missing"
                                            : ": no ROM assigned -> missing");
    }
}

static double read_one(OneWire &w, const uint8_t rom[8])
{
    uint8_t sp[9];
    if (!w.reset()) return NAN; /* no presence pulse */
    w.select(rom);
    w.write(0xBE); /* read scratchpad */
    for (int i = 0; i < 9; i++) sp[i] = w.read();
    return ds_scratchpad_to_c(sp); /* NAN on a bad CRC, a bus held low, the 85.0 power-on value */
}

void probes_tick(double values[PROBES_MAX])
{
    for (int i = 0; i < PROBES_MAX; i++) values[i] = NAN;
    if (conversion_started) /* the conversion started one second ago */
        for (int i = 0; i < COUNT; i++)
            if (where[i] >= 0) values[i] = read_one(*BUS[where[i]], TABLE[i].rom);
    conversion_started = false;
    for (int b = 0; b < NBUS; b++) {
        if (!bus_has_devices[b] || !BUS[b]->reset()) continue;
        BUS[b]->skip();
        BUS[b]->write(0x44, 0); /* Convert T on every probe of the bus; VDD-powered (no strong pull-up) */
        conversion_started = true;
    }
}
