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
import tarfile
import re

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


# Reviewed portfiles at the pinned vcpkg revision (including the applied
# opengl overlay). Changed recipes fail closed until inspected again.
BUILD_ONLY_PORTFILES = {
    "boost-uninstall": "eace5c0119f932e2d221c52dbd87d3a1cfe8ccfc",
    "opengl": "d43ef7e651b1230907d818c1001d64976fd624e0",
    "opengl-registry": "9a9e9cdd0e61f6b55176f856a574e35c0a32efb9",
}


def reviewed_windows_build_only_port(row, item, runner, record):
    name = item.get("name")
    port = row.get("vcpkg_provenance") or {}
    if (runner != "windows-2022" or name not in BUILD_ONLY_PORTFILES
            or row["component"] != "vcpkg:" + name
            or port.get("status") != "matched-port"
            or port.get("portfile_blob") != BUILD_ONLY_PORTFILES[name]):
        return False
    for path in record["review"]["payload_paths"]:
        p = path.casefold()
        # Only the known Cycles kernel/util runtime source directories are
        # allowed to contain headers. These are not vcpkg's SDK include tree.
        cycles = p.startswith(("sdk/source/kernel/", "sdk/source/util/"))
        if p.startswith("sdk/") and (
                p.startswith("sdk/include/") or p.endswith((".lib", ".a", ".obj", ".o"))
                or (not cycles and p.endswith((".h", ".hpp", ".hxx", ".inl")))):
            return False
        # Even an accidentally relocated GL header, registry or CMake helper
        # must not silently be classified as absent.
        if (p.rsplit("/", 1)[-1] in {"gl.h", "glu.h", "glext.h", "glcorearb.h",
                "gl.xml", "glx.xml", "wgl.xml", "reg.py", "opengl32.lib", "glu32.lib",
                "opengl32.dll", "glu32.dll", "vcpkg-cmake-wrapper.cmake"}
                or re.search(r"/(?:gl|gles[23]?|glsc2?)/[^/]+\.h$", p)
                or "/share/opengl/" in p):
            return False
    return True


def nonbundled(row, item, runner, record, provenance):
    key = row["component"]
    if key == "runtime:vc14":
        from scripts.system_vc import assert_no_redistributables, forbidden_file, validate_prerequisite
        validate_prerequisite(item)
        if any(forbidden_file(p) for p in record["files"]):
            raise ValueError("Microsoft runtime binaries remain")
        return {"distribution": "system", "reason": "Verified external Microsoft runtime prerequisite"}
    if key in c.required_bundled_components(runner, record["review"]["components"]):
        return None
    if key.startswith("conda:") and runner == "windows-2022":
        # This exact packaging route uses separately locked private CPython,
        # wheels and source SDK. It never copies its cross-test conda prefix.
        if record["review"]["components"].get("runtime:python") and not any(
                p.startswith(("_internal/", "Library/", "conda-meta/")) for p in record["review"]["payload_paths"]):
            return {"distribution": "build-only", "reason": "Windows cross-test prefix is not the packaged private runtime"}
    if reviewed_windows_build_only_port(row, item, runner, record):
        return {"distribution": "build-only", "reason":
                "Exact reviewed build-only portfile; no port headers, registry, CMake helpers "
                "or SDK import libraries in installer (Cycles runtime sources are separate)"}
    if key.startswith("conda:") and runner != "windows-2022":
        ev = provenance.get("conda", {}).get(key, {})
        if ev.get("status") == "exact-prefix-record" and row.get("owned_input_files") == []:
            # A basename match is not provenance. The separately recorded
            # PyInstaller + relocated native input closure is the authority.
            # Still audit the separately built Cycles/native source entries.
            return {"distribution": "build-only", "reason":
                    "No conda-owned file in the exact frozen Python/native staging input closure"}
    if key.startswith("conda:") and item["name"] in BUILD_TOOLS:
        if row.get("owned_input_files") == []:
            return {"distribution": "build-only", "reason": "General-purpose build tool; no recorded staging or freezing input"}
    if key.startswith("conda:"):
        roles = row.get("package_file_roles")
        if roles and roles["all"] == 0 and row.get("owned_input_files") == []:
            return {"distribution": "build-only", "reason": "Metadata-only dependency package with no owned files"}
    return None


