# Next steps, 29 Nov 2026

This file checks Youssef's audit ("Features we could add before the TSYP Challenge", 27 Nov, main @ `8268c29`; on M's laptop as the untracked `docs/audit/AUDIT.pdf`, there is no `AUDIT_2026-11-27.pdf`) against the repo and against Mayssam's laptop, and turns it into one plan for the three deadlines. Nothing was changed except this file. All the checks were run on 29 Nov. "Local" means Mayssam's laptop only, which is not in git.

People are named by git author: **M** Mayssam Hergli · **Y** Youssef El Mhamdi · **O** Ons Sassi · **H** Mohamed Amin Haffouz. Effort is in person-days (pd).

---

## 0. In one screen

- **Main hasn't moved since the audit.** It is still `8268c29` (19 Nov). No branch has a commit after 19 Nov, and no PR is open. So every "Problem" in the 45 cards is still true *in git*.
- **The audit missed one big thing because it lives only on M's laptop:** the STM32 board code. It is a PlatformIO / STM32duino layer for a NUCLEO-F401RE. It built for node1, node1_pump_off and node2 on 19 Nov. With it come node 1's status LEDs, the node 2 Peltier relay, the leak input, and the `demo.py hil` + `demo.py scenario` (8-step) demo, which ran on real node 1 during the Makeathon (local logs, 19–20 Nov). None of it is committed. This changes L1-01, L2-03, L10-04 and questions 1 and 2.
- **Tests.** Main: **408 passed / 30 skipped / 0 failed** (Python) and 7 C suites with 0 failures, plus the 3 Python checks. The difference from the audit's 403 / 28 is explained in §1.3. `fuzz_setpoint.c` still doesn't build on Windows, and it has 2 bugs where the audit names 1.
- **Claims to fix before 1 Dec:** the −21 %, "signed at the board", "the ledger holds only the fingerprint" (settlements carry kWh in clear), the deck's slider, CBAM and unsourced factors, and the stale lines.

---

## 1. Real state

### 1.1 Branches (after `git fetch --all`, 29 Nov)

`origin/main` = `8268c29`, 19 Nov 19:57, merge of PR #10 (twin3d). 150 commits.

