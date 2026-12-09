"""Hash-bound review of actual installer evidence; never create an approval."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
import urllib.request
from urllib.parse import urlparse
import zipfile

from scripts import release_compliance as c

SOURCE_HOSTS = frozenset({
    "github.com", "codeload.github.com", "raw.githubusercontent.com",
    "objects.githubusercontent.com", "release-assets.githubusercontent.com",
    "files.pythonhosted.org", "pypi.org", "pypi.io", "download.qt.io",
    "ftp.gnu.org", "ftpmirror.gnu.org", "www.gnu.org",
    "download.gnome.org", "www.freedesktop.org", "gitlab.freedesktop.org",
    "gitlab.com", "sourceforge.net", "downloads.sourceforge.net",
    "www.openssl.org", "www.python.org", "www.kernel.org", "www.x.org",
})
MAX_SOURCE_BYTES = 2 * 1024**3
TOTAL_SOURCE_BYTES = 8 * 1024**3


def checked_evidence(directory, expected_inputs=None):
    path = directory / "dist/release-inventory.json"
    record = c.read(path)
    report = c.read(directory / "dist/package-report.json")
    review = record["review"]
    c.require(review["runner"] in c.RUNNERS and record["schema"] == 2
              and record["inventory_sha256"] == c.canonical_digest(review),
              "Invalid installer inventory")
    c.require(report.get("inventory_sha256") == record["inventory_sha256"]
              and report.get("inventory_file_sha256") == c.digest(path)
              and report.get("staged_smoke") == report.get("installer_smoke") == "passed",
              "Inventory is not bound to a successful installer smoke report")
    if expected_inputs is not None:
        c.require(review["inputs_sha256"] == expected_inputs, "Wrong checkout evidence")
    c.require(sorted(p for p in record["files"] if not p.startswith("notices/")) ==
              review["payload_paths"], "Inventory file list differs")
    observed = review["observed_license_files"]
    with zipfile.ZipFile(directory / "dist/observed-notices.zip") as archive:
        c.require(len(archive.namelist()) == len(observed)
                  and set(archive.namelist()) == set(observed), "Notice archive coverage differs")
        for name, sha in observed.items():
            c.relative_path(name)
            c.require(hashlib.sha256(archive.read(name)).hexdigest() == sha
                      and record["files"][name]["sha256"] == sha,
                      f"Notice digest differs: {name}")
    path = directory / "dist/audit-provenance.json"
    if expected_inputs is not None or path.is_file() or report.get("audit_provenance_sha256"):
        c.require(path.is_file() and c.digest(path) == report.get("audit_provenance_sha256"),
                  "Package provenance digest differs or is missing")
    provenance = c.read(path) if path.is_file() else {}
    if provenance:
        c.require(provenance.get("runner") == review["runner"] and provenance.get("schema") == 1
                  and provenance.get("inventory_sha256") == record["inventory_sha256"],
                  "Package provenance does not match inventory")
    return record, report, provenance


def component_notices(review, key):
    paths = c.component_notice_hashes(review, key)
    all_paths = review["observed_license_files"]
    if key.startswith("wheel:"):
        prefix = key.split(":", 1)[1].replace("-", "_") + "-"
        paths = {p: h for p, h in all_paths.items()
                 if any(part.casefold().startswith(prefix) and part.casefold().endswith(".dist-info")
                        for part in p.split("/"))}
    elif key in {"source:cycles", "source:openusd", "source:openvdb"}:
        prefix = key.split(":")[1] + "-license"
        paths = {p: h for p, h in all_paths.items() if Path(p).name.casefold().startswith(prefix)}
    elif key == "runtime:python":
        paths = {p: h for p, h in all_paths.items() if p.casefold() == "python/license.txt"}
    elif key == "runtime:vc14":
        paths = c.component_notice_hashes(review, "conda:app:vc14_runtime")
    elif key == "tool:inno":
        paths = {p: h for p, h in all_paths.items() if p.casefold().startswith("notices/inno-licenses/")}
    return paths


def vcpkg_metadata(registry, components, root=c.ROOT):
    from scripts import patches
    baseline = c.read(root / "sdk/vcpkg.json")["builtin-baseline"]
    c.require(c.git(registry, "rev-parse", "HEAD").strip() == baseline, "Wrong vcpkg registry")
    versions = c.read(registry / "versions/baseline.json")["default"]
    result = {}
    with tempfile.TemporaryDirectory(prefix="ovdb-audit-ports-") as tmp:
        overlay = patches.prepare_ports(Path(tmp), registry)
        for key, item in components.items():
            if not key.startswith("vcpkg:"):
                continue
            name = item["name"]
            version = versions.get(name, {})
            if (version.get("baseline") != item["version"]
                    or str(version.get("port-version", 0)) != str(item["port_version"])):
                result[key] = {"status": "unresolved-port-version"}
                continue
            port = overlay / name
            if not port.is_dir():
                port = registry / "ports" / name
            manifest = port / "vcpkg.json"
            if manifest.is_file():
                data = c.read(manifest)
                result[key] = {"status": "matched-port", "license": data.get("license"),
                               "homepage": data.get("homepage"), "baseline": baseline,
                               "manifest_sha256": c.digest(manifest)}
    return result


def classify(key, item, review, notices, provenance, ports):
    evidence = provenance.get("conda", {}).get(key, {})
    wheel = provenance.get("wheels", {}).get(key, {})
    declared = item.get("license")
    if key.startswith("vcpkg:"):
        declared = ports.get(key, {}).get("license")
    if key.startswith("wheel:"):
        declared = wheel.get("license_expression") or wheel.get("license")
    if isinstance(declared, str) and declared in c.NOTICE_ONLY:
        status = "notice-only-candidate"
    elif re.search(r"\b(?:A?GPL|LGPL)-", str(declared), re.I):
        status = "source-or-license-choice-required"
    elif not declared:
        status = "license-evidence-required"
    else:
        status = "specific-terms-review"
    requirements = [] if notices else ["actual license/attribution text missing"]
    if key.startswith("conda:") and review["runner"] == "windows-2022":
        status = "windows-test-environment-candidate"
        requirements.append("confirm absence or map to separately pinned private runtime")
    elif key == "source:cycles":
        status = "build-managed-corresponding-source"
        requirements.append("publish exact patched Cycles source and build instructions")
    elif key in {"source:openusd", "vcpkg:opensubdiv", "conda:renderer:openusd",
                 "conda:renderer:libopensubdiv"}:
        status = "specific-terms-review"
        requirements.append("TOST/third-party notices and compiled component compatibility")
    elif key == "runtime:vc14" and item.get("provider") == "microsoft-system":
        from scripts.system_vc import validate_prerequisite
        validate_prerequisite(item)
        status = "external-system-prerequisite"
        requirements = ["Microsoft official installer, compatible system files, no bundled VC runtime"]
    elif key in {"runtime:vc14", "vcpkg:opengl"}:
        status = "vendor-entitlement-required"
        requirements.append("Microsoft SDK/redistributable terms and exact distributed files")
    elif key == "tool:inno":
        status = "specific-terms-review"
        requirements.append("retain actual engine copyright and verify embedded third-party terms")
    elif key in {"runtime:python", "wheel:numpy", "wheel:psutil", "source:openvdb"}:
        status = "embedded-components-review"
        requirements.append("account for embedded components and their obligations")
    elif key in {"wheel:pyside6-essentials", "wheel:shiboken6"}:
        status = "source-or-license-choice-required"
        requirements.append("verify community-edition grant, Qt module licenses and exact source")
        if not any(re.search(r"(?i)(?:lgpl|gpl)[-_ .]", p) for p in notices):
            requirements.append("observed wheel license files lack a named GPL/LGPL text")
    elif status == "source-or-license-choice-required":
        requirements.append("exact corresponding source or verified alternative license choice")
    if "LGPL" in str(declared).upper() or key.startswith(("wheel:pyside", "wheel:shiboken")):
        requirements.append("verify replacement/relinking and installation instructions")
    if key.startswith("conda:") and status != "windows-test-environment-candidate":
        requirements.append("confirm bundled/embedded attribution; basename match is not proof")
    if status == "notice-only-candidate" and not notices:
        status = "license-evidence-required"
    return {"component": key, "name": item["name"],
            "version": item.get("version") or item.get("revision") or item.get("sha"),
            "declared_license": declared, "status": status, "notice_sha256": notices,
            "requirements": requirements, "possible_payload_files": evidence.get("possible_payload_files", []),
            "conda_provenance": evidence.get("status"), "wheel_metadata": wheel or None,
            "vcpkg_provenance": ports.get(key),
            "auto_update_candidate": status == "notice-only-candidate"
                and key.startswith("conda:") and bool(notices)}


def approved_source_url(url):
    p = urlparse(url)
    return p.scheme == "https" and p.netloc in SOURCE_HOSTS and not p.fragment


def source_recipe(evidence):
    """Parse only rendered package metadata, never execute recipes or Jinja."""
    if evidence.get("status") != "exact-prefix-record" or not evidence.get("rendered_recipe"):
        return [], "exact rendered recipe missing"
    import yaml
    raw = evidence["rendered_recipe"]
    if "{{" in raw or "{%" in raw:
        return [], "unrendered recipe"
    try:
        recipe = yaml.safe_load(raw)
    except yaml.YAMLError:
        return [], "unparseable recipe"
    sources = recipe.get("source") if isinstance(recipe, dict) else None
    sources = [sources] if isinstance(sources, dict) else sources
    if not isinstance(sources, list) or not sources:
        return [], "no explicit source archives"
    records = []
    for source in sources:
        if not isinstance(source, dict):
            return [], "unsupported source entry"
        urls = source.get("url")
        urls = [urls] if isinstance(urls, str) else urls
        hashes = {key: source[key] for key, count in (("sha256", 64), ("sha512", 128))
                  if isinstance(source.get(key), str) and re.fullmatch("[a-f0-9]{" + str(count) + "}", source[key])}
        if not isinstance(urls, list) or not hashes:
            return [], "source not pinned by SHA-256/SHA-512"
        urls = [u for u in urls if isinstance(u, str) and approved_source_url(u)
                and urlparse(u).path.lower().endswith((".zip", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2"))]
        if not urls:
            return [], "source origin/format requires explicit review"
        patches = source.get("patches") or []
        folder = source.get("folder")
        if (not isinstance(patches, list) or not all(isinstance(p, str) for p in patches)
                or (folder is not None and not isinstance(folder, str))):
            return [], "unsupported recipe patch/folder format"
        records.append({"urls": urls, "hashes": hashes, "patches": patches, "folder": folder})
    return records, None


class SourceRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not approved_source_url(newurl):
            raise ValueError("Unreviewed source redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def check_source(source, budget, deadline=None):
    """Hash actual source bytes, without publishing or executing the archive."""
    opener = urllib.request.build_opener(SourceRedirect())
    errors = []
    for url in source["urls"]:
        try:
            if deadline is not None and time.monotonic() >= deadline:
                raise ValueError("total audit time budget exhausted")
            if budget[0] <= 0:
                raise ValueError("total audit download budget exhausted")
            digests = {key: hashlib.new(key) for key in set(source["hashes"]) | {"sha256"}}
            size = 0
            with opener.open(url, timeout=45) as response:
                if not approved_source_url(response.geturl()):
                    raise ValueError("unreviewed final source origin")
                while chunk := response.read(1024 * 1024):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise ValueError("total audit time budget exhausted")
                    size += len(chunk)
                    budget[0] -= len(chunk)
                    if size > MAX_SOURCE_BYTES or budget[0] < 0:
                        raise ValueError("audit source size/budget exceeded")
                    for stream in digests.values():
                        stream.update(chunk)
            result = {key: stream.hexdigest() for key, stream in digests.items()}
            if not size or any(result[key] != value for key, value in source["hashes"].items()):
                raise ValueError("source digest mismatch")
            return {"status": "archive-hash-verified", "url": url, "bytes": size, "sha256": result["sha256"]}
        except (OSError, ValueError) as exc:
            errors.append(f"{url}: {exc}")
    return {"status": "source-download-unverified", "errors": errors}


def pypi_sources(item):
    """Resolve an exact locked wheel against PyPI, then find its sdist."""
    name, version = item["name"], item["version"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not re.fullmatch(r"[A-Za-z0-9_.+-]+", version):
        return [], "invalid locked wheel identity"
    opener = urllib.request.build_opener(SourceRedirect())
    try:
        with opener.open(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as response:
            raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            return [], "PyPI metadata size limit"
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        return [], f"PyPI metadata unavailable: {exc}"
    urls = data.get("urls", [])
    if not any(f.get("packagetype") == "bdist_wheel"
               and f.get("digests", {}).get("sha256") == item.get("sha256") for f in urls):
        return [], "locked wheel hash not found in exact PyPI release"
    sources = []
    for f in urls:
        url, sha = f.get("url", ""), f.get("digests", {}).get("sha256", "")
        if (f.get("packagetype") == "sdist" and approved_source_url(url)
                and isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha)):
            sources.append({"urls": [url], "hashes": {"sha256": sha}, "patches": [], "folder": None})
    return sources, None if sources else "no sdist in exact PyPI release; upstream build evidence required"


def audit(directories, output, registry=None, fetch=False, root=c.ROOT, historical=False):
    output.mkdir(parents=True, exist_ok=True)
    expected = None if historical else c.canonical_digest(c.inputs(root))
    records, source_cache = {}, {}
    budget = [TOTAL_SOURCE_BYTES]
    deadline = time.monotonic() + 25 * 60
    for directory in directories:
        record, report, provenance = checked_evidence(directory, expected)
        review = record["review"]
        runner = review["runner"]
        c.require(runner not in records, "Duplicate platform")
        ports = vcpkg_metadata(registry, review["components"], root) if registry and runner == "windows-2022" else {}
        rows = []
        for key, item in sorted(review["components"].items()):
            row = classify(key, item, review, component_notices(review, key), provenance, ports)
            if row["status"] == "source-or-license-choice-required" and key.startswith("conda:"):
                evidence = provenance.get("conda", {}).get(key, {})
                sources, error = source_recipe(evidence)
                row["source_candidates"], row["source_plan_error"] = sources, error
                row["recipe_files"] = evidence.get("recipe_files", {})
                if fetch and (row["possible_payload_files"] or key.endswith(
                        (":pyside6", ":qt6-main", ":pyinstaller", ":pyinstaller-hooks-contrib"))):
                    for source in sources:
                        identity = c.canonical_digest(source)
                        if identity not in source_cache:
                            source_cache[identity] = check_source(source, budget, deadline)
                        source["verification"] = source_cache[identity]
            if fetch and key.startswith("wheel:"):
                sources, error = pypi_sources(item)
                row["source_candidates"], row["source_plan_error"] = sources, error
                for source in sources:
                    identity = c.canonical_digest(source)
                    if identity not in source_cache:
                        source_cache[identity] = check_source(source, budget, deadline)
                    source["verification"] = source_cache[identity]
                if key in {"wheel:pyside6-essentials", "wheel:shiboken6"}:
                    version = item["version"]
                    if re.fullmatch(r"\d+\.\d+\.\d+", version):
                        series = ".".join(version.split(".")[:2])
                        row["upstream_source_locations"] = [
                            f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{version}-src/",
                            f"https://download.qt.io/archive/qt/{series}/{version}/single/"]
            rows.append(row)
        records[runner] = {"inventory_sha256": record["inventory_sha256"],
                           "inputs_sha256": review["inputs_sha256"],
                           "installer_bytes": report["bytes"], "candidate_count": len(rows),
                           "notice_count": len(review["observed_license_files"]),
                           "status_counts": dict(Counter(row["status"] for row in rows)),
                           "embedded_wheel_candidates": sorted(set(provenance.get("wheels", {})) - set(review["components"])),
                           "components": rows}
    c.require(set(records) == set(c.RUNNERS), "Missing platform evidence")
    c.require(len({r["inputs_sha256"] for r in records.values()}) == 1, "Mixed build inputs")
    approval = "not evaluated (historical evidence)" if historical else "not approved"
    if not historical:
        paths = [directory / "dist/release-inventory.json" for directory in directories]
        c.write(output / "policy.draft.json", c.draft(paths, root))
        try:
            policy = c.load_policy(root)
            for path in paths:
                record = c.read(path)
                c.validate_inventory(record, record["review"]["runner"], policy)
            approval = "approved policy and inventories match; RC source and installer gates still required"
        except (RuntimeError, OSError, ValueError) as exc:
            approval = f"blocked: {exc}"
    result = {"schema": 1, "approval": approval, "platforms": records,
              "source_downloads": list(source_cache.values()),
              "note": "Candidate triage and archive hashes are not legal clearance or complete corresponding source proof."}
    c.write(output / "audit.json", result)
    lines = ["# Redistribution audit", "", f"Release gate: {approval}", "",
             "| Platform | Candidates | Notices | Notice-only candidates | Source/license choice | Other |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for runner, data in records.items():
        counts = data["status_counts"]
        simple = counts.get("notice-only-candidate", 0)
        source = counts.get("source-or-license-choice-required", 0)
        lines.append(f"| {runner} | {data['candidate_count']} | {data['notice_count']} | {simple} | {source} | "
                     f"{data['candidate_count'] - simple - source} |")
    lines += ["", "See audit.json for exact component versions, observed notices and unresolved obligations.",
              "No release approval is created by this job.",
              f"Source downloads verified: {sum(d['status'] == 'archive-hash-verified' for d in source_cache.values())} "
              f"of {len(source_cache)} attempted."]
    (output / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--vcpkg-registry", type=Path)
    parser.add_argument("--fetch-sources", action="store_true")
    parser.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    audit(args.evidence, args.output, args.vcpkg_registry, args.fetch_sources, historical=args.historical)


if __name__ == "__main__":
    main()
