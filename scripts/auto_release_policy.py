"""Build the release policy from actual three-platform installer evidence.

There is no per-version human approval or 'accept all OSS' switch. Rules are
intentionally scoped to evidence we can verify; any unresolved row prevents
emitting a publication policy. The artifact contains real notices, exact
recipes and source archives, not a fabricated owner approval.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import shutil
import zipfile

from scripts import release_compliance as c
from scripts.license_rules import license_choices

# These exact notices were inspected in the successful 2026-12-09 installers
# and, for OpenUSD/OpenVDB/Cycles, compared with their pinned source.
# Do not inherit a custom grant just because a future package has the same name.
EXACT_GRANTS = {
    "source:cycles": ("Apache-2.0", "8c6db340475136df3c1201d458fa5755698eace76e510471ecc9d857d6083dac"),
    "source:openvdb": ("Apache-2.0", "a6cba85bc92e0cff7a450b1d873c0eaa2e9fc96bf472df0247a26bec77bf3ff9"),
    "wheel:psutil": ("BSD-3-Clause", "c7adc4d5d1337a548b967421f1fbe258b93033a0417708fd6f4e38f8ecbceb80"),
    "vcpkg:snappy": ("BSD-3-Clause", "55172044f7e241207117448a4d9d6ba1d0925c8ad66b5d4c08c70adfa9cc3de6"),
}
# A separate installer engine is not relicensed as the application.
INNO_GRANT = "2e5346868c2a18434489824e11d65c3031620f792fefc415d05f19cd441abf5c"
CORE_CONDA = {"openvdb", "openusd", "qt6-main", "pyside6", "pyinstaller", "pyinstaller-hooks-contrib"}
# A small explicit list of general-purpose build tools. No broad name suffix
# rules for libraries or headers. Actual recorded input ownership is checked.
BUILD_TOOLS = {"cmake", "ninja", "make", "pkg-config", "pkgconfig", "git",
               "autoconf", "automake", "libtool", "m4", "bison", "flex",
               "c-compiler", "cxx-compiler", "fortran-compiler", "compilers",
               "sccache", "mold", "patchelf", "ld_impl_linux-64",
               "binutils", "binutils_impl_linux-64", "binutils_linux-64"}


def notice_texts(archive, row):
    result = {}
    for path, sha in row["notice_sha256"].items():
        data = archive.read(path)
        if hashlib.sha256(data).hexdigest() != sha:
            raise RuntimeError("Notice differs from inventory: " + path)
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            try:
                text = data.decode("utf-16")
            except UnicodeError:
                continue
        if text.strip():
            result[path] = text
    return result


def source_assets(row, evidence, source_dir):
    candidates = row.get("source_candidates", [])
    if not candidates or row.get("source_plan_error"):
        raise ValueError(row.get("source_plan_error") or "no exact corresponding-source plan")
    assets = {}
    for source in candidates:
        result = source.get("verification", {})
        status = result.get("status")
        if row["component"].startswith("conda:"):
            captured = evidence.get("captured_recipe_files", {})
            if any(p not in captured for p in source.get("patches", [])):
                raise ValueError("actual recipe patch bytes missing")
        if status == "recipe-local-source":
            continue
        if status not in {"archive-hash-verified", "git-commit-verified"}:
            raise ValueError("source not strongly verified: " + str(status))
        name = result.get("asset")
        if not name or c.relative_path(name).name != name:
            raise ValueError("verified source archive missing")
        path = source_dir / name
        if not path.is_file() or c.digest(path) != result.get("sha256"):
            raise ValueError("verified source bytes missing or changed")
        assets[name] = result["sha256"]
    return assets


def nonbundled(row, item, runner, record, provenance):
    key = row["component"]
    if key == "runtime:vc14":
        from scripts.system_vc import assert_no_redistributables, forbidden_file, validate_prerequisite
        validate_prerequisite(item)
        if any(forbidden_file(p) for p in record["files"]):
            raise ValueError("Microsoft runtime binaries remain")
        return {"distribution": "system", "reason": "Verified external Microsoft runtime prerequisite"}
    if key.startswith("conda:") and runner == "windows-2022":
        # This exact packaging route uses separately locked private CPython,
        # wheels and source SDK. It never copies its cross-test conda prefix.
        if record["review"]["components"].get("runtime:python") and not any(
                p.startswith(("_internal/", "Library/", "conda-meta/")) for p in record["review"]["payload_paths"]):
            return {"distribution": "build-only", "reason": "Windows cross-test prefix is not the packaged private runtime"}
    if key.startswith("conda:") and item["name"] in BUILD_TOOLS:
        if row.get("owned_input_files") == []:
            return {"distribution": "build-only", "reason": "General-purpose build tool; no recorded staging or freezing input"}
    if key.startswith("conda:") and item["name"] not in CORE_CONDA:
        roles = row.get("package_file_roles")
        if roles and roles["all"] == 0 and row.get("owned_input_files") == []:
            return {"distribution": "build-only", "reason": "Metadata-only dependency package with no owned files"}
    return None


def decision_for(row, item, runner, record, provenance, texts, sources_dir):
    key = row["component"]
    skipped = nonbundled(row, item, runner, record, provenance)
    if skipped:
        return skipped, {}
    if not texts:
        raise ValueError("actual license/attribution text missing")
    # Custom and embedded grants require specifically supported evidence.
    # In particular a commercial-only notice is not a Qt community grant.
    choice = row.get("license_choice")
    if key in EXACT_GRANTS:
        license_id, sha = EXACT_GRANTS[key]
        if sha not in row["notice_sha256"].values():
            raise ValueError("reviewed exact license text changed")
        choice = license_choices(license_id)
    elif key == "source:openusd":
        if item.get("sha") != "2095fafafd033fa23386d7ec6d58c7cc33974518" or "4d6e8e3a9bd0104e10c48e3bc6af2f0976448a70a377d20cef674740f96f4452" not in row["notice_sha256"].values():
            raise ValueError("OpenUSD source pin or TOST notice changed")
        # Reviewed this pinned tree: RapidJSON jsonchecker is absent; retain the
        # exact TOST/third-party text and provide the source and project patches.
        choice = {"selected": "Tomorrow Open Source Technology License 1.0", "obligation": "source"}
    elif key == "tool:inno":
        if INNO_GRANT not in row["notice_sha256"].values():
            raise ValueError("installer-engine license text changed")
        # The unmodified official setup engine is expressly redistributable.
        # Preserve the publisher notice; this is not an application relicensing.
        choice = {"selected": "Inno Setup License", "obligation": "notice"}
    elif row["status"] not in {"notice-only-candidate", "source-or-license-choice-required"}:
        raise ValueError("; ".join(row["requirements"]) or row["status"])
    if key.startswith(("wheel:pyside", "wheel:shiboken")):
        raise ValueError("Qt/PySide wheel module provenance and full LGPL/GPL notices still required")
    if not choice:
        raise ValueError("unresolved license expression")
    if key.startswith("conda:"):
        ev = provenance.get("conda", {}).get(key, {})
        if ev.get("status") != "exact-prefix-record" or not c.HEX.fullmatch(item.get("sha256") or ""):
            raise ValueError("exact conda package provenance missing")
    # The accepted SPDX branch must be a real grant in the package evidence;
    # a license expression never substitutes for an observed text.
    license_id = choice["selected"]
    decision = {"distribution": "bundled", "reason":
        "Conservative redistribution coverage of exact package and observed grant; " +
        ("recorded staging/freezing input" if row.get("owned_input_files") else "possible embedded/header/runtime component"),
        "license": license_id, "spdx": None if key in {"source:openusd", "tool:inno"} else license_id, "sources": []}
    assets = {}
    if key == "source:cycles":
        decision["sources"] = [f"source-cycles-{runner}.tar.gz"]
    elif choice["obligation"] == "source" or key == "source:openvdb":
        ev = provenance.get("conda", {}).get(key, {})
        assets = source_assets(row, ev, sources_dir)
        decision["sources"] = sorted(assets)
        if key.startswith("conda:"):
            if not ev.get("captured_recipe_files") or set(ev["captured_recipe_files"]) != set(ev.get("recipe_files", {})):
                raise ValueError("complete recipe/patch/script evidence missing")
            # Exact recipe ZIP is added to sources by compile_policy.
            decision["needs_recipe"] = True
        if "LGPL" in license_id or "qt6-main" in key or "pyside6" in key:
            # Only automatic for demonstrably shared libraries. Any static
            # or unclear relinking scenario remains a specific exception.
            owned = row.get("owned_input_files") or []
            if not any(".so" in p or p.endswith(".dylib") for p in owned):
                raise ValueError("shared-library replacement route is not established")
            decision["relinking"] = "README.md"
    return decision, assets


def compile_policy(directories, audit, output, root=c.ROOT):
    from scripts.redistribution_audit import checked_evidence
    inputs = c.inputs(root)
    expected = c.canonical_digest(inputs)
    policy = {"schema": 2, "generation": "automatic-evidence-v1",
              "review_url": "https://github.com/zkamiyama/OptimizeVDB/blob/main/docs/rc-release.md",
              "inputs_sha256": expected, "platforms": {}, "materials": {}, "sources": {}}
    staging = output / "auto-policy-staging"
    materials = staging / "materials"
    materials.mkdir(parents=True, exist_ok=True)
    sources_dir = output / "source-candidates"
    blockers = []
    for directory in directories:
        record, _, provenance = checked_evidence(directory, expected)
        review = record["review"]
        runner = review["runner"]
        rows = {r["component"]: r for r in audit["platforms"][runner]["components"]}
        if set(rows) != set(review["components"]):
            raise RuntimeError("Audit component coverage mismatch")
        entry = {"inventory_sha256": record["inventory_sha256"], "decisions": {}}
        policy["platforms"][runner] = entry
        with zipfile.ZipFile(directory / "dist/observed-notices.zip") as archive:
            for key, item in sorted(review["components"].items()):
                row = rows[key]
                try:
                    texts = notice_texts(archive, row)
                    decision, assets = decision_for(row, item, runner, record, provenance, texts, sources_dir)
                    if decision["distribution"] == "bundled":
                        name = f"{runner}/{key.replace(':', '-')}.txt"
                        path = materials / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text("\n\n".join(f"----- {p} -----\n{text}" for p, text in sorted(texts.items()))+"\n",
                                        encoding="utf-8")
                        policy["materials"][name] = c.digest(path)
                        decision["notice"] = name
                        if decision.pop("needs_recipe", False):
                            _, label, package = key.split(":")
                            recipes = directory / "dist/audit-recipes.zip"
                            recipe_out = staging / "recipe-assets"
                            recipe_out.mkdir(exist_ok=True)
                            temp = recipe_out / "recipe.zip"
                            with zipfile.ZipFile(recipes) as src, zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as dst:
                                for relative in sorted(provenance["conda"][key]["captured_recipe_files"]):
                                    path_in_zip = f"{label}/{package}/{relative}"
                                    # Store exact text file bytes and original relative paths.
                                    dst.writestr(relative, src.read(path_in_zip))
                            sha = c.digest(temp)
                            asset = "source-reviewed-recipe-" + sha + ".zip"
                            temp.replace(recipe_out / asset)
                            assets[asset] = sha
                            decision["sources"].append(asset)
                    for name, sha in assets.items():
                        policy["sources"][name] = {"sha256": sha, "origin": "verified-audit-artifact"}
                    entry["decisions"][key] = decision
                except (ValueError, RuntimeError, KeyError, OSError) as exc:
                    blockers.append({"runner": runner, "component": key, "reason": str(exc)})
        for label, paths in provenance.get("unattributed_inputs", {}).items():
            if paths:
                blockers.append({"runner": runner, "component": f"unattributed:{label}",
                                 "reason": "staging inputs not attributed to an exact package", "paths": paths})
    # Automatic rules cannot conclude a missing source or an unclassified
    # actual component is compliant. Preserve candidates only in the report.
    c.write(output / "auto-policy-blockers.json", blockers)
    if blockers:
        shutil.rmtree(staging)
        return {"status": "blocked", "blockers": blockers}
    readme = materials / "README.md"
    readme.write_text(
        "# Third-party redistribution materials\n\n"
        "The accompanying notices retain the applicable grants and copyrights. "
        "The corresponding-source assets include the exact upstream archives and "
        "recorded build recipes/patches. The project source includes the build and "
        "installation scripts. The patched Cycles source is provided separately per platform.\n\n"
        "For LGPL shared libraries, close OptimizeVDB, retain a backup, rebuild the "
        "library with its corresponding recipe for the same ABI and target, and "
        "replace its shared-library file in the installed _internal, renderer or "
        "native directory. The LGPL permits debugging modifications; no license "
        "condition of OptimizeVDB prohibits such reverse engineering. Rebuild the "
        "application from the provided project source if necessary.\n", encoding="utf-8")
    policy["materials"]["README.md"] = c.digest(readme)
    # Reuse the existing strict release verifier. No new bypass for generated policies.
    for directory in directories:
        record, _, _ = checked_evidence(directory, expected)
        c.validate_inventory(record, record["review"]["runner"], policy)
    archive_dir = staging / "sources"
    archive_dir.mkdir()
    for name, item in policy["sources"].items():
        source = sources_dir / name
        if not source.is_file():
            source = staging / "recipe-assets" / name
        if not source.is_file() or c.digest(source) != item["sha256"]:
            raise RuntimeError("Source asset disappeared: " + name)
        shutil.copy2(source, archive_dir / name)
    c.verify_sources(policy, archive_dir)
    c.write(staging / "policy.json", policy)
    return {"status": "ready", "blockers": [], "policy_sha256": c.digest(staging / "policy.json")}
