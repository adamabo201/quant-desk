"""Strategy discovery (program 2026-10-07, workstream D, tracking #614).

- ``grammar``: typed expressions over the registered STRATEGIES, seeded enumeration, canonical ids and manifests.
- ``compose``: an expression becomes target weights (never a registered strategy).
- ``stats``: explicit-N deflation, power and MinBTL, Hansen's SPA, Holm and Benjamini-Hochberg, HLZ hurdles.

The first user is ``lab/research/studies/discovery_null.py`` (D1, #615), which calibrates the survivor rule on synthetic
zero-edge and planted-edge campaigns before any real campaign runs.
"""
