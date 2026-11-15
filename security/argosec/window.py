"""The ESP32's 5 s window, as a reference for the firmware (docs/uart.md section 4).

The STM32 sends one frame per second; at the end of each 5 s window the ESP32 turns
the samples of a machine into the one value per variable it signs, following the
variable's `agg` in site.json:

  mean     mean of the valid (non-null) samples: temperatures, powers, flows
  last     last valid sample: duty (the command in force at the end of the window)
  any      true if true at ANY sample: cutoff_tripped (a trip seen once is reported)
  formula  not sampled: computed by the ESP32 from the window values of its inputs,
           i.e. from the values it signs in the same window (Q_drive, COP_used,
           Q_cold on the chiller, from the pipe meter on the chiller's port)

A variable with no valid sample in the window is null. A variable the STM32 never
sends (no field: a shared sensor, a sensor not fitted) is left out.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .siteconfig import METER_NS, evaluate_formula


def aggregate(samples: Sequence[Mapping[str, Any]], var_specs: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """One machine's 1 Hz samples (oldest first) -> its window values, in the type's order."""
    out: dict[str, Any] = {}
    for name, spec in var_specs.items():
        agg = spec["agg"]
        if agg == "formula" or spec.get("shared") or not any(name in s for s in samples):
            continue
        valid = [s[name] for s in samples if s.get(name) is not None]
        if not valid:
            out[name] = None
        elif agg == "mean":
            out[name] = sum(valid) / len(valid)
        elif agg == "last":
            out[name] = valid[-1]
        elif agg == "any":
            out[name] = any(valid)
        else:
            raise ValueError(f"{name}: unknown agg {agg!r}")
    return out


def window_estimates(machine: str, index: Mapping[str, Mapping[str, Any]],
                     window: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The `agg: formula` variables of `machine`, computed from this window's values.

    `index` = siteconfig.machine_index(dep); `window` = machine id -> window values of
    every machine of the board (only the machine itself and its port meter are read).
    Formulas may use other formula variables of the machine (COP_used, Q_drive), so
    they are evaluated until nothing changes; any missing input gives null."""
    info = index[machine]
    names: dict[str, Any] = {**info["params"], **window.get(machine, {})}
    meter = info.get("meter")
    if meter:
        names.update({f"{METER_NS}.{k}": v for k, v in {**index[meter]["params"], **window.get(meter, {})}.items()})
    todo = {n: s["formula"] for n, s in info["var_specs"].items() if s["agg"] == "formula"}
    out: dict[str, Any] = {}
    for _ in range(len(todo)):
        for name, f in todo.items():
            out[name] = names[name] = evaluate_formula(f, names)
    return {n: out[n] for n in todo}
