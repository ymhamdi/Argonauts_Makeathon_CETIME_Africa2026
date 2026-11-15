"""docs/variables.md must list exactly the variables of contract/site.example.json
machine_types: same names, order, units, kind (measured/estimated/status) and 5 s window
aggregation (mean/last/any/formula), one table per type."""
import re
from pathlib import Path

from argosec.siteconfig import CONTRACT_DIR, load_site, machine_index, resolve_type

DOC = (Path(__file__).resolve().parents[2] / "docs" / "variables.md").read_text(encoding="utf-8")
DEP = load_site(CONTRACT_DIR / "site.example.json")


def doc_tables() -> dict[tuple[str, str | None], list[tuple[str, str, str, str]]]:
    out: dict = {}
    for section in re.split(r"^## ", DOC, flags=re.M)[1:]:
        m = re.match(r"`(\w+)`(?: / `(\w+)`)?:", section)
        if not m:
            continue
        rows = re.findall(r"^\| `(\w+)` \| `([^`]+)` \| \**(measured|estimated|status)\** \| (mean|last|any|formula) \|",
                          section, re.M)
        out[(m.group(1), m.group(2))] = rows
    return out


def contract_tables():
    out = {}
    for t, spec in DEP["machine_types"].items():
        for v in sorted(spec.get("variants", {})) or [None]:
            r = resolve_type(DEP, t, v)
            out[(t, v)] = [(x["name"], x["unit"], x["kind"], x["agg"]) for x in r["variables"]]
    return out


def test_one_table_per_type_with_the_contract_variables():
    assert doc_tables() == contract_tables()


def test_every_machine_instance_is_listed():
    for mid in machine_index(DEP):
        assert f"`{mid}`" in DOC, mid


def test_shared_sensors_and_overrides_are_documented():
    """Instance-level sensor decisions (site.json) are spelled out in the doc too."""
    for mid, info in machine_index(DEP).items():
        for var, ref in info["shared"].items():
            assert f"`{mid}.{var}`" in DOC and f'"shared_sensor": {{"{var}": "{ref}"}}' in DOC, mid
        for var, spec in info["var_specs"].items():
            if spec.get("optional"):
                assert "optional" in DOC.lower() and (f"`{var}`" in DOC), (mid, var)
    assert "INA219/INA226" in DOC and "DS18B20" in DOC and "hard interlock" in DOC


def test_control_decisions_are_documented():
    """docs/uart.md section 7 decisions, as they appear in the contract."""
    c = DEP["control"]
    assert f"every **{c['setpoint_keepalive_s']} s**" in DOC and f"**{c['setpoint_timeout_s']} s**" in DOC
    assert f"every **{c['decision_period_s'] // 60} min**" in DOC
    for mid in ("heater_1", "pump_1", "chiller_1"):
        assert f"`duty_boot_safe` ratio = **{machine_index(DEP)[mid]['params']['duty_boot_safe']}**" in DOC, mid
    for mode in ("boot_safe", "remote", "local_fallback"):
        assert f"`{mode}`" in DOC
    q = machine_index(DEP)["chiller_1"]["var_specs"]["Q_drive"]["formula"]
    assert f"`{q}`" in DOC and "never rewritten" in DOC
