#!/usr/bin/env python3
"""Run the join-order benchmark and reduce its own logs to the report's artifacts.

See `docs/Exercises/Exercise12.md` section 1. One query, three tables, four
configurations; only the FROM list changes. `-j syntax` folds the FROM list
left to right, so min joins the filtered dimension first (1,000 rows) and max
joins the two fact tables first (10,000,000 rows). `-j optimized` runs with
both FROM lists.

Each configuration gets a fresh load, one discarded warm-up, and REPEATS timed
executions in one session. The numbers come from the engine's own log, which
is ingested into the engine and joined with `runs.csv` on sessionId before the
reduction: the engine labels its own join lines with their configuration.

Writes under `results/benchmark/`: `environment.txt`, `data.txt`, `runs.csv`,
`logs/<config>/{load,run}.log`, `joins.csv`, `summaries.csv`, `summary.csv`,
`intermediates.csv`, `runtime.png`/`runtime.svg`.

Usage: scripts/run_benchmark.py [repeats]
"""

import csv
import datetime
import io
import os
import platform
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ENGINE = REPO / "engine"
GENERATOR = REPO / "scripts" / "gen_benchmark_data.py"
DATA_DIR = REPO / "benchmark-data"
OUT = REPO / "results" / "benchmark"
LOGS = OUT / "logs"
WORK = OUT / "work"

CUSTOMERS = 1000
PER_CUSTOMER = 100
CAP = 10000
FILTER_CITY = "city042"
PREDICATES = "o_custname = s_custname AND s_custname = c_name AND c_city = '%s'" % FILTER_CITY
HEAP = "-Xmx2g"

# name, join mode, FROM list.
CONFIGS = [
    ("min", "syntax", "customers, shipments, orders"),
    ("max", "syntax", "orders, shipments, customers"),
    ("opt_min", "optimized", "customers, shipments, orders"),
    ("opt_max", "optimized", "orders, shipments, customers"),
]
CONFIG_ORDER = [name for name, _, _ in CONFIGS]
CONFIG_LABEL = {
    "min": "min\n(syntax, min FROM)",
    "max": "max\n(syntax, max FROM)",
    "opt_min": "optimized\n(min FROM list)",
    "opt_max": "optimized\n(max FROM list)",
}


def run(cmd, cwd=None, env=None, capture=False):
    """Run a command; stop with its stderr if it fails. stdout only if asked."""
    result = subprocess.run(
        [str(part) for part in cmd], cwd=cwd, env=env, text=True,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE)
    if result.returncode != 0:
        sys.exit("command failed (%d): %s\n%s"
                 % (result.returncode, " ".join(str(p) for p in cmd), result.stderr[-2000:]))
    return result


def sh(cmd):
    return subprocess.run(cmd, cwd=REPO, capture_output=True, text=True).stdout.strip()


def environment(repeats, data_text):
    java = subprocess.run(["java", "-version"], capture_output=True, text=True).stderr.splitlines()
    machine = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                             capture_output=True, text=True).stdout.strip()
    if not machine:
        try:
            with open("/proc/cpuinfo") as f:
                machine = next(line.split(":", 1)[1].strip()
                               for line in f if line.startswith("model name"))
        except (OSError, StopIteration):
            machine = platform.processor() or platform.machine()
    lines = [
        "commit=" + sh(["git", "rev-parse", "HEAD"]),
        "measured_at=" + datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "machine=" + machine,
        "jvm=" + (java[0] if java else "unknown"),
        "heap=" + HEAP,
        "maxRowsPerPartition=%d" % CAP,
        "repeats=%d (1 warm-up discarded + %d timed, one session per configuration)"
        % (repeats, repeats),
        "warm=warm JVM (the discarded warm-up runs in the timed session); "
        "data files in the OS page cache after the load",
        "predicates=" + PREDICATES,
        "configs=" + "; ".join("%s|%s|%s" % config for config in CONFIGS),
    ]
    return "\n".join(lines) + "\n" + data_text


def log_fields(path):
    with open(path) as f:
        for fields in csv.reader(f):
            if len(fields) >= 7:
                yield fields


