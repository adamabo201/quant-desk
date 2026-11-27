#!/usr/bin/env python3
"""Print production's zone as terraform derives it, so the deploy reads it from terraform/ instead of a copy (#2581).

terraform/prod_vm.tf: `prod_zone` when set, else `<prod_region>-a`; each value from terraform/production.tfvars when
it sets one, else the variable's default (prod_vm.tf, variables.tf). ops/tests/test_prod_zone.py pins that rule to
prod_vm.tf, so a change to how terraform picks the zone fails the ops suite until this follows it.

    python3 ops/gcp/prod_zone.py          # europe-west4-a
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def tfvar(text: str, name: str) -> str | None:
    """`name = "value"` at the start of a line of a .tfvars file."""
    m = re.search(rf'(?m)^{name}\s*=\s*"([^"]*)"', text)
    return m.group(1) if m else None


def default(text: str, name: str) -> str | None:
    """The string default of `variable "<name>"` in a .tf file."""
    block = re.search(rf'(?ms)^variable "{name}" \{{(.*?)^\}}', text)
    m = block and re.search(r'(?m)^\s*default\s*=\s*"([^"]*)"', block.group(1))
    return m.group(1) if m else None


def prod_zone(root: Path = ROOT) -> str:
    tf = root / "terraform"
    tfvars = (tf / "production.tfvars").read_text(encoding="utf-8")
    sources = [(tf / name).read_text(encoding="utf-8") for name in ("prod_vm.tf", "variables.tf")]

    def value(name: str) -> str | None:
        for found in (tfvar(tfvars, name), *(default(s, name) for s in sources)):
            if found is not None:
                return found
        return None

    zone, region = value("prod_zone"), value("prod_region")
    if zone:
        return zone
    if not region:
        raise SystemExit("prod_zone.py: no prod_region in terraform/ (variables.tf or production.tfvars)")
    return f"{region}-a"


if __name__ == "__main__":
    print(prod_zone())
