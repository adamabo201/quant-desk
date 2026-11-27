# btc-shock-alt-lag

FAIL-costs: untradable: every rule's mean gross per trade is below 56 bp ({"hold_minutes": 15, "k": 3.0} -0.36 bp, {"hold_minutes": 60, "k": 3.0} 2.08 bp, {"hold_minutes": 15, "k": 4.0} 2.37 bp, {"hold_minutes": 60, "k": 4.0} 6.7 bp); the holdout is never read (net per event -27.35 bp, event t -10.335, date t -9.575 vs > 0 and >= 2.0; lag minus control 0.23 bp, t 0.146 vs > 0 and >= 2.0; events 2517 vs >= 300; sleeve over the T-bill -145.3% vs >= 3%; dev DSR 0.00 vs >= 0.9)

| rule | events | coin-trades | gross/trade bp | net/event bp | event t | date t | lag-control bp | t | sleeve/yr | Sharpe |
|---|---|---|---|---|---|---|---|---|---|---|
| {"hold_minutes": 15, "k": 3.0} | 6734 | 31363 | -0.36 | -28.75 | -27.297 | -24.455 | 0.01 | 0.014 | -397.4% | -10.835183 |
| {"hold_minutes": 60, "k": 3.0} | 4209 | 19777 | 2.08 | -28.05 | -13.665 | -13.2 | -1.03 | -0.808 | -242.3% | -5.831976 |
| {"hold_minutes": 15, "k": 4.0} | 3486 | 19578 | 2.37 | -26.52 | -16.41 | -15.096 | 0.81 | 0.987 | -189.8% | -6.710545 |
| {"hold_minutes": 60, "k": 4.0} | 2517 | 14247 | 6.7 | -27.35 | -10.335 | -9.575 | 0.23 | 0.146 | -141.3% | -4.277862 |
