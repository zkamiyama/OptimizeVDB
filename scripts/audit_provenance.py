"""Collect exact package metadata for review, without shipping package caches."""
from __future__ import annotations

from email.parser import Parser
from pathlib import Path, PurePosixPath
import json

from scripts import release_compliance as c


def conda_metadata(prefix, label, components, payload_paths):
    result = {}
    # Matching a basename after relocation is only an attribution candidate.
    # Never use an absent match as proof that static/embedded code is absent.
    by_name = {}
    for path in payload_paths:
        if path.startswith(("native/", "renderer/", "_internal/")):
            by_name.setdefault(PurePosixPath(path).name.casefold(), []).append(path)
    for path in sorted((prefix / "conda-meta").glob("*.json")):
        data = c.read(path)
        name = data.get("name")
        key = f"conda:{label}:{name}"
        expected = components.get(key)
        if expected is None:
            continue
        same = all(data.get(field) == value for field, value in expected.items())
        if not same:
            result[key] = {"status": "prefix-record-mismatch"}
            continue
        source = data.get("extracted_package_dir") or (data.get("link") or {}).get("source")
        evidence = {"status": "exact-prefix-record", "package_sha256": data.get("sha256"),
                    "possible_payload_files": sorted({match for owned in data.get("files", [])
                        for match in by_name.get(PurePosixPath(owned.replace("\\", "/")).name.casefold(), [])})}
        if source:
            info = Path(source) / "info"
            recipe = info / "recipe"
            # Only record the rendered metadata text and hashes of recipe
            # files. Do not upload cached binary packages or build trees.
            if recipe.is_dir():
                evidence["recipe_files"] = {p.relative_to(recipe).as_posix(): c.digest(p)
                    for p in sorted(recipe.rglob("*")) if p.is_file() and not p.is_symlink()
                    and p.resolve().is_relative_to(recipe.resolve())}
                for filename in ("meta.yaml.rendered", "meta.yaml", "recipe.yaml"):
                    p = recipe / filename
                    if p.is_file() and not p.is_symlink() and p.stat().st_size <= 2 * 1024 * 1024:
                        try:
                            text = p.read_text(encoding="utf-8")
                        except UnicodeError:
                            continue
                        evidence["recipe_name"] = filename
                        evidence["rendered_recipe"] = text
                        break
            about = info / "about.json"
            if about.is_file() and about.stat().st_size <= 1024 * 1024:
                data = c.read(about)
                evidence["about"] = {k: data[k] for k in ("home", "dev_url", "license", "license_url")
                                     if k in data}
        result[key] = evidence
    return result


def wheel_metadata(app, components):
    result = {}
    site = app / "python/Lib/site-packages"
    for meta in sorted(site.glob("*.dist-info/METADATA")):
        if meta.stat().st_size > 2 * 1024 * 1024:
            continue
        message = Parser().parsestr(meta.read_text(encoding="utf-8"))
        name = (message.get("Name") or "").lower().replace("_", "-")
        key = f"wheel:{name}"
        if key not in components:
            # Standalone Python can embed pip and other distributions beyond
            # the four explicitly pinned wheels. Preserve them as candidates.
            key = f"embedded-wheel:{name}"
        license_files = {}
        for path in sorted((meta.parent / "licenses").rglob("*")):
            if path.is_file() and not path.is_symlink():
                license_files[path.relative_to(meta.parent).as_posix()] = c.digest(path)
        result[key] = {"name": name, "version": message.get("Version"),
                       "license_expression": message.get("License-Expression"),
                       "license": message.get("License"),
                       "classifiers": [s for s in message.get_all("Classifier", [])
                                       if s.startswith("License ::")],
                       "declared_license_files": message.get_all("License-File", []),
                       "license_files": license_files, "metadata_sha256": c.digest(meta)}
    return result


def collect(app, runner, prefixes, record, output):
    review = record["review"]
    conda = {}
    for label, prefix in prefixes:
        conda.update(conda_metadata(prefix, label, review["components"], review["payload_paths"]))
    c.write(output, {"schema": 1, "runner": runner, "inventory_sha256": record["inventory_sha256"],
                     "conda": conda, "wheels": wheel_metadata(app, review["components"])
                     if runner == "windows-2022" else {}})