def session_id(path):
    for fields in log_fields(path):
        if fields[5] == "Engine" and fields[6].startswith("engine started"):
            return fields[1]
    sys.exit("no session id in %s" % path)


def count(path, class_name, prefix=""):
    return sum(1 for fields in log_fields(path)
               if fields[5] == class_name and fields[6].startswith(prefix))


def run_config(name, mode, from_list, repeats):
    """Load, time and check one configuration; return its session id."""
    work, logdir = WORK / name, LOGS / name
    work.mkdir(parents=True)
    (work / "data").mkdir()
    logdir.mkdir(parents=True)

    (work / "load.sql").write_text(
        "CREATE TABLE customers (c_name STRING, c_city STRING);\n"
        "CREATE TABLE orders (o_orderkey LONG, o_custname STRING, o_quantity LONG);\n"
        "CREATE TABLE shipments (s_shipkey LONG, s_custname STRING, s_weight DOUBLE);\n"
        "COPY customers FROM '%s';\nCOPY orders FROM '%s';\nCOPY shipments FROM '%s';\n"
        % (DATA_DIR / "customers.csv", DATA_DIR / "orders.csv", DATA_DIR / "shipments.csv"))

    env = os.environ.copy()
    env["ENGINE_JAVA_OPTS"] = "%s -Dengine.maxRowsPerPartition=%d" % (HEAP, CAP)
    run([ENGINE, "-f", "load.sql"], cwd=work, env=env)
    shutil.move(str(work / "logs" / "engine.log"), str(logdir / "load.log"))
    shutil.rmtree(work / "logs", ignore_errors=True)

    sql = "SELECT * FROM %s WHERE %s;" % (from_list, PREDICATES)
    (work / "queries.sql").write_text((sql + "\n") * (repeats + 1))
    env["ENGINE_JAVA_OPTS"] = HEAP
    run([ENGINE, "-j", mode, "-f", "queries.sql"], cwd=work, env=env)
    shutil.move(str(work / "logs" / "engine.log"), str(logdir / "run.log"))
    shutil.rmtree(work / "logs", ignore_errors=True)

    selects = count(logdir / "run.log", "Executor", "statement=SELECT")
    joins = count(logdir / "run.log", "HashJoinOperator")
    if selects != repeats + 1 or joins != 2 * (repeats + 1):
        sys.exit("%s logged %d summaries and %d join lines, expected %d and %d"
                 % (name, selects, joins, repeats + 1, 2 * (repeats + 1)))
    return session_id(logdir / "run.log")


def parse_message(message):
    """The payload is space-separated key=value tokens; no regex needed."""
    return dict(token.split("=", 1) for token in message.split() if "=" in token)


def engine_rows(text):
    """The engine's headerless joined CSV: logs(7) + runs(3) columns."""
    for fields in csv.reader(io.StringIO(text)):
        if len(fields) != 10:
            sys.exit("engine join returned %d fields, expected 10: %r" % (len(fields), fields))
        yield fields


def read_engine_join(text):
    """Rows of `logs JOIN runs`, keyed by the logger class, warm-up dropped."""
    out = {}
    for fields in engine_rows(text):
        if int(fields[2]) > 1:
            out.setdefault(fields[5], []).append(
                {"config": fields[8], "statement": int(fields[2]), "message": parse_message(fields[6])})
    return out


def one(values, what, config):
    """A deterministic plan must produce one value; anything else is a bug."""
    if len(values) != 1:
        sys.exit("%s for %s is not deterministic: %r" % (what, config, sorted(values, key=str)))
    return next(iter(values))


def quantile(sorted_values, n):
    if len(sorted_values) == 1:
        return sorted_values[0]
    return statistics.quantiles(sorted_values, n=4, method="inclusive")[n - 1]