def _source_license_names(member):
    from pathlib import PurePosixPath
    p = PurePosixPath(member)
    name = p.name.casefold()
    if name in {"license", "license.txt", "license.md", "licence", "licence.txt",
                "copying", "copying.txt", "copying3", "copying.runtime",
                "copyright", "license.terms", "ftl.txt", "freetype.txt",
                "lgpl-3.0-only.txt", "gpl-3.0-only.txt",
                "lgpl-2.1-only.txt", "lgpl-2.1-or-later.txt"}:
        return True
    if "licenses" in [part.casefold() for part in p.parts] and name.endswith(
            (".txt", ".md")) and name.startswith(("lgpl", "gpl", "bsd", "mit", "apache")):
        return True
    return False


def upstream_license_texts(path):
    """Read only identified copyright/license documents in an exact verified
    source archive. Do not extract files, follow links, or run source scripts.
    """
    texts = {}
    total = 0
    def add(name, data):
        nonlocal total
        if not data or len(data) > 1024 * 1024:
            return
        try:
            decoded = data.decode("utf-8-sig")
        except UnicodeError:
            return
        total += len(data)
        if total > 24 * 1024 * 1024:
            raise ValueError("Excessive license documents in source archive")
        if decoded.strip():
            texts[name] = decoded
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                if not item.is_dir() and item.file_size <= 1024 * 1024 and _source_license_names(item.filename):
                    add(path.name + "/" + item.filename, archive.read(item))
    else:
        with tarfile.open(path, "r:*") as archive:
            for item in archive:
                if item.isfile() and item.size <= 1024 * 1024 and _source_license_names(item.name):
                    stream = archive.extractfile(item)
                    if stream is not None:
                        with stream:
                            add(path.name + "/" + item.name, stream.read())
    return texts


def verified_upstream_notices(row, directory, cache):
    """Supplement missing binary-package notice from the exact recipe-pinned
    upstream source, never from a guessed SPDX license string.
    """
    notices = {}
    for source in row.get("source_candidates", []):
        result = source.get("verification", {})
        if result.get("status") not in {"archive-hash-verified", "git-commit-verified"}:
            continue
        asset = result.get("asset")
        if not isinstance(asset, str):
            continue
        file = directory / asset
        if not file.is_file() or c.digest(file) != result.get("sha256"):
            raise ValueError("Original source proof changed before notice recovery")
        if result["sha256"] not in cache:
            cache[result["sha256"]] = upstream_license_texts(file)
        notices.update(cache[result["sha256"]])
    return notices


def split_freetype_notices(archive, row, item, record, provenance):
    """A conda-build split output may omit the parent's actual FTL notice.

    Reuse the original notice only from the same exact source and parent
    build recipe, with both package identities and captured files verified.
    """
    key = row["component"]
    if key not in {"conda:app:libfreetype6", "conda:renderer:libfreetype6"}:
        return {}
    from scripts.redistribution_audit import source_recipe
    review = record["review"]
    components = review["components"]
    conda = provenance.get("conda", {})
    target = conda.get(key, {})

    def exact(ev, package):
        return (ev.get("status") == "exact-prefix-record"
                and c.HEX.fullmatch(package.get("sha256") or "")
                and ev.get("package_sha256") == package["sha256"]
                and (license_choices(package.get("license")) or {}).get("selected") == "FTL")

    def parent(ev):
        names = ("parent/meta.yaml", "parent/build.sh")
        captured = ev.get("captured_recipe_files", {})
        files = ev.get("recipe_files", {})
        if all(c.HEX.fullmatch(captured.get(n) or "") and captured[n] == files.get(n)
               for n in names):
            return tuple(captured[n] for n in names)
        return None

    if not exact(target, item) or not parent(target):
        return {}
    sources, error = source_recipe(target, review["runner"])
    if error or not sources or not all(
            {"sha256", "sha512"} & source.get("hashes", {}).keys() for source in sources):
        return {}
    for sibling_key in ("conda:app:freetype", "conda:renderer:freetype"):
        sibling = components.get(sibling_key, {})
        ev = conda.get(sibling_key, {})
        if (sibling.get("version") != item["version"] or not exact(ev, sibling)
                or parent(ev) != parent(target)
                or source_recipe(ev, review["runner"]) != (sources, None)):
            continue
        paths = {p: h for p, h in c.component_notice_hashes(review, sibling_key).items()
                 if p.casefold().endswith("/docs/ftl.txt")}
        texts = notice_texts(archive, {"notice_sha256": paths})
        if texts and all("The FreeType Project LICENSE" in text and "Redistribution" in text
                         for text in texts.values()):
            return texts
    return {}


