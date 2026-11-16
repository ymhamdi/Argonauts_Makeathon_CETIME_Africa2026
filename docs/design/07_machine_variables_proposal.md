# Argonauts — Machine Variables Proposal (for team review)

> Draft by Haffouz, to unblock while we wait on schema decision. Not final — react/edit freely.

## 1. Which schema should we keep?

We currently have **two separate, non-connected machine-description formats**:

| | `contract/site.json` (Mayssam's branch) | `integration_machines_etapes_1_a_7/` (Ons's branch) |
|---|---|---|
| Machines named | `heater_1`, `tank_hot_1`, `pump_1`, `chiller_1`, `tank_cold_1` | families: PUMP, BOILER, CHILLER, ENGINE... |
| Wired into | signing → gateway → Hedera anchoring → Neo4j (the real pipeline) | its own Flask UI + validator, nothing downstream yet |
| Status | marked "needs team review" | has its own smoke test, works standalone |

**Proposal: `site.json` wins**, because it's the one already connected to everything that actually runs (signer, gateway, Hedera, Neo4j). Ons's work isn't wasted — her **families → generic/specific attributes → compatibility rules** structure is good design and should be kept, just rewired to validate against `site.json`'s schema instead of its own separate one.

**Open ask to the team:** confirm this, or argue for the reverse, before more code gets built on either side.

## 2. The variable proposal — reasoning, not just a list

The question behind every variable below: **"what's the minimum set of numbers that fully describes what's physically happening inside this machine, such that a model reading only those numbers could predict what happens next?"** Not "everything measurable" — the minimal state, plus anything that directly feeds a health/maintenance signal. This is the actual target of criterion 5 (minimality) from the earlier variable-naming discussion.

### Heater (`heater_1`) — CHP stand-in

| Variable | Unit | Why |
|---|---|---|
| `P_heater` | W | Pure input→output device, no internal state of its own. Power draw is the only number that describes "what is this machine doing right now." |

### Hot tank (`tank_hot_1`)

| Variable | Unit | Why |
|---|---|---|
| `T_top` | °C | Hot water rises; this is the usable-heat zone |
| `T_mid` | °C | Needed to tell a real gradient apart from a flat/mixed tank |
| `T_bot` | °C | Cold inflow zone |

**Why three and not one average:** a tank stratifies (hot on top, cold at bottom). One average temperature hides exactly the thing that matters: how much *usable* hot energy is actually available right now vs. how much has mixed down and gone lukewarm. Three points is the minimum to distinguish a real gradient shape from a flat one.

| Parameter (not a live variable) | Unit | Why |
|---|---|---|
| `UA_loss` | W/K | Insulation quality; estimated online by RLS, starts from a datasheet/computed prior |
| `volume_m3` | m³ | Needed for the tank's energy-balance equation |

### Pump (`pump_1`)

| Variable | Unit | Why |
|---|---|---|
| `flow_rate` | L/min | The pump's actual job is moving fluid; this is that number directly — it sets how fast heat moves from heater to tank |
| `P_pump` | W | Not needed for the physics — it's a health signal. Rising power for the same flow = wear or blockage, feeds predictive maintenance |

### Chiller (`chiller_1`) — Peltier stand-in

| Variable | Unit | Why |
|---|---|---|
| `T_drive` | °C | The chiller's whole physics is one equation: `Q_cold = COP(T_drive) · Q_drive`. This is the input side of it |
| `Q_cold` | W | The output side of the same equation |

**Why just two:** those two numbers, plus the COP relationship between them, fully describe the chiller's behavior. Nothing else about its internals needs tracking.

| Parameter | Unit | Why |
|---|---|---|
| `COP_nominal` | ratio | Estimated online by RLS; starts from a datasheet prior; drift = degradation signal |
| `T_drive_min` | °C | Below this, the chiller can't run — needed for the compatibility/safety check |

### Cold tank (`tank_cold_1`)

| Variable | Unit | Why |
|---|---|---|
| `T_cold` | °C | **Only one**, unlike the hot tank — this tank is small and actively stirred by the Peltier setup, so there's no meaningful gradient. Adding `T_top`/`T_bot` here would violate minimality: measuring something that doesn't physically vary in a way that matters |

## 3. The pattern across all five

| Machine | # variables | What decided the count |
|---|---|---|
| Heater | 1 | no internal state — pure input→output |
| Hot tank | 3 | has a spatial gradient that matters |
| Pump | 2 | 1 for function (flow), 1 for health (power) |
| Chiller | 2 | input + output of its one governing equation |
| Cold tank | 1 | well-mixed, no gradient to capture |

**The rule:** a variable earns a place only if it's either (a) part of the minimal state needed to predict the machine's next moment, or (b) a direct health/maintenance signal. More sensors ≠ better — anything outside those two jobs just makes the schema harder to keep consistent across machines.

## 4. Still open — needs the team's input

- Does everyone agree `site.json` should be the canonical format? (§1)
- Do these variable choices match what's physically on the rig, or did we miss/overcount anything?
- Should units be added directly into `site.json`'s schema this week, before more machine entries get written?

## 5. What's NOT in this doc

The actual JSON structure (field names, nesting, `scope`/`estimated_by` tags) is a separate, later conversation — this doc is only about **which variables, and why**, so we agree on substance before arguing format.