def summarize(summaries, joins):
    by_config = {}
    for r in summaries:
        by_config.setdefault(r["config"], []).append(r)
    first_join = {}
    for r in joins:
        first_join.setdefault(r["config"], []).append(int(r["message"]["join"]))
    first_join = {config: min(numbers) for config, numbers in first_join.items()}
    min_first = one({int(r["message"]["rowsOut"]) for r in joins
                     if r["config"] == "min" and int(r["message"]["join"]) == first_join["min"]},
                    "min first join", "min") if "min" in first_join else None

    rows = []
    for config in CONFIG_ORDER:
        if config not in by_config:
            continue
        records = sorted(by_config[config], key=lambda r: r["statement"])
        times = sorted(int(r["message"]["durationMs"]) for r in records)
        first_rows = one({int(r["message"]["rowsOut"]) for r in joins
                          if r["config"] == config and int(r["message"]["join"]) == first_join.get(config)},
                         "first join", config) if config in first_join else ""
        rows.append({
            "config": config,
            "mode": records[0]["message"]["mode"],
            "fromList": records[0]["message"]["table"].replace(";", ", "),
            "joinOrder": records[0]["message"]["joinOrder"].replace(";", ", "),
            "repetitions": len(times),
            "durationsMs": ";".join(str(t) for t in times),
            "medianDurationMs": statistics.median(times),
            "q1DurationMs": quantile(times, 1),
            "q3DurationMs": quantile(times, 3),
            "minDurationMs": times[0],
            "maxDurationMs": times[-1],
            "rowsOut": one({int(r["message"]["rowsOut"]) for r in records}, "final rowsOut", config),
            "firstIntermediateRows": first_rows,
            "pickedMinFirstJoin": "" if min_first is None or first_rows == "" else first_rows == min_first,
        })
    return rows


def intermediate_rows(joins):
    rows = []
    for config in CONFIG_ORDER:
        records = [r for r in joins if r["config"] == config]
        if not records:
            continue
        numbers = sorted({int(r["message"]["join"]) for r in records})
        for step, number in enumerate(numbers, start=1):
            group = [r for r in records if int(r["message"]["join"]) == number]

            def field(key):
                return one({r["message"][key] for r in group}, key, config)

            est, actual = int(field("estRows")), int(field("rowsOut"))
            rows.append({
                "config": config,
                "mode": "optimized" if config.startswith("opt") else "syntax",
                "step": step,
                "joinNumber": number,
                "tables": field("tables"),
                "estRows": est,
                "rowsOut": actual,
                "estRowsPerActual": "%.3f" % (est / actual) if actual else "",
                "rowsBuild": int(field("rowsBuild")),
                "rowsProbe": int(field("rowsProbe")),
                "crossProduct": field("crossProduct"),
            })
    return rows


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def make_plot(summary):
    try:
        import matplotlib
    except ModuleNotFoundError as e:
        sys.exit("matplotlib is required for runtime.png (%s)" % e)
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    data = [[int(t) for t in r["durationsMs"].split(";") if t] for r in summary]
    fig, ax = plt.subplots(figsize=(9, 5.5))
    ax.boxplot(data, widths=0.5)
    ax.set_xticks(range(1, len(summary) + 1),
                  [CONFIG_LABEL.get(r["config"], r["config"]) for r in summary])
    top = max(max(times) for times in data)
    for x, r in enumerate(summary, start=1):
        if r["firstIntermediateRows"] != "":
            ax.text(x, max(data[x - 1]) + top * 0.03,
                    "first join %s rows" % format(r["firstIntermediateRows"], ","),
                    ha="center", va="bottom", fontsize=8)
    ax.set_ylim(0, top * 1.18)
    ax.set_ylabel("end-to-end SELECT duration (ms)\nbox = IQR, line = median, "
                  "whiskers = 1.5 IQR, %d executions" % max(r["repetitions"] for r in summary))
    ax.set_xlabel("configuration (forced join order)")
    ax.set_title("Join-order benchmark: three-way join, 1,000 / 100,000 / 100,000 rows, "
                 "c_city = 'city042' (1%)")
    ax.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(OUT / "runtime.png", dpi=150)
    fig.savefig(OUT / "runtime.svg")


