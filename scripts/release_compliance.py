"""Redistribution evidence and reusable, fail-closed owner review.

A lock or an SPDX label is not legal clearance. Review the observed candidate
components (including conservative build-only candidates) and the staged
payload layout. The checked-in policy and actual evidence authorize publication.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
from urllib.parse import urlparse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RUNNERS = ("ubuntu-24.04", "windows-2022", "macos-15")
HEX = re.compile(r"[0-9a-f]{64}")
POLICY = Path("packaging/rc-compliance/policy.json")
MATERIALS = POLICY.parent / "materials"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def canonical_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def relative_path(name):
    p = PurePosixPath(name)
    require(bool(name) and p.as_posix() == name and not p.is_absolute()
            and ".." not in p.parts and "\\" not in name and ":" not in name,
            f"Unsafe relative path: {name}")
    return Path(*p.parts)


def inputs(root=ROOT):
    # Do not include the application version/tag or generated binaries. Any
    # dependency pin, upstream patch or distribution recipe change is reviewed.
    names = [
        "pixi.lock", "renderer/pixi.lock", "renderer/cycles-pin.txt",
        "sdk/sources.json", "sdk/vcpkg.json", "sdk/windows-toolchain.json",
        "packaging/python-runtime-win64.json", "packaging/windows.iss",
        "packaging/OptimizeVDB.spec", "packaging/runtime_deps.cmake",
        "scripts/build_sdk.py", "scripts/native_stage.py", "scripts/package.py",
        "scripts/python_runtime.py", "scripts/vc_runtime.py", "scripts/system_vc.py",
        "packaging/vc-runtime.ps1",
        "scripts/release_compliance.py", "scripts/rc_release.py",
        "scripts/redistribution_audit.py", "scripts/audit_provenance.py", "scripts/license_rules.py",
        "scripts/auto_release_policy.py",
        "scripts/cross_windows.py", "scripts/cross_artifact.py",
        "scripts/native_bundle.py", "renderer/build.py",
        "scripts/package_environment.py", "scripts/windows_dependencies.py",
        "scripts/deb_dependencies.py", "packaging/windows-utf8.manifest",
        "LICENSE", "LICENSING.md",
    ]
    paths = [root / name for name in names]
    paths += sorted(p for folder in ("patches", "sdk/toolchains", "sdk/triplets")
                    for p in (root / folder).rglob("*") if p.is_file())
    require(all(p.is_file() for p in paths), "Missing redistribution input")
    return {p.relative_to(root).as_posix():
            hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            for p in paths}


def license_file(path):
    name = path.name.casefold()
    if path.suffix.casefold() not in {"", ".txt", ".md", ".rst", ".html", ".htm", ".pdf", ".license"}:
        return False
    parts = [part.casefold() for part in path.parts]
    return (name == "copyright" or name.startswith(("license", "licence", "copying", "notice"))
            or "-license" in name or any(part in {"licenses", "conda-licenses", "sdk-licenses"}
                                         for part in parts))


def collect_conda_notices(prefix, dest, label):
    """Use the resolved package cache, never guessed upstream license text."""
    for meta in sorted((prefix / "conda-meta").glob("*.json")):
        d = read(meta)
        name = d.get("name", "")
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", name), "Invalid conda package name")
        link = d.get("link") or {}
        source = d.get("extracted_package_dir") or link.get("source")
        if not source:
            continue  # Record absent notices for review; do not invent them.
        info = Path(source) / "info"
        licenses = info / "licenses"
        # Conda supports both the legacy info/license.txt and info/licenses.
        # A missing cache/notice is an audit gap, never a permissive grant.
        if licenses.is_dir():
            for path in sorted(licenses.rglob("*")):
                if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(licenses.resolve()):
                    target = dest / label / name / path.relative_to(licenses)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
        legacy = info / "license.txt"
        if legacy.is_file() and not legacy.is_symlink():
            target = dest / label / name / "legacy-info-license.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(legacy, target)


def vcpkg_components(path):
    result = {}
    for paragraph in path.read_text(encoding="utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if ": " in line and not line.startswith((" ", "\t")))
        if (fields.get("Architecture") != "ovdb-x64-windows-clang"
                or fields.get("Status", "").split()[-1:] != ["installed"]):
            continue
        name = fields["Package"]
        item = result.setdefault(name, {"name": name, "version": fields.get("Version", ""),
                                         "port_version": fields.get("Port-Version", "0"), "features": []})
        if fields.get("Feature"):
            item["features"].append(fields["Feature"])
        if fields.get("Version"):
            item["version"] = fields["Version"]
        if fields.get("Port-Version"):
            item["port_version"] = fields["Port-Version"]
    require(result and all(item["version"] for item in result.values()),
            "Missing exact target vcpkg package versions")
    for item in result.values():
        item["features"] = sorted(set(item["features"]))
    return result


def payload_inventory(app):
    result = {}
    for path in sorted(app.rglob("*")):
        relative = path.relative_to(app).as_posix()
        parts = tuple(p.casefold() for p in path.relative_to(app).parts)
        require("windows kits" not in parts and not any(
            parts[i:i+3] == ("vc", "tools", "msvc") for i in range(len(parts))),
            f"Microsoft development SDK in installer: {relative}")
        require(not any(p in {"windows-sdk-headers.vfs.json", "windows-sdk-libraries.vfs.json",
                              "xwin", "sysroot"} for p in parts),
                f"Development sysroot in installer: {relative}")
        if parts and parts[0] == "sdk":
            require(path.suffix.casefold() not in {".lib", ".a", ".obj", ".o", ".pdb", ".exp"}
                    and not any(p == "include" for p in parts),
                    f"Development-only SDK file in installer: {relative}")
        if path.is_symlink():
            require(path.resolve().is_relative_to(app.resolve()) and path.exists(),
                    f"Escaping or broken payload link: {relative}")
            result[relative] = {"symlink": os.readlink(path)}
        elif path.is_file():
            result[relative] = {"sha256": digest(path), "bytes": path.stat().st_size}
    require(result, "Empty installer payload")
    return result


def inno_installation(candidate):
    """Resolve a real, complete compiler installation, not a PATH shim.

    The current windows.iss uses the standard x86 Setup/SetupLdr engines,
    even for an x64 application. Compare Windows filenames case-insensitively,
    but return the actual on-disk ISCC path for hashing and invocation.
    """
    candidate = Path(candidate).resolve()
    require(candidate.is_file() and candidate.name.casefold() == "iscc.exe",
            f"Not an Inno Setup compiler: {candidate}")
    files = {}
    for path in sorted(candidate.parent.iterdir()):
        if path.is_file():
            key = path.name.casefold()
            require(key not in files, f"Ambiguous Inno Setup filename: {path}")
            files[key] = path
    required = {"iscc.exe", "iscmplr.dll", "ispp.dll", "setup.e32", "setupldr.e32", "default.isl"}
    missing = sorted(name for name in required
                     if name not in files or files[name].stat().st_size == 0)
    require(not missing, f"Incomplete Inno Setup installation at {candidate.parent}: {', '.join(missing)}")
    return files["iscc.exe"]


def find_inno_compiler():
    candidates = []
    path = shutil.which("ISCC.exe")
    if path:
        candidates.append(Path(path))
    # Chocolatey can put an ISCC shim on PATH. Both x86 and x64 editions
    # can be installed in either of these roots; support per-user installs.
    roots = [Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
             Path(os.environ.get("ProgramFiles", r"C:\Program Files"))]
    if os.environ.get("ProgramW6432"):
        roots.append(Path(os.environ["ProgramW6432"]))
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    for root in roots:
        for version in (6, 7):
            candidates.append(root / f"Inno Setup {version}" / "ISCC.exe")
    failures = []
    for candidate in dict.fromkeys(candidates):
        if not candidate.is_file():
            continue
        try:
            return inno_installation(candidate)
        except RuntimeError as exc:
            failures.append(str(exc))
    raise RuntimeError("Install a complete Inno Setup 6 or 7 distribution. "
                       + ("; ".join(failures) if failures else
                          "No ISCC.exe found on PATH or in standard install directories."))


def inno_inventory(inno):
    compiler = inno_installation(inno)
    root = compiler.parent
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        # The machine-specific uninstaller is not an input to ISCC.
        if re.fullmatch(r"unins[0-9]+\.(?:exe|dat|msg)", path.name, re.I):
            continue
        if (path.suffix.casefold() in {".exe", ".dll", ".e32", ".e64", ".isl", ".bin",
                                      ".iss", ".issig", ".ispublickey", ".bmp", ".ico"}
                or license_file(path.relative_to(root))):
            key = relative.casefold()
            require(key not in files, f"Ambiguous Inno Setup provenance path: {relative}")
            require(path.resolve().is_relative_to(root.resolve()),
                    f"Inno Setup input escapes installation: {path}")
            files[key] = digest(path)
    return {"name": "Inno Setup (installer engine)", "files": files}


def collect_inno_notices(inno, dest):
    root = inno_installation(inno).parent
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink() and license_file(path.relative_to(root)):
            require(path.resolve().is_relative_to(root.resolve()),
                    f"Inno Setup notice escapes installation: {path}")
            target = dest / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def snapshot(app, runner, root=ROOT, inno=None):
    require(runner in RUNNERS, "Unknown release platform")
    notices = app / "notices"
    components = {}
    labels = ("app",) if runner == "windows-2022" else ("app", "renderer")
    for label in labels:
        records = read(notices / f"{label}-dependencies.json")
        require(isinstance(records, list) and records, f"Missing {label} dependency inventory")
        for d in records:
            name = d.get("name")
            require(name and d.get("version") and d.get("url"), "Incomplete conda provenance")
            key = f"conda:{label}:{name}"
            require(key not in components, f"Duplicate component: {key}")
            components[key] = d
    components["source:cycles"] = {
        "name": "Cycles/hdCycles", "revision": (root / "renderer/cycles-pin.txt").read_text().strip(),
        "url": "https://github.com/blender/cycles", "patch_stack": "cycles+cycles_sdk"
        if runner == "windows-2022" else "cycles"}
    if runner == "windows-2022":
        pins = read(root / "sdk/sources.json")
        for key in ("openvdb", "openusd"):
            components[f"source:{key}"] = dict(pins[key], name=key)
        for name, d in vcpkg_components(notices / "vcpkg-status.txt").items():
            components[f"vcpkg:{name}"] = d
        lock = read(notices / "python-runtime-win64.json")
        components["runtime:python"] = dict(lock["python"], name="CPython (Python Build Standalone)")
        for name, d in lock["wheels"].items():
            components[f"wheel:{name.casefold()}"] = dict(d, name=name)
        from scripts.system_vc import assert_no_redistributables, validate_prerequisite, MANIFEST
        assert_no_redistributables(app)
        runtime = validate_prerequisite(read(notices / MANIFEST))
        require(read(notices / "sdk-runtime.json")["vc_runtime"] == runtime,
                "SDK prerequisite differs from installer prerequisite")
        require(read(notices / "python-runtime-manifest.json")["external_vc"] == runtime,
                "Python prerequisite differs from installer prerequisite")
        components["runtime:vc14"] = dict(runtime, name="Microsoft VC14 runtime (system prerequisite)")
        require(inno is not None, "Missing exact Inno Setup compiler")
        components["tool:inno"] = inno_inventory(inno)

    files = payload_inventory(app)
    licenses = {name: value["sha256"] for name, value in files.items()
                if "sha256" in value and license_file(PurePosixPath(name))}
    require(licenses, "No observed license texts")
    observed = {
        "runner": runner, "inputs_sha256": canonical_digest(inputs(root)),
        "components": components, "observed_license_files": licenses,
        # File content hashes are retained separately as evidence. Rebuilding
        # our own application need not invalidate a dependency review.
        "payload_paths": sorted(name for name in files if not name.startswith("notices/")),
    }
    return {"schema": 2, "review": observed,
            "inventory_sha256": canonical_digest(observed), "files": files}


def load_policy(root=ROOT, raw=None):
    path = root / POLICY
    require(path.is_file(), "No reviewed schema-2 redistribution policy; see docs/rc-release.md")
    # The candidate checkout already binds the policy to the release commit.
    # No duplicated mutable Actions approval variable or per-release click.
    if raw is not None:
        require(isinstance(raw, str) and HEX.fullmatch(raw), "No reviewed policy SHA-256")
        require(digest(path) == raw, "Explicit policy SHA-256 differs")
    policy = read(path)
    require(policy.get("schema") == 2, "Legacy redistribution approval is not accepted")
    url = urlparse(policy.get("review_url", ""))
    require(url.scheme == "https" and bool(url.netloc), "Missing HTTPS owner review record")
    current_inputs = inputs(root)
    current_hash = canonical_digest(current_inputs)
    baseline_hash = policy.get("inputs_sha256")
    if "renewal" in policy:
        baseline_inputs = policy["renewal"].get("input_files")
        require(isinstance(baseline_inputs, dict)
                and canonical_digest(baseline_inputs) == baseline_hash,
                "Invalid approved renewal input baseline")
        require(set(current_inputs) == set(baseline_inputs),
                "Redistribution input set changed")
        changed = {name for name in current_inputs if current_inputs[name] != baseline_inputs[name]}
        # Only conda lock changes may be evaluated automatically. Recipe,
        # source pin, patch, packager and policy-engine changes require review.
        require(changed <= {"pixi.lock", "renderer/pixi.lock"},
                "Redistribution recipes/patches changed; review required")
        # This is an in-memory effective view of the approved policy, not
        # another approval, and is reproducible on every runner.
        policy["approved_inputs_sha256"] = baseline_hash
        policy["inputs_sha256"] = current_hash
    else:
        require(baseline_hash == current_hash,
                "Redistribution inputs changed; review new dependency pins/patches")
    platforms = policy.get("platforms", {})
    require(set(platforms) == set(RUNNERS), "Review must cover all three platforms")
    for runner, entry in platforms.items():
        require(HEX.fullmatch(entry.get("inventory_sha256", "")) and
                isinstance(entry.get("decisions"), dict) and entry["decisions"],
                f"Missing reviewed inventory/decisions: {runner}")
    materials = policy.get("materials", {})
    require(isinstance(materials, dict) and "README.md" in materials,
            "Missing reviewed notices/relinking instructions")
    for name, sha in materials.items():
        material = root / MATERIALS / relative_path(name)
        require(HEX.fullmatch(sha) and material.is_file() and not material.is_symlink()
                and material.resolve().is_relative_to((root / MATERIALS).resolve())
                and material.stat().st_size > 0 and digest(material) == sha,
                f"Missing or changed reviewed material: {name}")
    sources = policy.get("sources", {})
    require(isinstance(sources, dict) and sources, "Missing reviewed source asset list")
    for name, item in sources.items():
        require(re.fullmatch(r"source-reviewed-[A-Za-z0-9_.-]+\.(?:zip|tar\.gz|tar\.xz|tar\.bz2)", name)
                and HEX.fullmatch(item.get("sha256", "")), f"Invalid source asset: {name}")
        if item.get("origin") == "verified-audit-artifact":
            require(policy.get("generation") == "automatic-evidence-v1",
                    "Generated source asset requires an automatic evidence policy")
        else:
            url = urlparse(item.get("url", ""))
            require(url.scheme == "https" and bool(url.netloc) and not url.username,
                    f"Source asset must use public HTTPS: {name}")
    return policy


# Deliberately small, notice-only SPDX set. No OR/AND expression, exception,
# copyleft, patent/custom or proprietary inference from package names.
NOTICE_ONLY = frozenset({"0BSD", "MIT", "BSD-2-Clause", "BSD-3-Clause",
                         "BSL-1.0", "ISC", "Zlib", "Apache-2.0"})


def component_notice_hashes(review, key):
    if key.startswith("conda:"):
        _, label, name = key.split(":")
        prefix = f"notices/conda-licenses/{label}/{name}/"
    elif key.startswith("vcpkg:"):
        prefix = "notices/sdk-licenses/vcpkg/" + key.split(":", 1)[1] + "/"
    else:
        return {}
    return {path: sha for path, sha in review["observed_license_files"].items()
            if path.startswith(prefix)}


def conda_update_allowed(before, after, decision, old_review, new_review, key):
    """Reuse a reviewed grant only for the same conda component/license.

    A reviewed rule opts in per component, not globally by SPDX string.
    Preserve all actual observed notices, distribution shape and all other
    provenance. Source-required, embedded/ambiguous and vendor decisions
    are not eligible for this fast path.
    """
    if (not key.startswith("conda:") or decision.get("auto_update") is not True
            or decision.get("distribution") != "bundled"
            or decision.get("license") not in NOTICE_ONLY
            or before.get("license") != after.get("license")
            or after.get("license") != decision.get("license")
            or decision.get("sources") or decision.get("relinking")):
        return False
    notices = component_notice_hashes(old_review, key)
    if not notices or notices != component_notice_hashes(new_review, key):
        return False
    fields = {"version", "build", "sha256", "md5", "url"}
    if {k: v for k, v in before.items() if k not in fields} != {
            k: v for k, v in after.items() if k not in fields}:
        return False
    for item in (before, after):
        if not HEX.fullmatch(item.get("sha256") or "") or not item.get("version") or not item.get("build"):
            return False
        url = urlparse(item.get("url") or "")
        if (url.scheme != "https" or url.netloc != "conda.anaconda.org"
                or url.query or url.fragment or not url.path.startswith("/conda-forge/")):
            return False
        stem = f"{item['name']}-{item['version']}-{item['build']}"
        if Path(url.path).name not in {stem + ".conda", stem + ".tar.bz2"}:
            return False
    return (urlparse(before["url"]).path.rsplit("/", 1)[0]
            == urlparse(after["url"]).path.rsplit("/", 1)[0])


def validate_renewal(record, entry, policy):
    review = record["review"]
    previous = entry.get("baseline_review")
    require("renewal" in policy and isinstance(previous, dict)
            and canonical_digest(previous) == entry["inventory_sha256"]
            and previous["inputs_sha256"] == policy["approved_inputs_sha256"],
            f"Unreviewed component/notice/payload change: {review['runner']}")
    # Any added/removed file or changed license text is an exception. Compare
    # full review records after removing only the explicitly allowed fields.
    mutable = {"inputs_sha256", "components"}
    require({k: v for k, v in previous.items() if k not in mutable} ==
            {k: v for k, v in review.items() if k not in mutable},
            "Observed license text or payload layout changed")
    require(set(previous["components"]) == set(review["components"]),
            "Added or removed redistribution candidate")
    for key, before in previous["components"].items():
        after = review["components"][key]
        if before == after:
            continue
        require(conda_update_allowed(before, after, entry["decisions"].get(key, {}),
                                     previous, review, key),
                f"Unreviewed dependency or source obligation change: {key}")


def required_bundled_components(runner, components):
    """Required runtime roles, not every environment that installs a package.

    The renderer uses its own OpenUSD/OpenVDB closure, not the Qt GUI.
    PyInstaller is embedded in the app; its analysis-only hooks package is
    not necessarily distributed. Optional candidates still need a complete
    reviewed decision based on the actual staging/freezing evidence.
    """
    require(runner in RUNNERS, "Unknown release platform")
    required = {"source:cycles"}
    if runner == "windows-2022":
        required |= {"source:openvdb", "source:openusd", "runtime:python", "tool:inno"}
        required |= {key for key in components if key.startswith("wheel:")}
    else:
        required |= {"conda:app:openvdb", "conda:renderer:openvdb",
                     "conda:renderer:openusd", "conda:app:qt6-main",
                     "conda:app:pyside6", "conda:app:pyinstaller"}
    return required


def validate_inventory(record, runner, policy):
    review = record["review"]
    require(record.get("schema") == 2 and review["runner"] == runner
            and review["inputs_sha256"] == policy["inputs_sha256"]
            and record.get("inventory_sha256") == canonical_digest(review),
            "Malformed or mixed redistribution inventory")
    entry = policy["platforms"][runner]
    if entry["inventory_sha256"] != record["inventory_sha256"]:
        validate_renewal(record, entry, policy)
    decisions = entry["decisions"]
    require(set(decisions) == set(review["components"]), "Review does not cover all candidate components")
    cycle = f"source-cycles-{runner}.tar.gz"
    mandatory = required_bundled_components(runner, review["components"])
    if runner == "windows-2022":
        from scripts.system_vc import forbidden_file, validate_prerequisite
        require("runtime:vc14" in review["components"], "Missing system VC runtime prerequisite")
        validate_prerequisite(review["components"]["runtime:vc14"])
        require(decisions["runtime:vc14"].get("distribution") == "system",
                "Microsoft VC runtime must be a system prerequisite, never bundled")
        require(not any(forbidden_file(path) for path in record["files"]),
                "Microsoft runtime binaries in distribution inventory")
        # The Windows cross-test environment is not the packaged Python tree.
        for key in ("conda:app:vc14_runtime", "conda:app:vc", "conda:app:vcomp14", "conda:app:ucrt"):
            if key in decisions:
                require(decisions[key].get("distribution") != "bundled",
                        f"Microsoft runtime test package must not be bundled: {key}")
    require(mandatory <= set(review["components"]),
            "Missing required bundled components: " + ", ".join(sorted(mandatory - set(review["components"]))))
    for key, decision in decisions.items():
        disposition = decision.get("distribution")
        require(disposition in ("bundled", "build-only", "system")
                and isinstance(decision.get("reason"), str) and decision["reason"].strip(),
                f"Missing distribution decision/reason: {key}")
        require(key not in mandatory or disposition == "bundled", f"Required bundled component: {key}")
        if disposition != "bundled":
            continue
        license_id = decision.get("license", "")
        require(isinstance(license_id, str) and license_id.strip()
                and license_id not in {"NOASSERTION", "NONE", "UNKNOWN"},
                f"Missing reviewed license: {key}")
        notice = decision.get("notice")
        require(notice in policy["materials"], f"Missing reviewed license/notice: {key}")
        sources = decision.get("sources", [])
        require(isinstance(sources, list) and all(
            s in policy["sources"] or (key == "source:cycles" and s == cycle) for s in sources),
            f"Unknown corresponding-source asset: {key}")
        qt = bool(re.search(r"(^|[:_-])(qt[56]?|pyside[26]?|shiboken[26]?)([:_-]|$)", key, re.I))
        if "GPL" in license_id.upper() or qt:
            require(sources, f"Missing corresponding source: {key}")
        if qt or "LGPL" in license_id.upper():
            require(decision.get("relinking") in policy["materials"],
                    f"Missing reviewed replacement/relinking instructions: {key}")
        if key == "source:cycles":
            require(cycle in sources, "Cycles source must match the actual platform patch stack")
    return decisions


def spdx(record, decisions, candidate, root=ROOT):
    runner = record["review"]["runner"]
    packages = [{"name": "OptimizeVDB", "SPDXID": "SPDXRef-Product",
                 "downloadLocation": "NOASSERTION", "filesAnalyzed": False,
                 "licenseConcluded": "GPL-3.0-or-later", "licenseDeclared": "GPL-3.0-or-later",
                 "copyrightText": "NOASSERTION"}]
    relations = [{"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES",
                  "relatedSpdxElement": "SPDXRef-Product"}]
    extracted = []
    for i, (key, d) in enumerate(sorted(decisions.items())):
        if d["distribution"] != "bundled":
            continue
        c = record["review"]["components"][key]
        ident = f"SPDXRef-Component-{i}"
        # Use the reviewer-supplied SPDX expression, or a LicenseRef with
        # the exact reviewed UTF-8 terms for custom/vendor licenses.
        concluded = d.get("spdx")
        if not concluded:
            concluded = f"LicenseRef-Component-{i}"
            extracted.append({"licenseId": concluded, "name": d["license"],
                              "extractedText": (root / MATERIALS / relative_path(d["notice"])).read_text(encoding="utf-8")})
        require(isinstance(concluded, str) and concluded.strip() and concluded not in {"NONE", "NOASSERTION"},
                f"Invalid reviewed SPDX expression: {key}")
        pkg = {"name": c["name"], "SPDXID": ident,
               "downloadLocation": "NOASSERTION", "filesAnalyzed": False,
               "licenseConcluded": concluded, "licenseDeclared": "NOASSERTION",
               "copyrightText": "NOASSERTION",
               "comment": f"{key}; reviewed terms: {d['license']}; notice: {d['notice']}"}
        version = c.get("version") or c.get("revision") or c.get("sha")
        if version:
            pkg["versionInfo"] = str(version)
        packages.append(pkg)
        relations.append({"spdxElementId": "SPDXRef-Product", "relationshipType": "CONTAINS",
                          "relatedSpdxElement": ident})
    return {"spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0", "SPDXID": "SPDXRef-DOCUMENT",
            "name": f"OptimizeVDB-{runner}",
            "documentNamespace": f"https://github.com/zkamiyama/OptimizeVDB/spdx/{candidate}/{runner}",
            "creationInfo": {"created": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "creators": ["Tool: OptimizeVDB release_compliance"]},
            "packages": packages, "relationships": relations,
            "hasExtractedLicensingInfos": extracted}


def prepare(app, runner, prefixes, inno=None, release=False, root=ROOT):
    notices = app / "notices"
    for name in ("LICENSE", "LICENSING.md"):
        shutil.copy2(root / name, notices / name)
    for label, prefix in prefixes:
        collect_conda_notices(prefix, notices / "conda-licenses", label)
    if runner == "windows-2022":
        require(inno is not None, "Missing exact Inno Setup compiler")
        collect_inno_notices(inno, notices / "inno-licenses")
    record = snapshot(app, runner, root, inno)
    write(root / "dist/release-inventory.json", record)
    from scripts.audit_provenance import collect
    collect(app, runner, prefixes, record, root / "dist/audit-provenance.json")
    # Development review artifacts contain metadata and license texts only,
    # not executable payloads, import libraries or a development SDK.
    with zipfile.ZipFile(root / "dist/observed-notices.zip", "w",
                         compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(record["review"]["observed_license_files"]):
            archive.write(app / relative_path(name), name)
    if release:
        policy = load_policy(root)
        decisions = validate_inventory(record, runner, policy)
        for name in sorted(policy["materials"]):
            target = notices / "reviewed" / relative_path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / MATERIALS / relative_path(name), target)
        candidate = git(root, "rev-parse", "HEAD").strip()
        write(notices / "SBOM.spdx.json", spdx(record, decisions, candidate, root))
        shutil.copy2(root / POLICY, notices / "reviewed-policy.json")
    return record


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True, encoding="utf-8")


# Cycles uses Pixi/vcpkg dependencies in all qualified CPU builds
# (WITH_LIBS_PRECOMPILED=OFF). Upstream .gitmodules explicitly disables these
# ten platform binary repositories. They are not corresponding source.
CYCLES_PRECOMPILED_GITLINKS = frozenset({
    "lib/linux_x64", "lib/linux_arm64", "lib/macos_arm64",
    "lib/windows_x64", "lib/windows_arm64",
    "lib/legacy/linux_x64", "lib/legacy/macos_arm64", "lib/legacy/macos_x64",
    "lib/legacy/windows_x64", "lib/legacy/windows_arm64",
})


def cycles_precompiled_gitlinks(checkout):
    """Recognize only the reviewed, disabled binary repositories."""
    excluded = {}
    for line in git(checkout, "ls-files", "--stage", "-z").split("\0"):
        if not line:
            continue
        meta, name = line.split("\t", 1)
        mode, sha, stage = meta.split()
        if mode != "160000" or name not in CYCLES_PRECOMPILED_GITLINKS:
            continue
        require(stage == "0", "Unmerged precompiled gitlink")
        # Read the staged .gitmodules, not mutable local Git configuration.
        def setting(key):
            return git(checkout, "config", "--blob", ":.gitmodules",
                       "--get", f"submodule.{name}.{key}").strip()
        platform = name.rsplit("/", 1)[-1]
        require(setting("path") == name and setting("update") == "none"
                and setting("url") == f"https://projects.blender.org/blender/lib-{platform}.git",
                f"Precompiled submodule identity or update policy changed: {name}")
        path = checkout / relative_path(name)
        require(not path.is_symlink() and (not path.exists()
                or (path.is_dir() and not any(path.iterdir()))),
                f"Unexpected populated precompiled library checkout: {name}")
        excluded[name] = sha
    return excluded


def archive_tracked(archive, checkout, prefix, trees, omitted_gitlinks=None):
    # Git index includes the exact staged upstream patches. Never include a
    # build directory, a .git database, the xwin sysroot or untracked files.
    subprocess.run(["git", "diff", "--quiet", "--"], cwd=checkout, check=True)
    trees[prefix] = {"head": git(checkout, "rev-parse", "HEAD").strip(),
                     "tree": git(checkout, "write-tree").strip()}
    for line in git(checkout, "ls-files", "--stage", "-z").split("\0"):
        if not line:
            continue
        meta, name = line.split("\t", 1)
        mode, sha, stage = meta.split()
        require(stage == "0", "Unmerged corresponding source")
        path = checkout / relative_path(name)
        arcname = prefix + "/" + name
        if mode == "160000":
            if name in (omitted_gitlinks or {}):
                require(omitted_gitlinks[name] == sha, f"Excluded gitlink changed: {name}")
                continue
            require(path.is_dir() and not path.is_symlink()
                    and (path / ".git").exists()
                    and Path(git(path, "rev-parse", "--show-toplevel").strip()).resolve() == path.resolve()
                    and git(path, "rev-parse", "HEAD").strip() == sha,
                    f"Uninitialized or mismatched submodule: {name}")
            archive_tracked(archive, path, arcname, trees)
        else:
            require(mode in ("100644", "100755", "120000") and (path.is_file() or path.is_symlink()),
                    f"Missing tracked source: {name}")
            archive.add(path, arcname=arcname, recursive=False)


# These are the project-owned files copied by renderer/build.py, not
# tracked upstream files. They are covered by the qualified native input key.
CYCLES_COPIED_INPUTS = (
    ("sdk/toolchains/cpu-baseline.cmake", "optimizevdb-cpu-baseline.cmake"),
    ("renderer/worker.cpp", "src/app/optimizevdb_render_worker.cpp"),
    ("packaging/windows-utf8.manifest", "src/app/optimizevdb-windows.manifest"),
    ("renderer/usd_abi_probe.cpp", "src/app/optimizevdb_usd_abi_probe.cpp"),
)


def reconstruct_cycles_checkout(checkout, pin, root, *, windows_sdk=False):
    """Source-only replay of a pinned build, without CMake or a compiler."""
    from scripts import patches
    patches.checkout_for_check(checkout, "https://github.com/blender/cycles.git", pin)
    patches.apply_stack(checkout, "cycles")
    if windows_sdk:
        patches.apply_stack(checkout, "cycles_sdk")
    subprocess.run(["git", "submodule", "update", "--init", "--recursive", "--depth", "1"],
                   cwd=checkout, check=True)
    for original, copied in CYCLES_COPIED_INPUTS:
        shutil.copy2(root / original, checkout / copied)


def archive_cycles_checkout(checkout, pin, output, runner, root):
    require(checkout.is_dir() and Path(git(checkout, "rev-parse", "--show-toplevel").strip()).resolve()
            == checkout.resolve(), "Missing standalone Cycles source checkout")
    require(git(checkout, "rev-parse", "HEAD").strip() == pin, "Cycles source pin mismatch")
    output.mkdir(parents=True, exist_ok=True)
    path = output / f"source-cycles-{runner}.tar.gz"
    trees = {}
    omitted = cycles_precompiled_gitlinks(checkout)
    with tarfile.open(path, "w:gz", compresslevel=3) as archive:
        archive_tracked(archive, checkout, "cycles", trees, omitted)
        for original, copied in CYCLES_COPIED_INPUTS:
            source = checkout / copied
            require(source.is_file() and not source.is_symlink() and digest(source) == digest(root / original),
                    f"Generated Cycles source differs: {copied}")
            archive.add(source, arcname="cycles/" + copied, recursive=False)
    require(trees and path.stat().st_size > 0, "Empty corresponding Cycles source")
    verify_cycles_archive_layout(path, omitted)
    return path, trees, omitted


def verify_cycles_archive_layout(path, omitted):
    require(isinstance(omitted, dict) and set(omitted) <= CYCLES_PRECOMPILED_GITLINKS
            and all(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha)
                    for sha in omitted.values()),
            "Invalid omitted precompiled gitlink evidence")
    # The published source must not contain these unused binary repositories,
    # including when an attacker or a future packager inserts files manually.
    with tarfile.open(path, "r:gz") as archive:
        names = set()
        for member in archive:
            name = member.name
            require(name not in names, f"Duplicate Cycles source archive member: {name}")
            names.add(name)
            require(not any(name == "cycles/" + p or name.startswith("cycles/" + p + "/")
                            for p in omitted),
                    f"Unexpected precompiled binary in Cycles source: {name}")
        require(all("cycles/" + copied in names for _, copied in CYCLES_COPIED_INPUTS),
                "Missing generated Cycles source in archive")


def check_cycles_source(root=ROOT):
    """Exercise real upstream Unix and Windows source archives before compilation."""
    pin = (root / "renderer/cycles-pin.txt").read_text().strip()
    with tempfile.TemporaryDirectory(prefix="ovdb-cycles-archive-check-") as tmp:
        temp = Path(tmp)
        for runner in ("ubuntu-24.04", "windows-2022"):
            checkout = temp / runner
            reconstruct_cycles_checkout(checkout, pin, root, windows_sdk=runner == "windows-2022")
            path, trees, omitted = archive_cycles_checkout(checkout, pin, temp / "out", runner, root)
            require(trees["cycles"]["head"] == pin, "Source preflight pin mismatch")
            print(f"{runner}: archived actual pinned patched source, {len(omitted)} unused binary "
                  f"gitlinks recorded, SHA-256 {digest(path)}", flush=True)
    print("OVDB_CYCLES_SOURCE_ARCHIVES_OK", flush=True)


def cycles_source(runner, output, root=ROOT, *, native_manifest_sha256=None):
    require(runner in RUNNERS, "Unknown source platform")
    checkout = root / "build/cycles-src"
    pin = (root / "renderer/cycles-pin.txt").read_text().strip()
    if checkout.exists():
        # Cold build: archive the actual patched build checkout, never replace
        # an existing dirty or wrong-revision tree with a clean reconstruction.
        path, trees, omitted = archive_cycles_checkout(checkout, pin, output, runner, root)
        origin = "build-checkout"
    else:
        # Qualified Unix caches intentionally contain runtime files only.
        # Reconstruct from the verified native manifest's exact input key;
        # the RC caller checks the manifest against the installed inventory.
        require(runner != "windows-2022" and isinstance(native_manifest_sha256, str)
                and HEX.fullmatch(native_manifest_sha256),
                "Missing Cycles build checkout and qualified Unix native source identity")
        with tempfile.TemporaryDirectory(prefix="ovdb-cycles-source-") as tmp:
            restored = Path(tmp) / "cycles"
            reconstruct_cycles_checkout(restored, pin, root)
            path, trees, omitted = archive_cycles_checkout(restored, pin, output, runner, root)
        origin = "qualified-cache-source-replay"
    record = {"runner": runner, "sha": git(root, "rev-parse", "HEAD").strip(),
              "inputs_sha256": canonical_digest(inputs(root)), "trees": trees,
              "archive_sha256": digest(path), "source_origin": origin,
              "omitted_precompiled_submodules": omitted}
    if runner == "windows-2022":
        cross = root / "build/cross-windows/cross-manifest.json"
        require(read(cross)["producer_sha"] == record["sha"], "Mixed cross source/producer revisions")
        record["cross_manifest_sha256"] = digest(cross)
    elif native_manifest_sha256 is not None:
        require(HEX.fullmatch(native_manifest_sha256), "Invalid qualified native manifest SHA-256")
        record["native_manifest_sha256"] = native_manifest_sha256
    write(output / f"source-cycles-{runner}.json", record)


def verify_cycles(runner, directory, candidate, policy, cross=None, *, native_manifest_sha256=None):
    path = directory / f"source-cycles-{runner}.tar.gz"
    record = read(directory / f"source-cycles-{runner}.json")
    require(record.get("runner") == runner and record.get("sha") == candidate
            and record.get("inputs_sha256") == policy["inputs_sha256"]
            and record.get("trees") and path.is_file()
            and record.get("archive_sha256") == digest(path),
            "Missing or mismatched corresponding Cycles source")
    verify_cycles_archive_layout(path, record.get("omitted_precompiled_submodules"))
    if runner == "windows-2022":
        expected = digest(cross) if isinstance(cross, Path) else cross
        require(expected and record.get("cross_manifest_sha256") == expected
                and record.get("source_origin") == "build-checkout",
                "Windows corresponding source does not match the actual cross artifact")
    else:
        require(isinstance(native_manifest_sha256, str) and HEX.fullmatch(native_manifest_sha256)
                and record.get("native_manifest_sha256") == native_manifest_sha256
                and record.get("source_origin") in {"build-checkout", "qualified-cache-source-replay"},
                "Unix corresponding source does not match the installed qualified native manifest")


def verify_sources(policy, directory):
    require(directory.is_dir() and {p.name for p in directory.iterdir()} == set(policy["sources"]),
            "Missing or unexpected reviewed corresponding-source assets")
    for name, item in policy["sources"].items():
        path = directory / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size > 0
                and digest(path) == item["sha256"],
                f"Reviewed source hash mismatch: {name}")


def download_sources(policy, directory):
    directory.mkdir(parents=True, exist_ok=False)
    for name, item in sorted(policy["sources"].items()):
        path = directory / name
        with urllib.request.urlopen(item["url"], timeout=120) as response, path.open("wb") as out:
            require(urlparse(response.geturl()).scheme == "https", "Source download left HTTPS")
            shutil.copyfileobj(response, out)
        require(path.stat().st_size > 0 and digest(path) == item["sha256"],
                f"Reviewed source hash mismatch: {name}")
        require(zipfile.is_zipfile(path) or tarfile.is_tarfile(path),
                f"Reviewed corresponding source is not an archive: {name}")
    verify_sources(policy, directory)


def draft(inventories, root=ROOT):
    """Produce an explicitly unapproved review worksheet, never an approval."""
    expected = canonical_digest(inputs(root))
    platforms = {}
    for path in inventories:
        record = read(path)
        review = record["review"]
        runner = review["runner"]
        require(runner in RUNNERS and runner not in platforms
                and review["inputs_sha256"] == expected
                and record["inventory_sha256"] == canonical_digest(review),
                "Mixed, stale or invalid candidate inventories")
        decisions = {}
        for key, value in sorted(review["components"].items()):
            decisions[key] = {"distribution": None, "reason": "",
                              "license": value.get("license") or "",
                              "spdx": "", "notice": "", "sources": [], "relinking": ""}
            if key == "runtime:vc14" and value.get("provider") == "microsoft-system":
                from scripts.system_vc import validate_prerequisite
                validate_prerequisite(value)
                decisions[key].update(distribution="system",
                                      reason="Microsoft official prerequisite; no redistributed runtime binaries")
        platforms[runner] = {"inventory_sha256": record["inventory_sha256"],
                             "baseline_review": review, "decisions": decisions}
    require(set(platforms) == set(RUNNERS), "Supply one inventory for each target platform")
    return {"schema": 2, "review_url": "", "inputs_sha256": expected,
            "renewal": {"input_files": inputs(root)},
            "platforms": platforms, "materials": {}, "sources": {}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("inputs", "sources", "cycles", "cycles-check", "draft"))
    parser.add_argument("--inventory", type=Path, action="append", default=[])
    parser.add_argument("--runner", choices=RUNNERS)
    parser.add_argument("--directory", type=Path, default=ROOT / "rc-reviewed-sources")
    args = parser.parse_args()
    if args.mode == "inputs":
        print(json.dumps({"inputs": inputs(), "inputs_sha256": canonical_digest(inputs())}, indent=2))
    elif args.mode == "sources":
        download_sources(load_policy(), args.directory)
    elif args.mode == "draft":
        print(json.dumps(draft(args.inventory), indent=2, sort_keys=True))
    elif args.mode == "cycles-check":
        check_cycles_source()
    else:
        cycles_source(args.runner, args.directory)


if __name__ == "__main__":
    main()
