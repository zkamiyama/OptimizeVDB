"""Independent, exact-plan vcpkg diagnostics; never a qualified SDK producer."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from scripts import build_sdk as sdk

ROOT = sdk.ROOT
SHARDS = 6
WORK = ROOT / "build/dependency-matrix"
REPORTS = ROOT / "build/dependency-reports"
TARGET = sdk.CROSS_TRIPLET
HOST = "x64-linux"
PLAN_LINE = re.compile(
    r"^\s*(?:\*\s+)?([a-z0-9-]+)(?:\[([a-z0-9,-]+)\])?"
    r":([a-z0-9-]+)@(\S+)(?:\s+--\s+.*)?\s*$"
)
OUTCOMES = {"passed", "failed", "blocked", "incomplete"}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def plan_id(port):
    return port["name"] + ":" + port["triplet"]


def parse_plan(output):
    result = {}
    for line in output.splitlines():
        match = PLAN_LINE.fullmatch(line)
        if not match:
            continue
        name, features, triplet, version = match.groups()
        if triplet not in {TARGET, HOST}:
            raise RuntimeError(f"Unexpected diagnostic triplet: {triplet}")
        record = {"name": name, "triplet": triplet, "version": version,
                  "features": sorted(set((features or "").split(",")) - {"", "core"})}
        key = plan_id(record)
        if key in result:
            raise RuntimeError(f"Duplicate package in vcpkg plan: {key}")
        result[key] = record
    if not result:
        raise RuntimeError("No packages in vcpkg dry-run plan; refusing empty coverage")
    return [result[key] for key in sorted(result)]


def plan_hash(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def case_manifest(original, target):
    # Keep the real registry baseline and overrides. Request the exact feature
    # set from the full plan rather than the port's possibly different defaults.
    value = {key: original[key] for key in ("builtin-baseline", "overrides", "vcpkg-configuration")
             if key in original}
    value.update({"name": "ovdb-isolated-diagnostic", "version-string": "0",
                  "dependencies": [{
                      "name": target["name"],
                      "host": target["triplet"] == HOST,
                      "default-features": False,
                      "features": target["features"],
                  }]})
    return value


def check_case_plan(full, case, target):
    """Never test another version/feature set and call it the original port."""
    expected = {plan_id(port): port for port in full}
    actual = {plan_id(port): port for port in case}
    key = plan_id(target)
    if actual.get(key) != target:
        raise RuntimeError(f"Isolated target does not match exact full plan: {key}")
    for identity, port in actual.items():
        entry = expected.get(identity)
        if (not entry or entry["version"] != port["version"]
                or not set(port["features"]) <= set(entry["features"])):
            raise RuntimeError(f"Isolated dependency differs from full plan: {identity}")


def command(vcpkg, overlay, manifest, case):
    return [vcpkg, "install", f"--x-manifest-root={manifest}",
            f"--x-install-root={case / 'deps'}",
            f"--x-buildtrees-root={case / 'buildtrees'}",
            f"--x-packages-root={case / 'packages'}",
            f"--overlay-triplets={sdk.SPEC / 'triplets'}",
            f"--overlay-ports={overlay}", f"--triplet={TARGET}",
            f"--host-triplet={HOST}", "--disable-metrics"]


def dry_run(args, env):
    result = subprocess.run([str(a) for a in args] + ["--dry-run"],
                            cwd=ROOT, env=env, text=True, encoding="utf-8",
                            errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode:
        print(result.stdout, flush=True)
        raise RuntimeError(f"vcpkg dry-run failed: {result.returncode}")
    return parse_plan(result.stdout)


def installed(status, port):
    # The installed database must contain the requested core and all features.
    found = set()
    for paragraph in status.read_text(encoding="utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if ": " in line and not line.startswith((" ", "\t")))
        if (fields.get("Package") == port["name"]
                and fields.get("Architecture") == port["triplet"]
                and fields.get("Status") == "install ok installed"):
            found.add(fields.get("Feature", "core"))
    return {"core", *port["features"]} <= found


def outcome(target, detail):
    key = plan_id(target)
    for failure in detail.get("failures", []):
        if failure["port"] + ":" + failure["triplet"] == key:
            return "blocked" if failure["status"].startswith("CASCADED") else "failed"
    # Nonzero without an explicit target outcome is infrastructure/coverage
    # failure, not evidence that the target compiled or itself failed.
    return "incomplete"


def run_case(vcpkg, overlay, full, original, target, env):
    key = plan_id(target)
    case = WORK / "cases" / key.replace(":", "--")
    case.mkdir(parents=True, exist_ok=False)
    manifest = case / "manifest"
    write_json(manifest / "vcpkg.json", case_manifest(original, target))
    args = command(vcpkg, overlay, manifest, case)
    result = {"target": target, "status": "incomplete", "detail": {}}
    detail_path = case / "result.json"
    try:
        check_case_plan(full, dry_run(args, env), target)
        try:
            sdk.run_cross_vcpkg(WORK, args + ["--keep-going", "--clean-after-build"], env,
                                report_path=detail_path, buildtrees=case / "buildtrees",
                                write_summary=False)
        except subprocess.CalledProcessError:
            result["detail"] = json.loads(detail_path.read_text(encoding="utf-8"))
            result["status"] = outcome(target, result["detail"])
        else:
            if not installed(case / "deps/vcpkg/status", target):
                raise RuntimeError("Successful vcpkg exit without installed target/features")
            result["status"] = "passed"
    except Exception as error:
        result["error"] = str(error)[:2000]
        print(f"Case {key} incomplete: {error}", flush=True)
    finally:
        # Only the local ABI-keyed binary cache is shared inside this runner.
        # No SDK files, development prefix or raw buildtree cross job boundaries.
        shutil.rmtree(case)
    return result


def run_shard(index, jobs):
    if not sdk.cross_host() or not 0 <= index < SHARDS or not 1 <= jobs <= 8:
        raise RuntimeError("Use a qualified Linux cross environment and valid shard/jobs")
    if WORK.exists():
        raise RuntimeError("Diagnostic workdir already exists; start with a clean runner")
    WORK.mkdir(parents=True)
    sdk.prepare_toolchain(WORK)
    vcpkg = sdk.bootstrap_vcpkg(WORK)
    overlay = sdk.prepare_cross_ports(WORK, vcpkg.parent)
    cache = WORK / "local-cache"
    cache.mkdir()
    env = os.environ.copy()
    env.update(VCPKG_BINARY_SOURCES=f"clear;files,{cache},readwrite",
               VCPKG_MAX_CONCURRENCY=str(jobs), VCPKG_DISABLE_METRICS="1",
               NO_COLOR="1")
    original = json.loads((sdk.SPEC / "vcpkg.json").read_text(encoding="utf-8"))
    full = dry_run(command(vcpkg, overlay, sdk.SPEC, WORK / "full-plan"), env)
    # Deterministic coverage of every target and host port, including transitive
    # packages. Each shard resolves the same full graph and records its hash.
    report = {"schema": 1, "shard": index, "shards": SHARDS, "sha": os.environ.get(
        "GITHUB_SHA", subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()),
        "plan": full, "plan_sha256": plan_hash(full), "cases": []}
    path = REPORTS / f"shard-{index}.json"
    write_json(path, report)
    for target in full[index::SHARDS]:
        print(f"\n=== Isolated port {plan_id(target)} @{target['version']} ===", flush=True)
        result = run_case(vcpkg, overlay, full, original, target, env)
        report["cases"].append(result)
        # Incremental report even if a later case times out or the runner fails.
        write_json(path, report)
        print(f"Isolated result: {plan_id(target)} {result['status']}", flush=True)
    return int(any(case["status"] != "passed" for case in report["cases"]))


def collect(directory, sha):
    reports = {}
    problems = []
    full = None
    by_port = {}
    for path in sorted(directory.glob("shard-*.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        index = report["shard"]
        if (report["schema"] != 1 or report["shards"] != SHARDS
                or not 0 <= index < SHARDS or index in reports or report["sha"] != sha
                or plan_hash(report["plan"]) != report["plan_sha256"]):
            raise RuntimeError(f"Invalid/mismatched shard report: {path}")
        if full is None:
            full = report["plan"]
        if report["plan"] != full:
            raise RuntimeError("Shards resolved different dependency graphs")
        reports[index] = report
        expected = {plan_id(port): port for port in full[index::SHARDS]}
        for case in report["cases"]:
            key = plan_id(case["target"])
            if (expected.get(key) != case["target"] or key in by_port
                    or case["status"] not in OUTCOMES):
                raise RuntimeError(f"Unexpected or duplicate case: {key}")
            by_port[key] = case
    for index in range(SHARDS):
        if index not in reports:
            problems.append(f"Missing shard {index}")
    cases = []
    for port in full or []:
        key = plan_id(port)
        cases.append(by_port.get(key, {"target": port, "status": "incomplete",
                                      "error": "No result from assigned shard", "detail": {}}))
    counts = {status: sum(case["status"] == status for case in cases) for status in sorted(OUTCOMES)}
    if not full:
        problems.append("No full dependency plan was recovered")
    return {"schema": 1, "sha": sha, "plan_sha256": plan_hash(full) if full else None,
            "expected": len(full or []), "counts": counts, "problems": problems, "cases": cases}


def summarize(result):
    counts = result["counts"]
    lines = ["# Windows isolated dependency diagnostics", "",
             f"Expected ports: {result['expected']}; passed: {counts['passed']}; "
             f"failed: {counts['failed']}; dependency-blocked: {counts['blocked']}; "
             f"incomplete: {counts['incomplete']}.", "",
             "This is a diagnostic build, not an SDK or runtime qualification.", ""]
    lines.extend("- " + item for item in result["problems"])
    lines.extend(["", "| Port | Version | Result |", "|---|---|---|"])
    for case in result["cases"]:
        port = case["target"]
        lines.append(f"| {plan_id(port)} | {port['version']} | {case['status']} |")
    errors = {}
    for case in result["cases"]:
        if case.get("error"):
            errors.setdefault(plan_id(case["target"]), set()).add(case["error"])
        for diagnostic in case.get("detail", {}).get("diagnostics", []):
            key = diagnostic["port"] + ":" + diagnostic["triplet"]
            errors.setdefault(key, set()).update(diagnostic["errors"])
    for key, messages in sorted(errors.items()):
        lines.extend(["", f"### {key}", ""])
        # Deduplicate failures repeated in separate closures. Avoid Markdown
        # interpretation of compiler output and keep GitHub's summary bounded.
        lines.extend("    " + line[:1000] for line in sorted(messages)[:24])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    shard = sub.add_parser("shard")
    shard.add_argument("--index", type=int, required=True)
    shard.add_argument("--jobs", type=int, default=4)
    aggregate = sub.add_parser("aggregate")
    aggregate.add_argument("--reports", type=Path, required=True)
    aggregate.add_argument("--sha", required=True)
    args = parser.parse_args()
    if args.action == "shard":
        return run_shard(args.index, args.jobs)
    result = collect(args.reports, args.sha)
    write_json(REPORTS / "aggregate.json", result)
    summary = summarize(result)
    (REPORTS / "aggregate.md").write_text(summary, encoding="utf-8")
    print(summary, flush=True)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(summary[:900000])
    return int(bool(result["problems"]) or result["counts"]["passed"] != result["expected"])


if __name__ == "__main__":
    sys.exit(main())
