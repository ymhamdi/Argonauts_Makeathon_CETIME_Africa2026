# Demand pattern: heat and cold demand (for the simulators)

The same pattern drives three things:
- pump_2's schedule on the rig (it emulates the cold load);
- the edge-AI twin (`edge_ai/edge_ai/data/demand_pattern.py`);
- Ons's simulator.

This page has everything needed to reproduce it **exactly**, in any language, without
reading the Python. The reference values in §5 tell you when you've got it right.

> Stack note (16 Nov): in `security/tools/rig_model.py` pump_2 has no thermal effect, so in
> Mayssam's simulator this pattern changes nothing physically. It matters wherever a cold
> load is modelled: the edge-AI twin, and Ons's simulator if it models one.

## 1. Time

- `t`: seconds since **midnight of day 0** (simulation clock, t ≥ 0). To use Unix time,
  pick a midnight `t_midnight` and set `t = unix − t_midnight`.
- `day = floor(t / 86400)`
- `h = (t − 86400·day) / 3600`: hour of the day, 0 ≤ h < 24.

## 2. Formula (per channel: heat, cold)

```
u0 = U(seed, ch, day, 0)        u1 = U(seed, ch, day, 1)        u2 = U(seed, ch, day, 2)

start = start_h     + jitter_start_h  · (2·u0 − 1)      # jitter on
amp   = amplitude_w · (1 + jitter_amp_frac · (2·u1 − 1))
dur   = duration_h  + jitter_dur_h    · (2·u2 − 1)
                                                         # jitter off: start = start_h, amp = amplitude_w, dur = duration_h
x    = clip( min(h − start, start + dur − h) / ramp_h , 0, 1 )
if x == 0:  P = 0                                        # outside the window: exactly zero, no noise
w    = x² · (3 − 2x)                                     # smoothstep ramp up / plateau / ramp down
slow = 1 + slow_amp · sin(2π · t / (slow_period_d · 86400) + slow_phase)
k    = floor(t / noise_step_s)
z    = sqrt(−2 · ln(1 − U(seed, ch, k, 3))) · cos(2π · U(seed, ch, k, 4))    # N(0,1), Box–Muller
P    = max(0, w · (amp · slow + noise_sd_w · z))         # watts
```

Channel ids: **heat = 1, cold = 2**. The jitter is drawn once per day and channel and is
**uniform** in ±(range). The noise is held constant over each `noise_step_s`.

**pump_2 duty** (emulates the cold load): `duty = clip(P_cold / cold_w_at_full_duty, 0, 1)`.
In the twin, the cold load drawn is `duty · cold_w_at_full_duty`.

## 3. The random numbers `U(a, b, c, d)`

`U` is not a library RNG; it's a fixed integer hash. All arithmetic is on **unsigned
64-bit integers, wrapping mod 2⁶⁴**:

```
splitmix64(z):
    z = z + 0x9E3779B97F4A7C15
    z = (z XOR (z >> 30)) · 0xBF58476D1CE4E5B9
    z = (z XOR (z >> 27)) · 0x94D049BB133111EB
    return z XOR (z >> 31)

U(a, b, c, d):
    x = 0
    for v in (a, b, c, d):  x = splitmix64(x + v)
    return (x >> 11) / 2⁵³            # double in [0, 1)
```

In JavaScript, use `BigInt` and mask with `& 0xFFFFFFFFFFFFFFFFn` after every `+` and `·`.
In C, use `uint64_t`.

## 4. Parameters (defaults, `DemandConfig()`)

| Parameter | Heat (ch 1) | Cold (ch 2) |
|---|---|---|
| `amplitude_w` | 30 W | 40 W |
| `start_h` | 6.0 | 12.5 |
| `duration_h` (ramp up + plateau + ramp down) | 3.0 | 5.0 |
| `ramp_h` | 0.5 | 0.5 |
| `slow_amp` | 0.15 | 0.15 |
| `slow_period_d` | 7 | 7 |
| `slow_phase` (rad) | 0.0 | 1.0 |
| `noise_sd_w` | 2.0 W | 2.0 W |
| `jitter_start_h` | 0.75 (±45 min) | 0.75 |
| `jitter_amp_frac` | 0.20 (±20 %) | 0.20 |
| `jitter_dur_h` | 1.0 (±1 h) | 1.0 |

Shared settings: `jitter = true`, `noise_step_s = 60`, `cold_w_at_full_duty = 60 W`, `seed = 0`.

So heat peaks in the morning (around 07:30) and cold in the afternoon (around 15:00).
A window always stays inside its day (this is checked).

## 5. Reference values (seed 0, jitter on): check your implementation against these

| Quantity | Value |
|---|---|
| `splitmix64(0)` | `0xe220a8397b1dcdaf` |
| `U(0, 1, 0, 0)` | 0.8164140271575341 |
| `U(0, 2, 0, 0)` | 0.46591184786074635 |
| day 0 heat (start, amp, dur) | 6.474621040736301, 35.51503745181649, 2.0978466258664517 |
| day 0 cold (start, amp, dur) | 12.44886777179112, 34.81763047585489, 4.450768571352439 |
| day 1 cold (start, amp, dur) | 11.828093203170313, 36.7689064212399, 5.6398584588763665 |
| `P_heat(t = 7.5 h)` | 40.22740336231843 W |
| `P_cold(t = 13 h)` | 41.55344470935401 W (pump_2 duty 0.6925574118225668) |
| `P_cold(t = 15 h)` | 40.09067781765967 W (pump_2 duty 0.6681779636276611) |
| `P_cold(t = 3 h)`, `P_cold(t = 17.25 h)` | 0 |

`edge_ai/tests/test_config.py::test_demand_pattern_reference_values` pins the same numbers.