def verified_qt_wheel(row, item, texts, sources_dir, provenance):
    wheel = provenance.get("wheels", {}).get(row["component"], {})
    # The locked-wheel inventory records name/version/hash only; its SPDX
    # grant is in the separately extracted, hash-bound wheel METADATA.
    # Comparing it with item.get("license") rejects every real PyPI wheel.
    if (wheel.get("version") != item["version"]
            or wheel.get("name") != item["name"].casefold().replace("_", "-")
            or "LGPL-3.0-only" not in (wheel.get("license") or "")
            or not wheel.get("metadata_sha256")):
        raise ValueError("Wheel community license/locked version evidence missing")
    assets = source_assets(row, {}, sources_dir)
    if len(row.get("source_candidates", [])) != 2 or len(assets) < 2:
        raise ValueError("Official Qt and PySide source archives are incomplete")
    if not any("GNU LESSER GENERAL PUBLIC LICENSE" in content.upper()
               for content in texts.values()):
        raise ValueError("LGPLv3 terms missing from verified Qt source")
    if not any("pyside-setup" in candidate.get("urls", [""])[0] for candidate in row["source_candidates"]):
        raise ValueError("No exact PySide official source archive")
    if not any("qt-everywhere" in candidate.get("urls", [""])[0] for candidate in row["source_candidates"]):
        raise ValueError("No exact Qt official source archive")
    return assets


