#!/usr/bin/env python3
"""Generate the join-order benchmark's three CSVs, byte-for-byte reproducible.

See `docs/Exercises/Exercise12.md` section 1. The schema is the exercise's:

    customers (c_name STRING, c_city STRING)                         dimension
    orders    (o_orderkey LONG, o_custname STRING, o_quantity LONG)  fact
    shipments (s_shipkey LONG, s_custname STRING, s_weight DOUBLE)   fact

The shapes are fixed by the question the benchmark asks:

  * `customers` is the dimension table: 1,000 rows over 100 cities, so an
    equality filter on the city keeps 10 of 1,000 rows = 1%. `c_name` is
    unique (NDV 1,000), which is what makes the filtered dimension small.
  * `orders` and `shipments` are the two fact tables: 100,000 rows each,
    exactly 100 rows per customer. Their foreign keys are a *shuffled*
    multiset, not customer-ordered runs: every 10,000-row partition then
    holds close to 1,000 distinct customers, so the per-partition NDV the
    catalog merges by maximum stays close to the table's 1,000 and the
    join estimate is meaningful instead of an artifact of sorted input.
  * Cities are assigned round-robin (`i % 100`), so every city has exactly
    10 customers: the filter's selectivity is a stated 1%, not a measured
    one. The benchmark filter is `c_city = 'city042'`.

Joining the two fact tables on `o_custname = s_custname` pairs every order
of a customer with every shipment of that customer: 1,000 * 100 * 100 =
10,000,000 rows. Joining the filtered dimension first leaves 10 * 100 =
1,000 rows in the first intermediate result. Those two numbers are the
benchmark's min and max, and they are exact by construction.

The seed is fixed: re-running this script rewrites byte-identical files.
`scripts/run_benchmark.sh` records the checksums in `results/benchmark/`,
so a teammate can regenerate the inputs and rerun the benchmark with the
same data.

Usage:
    python3 scripts/gen_benchmark_data.py [out_dir] [customers] [per_customer]

`customers` defaults to 1,000 and `per_customer` to 100; the fact tables
then have `customers * per_customer` rows each. Both overrides exist so a
pilot can scale the row counts (the exercise asks for that) without editing
the committed defaults; the benchmark itself uses the defaults.
"""

import hashlib
import random
import sys
from pathlib import Path

# Fixed seed: part of the benchmark's stated conditions. Changing it changes
# which customer each order/shipment belongs to and therefore which rows land
# in which partition. The two fact tables use different seeds so their foreign
# keys are shuffled independently, as two independent fact tables would be.
SEED = 20261201
ORDERS_SEED = SEED
SHIPMENTS_SEED = SEED + 1

CUSTOMERS = 1_000
CITIES = 100
PER_CUSTOMER = 100

CUSTOMERS_SCHEMA = "c_name STRING, c_city STRING"
ORDERS_SCHEMA = "o_orderkey LONG, o_custname STRING, o_quantity LONG"
SHIPMENTS_SCHEMA = "s_shipkey LONG, s_custname STRING, s_weight DOUBLE"

FILTER_CITY = "city042"


def customer_name(i: int) -> str:
    """A unique name, so customers.c_name has NDV equal to the row count."""
    return "cust%04d" % i


def city_name(i: int) -> str:
    """A city of the round-robin assignment, so each city keeps 1% of rows."""
    return "city%03d" % i


def foreign_keys(customers: int, per_customer: int, seed: int) -> list[str]:
    """A shuffled multiset: each customer name appears exactly `per_customer` times."""
    keys = []
    for c in range(customers):
        keys.extend([customer_name(c)] * per_customer)
    random.Random(seed).shuffle(keys)
    return keys


def write_customers(path: Path, customers: int) -> None:
    with path.open("w") as f:
        for i in range(customers):
            f.write("%s,%s\n" % (customer_name(i), city_name(i % CITIES)))


def write_orders(path: Path, customers: int, per_customer: int) -> None:
    keys = foreign_keys(customers, per_customer, ORDERS_SEED)
    with path.open("w") as f:
        for i, cust in enumerate(keys):
            # The key is the row number; quantity is a deterministic spread so
            # the column has a plausible NDV without another random stream.
            f.write("%d,%s,%d\n" % (i + 1, cust, (i * 7919) % 100 + 1))


def write_shipments(path: Path, customers: int, per_customer: int) -> None:
    keys = foreign_keys(customers, per_customer, SHIPMENTS_SEED)
    with path.open("w") as f:
        for i, cust in enumerate(keys):
            f.write("%d,%s,%.2f\n" % (i + 1, cust, (i * 104729) % 100000 / 100.0))


def main() -> int:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("benchmark-data")
    customers = int(sys.argv[2]) if len(sys.argv) > 2 else CUSTOMERS
    per_customer = int(sys.argv[3]) if len(sys.argv) > 3 else PER_CUSTOMER

    if customers <= 0 or customers % CITIES != 0:
        print("customers must be a positive multiple of %d, got %d" % (CITIES, customers),
              file=sys.stderr)
        return 2
    if per_customer <= 0:
        print("per_customer must be positive, got %d" % per_customer, file=sys.stderr)
        return 2

    facts = customers * per_customer
    out_dir.mkdir(parents=True, exist_ok=True)

    write_customers(out_dir / "customers.csv", customers)
    write_orders(out_dir / "orders.csv", customers, per_customer)
    write_shipments(out_dir / "shipments.csv", customers, per_customer)

    print("seed=%d orders_seed=%d shipments_seed=%d" % (SEED, ORDERS_SEED, SHIPMENTS_SEED))
    print("customers=%d cities=%d per_city=%d" % (customers, CITIES, customers // CITIES))
    print("orders=%d per_customer=%d" % (facts, per_customer))
    print("shipments=%d per_customer=%d" % (facts, per_customer))
    print("filter_city=%s matches=%d of %d (1%%)"
          % (FILTER_CITY, customers // CITIES, customers))
    print("max_intermediate=%d min_intermediate=%d"
          % (customers * per_customer * per_customer, (customers // CITIES) * per_customer))
    for name, schema in (("customers.csv", CUSTOMERS_SCHEMA),
                         ("orders.csv", ORDERS_SCHEMA),
                         ("shipments.csv", SHIPMENTS_SCHEMA)):
        p = out_dir / name
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        print("%s schema=%s rows=%d bytes=%d sha256=%s"
              % (name, schema, sum(1 for _ in p.open()), p.stat().st_size, digest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