def main():
    repeats = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    if not (REPO / "target" / "engine.jar").exists():
        sys.exit("target/engine.jar is missing; run 'mvn package' first")

    shutil.rmtree(OUT, ignore_errors=True)
    LOGS.mkdir(parents=True)
    WORK.mkdir(parents=True)

    data_text = run([sys.executable, GENERATOR, DATA_DIR, CUSTOMERS, PER_CUSTOMER],
                    capture=True).stdout
    (OUT / "data.txt").write_text(data_text)
    (OUT / "environment.txt").write_text(environment(repeats, data_text))
    print((OUT / "environment.txt").read_text(), end="")

    runs = []
    for name, mode, from_list in CONFIGS:
        runs.append((run_config(name, mode, from_list, repeats), name, repeats))
        print("done %s (session %s, mode %s, from %s)" % (name, runs[-1][0], mode, from_list))
    with open(OUT / "runs.csv", "w", newline="") as f:
        csv.writer(f).writerows(runs)

    # Analysis through the engine's own joins: ingest the timed logs, label
    # them with runs.csv, and let the engine produce the rows we reduce.
    (OUT / "ingest-all.log").write_text(
        "".join((LOGS / name / "run.log").read_text() for name in CONFIG_ORDER))
    ingest = OUT / "ingest"
    ingest.mkdir()
    (OUT / "ingest.sql").write_text(
        "CREATE TABLE logs (timestamp STRING, sessionId STRING, statementNumber LONG, "
        "threadId LONG, logLevel STRING, className STRING, logMessage STRING);\n"
        "COPY logs FROM '%s';\n"
        "CREATE TABLE runs (r_session STRING, r_config STRING, r_repetition LONG);\n"
        "COPY runs FROM '%s';\n" % (OUT / "ingest-all.log", OUT / "runs.csv"))
    run([ENGINE, "-f", OUT / "ingest.sql"], cwd=ingest)

    def analysis(where):
        return run([ENGINE, "-c",
                    "SELECT * FROM logs, runs WHERE sessionId = r_session AND %s;" % where],
                   cwd=ingest, capture=True).stdout

    joins_text = analysis("className = 'HashJoinOperator'")
    summaries_text = analysis("className = 'Executor'")
    (OUT / "joins.csv").write_text(joins_text)
    (OUT / "summaries.csv").write_text(summaries_text)

    joins = read_engine_join(joins_text).get("HashJoinOperator", [])
    summaries = read_engine_join(summaries_text).get("Executor", [])
    summary = summarize(summaries, joins)
    intermediates = intermediate_rows(joins)
    write_csv(OUT / "summary.csv", summary)
    write_csv(OUT / "intermediates.csv", intermediates)
    make_plot(summary)

    print("%-8s %-38s %8s %16s %12s"
          % ("config", "plan order", "median", "IQR", "first join"))
    for r in summary:
        first = (format(r["firstIntermediateRows"], ",")
                 if r["firstIntermediateRows"] != "" else "-")
        print("%-8s %-38s %8.0f %7.0f-%-7.0f %12s"
              % (r["config"], r["joinOrder"], r["medianDurationMs"],
                 r["q1DurationMs"], r["q3DurationMs"], first))
    by_name = {r["config"]: r for r in summary}
    if "min" in by_name and "max" in by_name:
        print("\nmin median = %.0f ms, max median = %.0f ms, max/min = %.2fx"
              % (by_name["min"]["medianDurationMs"], by_name["max"]["medianDurationMs"],
                 by_name["max"]["medianDurationMs"] / by_name["min"]["medianDurationMs"]))
        for name in ("opt_min", "opt_max"):
            if name in by_name:
                r = by_name[name]
                print("%s: first join %s rows, min's is %s -> picks the min first join: %s"
                      % (name, format(r["firstIntermediateRows"], ","),
                         format(by_name["min"]["firstIntermediateRows"], ","),
                         "yes" if r["pickedMinFirstJoin"] else "NO"))
    print("wrote %s, %s, %s and %s"
          % (OUT / "summary.csv", OUT / "intermediates.csv", OUT / "runtime.png", OUT / "runtime.svg"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
