"""Hash-bound review of actual installer evidence; never create an approval."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tempfile
import subprocess
import shutil
import time
import urllib.request
from urllib.parse import urlparse, urlunparse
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
    "ffmpeg.org", "www.ffmpeg.org", "download.savannah.gnu.org", "savannah.gnu.org",
    "download.savannah.nongnu.org", "download.osgeo.org", "ftp.fau.de",
    "download.kde.org", "curl.se", "libjpeg-turbo.org", "www.mpg123.de",
    "xorg.freedesktop.org", "gitlab.gnome.org", "www.videolan.org", "code.videolan.org",
    "download.videolan.org", "bitbucket.org", "www.cairographics.org",
    "cairographics.org", "download.sourceforge.net", "ftp.osuosl.org", "mirrors.ocf.berkeley.edu",
    "www.sqlite.org", "dbus.freedesktop.org", "ftp.gnome.org", "download.gnome.org",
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
    recipes_sha = provenance.get("recipe_archive_sha256")
    if recipes_sha:
        c.require(report.get("audit_recipes_sha256") == recipes_sha, "Recipe archive is not bound to installer report")
        recipe_archive = directory / "dist/audit-recipes.zip"
        c.require(recipe_archive.is_file() and c.digest(recipe_archive) == recipes_sha,
                  "Recipe archive digest differs or is missing")
        expected = {}
        for key, item in provenance["conda"].items():
            _, label, name = key.split(":")
            for relative, sha in item.get("captured_recipe_files", {}).items():
                path = f"{label}/{name}/{relative}"
                c.relative_path(path)
                c.require(sha == item["recipe_files"][relative], "Recipe digest differs from package")
                expected[path] = sha
        with zipfile.ZipFile(recipe_archive) as archive:
            c.require(len(archive.namelist()) == len(expected) and set(archive.namelist()) == set(expected),
                      "Recipe archive coverage differs")
            for name, sha in expected.items():
                c.require(hashlib.sha256(archive.read(name)).hexdigest() == sha,
                          f"Recipe digest differs: {name}")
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
                portfile = port / "portfile.cmake"
                # Bind special build-only classifications to the exact effective
                # upstream or patched Git blob, not merely the package name.
                blob = portfile.read_bytes() if portfile.is_file() else None
                portfile_blob = (hashlib.sha1(b"blob " + str(len(blob)).encode("ascii") +
                                             b"\0" + blob).hexdigest() if blob is not None else None)
                result[key] = {"status": "matched-port", "license": data.get("license"),
                               "homepage": data.get("homepage"), "baseline": baseline,
                               "manifest_sha256": c.digest(manifest),
                               "portfile_blob": portfile_blob}
    return result


def classify(key, item, review, notices, provenance, ports):
    evidence = provenance.get("conda", {}).get(key, {})
    wheel = provenance.get("wheels", {}).get(key, {})
    declared = item.get("license")
    if key.startswith("vcpkg:"):
        declared = ports.get(key, {}).get("license")
    if key.startswith("wheel:"):
        declared = wheel.get("license_expression") or wheel.get("license")
    from scripts.license_rules import license_choices
    choices = license_choices(declared)
    if choices and choices["obligation"] == "notice":
        status = "notice-only-candidate"
    elif choices and choices["obligation"] == "source":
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
    if "LGPL" in str((choices or {}).get("selected", declared)).upper() or key.startswith(("wheel:pyside", "wheel:shiboken")):
        requirements.append("verify replacement/relinking and installation instructions")
    if key.startswith("conda:") and status != "windows-test-environment-candidate":
        requirements.append("confirm bundled/embedded attribution; basename match is not proof")
    if status == "notice-only-candidate" and not notices:
        status = "license-evidence-required"
    return {"component": key, "name": item["name"],
            "version": item.get("version") or item.get("revision") or item.get("sha"),
            "declared_license": declared, "license_choice": choices, "status": status, "notice_sha256": notices,
            "requirements": requirements, "possible_payload_files": evidence.get("possible_payload_files", []),
            "owned_input_files": evidence.get("owned_input_files"),
            "package_file_roles": evidence.get("package_file_roles"),
            "conda_provenance": evidence.get("status"), "wheel_metadata": wheel or None,
            "vcpkg_provenance": ports.get(key),
            "auto_update_candidate": status == "notice-only-candidate"
                and key.startswith("conda:") and bool(notices)}


def approved_source_url(url, *, sourceforge_mirror=False):
    try:
        p = urlparse(url)
        return (p.scheme == "https" and not p.username and not p.password
                and not p.port and not p.fragment
                and (p.hostname in SOURCE_HOSTS or (sourceforge_mirror and
                     re.fullmatch(r"[a-z0-9-]+\.dl\.sourceforge\.net", p.hostname or ""))))
    except ValueError:
        return False


def source_recipe(evidence, platform=None):
    """Consume exact rendered metadata; never execute recipes or Jinja."""
    if evidence.get("status") != "exact-prefix-record" or not evidence.get("rendered_recipe"):
        return [], "exact rendered recipe missing"
    import yaml
    try:
        doc = yaml.safe_load(evidence["rendered_recipe"])
    except yaml.YAMLError:
        return [], "unparseable recipe"
    if not isinstance(doc, dict):
        return [], "invalid recipe"
    nested = doc.get("recipe")
    recipe = nested if isinstance(nested, dict) else doc
    sources = doc.get("finalized_sources") or recipe.get("source")
    parent_recipe = False
    if not sources and evidence.get("parent_recipe"):
        try:
            parent = yaml.safe_load(evidence["parent_recipe"])
            sources = parent.get("source") if isinstance(parent, dict) else None
            parent_recipe = True
        except yaml.YAMLError:
            return [], "unparseable parent recipe"
    sources = [sources] if isinstance(sources, dict) else sources
    cache_sources = doc.get("finalized_cache_sources") or []
    cache_sources = [cache_sources] if isinstance(cache_sources, dict) else cache_sources
    if not isinstance(cache_sources, list):
        return [], "unsupported finalized cache sources"
    if isinstance(sources, list):
        sources = cache_sources + sources
    elif sources is None and cache_sources:
        sources = cache_sources
    if not isinstance(sources, list) or not sources:
        return [], "no explicit source archives"
    records = []
    for source in sources:
        if not isinstance(source, dict):
            return [], "unsupported source entry"
        if any(marker in json.dumps(source) for marker in ("{{", "{%")):
            return [], "unrendered source entry"
        patches = source.get("patches") or []
        folder = source.get("target_directory", source.get("folder"))
        if (not isinstance(patches, list) or not all(isinstance(p, str) for p in patches)
                or (folder is not None and not isinstance(folder, str))):
            return [], "unsupported recipe patch/folder format"
        try:
            for name in patches:
                c.relative_path(name)
            if folder and folder != ".":
                c.relative_path(folder)
        except RuntimeError:
            return [], "unsafe recipe patch/folder path"
        # Conda-build split output recipes often store patches in the
        # captured parent directory, while the rendered child recipe refers
        # to them by paths relative to the parent. Select the exact hashed
        # captured file rather than declaring the real patch missing.
        captured = evidence.get("captured_recipe_files", {})
        if parent_recipe:
            patches = ["parent/" + p for p in patches]
        else:
            patches = [("parent/" + p if p not in captured and "parent/" + p in captured
                        else p) for p in patches]
        git_url = source.get("git", source.get("git_url"))
        revision = source.get("rev", source.get("git_rev"))
        if git_url:
            if (not isinstance(git_url, str) or not approved_source_url(git_url)
                    or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision)):
                return [], "git source does not identify an exact commit"
            records.append({"git": git_url, "revision": revision, "patches": patches, "folder": folder})
            continue
        if "path" in source:
            name = source["path"]
            if not isinstance(name, str):
                return [], "unsupported local source"
            try:
                c.relative_path(name)
            except RuntimeError:
                return [], "local source outside captured recipe"
            if parent_recipe:
                name = "parent/" + name
            files = evidence.get("captured_recipe_files", {})
            if not any(p == name or p.startswith(name + "/") for p in files):
                return [], "local recipe source not captured"
            records.append({"local": name, "patches": patches, "folder": folder})
            continue
        urls = source.get("url")
        urls = [urls] if isinstance(urls, str) else urls
        hashes = {key: source[key] for key, count in (("sha256", 64), ("sha512", 128), ("md5", 32))
                  if isinstance(source.get(key), str) and re.fullmatch("[a-f0-9]{" + str(count) + "}", source[key])}
        if not isinstance(urls, list) or not hashes:
            return [], "source not pinned by a package-recipe digest"
        allowed = []
        excluded_platform_source = False
        for url in urls:
            if not isinstance(url, str):
                continue
            p = urlparse(url)
            # Some Linux/macOS Qt recipe variants describe a Windows-only
            # software-OpenGL .7z input; no such file is compiled or shipped.
            if (platform in {"ubuntu-24.04", "macos-15"}
                    and folder == "opengl32sw" and p.path.endswith(".7z")):
                excluded_platform_source = True
                continue
            if p.scheme == "http":
                url = urlunparse(p._replace(scheme="https"))
            p = urlparse(url)
            if p.hostname == "ftp.gnome.org" and p.path.startswith("/pub/gnome/"):
                url = "https://download.gnome.org/" + p.path.removeprefix("/pub/gnome/")
            if p.hostname == "bitbucket.org" and p.path == "/multicoreware/x265_git/downloads/x265_3.5.tar.gz":
                # The owner migrated the identical historical release asset.
                url = "https://github.com/Multicorewareinc/x265/releases/download/3.5/x265_3.5.tar.gz"
            if approved_source_url(url) and urlparse(url).path.lower().endswith(
                    (".zip", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2")):
                allowed.append(url)
        if not allowed:
            if excluded_platform_source:
                continue
            return [], "source origin/format requires explicit review"
        records.append({"urls": allowed, "hashes": hashes, "patches": patches, "folder": folder})
    return records, None


def is_sourceforge(url):
    return urlparse(url).hostname in {"sourceforge.net", "downloads.sourceforge.net", "download.sourceforge.net"}


class SourceRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        origin = getattr(req, "ovdb_sourceforge", False) or is_sourceforge(req.full_url)
        if not approved_source_url(newurl, sourceforge_mirror=origin):
            raise ValueError("Unreviewed source redirect")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        redirected.ovdb_sourceforge = origin
        return redirected


def collect_git_source(source, budget, deadline, output):
    """Archive exactly the recorded source commit. Never run a source script."""
    url, revision = source["git"], source["revision"]
    if not approved_source_url(url) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        return {"status": "source-download-unverified", "errors": ["invalid git identity"]}
    try:
        with tempfile.TemporaryDirectory(prefix="ovdb-audit-git-") as temp:
            repo = Path(temp) / "repo"
            repo.mkdir()
            def git(*args):
                seconds = 180 if deadline is None else min(180, max(1, deadline - time.monotonic()))
                return subprocess.check_output(["git", "-C", str(repo), "-c", "protocol.file.allow=never",
                    "-c", "protocol.ext.allow=never", *args], stderr=subprocess.STDOUT,
                    timeout=seconds)
            git("init", "-q")
            git("fetch", "--depth=1", "--no-tags", url, revision)
            if git("rev-parse", "FETCH_HEAD").decode().strip() != revision:
                raise ValueError("source commit mismatch")
            if any(line.startswith(b"160000 ") for line in git("ls-tree", "-r", revision).splitlines()):
                # A git archive alone omits submodule source. Do not call it
                # complete. Use a publisher's full source tarball instead.
                raise ValueError("git source contains submodules; full source archive required")
            archive = Path(temp) / "source.tar.gz"
            git("archive", "--format=tar.gz", "--prefix=source/", "-o", str(archive), revision)
            size = archive.stat().st_size
            budget[0] -= size
            if not size or size > MAX_SOURCE_BYTES or budget[0] < 0:
                raise ValueError("source archive exceeds audit budget")
            sha = c.digest(archive)
            result = {"status": "git-commit-verified", "git": url, "revision": revision,
                      "sha256": sha, "bytes": size}
            if output is not None:
                output.mkdir(parents=True, exist_ok=True)
                name = "source-reviewed-" + sha + ".tar.gz"
                shutil.copyfile(archive, output / name)
                result["asset"] = name
            return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"status": "source-download-unverified", "errors": [f"{url}@{revision}: {exc}"]}


def qt_official_sha256(url):
    """Read a publisher checksum, never treat a locally computed hash as a pin."""
    if urlparse(url).hostname != "download.qt.io":
        return None
    opener = urllib.request.build_opener(SourceRedirect())
    for suffix in (".sha256", ".mirrorlist"):
        try:
            with opener.open(url + suffix, timeout=30) as response:
                text = response.read(512 * 1024 + 1).decode("utf-8")
            if len(text) > 512 * 1024:
                continue
            if suffix == ".sha256":
                match = re.fullmatch(r"\s*([a-fA-F0-9]{64})(?:\s+\*?[^\r\n]+)?\s*", text)
            else:
                import html
                readable = re.sub(r"<[^>]*>", " ", html.unescape(text))
                readable = " ".join(readable.split())
                match = re.search(r"(?i)SHA[- ]?256(?:\s*(?:Sum|Hash))?\s*[:=]\s*([a-f0-9]{64})\b", readable)
            if match:
                return match.group(1).lower()
        except (OSError, UnicodeError, ValueError):
            pass
    return None


def qt_wheel_sources(item):
    """Resolve the exact upstream Qt/PySide source archives for a PyPI wheel."""
    version = item.get("version", "")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return [], "unsupported Qt wheel version"
    series = ".".join(version.split(".")[:2])
    urls = [
        f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{version}-src/pyside-setup-everywhere-src-{version}.tar.xz",
        f"https://download.qt.io/archive/qt/{series}/{version}/single/qt-everywhere-src-{version}.tar.xz",
    ]
    records = []
    for url in urls:
        sha = qt_official_sha256(url)
        if not sha:
            return [], f"Official Qt source SHA-256 unavailable: {url}"
        # Match the publisher SHA-256 while fetching from a deterministic
        # official mirror, avoiding dynamic redirect destinations.
        mirror_url = url.replace("https://download.qt.io/", "https://ftp.fau.de/qtproject/")
        records.append({"urls": [mirror_url, url], "hashes": {"sha256": sha},
                        "patches": [], "folder": None})
    return records, None


# Independently checked publisher values, not hashes inferred from a download.
# Keep exact recipe MD5 as well. The Qt mirror lists publish both values.
# https://download.qt.io/official_releases/qt/<series>/<version>/single/
QT_ARCHIVE_PINS = {
    "6.11.1": ("25d4d1dd74c92b978f164e8f20805985",
               "252acef8c5ae68074d91cadba2ee4a83465051bbb970dd26e8f0daa0f3904e03"),
    "6.12.1": ("c15b83ce17cb804cc71ec054afc5c87e",
               "cedb7a6dd4aec5d1c9d03df46028a523c9a274869528a6f3041667f47d14966f"),
}


def qt_recipe_hashes(source):
    """Strengthen legacy Qt recipe pins from the matching publisher archive.

    Only exact Qt release paths on the publisher or known mirror qualify.
    No generic MD5 exception and no locally computed checksum promotion.
    """
    hashes = dict(source["hashes"])
    if set(hashes) != {"md5"}:
        return hashes, None
    for url in source["urls"]:
        p = urlparse(url)
        if not approved_source_url(url) or p.hostname not in {"download.qt.io", "ftp.fau.de"}:
            continue
        m = re.fullmatch(r"/(?:qtproject/)?(?:official_releases|archive)/qt/"
                         r"(\d+\.\d+)/(\d+\.\d+\.\d+)/single/"
                         r"qt-everywhere-src-\2\.tar\.xz", p.path)
        if not m or m[1] != ".".join(m[2].split(".")[:2]) or p.query:
            continue
        path = f"qt/{m[1]}/{m[2]}/single/qt-everywhere-src-{m[2]}.tar.xz"
        official = "https://download.qt.io/official_releases/" + path
        pinned = QT_ARCHIVE_PINS.get(m[2])
        if pinned:
            if pinned[0] != hashes["md5"]:
                continue
            sha = pinned[1]
        else:
            sha = qt_official_sha256(official)
            if not sha:
                official = "https://download.qt.io/archive/" + path
                sha = qt_official_sha256(official)
        if sha and re.fullmatch(r"[a-f0-9]{64}", sha):
            hashes["sha256"] = sha
            return hashes, official
    return hashes, None


def check_source(source, budget, deadline=None, output=None):
    """Collect verified archives; a digest does not establish source completeness."""
    if "local" in source:
        return {"status": "recipe-local-source", "path": source["local"]}
    if "git" in source:
        return collect_git_source(source, budget, deadline, output)
    opener = urllib.request.build_opener(SourceRedirect())
    hashes, publisher = qt_recipe_hashes(source)
    errors = []
    for url in source["urls"]:
        temp = None
        try:
            if deadline is not None and time.monotonic() >= deadline:
                raise ValueError("total audit time budget exhausted")
            if budget[0] <= 0:
                raise ValueError("total audit download budget exhausted")
            strong = "sha256" in hashes or "sha512" in hashes
            digests = {key: hashlib.new(key) for key in set(hashes) | {"sha256"}}
            size = 0
            if output is not None:
                output.mkdir(parents=True, exist_ok=True)
                temp = tempfile.NamedTemporaryFile(dir=output, prefix=".incoming-", delete=False)
            with opener.open(url, timeout=45) as response:
                if not approved_source_url(response.geturl(), sourceforge_mirror=is_sourceforge(url)):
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
                    if temp is not None:
                        temp.write(chunk)
            result = {key: stream.hexdigest() for key, stream in digests.items()}
            if not size or any(result[key] != value for key, value in hashes.items()):
                raise ValueError("source digest mismatch")
            report = {"status": "archive-hash-verified" if strong else "legacy-md5-verified",
                      "url": url, "bytes": size, "sha256": result["sha256"]}
            if publisher:
                report["publisher_checksum_url"] = publisher + ".mirrorlist"
                report["verified_recipe_md5"] = result["md5"]
            if temp is not None:
                import tarfile
                temp.close()
                path = Path(temp.name)
                if not (zipfile.is_zipfile(path) or tarfile.is_tarfile(path)):
                    raise ValueError("downloaded input is not a supported archive")
                suffix = next(s for s in (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".zip")
                              if urlparse(url).path.lower().endswith(s))
                suffix = {".tgz": ".tar.gz", ".txz": ".tar.xz", ".tbz2": ".tar.bz2"}.get(suffix, suffix)
                name = "source-reviewed-" + result["sha256"] + suffix
                path.replace(output / name)
                report["asset"] = name
            return report
        except (OSError, ValueError, StopIteration) as exc:
            errors.append(f"{url}: {exc}")
        finally:
            if temp is not None:
                temp.close()
                Path(temp.name).unlink(missing_ok=True)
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
    if not sources and name.lower().replace("_", "-") in {"pyside6-essentials", "shiboken6"}:
        return qt_wheel_sources(item)
    return sources, None if sources else "no sdist in exact PyPI release; upstream build evidence required"


def audit(directories, output, registry=None, fetch=False, root=c.ROOT, historical=False):
    output.mkdir(parents=True, exist_ok=True)
    expected = None if historical else c.canonical_digest(c.inputs(root))
    records, source_cache = {}, {}
    budget = [TOTAL_SOURCE_BYTES]
    deadline = time.monotonic() + 25 * 60
    # Keep actual verified source material (not just a hash) locally until the
    # audit has a complete publication plan. Deduplicate by source digest.
    source_output = output / "source-candidates" if fetch else None
    for directory in directories:
        record, report, provenance = checked_evidence(directory, expected)
        review = record["review"]
        runner = review["runner"]
        c.require(runner not in records, "Duplicate platform")
        ports = vcpkg_metadata(registry, review["components"], root) if registry and runner == "windows-2022" else {}
        rows = []
        for key, item in sorted(review["components"].items()):
            row = classify(key, item, review, component_notices(review, key), provenance, ports)
            if (row["status"] in {"source-or-license-choice-required", "specific-terms-review",
                                   "license-evidence-required"}
                    and key.startswith("conda:") and runner != "windows-2022"
                    and row.get("owned_input_files") != []):
                evidence = provenance.get("conda", {}).get(key, {})
                sources, error = source_recipe(evidence, runner)
                row["source_candidates"], row["source_plan_error"] = sources, error
                row["recipe_files"] = evidence.get("recipe_files", {})
                if fetch and (row.get("owned_input_files") or
                        (row.get("owned_input_files") is None and row["possible_payload_files"])):
                    for source in sources:
                        identity = c.canonical_digest(source)
                        if identity not in source_cache:
                            source_cache[identity] = check_source(source, budget, deadline, source_output)
                        source["verification"] = source_cache[identity]
            if fetch and key in {"source:openvdb", "source:openusd"}:
                source = {"git": item["url"], "revision": item["sha"], "patches": [], "folder": None}
                identity = c.canonical_digest(source)
                if identity not in source_cache:
                    source_cache[identity] = check_source(source, budget, deadline, source_output)
                source["verification"] = source_cache[identity]
                row["source_candidates"] = [source]
            if fetch and key.startswith("wheel:"):
                sources, error = pypi_sources(item)
                row["source_candidates"], row["source_plan_error"] = sources, error
                for source in sources:
                    identity = c.canonical_digest(source)
                    if identity not in source_cache:
                        source_cache[identity] = check_source(source, budget, deadline, source_output)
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
    if fetch and not historical:
        from scripts.auto_release_policy import compile_policy
        automatic = compile_policy(directories, result, output, root)
        result["automatic_policy"] = automatic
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
    if "automatic_policy" in result:
        auto = result["automatic_policy"]
        lines += ["", f"Automatic policy: {auto['status']}; unresolved: {len(auto['blockers'])}",
                  "See auto-policy-blockers.json for exact remaining exceptions."]
    lines += ["", "See audit.json for exact component versions, observed notices and unresolved obligations.",
              "A complete automatic policy is emitted only when all required evidence is available.",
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