def decision_for(row, item, runner, record, provenance, texts, sources_dir):
    key = row["component"]
    if (key.startswith("conda:") and
            key in c.required_bundled_components(runner, record["review"]["components"])):
        ev = provenance.get("conda", {}).get(key, {})
        if (ev.get("status") != "exact-prefix-record"
                or not row.get("owned_input_files")
                or row["owned_input_files"] != ev.get("owned_input_files")):
            raise ValueError("Required bundled runtime lacks exact staging/freezing ownership")
    skipped = nonbundled(row, item, runner, record, provenance)
    if skipped:
        return skipped, {}
    # Missing binary-notice extraction is not a new license prohibition.
    # The caller supplements only hash-verified upstream license materials.
    if not texts and key != "conda:app:libsqlite":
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
    elif key in {"conda:renderer:openusd", "conda:renderer:libopensubdiv",
                 "vcpkg:opensubdiv"}:
        if key.endswith("openusd"):
            if "TOMORROW OPEN SOURCE TECHNOLOGY LICENSE" not in "\n".join(texts.values()).upper():
                raise ValueError("OpenUSD TOST and third-party terms missing")
            choice = {"selected": "LicenseRef-TOST-1.0", "obligation": "source"}
        else:
            if not any("TOMORROW OPEN SOURCE TECHNOLOGY LICENSE" in text.upper()
                       for text in texts.values()):
                raise ValueError("OpenSubdiv TOST license notice missing")
            choice = {"selected": "LicenseRef-TOST-1.0", "obligation": "notice"}
    elif key.startswith("conda:renderer:libgl") and item.get("license") == "LicenseRef-libglvnd":
        if not any("redistribution" in text.lower() or "permission" in text.lower()
                   for text in texts.values()):
            raise ValueError("libglvnd redistribution terms missing")
        choice = {"selected": "LicenseRef-libglvnd", "obligation": "notice"}
    elif key == "runtime:python":
        if not any("PYTHON SOFTWARE FOUNDATION" in text.upper() for text in texts.values()):
            raise ValueError("Python standalone PSF license document missing")
        choice = {"selected": "PSF-2.0", "obligation": "notice"}
    elif key in {"wheel:numpy", "wheel:psutil"}:
        if not row["notice_sha256"] or not row.get("license_choice"):
            raise ValueError("Locked wheel licenses and notices missing")
        choice = row["license_choice"]
    elif key.startswith(("wheel:pyside", "wheel:shiboken")):
        # LGPLv3 is the requested community-license option. Preserve official
        # wheel source, licenses and the ability to replace the DLLs.
        verified_qt_wheel(row, item, texts, sources_dir, provenance)
        choice = {"selected": "LGPL-3.0-only", "obligation": "source"}
    elif key == "conda:app:libsqlite":
        if item.get("license") != "blessing":
            raise ValueError("Unexpected SQLite license")
        # SQLite's public-domain blessing does not impose a corresponding
        # source obligation. Never require a source tarball just to accept
        # that verified package metadata and copyright status.
        texts["SQLite public domain"] = (
            "SQLite is in the public domain. The exact SQLite source and "
            "Conda recipe hash for this build are recorded in this release. "
            "Upstream project: https://www.sqlite.org/copyright.html")
        choice = {"selected": "LicenseRef-SQLite-Public-Domain", "obligation": "notice"}
    elif key.startswith("conda:") and item.get("license") == "TCL":
        if not any("copyright" in t.lower() for t in texts.values()):
            raise ValueError("Tcl/Tk copyright terms missing")
        choice = {"selected": "TCL", "obligation": "notice"}
    elif row["status"] == "license-evidence-required" and row.get("license_choice"):
        choice = row["license_choice"]
    elif key == "tool:inno":
        if INNO_GRANT not in row["notice_sha256"].values():
            raise ValueError("installer-engine license text changed")
        # The unmodified official setup engine is expressly redistributable.
        # Preserve the publisher notice; this is not an application relicensing.
        choice = {"selected": "Inno Setup License", "obligation": "notice"}
    elif row["status"] not in {"notice-only-candidate", "source-or-license-choice-required"}:
        raise ValueError("; ".join(row["requirements"]) or row["status"])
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
        "license": license_id, "spdx": None if license_id.startswith("LicenseRef-") or
            key in {"source:openusd", "tool:inno"} else license_id, "sources": []}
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
        if ("LGPL" in license_id or "qt6-main" in key or "pyside6" in key
                or key.startswith("wheel:shiboken")):
            # Only automatic for demonstrably shared libraries. Any static
            # or unclear relinking scenario remains a specific exception.
            owned = row.get("owned_input_files") or []
            if not key.startswith("wheel:") and not any(
                    ".so" in p or p.endswith(".dylib") for p in owned):
                raise ValueError("shared-library replacement route is not established")
            if key.startswith("wheel:") and not any(
                    p.lower().endswith((".dll", ".pyd")) and "pyside6/" in p.lower()
                    for p in record["review"]["payload_paths"]):
                raise ValueError("Replaceable PySide6 Qt dynamic libraries not found")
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
    extracted_notices = {}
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
                    # The binary package may omit license files despite its
                    # source tarball having an unmodified grant. Derive any
                    # supplemental texts exclusively from verified source.
                    if (not texts and key.startswith("conda:") and
                            row.get("owned_input_files")):
                        texts.update(split_freetype_notices(archive, row, item, record, provenance))
                        if not texts:
                            texts.update(verified_upstream_notices(row, sources_dir, extracted_notices))
                    if key.startswith(("wheel:pyside", "wheel:shiboken")):
                        texts.update(verified_upstream_notices(row, sources_dir, extracted_notices))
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
        "application from the provided project source if necessary.\n\n"
        "This software is based in part on the work of the FreeType Team "
        "(https://freetype.org).\n", encoding="utf-8")
    policy["materials"]["README.md"] = c.digest(readme)
    # Reuse the existing strict release verifier. No new bypass for generated policies.
    for directory in directories:
        record, _, _ = checked_evidence(directory, expected)
        runner = record["review"]["runner"]
        try:
            c.validate_inventory(record, runner, policy)
        except (RuntimeError, ValueError, KeyError) as exc:
            blockers.append({"runner": runner, "component": "policy:inventory",
                             "reason": str(exc)})
    if blockers:
        # Preserve every platform's validation failures in the audit artifact;
        # do not leave a misleading empty blocker list or a publishable policy.
        c.write(output / "auto-policy-blockers.json", blockers)
        shutil.rmtree(staging)
        return {"status": "blocked", "blockers": blockers}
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
