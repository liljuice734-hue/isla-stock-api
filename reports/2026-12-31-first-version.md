# Isla Stock & Orders API: first version

31 December 2026. On this PC only. Not on GitHub or the website.

## Built

Products, stock movements, orders, roles, app keys, a sales report, documentation and a demo page.

## Checks

| Check | Result |
| --- | --- |
| Tests with SQLite | 41 passed |
| The same tests with a real PostgreSQL server | 41 passed |
| Demo page in Edge | 40 orders for the last 5: 5 accepted, 35 refused, 0 left. Same order sent 3 times: counted once |
| Phone width | Nothing too wide |

The tests found one mistake, now fixed: a refused status change crashed instead of explaining itself.

## Not tested

Real customers, very large data, and running for a long time. The limits are in the README.