| Branch | Last commit | Author | Behind / ahead of main | Status |
|---|---|---|---|---|
| `ons2` | `937e0ec` 18 Nov | O | 25 / **8** | not merged: prototype rig, jury demo, outbox fix |
| `presentation` | `7d9669d` 19 Nov | Y (merges #12, #13) | 10 / **7** | not merged: deck + speech PDF |
| `mhamdi/prototype-slide` | `a4d70b1` 19 Nov | Y | 10 / 5 | merged into `presentation` |
| `mhamdi/edge-ai` | `11334b9` 17 Nov | Y | 75 / **2** | not merged: descaling alert, forecasters, H24 |
| `haffouz/edge-ai` | `95ae283` 16 Nov | H | 146 / **5** | not merged: contract v3, GRU, rig logger, demand spec (17.8k lines) |
| `youssef/firmware` | `7da6d4c` 18 Nov | Y | 49 / **3** | not merged: real-ESP32 README text only |
| `mhamdiyjarebfdash` | `5e3439c` 16 Nov | Y | 100 / 2 | not merged: dashboard PRODUCT.md |
| `ons`, `nouvelle-version` | 16 Nov | O | no merge base | early `argonauts_aas`, superseded by `aas/` |
| `mayssam/{trust-layer, multi-node, integration, dashboard, firmware-sil}`, `mhamdi/{readme, twin3d}`, `youssef/stack-fixes` | 13–18 Nov | M / Y | x / 0 | fully merged, can be deleted |
| local `mayssam/stm32-platform` | `b92fb5e` | – | 10 / 0 | **empty**: the work it is named for is uncommitted (below) |
| local `presentation` (checked out) | `775ec27` | – | 6 behind `origin/presentation` | stale, pull before editing the deck |
| local `main` | `e6747c0` | – | 149 behind | stale ref, harmless |

PRs: #1–#13 are all closed (#3 closed without merge). **No open PR.** There are no stashes and no unpushed commits.

### 1.2 At risk: exists only on M's laptop

| What | Where | Size / date | Why it matters |
|---|---|---|---|
| STM32 board code (PlatformIO, STM32duino, `ststm32@20.0.0`, NUCLEO-F401RE/F411RE/F446RE envs) | `firmware/stm32/pio/` (untracked) | 7 files, about 1.4k lines; `.bin` built 19 Nov 12:01 for node1 / node1_pump_off / node2 | the only board code anywhere (L2-03) |
| Status LEDs (red PA6 / yellow PB0 / green PA4) and the node 2 Peltier relay window (PA6) | `firmware/stm32/node/app/status_led.*`, `relay_window.*`, `test_platform_logic.c` (untracked) | 70 host checks pass | it's portable C, host-tested |
| Board config as built: leak on PA1, "chauffe" LED PA8, heater **not fitted**, BME280, LCD, MPU6050, node 1 wiring table | 19 modified files (`firmware/config/*`, `HARDWARE.md`, `sensors.c`, `node_app.c`, tests) | +905 / −63 lines, 18–19 Nov | describes the rig as built |
| `demo.py hil` (real node 1 on the ST-Link COM port) and `demo.py scenario` (8 steps: signed, MPC, Hedera, meter fraud +30 %, replay/forge, twin, leak, brain-out) | `scripts/demo.py`, `demolib.py`, `firmware/tests/sil/virtual_board.py`, dashboard journal | +282 lines in demo.py | most of L10-04, already built |
| Leak alarm sound | `sound/yalatif.mp3` | – | used by scenario step 7 |
| Run evidence of 19–20 Nov: 477 events, scenario steps 1/8 to 8/8, "site1 REAL node, HIL on COM3" (17×) | `gateway/data/demo/events.jsonl`, `vboard.log`, `gateway.log` (ignored) | 19 Nov 08:22 to 20 Nov 11:00 UTC | the only proof that the prototype ran (L1-01) |
| Local proof DB behind the anchors | `gateway/data/argonauts.db` (ignored) | 132 MB, last write 20 Nov | needed to re-verify past periods. Back it up offline, **never in git** |
| Device keys, NATS certs, `.env` | `security/keys/`, `infra/nats/`, `infra/.env` (ignored) | – | back them up offline, **never in git** |
| `argonauts-audit/` (measure_cusum.json), `argonauts-twin3d/` (renders) | **not on this laptop** (searched `C:\Users\USER`, depth 5) | – | they must be on the audit author's laptop (L5-01, L5-02) |

### 1.3 Tests (29 Nov)

| Suite | Audit (18/27 Nov) | Main `8268c29` | Local working tree (`presentation` `775ec27` + uncommitted) |
|---|---|---|---|
| security | 153 / 4 skip | 153 / 4 | 153 / 4 |
| gateway | 157 / 5 | 157 / 5 | 157 / 5 |
| dashboard | 33 / 2 | 33 / **9** | **35** / 8 |
| firmware (pytest) | 0 / 5 | **5 / 0** | 5 / 0 |
| infra | 7 / 8 | 7 / 8 | 7 / 8 |
| aas | 23 / 1 | 23 / 1 | 23 / 1 |
| scripts | 5 / 0 | 5 / 0 | 5 / 0 |
| edge_ai | 25 / 3 | 25 / 3 | 25 / 3 |
| **Total Python** | **403 / 28** | **408 / 30 / 0 failed** | **410 / 29 / 0 failed** |
| twin3d | 14 / 14 | **14 / 14** (27 min 45 s) | n/a (not on `presentation`) |
| C host tests (zig 0.17.1) | pass, fuzz fails | 7 suites, 0 failed (uart 72, window 41+6, control 97, stm32_app 56, esp32_app 56, board_config 25); check_window 600 / 0 mismatches; check_fake_stm32 OK | same, plus stm32_app **103**, board_config **35**, platform_logic **70** |
| `fuzz_setpoint.c` | doesn't build (`:33-34`) | doesn't build: **3 errors**, `:33` 64→32 bit, `:34` shift ≥ width, **and `:22-23` `-Wstring-concatenation`** | same |

The local tree adds 2 dashboard tests (local `state.py` changes) and has no twin3d, since its base predates PR #10. Why the counts differ from the audit: firmware's 5 tests now run, because a C compiler is present (+5 passed, −5 skipped). The dashboard has 7 more skips, because `test_layout.py` needs a dashboard on `:8080`; that is environment, not a regression. The live NATS end-to-end tests and `aas demo5` were **not** re-run.

---

## 2. The audit, checked

### 2.1 Section 1 "What we already have"

| Feature | Audit | Now | Agree? | Evidence (29 Nov) |
|---|---|---|---|---|
| Contract v4 | WORKS | WORKS | yes | siteconfig tests in security 153 / 4; main unchanged |
| Design rig (300 W heater, 4-layer tank) | STALE | STALE | yes | README:57; the local `board_config_node1.h:22` says `NODE1_HEATER_FITTED 0` |
| Prototype as built | CLAIMED | **PARTIAL (local)** | partly | local PlatformIO build and HIL scenario logs of 19–20 Nov (§1.2); nothing in git |
| Portable firmware C | WORKS | WORKS | yes | C suites above. fuzz: 3 errors, not 1 |
| Firmware on the stack as virtual boards | WORKS | WORKS | yes | `docs/runs/2026-11-18/vboard.log`; firmware pytest 5 / 0 |
| Ed25519 on a real ESP32 | CLAIMED | CLAIMED | yes | only `youssef/firmware` `3a70c75` (README text) |
| ESP32 node app on a board | PARTIAL | PARTIAL | yes, add | the local `nats-native.log` shows a TLS handshake abort from hotspot client `172.20.10.3` (19 Nov 12:44). The CN fix is missing (§3) |
| STM32 board code | MISSING | **PARTIAL (local, uncommitted)** | **no** | `firmware/stm32/pio/` and `.pio/build/*/firmware.bin` (19 Nov) |
| Signed envelope + gateway | WORKS | WORKS | yes | 153 + 157 pass. Live 4/4 not re-run |
| Merkle on Hedera | WORKS | WORKS, **idle** | yes, add | mirror: 5,653 messages, **last one 20 Nov 10:56 UTC**. README:19 still says "1,913 roots" |
| Verifier UNTOUCHED / TAMPERED | WORKS | WORKS | yes | `terminal.txt:73` |
| Outbox | WORKS | WORKS | yes | the overflow fix is only on `ons2` `4042e69` |
| Settlement privacy | PARTIAL | PARTIAL | yes | mirror seq 5648: `sent_kwh 0.002152, received_kwh 0.002212, lambda null` in clear |
| ESP32 key protection | MISSING | MISSING | yes | – |
| MPC planner | WORKS | WORKS | yes | edge_ai 25 / 3 |
| −21 % | WORKS in sim, misread | same | yes | `summary.md:11-12`: heater 5184→3999 Wh (−22.9 %), Peltier 288→291, emulated cold 3212→2491; flat tariff gives the same result |
| STEG tariff | MISSING | MISSING | yes | `edge_ai/settings/` holds only placeholder / flat |
| Descaling alert | PARTIAL (branch) | same | yes | `mhamdi/edge-ai` 2 ahead / 75 behind |
| site3 twin + CUSUM | WORKS | WORKS | yes, add | its false-alarm study is not on M's laptop either |
| twin3d | WORKS | WORKS | yes | `twin3d/tests` |
| site3 on ESP32-S3 | STALE | STALE | yes | README:57 vs `firmware/README.md:28` |
| Settlement statuses | WORKS | WORKS | yes | `settlement.py:10-16` |
| Keeper / local_fallback / 59 °C clamp | WORKS | WORKS | yes, add | old "fixed schedule" text is still in `demo.py:583`, `docs/handoff.md:18`, `contract/site.example.json:500` (control.description) **and deck slide 6 `index.html:354`** |
| Dashboard | WORKS | WORKS | yes | 33 pass |
| AAS + OPC UA | WORKS | WORKS | yes | aas 23 / 1 (demo5 not re-run) |
| BaSyx push | CLAIMED | CLAIMED | yes | `docs/overview.md:72` |
| Impact figures (550 DT, 8.6→6.0 Wh) | CLAIMED | CLAIMED | yes | `index.html:473` cites a BMC doc that is on no branch |
| demo.py (8 commands) | WORKS | WORKS | yes | `terminal.txt` (not re-run) |
| demo.py jury | PARTIAL | PARTIAL | yes, add | ons2 only; a second, different demo (`hil` / `scenario`) exists locally |
| Deck | STALE for 7:00 | STALE | yes | `index.html:630` `TOTAL = 600` |

### 2.2 Cards L1-01 … L10-05

Every "Builds on" path and commit exists where the audit says, with these exceptions: `edge_ai/harness.py` is really at `edge_ai/edge_ai/harness.py` (L4-02); "handover 05" is `05_security_networks.md`; and `argonauts-audit/` and `argonauts-twin3d/` (L5-01, L5-02) are not in git and not on M's laptop. Because nothing reached main after 19 Nov, **no card's Problem has been fixed in git.** The cards that local work changes:

| Card | Problem still true? | What changes |
|---|---|---|
| L1-01 bench log | in git, yes | local logs of HIL scenario runs exist (19–20 Nov); committing a scrubbed excerpt plus a new 10 min log is ½ day, not a new bench session |
| L1-04 ons2 onto main | yes | **conflicts with the local work**: both edit `node_app.c` and `test_stm32_app.c`, and both implement a SAFE (ons2: mode code 3 in `control.c` plus a contract change; local: `force_off` in `node_app.c`). One SAFE must win |
| L2-01 | yes | fuzz has a second error at `:22-23` |
| L2-02 real ESP32 in the chain | yes | add the TLS CN fix (§3); local HIL already wires the real STM32 + ESP32 path |
| L2-03 STM32 board code | **mostly built locally** | effort drops from 5 pd to about 2 pd: commit it, bring up node 2, log. Its question is answered locally: NUCLEO-F401RE, STM32duino on PlatformIO |
| L4-03 | yes | the "health.py deleted in the working tree" question is not about M's laptop |
| L4-05 | yes | the two 6 h runs had to start by 29 Nov, so **it can't make 1 Dec** |
| L10-01 QR | yes | the topic has been idle since 20 Nov: the stack must run during the pitch for roots to arrive |
| L10-02 stale lines | yes | add `index.html:354`, the contract's control.description, README:19 (403 tests, 1,913 roots), README:279 (138 commits, now 150) |
| L10-04 demo.py pitch | **mostly built locally** | `demo.py scenario` already runs a fixed 8-step timeline with cues |

### 2.3 Ownership: git authorship (vs README:267-277)

| Area | Lines on main (git blame) | Commits, all branches | README says |
|---|---|---|---|
| dashboard | M 4,232 · Y 158 | M 12 · Y 2 · O 1 | Youssef Atig (**0 commits anywhere**) |
| planner / edge_ai | Y 2,051 · H 228 · M 81 | Y 8 · H 7 (mostly `haffouz/edge-ai`) · O 1 · M 1 | Haffouz |
| firmware | Y 3,955 · M 1,958 (+ local platform layer by M) | Y 17 · M 13 · O 1 | Haffouz + Y (hardware) |
| security | M 5,035 · Y 60 | M 35 · O 2 · Y 2 | M |
| gateway | M 4,984 · Y 68 | M 39 · O 4 · Y 1 | M |
| aas | M 1,618 (integration) · Y 7; original `argonauts_aas` by O on `ons` | M 4 · Y 1 | (README:279: O's code) |
| twin3d | Y 2,530 | Y 9 | – |
| demo scripts, infra, contract | M 2,171 / 648 / – | M 14 · O 2 / M 12 / M 12 · O 1 | – |
| deck | – | Y 3 · O 2 | – |

Main has 150 commits: M 98, Y 50 (9 of them merges, as "Youssef Mhamdi", same e-mail), H 2, O 0.

---

## 3. Not covered by the audit

| Item | Found | State |
|---|---|---|
| NATS TLS `common_name = "nats"` in `firmware/esp32/node/main/main.c` | **on no branch and not local.** `main.c:178-185` sets only the CA, so the ESP32 checks the URI host against the cert SAN, and every new venue IP means `scripts/venue_wifi.py` must regenerate the cert. The SAN already contains `DNS:nats` (`infra/gen-certs.sh:20`) | to do: one line, `.broker.verification.common_name = "nats"`, then rebuild and reflash. It removes the cert regeneration at the venue. The broker IP in the board's NVS (`make_net_nvs_csv.py --broker`) still has to follow the laptop. M or Y, ¼ pd |
| STM32 platform / board code | local only (§1.2); local branch `mayssam/stm32-platform` is empty | commit and push now |
| Status LEDs PA6 / PB0 / PA4 | local only (`status_led.c`, 70 checks with relay_window) | commit |
| Leak sensor | ons2 (sim + jury act, SAFE code 3, contract change) **and** local (PA1 input, `force_off`, scenario step 7): two implementations | pick one (Q1) |
| Demonstrator config (thermos, no heater, Peltier on relay) | ons2 `e0a97ea` (contract + sim profile) and local board configs (heater not fitted, Peltier relay PA6, 10 s window) | probes: local node 1 has 7 positions (6 DS18B20 + BME280), node 2 has 4 (3 + BME280). **"5 probes" appears nowhere**: confirm on the bench |
| Régie | **not found** on any branch or locally | unknown: say what it is meant to be |
| Scenario mode | local only (`demo.py scenario`) | commit |
| TTL 20 s | **not found** as a demo setting. ons2 uses `--ttl-s 30` (`demo_jury.py:41`); `ttl_s 20` appears only in a frame test (`check_fake_stm32.py:144`) | decide 20 or 30 |
| Fraud switch | local scenario step 4 is software (`control.json` overclaim +30 %). **No physical switch** in the PlatformIO code | if a hardware switch is wanted, it is new work |
| `docs/DEMO_RUNBOOK.md` | `ons2` only | comes with L1-04 |
| `BENCH_BRINGUP.md`, `BOARD_BRINGUP.md` | **don't exist anywhere**, although the local `platformio.ini` points to `docs/BOARD_BRINGUP.md` | write them, or fold them into `firmware/HARDWARE.md` |
| Time sync (B6.5, "enough for now") | the local `gateway.log` has about 213k `clock_skew` rejects on 18–19 Nov across **all three** kids (simulated ones too); cause not established | test it during rehearsal, as the audit asks. Not proven to be the real board |
| Other stranded branch work | `haffouz/edge-ai` (GRU forecasters, rig logger, 48 h Part B results, on contract v3); `mhamdiyjarebfdash` (PRODUCT.md); `presentation` (the deck itself is not on main) | cite or archive; don't merge v3 code |

---

## 4. The five questions: facts and a recommendation each

| # | Facts that decide it | Recommendation |
|---|---|---|
| 1 Which rig? | Main, README and contract describe the design rig. The thing that ran (19–20 Nov, local logs) is the prototype: heater not fitted, LED shows the duty, Peltier on a relay, leak sensor. ons2 has a sim profile + jury demo + a **contract change** (new hash), and conflicts with the local board code (two SAFE implementations). Blocks L1-04, L5-02, L5-03 and every result's wording | **Recommendation:** present the prototype on stage (it exists and ran), and keep the design rig as the simulated reference for every number. 1 Dec report: describe both, labelled. Commit the local board code first. Merge only what the demo needs from ons2 (outbox fix, runbook), and decide SAFE in one place; no contract change before 5 Dec unless SAFE needs it |
| 2 What drove the prototype? | Makeathon was 17–19 Nov (handover 01:250). The local STM32duino code was written 18–19 Nov, built 19 Nov 12:01, and HIL scenario runs are logged from 19 Nov 08:22 UTC. Not in git | **Recommendation:** answer "our own STM32 firmware, the portable C compiled unchanged under PlatformIO". Push it today, and commit a scrubbed log excerpt as `docs/runs/2026-11-19/`. The rig can then travel to Hammamet |
| 3 Who owns what? | Git (§2.3): M owns trust layer, gateway, dashboard, demo, infra, contract, STM32 platform. Y owns portable firmware, ESP32, planner code, twin3d, README, deck slides. O owns AAS origin, ons2 prototype rig, deck base, energy/KPI. H owns the original edge_ai and forecasting. Youssef Atig has 0 commits | **Recommendation:** fix the README table to match git on 1 Dec (½ h, Y). Report editor: Y (wrote the README and its sources). Submitter by 19:00: M. The team confirms |
| 4 Change the ledger before 5 Dec? | Settlements carry kWh in clear (seq 5648), while the deck notes (`index.html:390`) say the chain holds "l'empreinte, pas les données". Hash-only = `settle.py`, `anchor.py`, `verify.py`, dashboard: about 1 pd, needs a salt (small kWh values can be brute-forced). A price (L6-02) adds a contract field: about 2 pd, plus an assumed price | **Recommendation:** yes to hash-only + salt (L3-01) by 3 Dec, with old messages still readable. No to price before 5 Dec. 1 Dec report: say plainly that settlement kWh are public today |
| 5 How to say the −21 %? | All of it is heater energy (5184→3999 Wh, −22.9 %). Purchased electricity for cold went **up** (288→291 Wh). A flat tariff gives the same −21 %. The deck slider applies 21 % to "électricité utilisée pour le froid": wrong. STEG run = 1 pd (3 min 38 s per run, `--tariff` exists); the gain may be small | **Recommendation:** "In a 24 h simulation, the MPC kept both tanks in band 100 % of the time with 23 % less heat input than a fixed plan. Purchased electricity was unchanged. The tariff is a placeholder." Spend the 1 pd on STEG (L4-01) and report whatever it gives. L4-04 (cold demand) after 1 Dec |

---

## 5. Plan

Order inside each deadline = the order to do it. ⛔ = blocks the rows that cite it. ⚠ = doesn't fit as stated.

### By 1 Dec 20:00: report (Sun 29 → Tue 1, about 2.5 days)

| # | Task | Card | Owner | pd | Depends | Done when |
|---|---|---|---|---|---|---|
| 1 ⛔ | Push the local-only work: STM32 `pio/` (without `.pio/`), status_led, relay_window, board configs, HIL/scenario, HARDWARE.md, onto `mayssam/stm32-platform`; add `.pio/` and `__pycache__/` to `.gitignore`; back up `argonauts.db` and keys offline | – | M | 0.5 | – | `git status` shows only ignored files; branch on origin; host tests pass on it |
| 2 ⛔ | Push `argonauts-audit/` results and the twin3d partial renders, from the laptop that has them | L5-01 | Y | 0.25 | – | `docs/runs/…/measure_cusum.json` on a branch |
| 3 | **−21 %** reworded everywhere (README:7, 19, 75, 260; deck slider `index.html:417-421`; report) using Q5's sentence | L4-02 + L9-01 | Y (README, harness), O (deck) | 0.5 | Q5 | `git grep "21 %"` shows only the sourced sentence; harness summary prints purchased electricity separately from heat input |
| 4 | **"Signed at the board"** → "signed by the node firmware; a real ESP32 passed 11/11 vectors" (README:7, 41, 95; deck :380, :464) until L2-02 lands | – | M | 0.1 | – | no sentence says a real board's packets reached the gateway |
| 5 | **Ledger wording**: "batch roots only; settlement kWh are public today, hash-only planned" (deck notes :390, README, report) | L3-01 (text) | M | 0.1 | Q4 | the report and the deck don't say "no data on the ledger" |
| 6 | **Deck numbers**: CBAM next to a dairy (:252, :440); commit the BMC doc behind 550 DT, 0.2907 DT/kWh, 0.468 kg/kWh, 8.6→6.0 Wh | L9-01 | Y (slide 17 author) + O | 0.5 | – | every deck number has a file in git |
| 7 | **Stale lines**: demo.py:583; handoff.md:18; deck :354; README:57 (site3), :150 (twin3d "draft"), :19 (counts → 408 / 30, 5,653 messages), :279 (150 commits), team table | L10-02 | Y (README), M (demo, handoff), O (deck) | 0.5 | Q3 | the audit's list plus §2.2's additions are clean. The contract's control.description waits for the next contract hash |
| 8 | Merge `youssef/firmware` (3 doc commits) and fix fuzz_setpoint (`:22-23` and `:33-34`) | L2-01 | Y | 0.5 | – | `build.sh` with zig prints ALL HOST TESTS PASS including fuzz |
| 9 | STEG tariff run, sourced | L4-01 | O (tariff source) + Y (run) | 1 | – | a dated result file cites the STEG tariff class and URL |
| 10 | Bench evidence: commit a scrubbed excerpt of the 19–20 Nov HIL logs, plus one new 10 min `pio device monitor` + `demo.py hil` log | L1-01 | M | 0.5 | 1 | `docs/runs/2026-11-19/` or `-30/` in git |
| 11 | Outbox overflow fix (cherry-pick `4042e69`) | L3-02 | M | 0.5 | – | gateway tests pass with it |
| 12 | MRV mapping (backup slide + report table) | L9-03 | O + M | 1 | 6 | one table: what an auditor checks → where it is in our chain |
| 13 ⚠ | Reference plant with stated assumptions | L9-02 | O | 2 | 6 | fits only if O starts 29 Nov **and** drops task 12 to M. Otherwise the report says "per kWh of heat only" |
| 14 ⚠ | Descaling merge | L4-03 | Y | 1.5 | – | Y's load is already about 2.4 pd. **The report cites the branch result instead** |
| ✗ | Verifiable saving on HashScan | L4-05 | – | – | – | **can't fit**: the two 6 h runs had to start by 29 Nov. Moved to 5 Dec |

Load: M about 2.3 pd, Y about 2.4 pd, O about 2.5–4.5 pd (**O is over**: move task 12 to M or H), H is free and should write report sections (AI, forecasting) and help O with the tariff. Report writing itself comes on top.

### By 5 Dec: pitch

| # | Task | Card | Owner | pd | Depends | Done when |
|---|---|---|---|---|---|---|
| 1 ⛔ | Decide SAFE in one place and merge what the demo needs from ons2 (runbook, sim profile), rebased on task 1.1 | L1-04 | M + O | 2 | Q1, 1.1 | one branch with both, full test run green, contract hash announced if it changed |
| 2 ⛔ | ESP32 TLS `common_name = "nats"`, rebuild, reflash | new | Y + M | 0.25 | – | the board connects on a hotspot without `venue_wifi.py` regenerating the cert |
| 3 | One real ESP32 in the live chain (real node 1 via `demo.py hil`) | L2-02 | Y + M | 1.5 | 2 | dated log: ≥10 min of esp32-01 packets verified, 0 unexpected rejects |
| 4 | Hash-only + salted settlements | L3-01 | M | 1 | Q4 | `verify.py` checks new and old settlements; mirror shows no kWh |
| 5 | Deck to 7:00 (`TOTAL = 420`) + run sheet, 4 clips, 3 logged rehearsals using `demo.py scenario` | L10-03 + L10-04 | all; operator M | 2 | 1, 3 | three rehearsal logs ≤ 7:00 in `docs/runs/` |
| 6 | Time-sync check on the hotspot | B6.5 | M | 0.25 | 3 | 0 `clock_skew` rejects in a 10 min run |
| 7 | QR to the topic (stack running during the pitch) | L10-01 | M | 0.1 | 5 | the QR opens HashScan and new roots arrive |
| 8 | Jury picks the falsified value | L10-05 | M | 1 | 5 | `demo.py tamper --value` |
| 9 | Verifiable saving: two 6 h runs, recomputed from anchored records | L4-05 | M + Y | 2 + runs | 1.3 | runs started by 2 Dec; result file with roots |
| 10 | twin3d 20 s clip (rig per Q1) | L5-02 | Y | 1 | Q1 | clip in the deck |
| 11 | Cold-demand scenario | L4-04 | H + O | 3 | 1.9 | result file; the gain is reported even if small |
| 12 | Incomplete status for a silent meter, only if netcut is shown | L6-01 | M | 1 | – | netcut no longer yields an 83 % ÉCART |

⚠ M carries about 9 pd here, against about 4 working days. If something slips, **cut 12, then 8, then 9.** Tasks 1–5 are the pitch.

### By 12 Dec: final

| # | Task | Card | Owner | pd | Depends | Done when |
|---|---|---|---|---|---|---|
| 1 | Node 2 on its own STM32 (code exists; bring-up and log) | L2-03 | M + Y | 2 | 5 Dec #1, #3 | both nodes physical in one logged run |
| 2 | Bill both factories sign | L3-05 | M | 4 | 5 Dec #4 | two signatures anchored per period |
| 3 | Carbon Footprint AAS submodel | L8-04 | O | 4 | 1 Dec #6, 5 Dec #4 | UAExpert still + test |
| 4 | Priced settlement and N-site load test | L6-02, L6-03 | M + O | 4 | 5 Dec #4 | price labelled as an assumption; a packets/s figure |
| 5 | OPC UA capture + `--secure` | L8-01, L8-02 | O | 1 | – | screenshot in `docs/runs/` |
| 6 | Descaling alert merged | L4-03 | Y | 1.5 | – | on main, tests green |
| 7 | Key protection on a **spare** ESP32 | L3-04 | M + Y | 2 | 5 Dec #3 | flash encryption on, read_flash shows ciphertext |
| ⚠ | Real heater in the thermos | L1-03 | Y + H | 3 | parts | only if a heater inside the KSD301's rating is in hand by 5 Dec |
| ✗ | Distilled policy (L2-05), GNN (L4-06), A/B OTA, ADMM (L6-04), twin3d live (L5-04), ESP32-S3 site3 (L5-05) | – | – | – | – | **Won't**, as the audit recommends |
