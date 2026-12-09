"""Publish a fully assembled, verified RC. Retry publication, not compilation."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, encoding="utf-8")


def api(*args):
    return json.loads(gh("api", *args))


def pages(endpoint):
    # --slurp collects ALL pages into one JSON array of page arrays.
    result = api("--paginate", "--slurp", endpoint)
    require(isinstance(result, list) and all(isinstance(page, list) for page in result),
            "Expected paginated GitHub array response")
    return [item for page in result for item in page]


def digest(path):
    with path.open("rb") as stream:
        return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def expected_assets(directory):
    files = list(directory.iterdir())
    require(files and all(p.is_file() and not p.is_symlink() and p.stat().st_size > 0 for p in files),
            "Invalid assembled release assets")
    return {p.name: {"size": p.stat().st_size, "digest": digest(p)} for p in files}


def verify_uploaded(expected, assets):
    names = [a["name"] for a in assets]
    require(len(names) == len(set(names)), "Duplicate uploaded release asset names")
    missing = set(expected) - set(names)
    unexpected = set(names) - set(expected)
    require(not missing and not unexpected,
            f"Uploaded release asset list differs: expected={len(expected)} actual={len(names)} "
            f"missing={sorted(missing)} unexpected={sorted(unexpected)}")
    for asset in assets:
        item = expected[asset["name"]]
        require(asset.get("size") == item["size"] and asset.get("digest") == item["digest"]
                and asset.get("state") == "uploaded",
                "Uploaded asset not verified: " + asset["name"])
    return len(assets)


def tag_sha(repo, tag):
    # Resolve a lightweight or annotated tag without changing it.
    ref = api(f"repos/{repo}/git/ref/tags/{tag}")["object"]
    for _ in range(10):
        if ref["type"] == "commit":
            return ref["sha"]
        require(ref["type"] == "tag", "Invalid RC tag target")
        ref = api(f"repos/{repo}/git/tags/{ref['sha']}")["object"]
    raise RuntimeError("Too many annotated tag indirections")


def matching_release(repo, tag):
    found = [r for r in pages(f"repos/{repo}/releases?per_page=100") if r["tag_name"] == tag]
    require(len(found) <= 1, "Multiple releases for exact RC tag")
    return found[0] if found else None


def publish(repo, tag, sha, directory, notes, recover_id=None):
    require(re.fullmatch(r"v\d+\.\d+\.\d+-rc\.[1-9]\d*", tag), "Invalid RC tag")
    require(re.fullmatch(r"[a-f0-9]{40}", sha), "Invalid candidate commit SHA")
    expected = expected_assets(directory)
    release = matching_release(repo, tag)
    if recover_id is not None:
        require(release is not None and release["id"] == recover_id,
                "Recovery requires the exact existing release ID")
    if release is None:
        require(recover_id is None, "Recovery must not create a new release")
        # Check tag refs using the exact ref name; never update a tag.
        refs = api(f"repos/{repo}/git/matching-refs/tags/{tag}")
        if not any(r["ref"] == f"refs/tags/{tag}" for r in refs):
            gh("api", "--method", "POST", f"repos/{repo}/git/refs",
               "-f", f"ref=refs/tags/{tag}", "-f", f"sha={sha}")
        require(tag_sha(repo, tag) == sha, "RC tag points to a different commit")
        gh("release", "create", tag, "--verify-tag", "--draft", "--prerelease",
           "--latest=false", "--title", f"OptimizeVDB {tag}", "--notes-file", str(notes),
           *[str(directory / name) for name in sorted(expected)])
        release = matching_release(repo, tag)
    require(release is not None and tag_sha(repo, tag) == sha, "Missing release or mismatched tag")
    require(release["prerelease"] and release["name"] == f"OptimizeVDB {tag}"
            and (release.get("body") or "").strip() == notes.read_text(encoding="utf-8").strip(),
            "Existing release title, notes or prerelease status differs")
    release_id = release["id"]
    if recover_id is not None:
        require(release_id == recover_id, "Release ID changed")
    assets = pages(f"repos/{repo}/releases/{release_id}/assets?per_page=100")
    count = verify_uploaded(expected, assets)
    print(f"Verified all {count} uploaded assets across all API pages", flush=True)
    # An already-published identical RC is an idempotent successful retry.
    if release["draft"]:
        gh("release", "edit", tag, "--draft=false", "--prerelease", "--latest=false")
    result = api(f"repos/{repo}/releases/{release_id}")
    require(result["tag_name"] == tag and not result["draft"] and result["prerelease"]
            and tag_sha(repo, tag) == sha, "RC publication not confirmed")
    print(f"Published: {result['html_url']}", flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"## Published experimental RC\n\n[{tag}]({result['html_url']})\n\n"
                      f"Commit: {sha}\n\nVerified {count} uploaded assets. All qualification gates passed.\n")
    return result["html_url"]


def verify_recovery_run(repo, request):
    """Only recover a completed, already-assembled candidate from this repo."""
    run_id = request["run_id"]
    sha = request["sha"]
    require(isinstance(run_id, int) and run_id > 0, "Invalid recovery run ID")
    run = api(f"repos/{repo}/actions/runs/{run_id}")
    require(run["id"] == run_id and run["head_sha"] == sha
            and run["repository"]["full_name"] == repo
            and run["head_repository"]["full_name"] == repo
            and run["path"] == ".github/workflows/release-rc.yml"
            and run["status"] == "completed" and run["conclusion"] == "failure",
            "Recovery source is not the completed failed RC run for this candidate")
    # Jobs API is an object with a jobs array per page, rather than an array.
    job_pages = api("--paginate", "--slurp",
                    f"repos/{repo}/actions/runs/{run_id}/attempts/{run['run_attempt']}/jobs?per_page=100")
    jobs = [j for page in job_pages for j in page["jobs"]]
    by_name = {j["name"]: j for j in jobs}
    required = {"audit / Redistribution evidence and source audit (no publication)",
                "preflight", "core / build-and-test (ubuntu-24.04)",
                "core / build-and-test (macos-15)", "core / audit-tests / audit-tests",
                "renderer / cpu (ubuntu-24.04)", "renderer / cpu (macos-15)",
                "installers / package (ubuntu-24.04)", "installers / package (macos-15)",
                "installers / windows-cross / Linux to Windows x64 (Clang-cl / LLD)",
                "installers / windows-cross / Windows execution and Inno packaging (no C++ compiler)"}
    require(required <= set(by_name) and all(by_name[n]["conclusion"] == "success" for n in required),
            "Original candidate did not pass every required qualification job")
    require(len(by_name) == len(jobs), "Ambiguous source job names")
    require(all(j["conclusion"] in {"success", "skipped"} for j in jobs if j["name"] != "publish"),
            "Original candidate has a failed non-publication job")
    pub = by_name["publish"]
    require(pub["conclusion"] == "failure" and any(
        s["name"] == "Verify all assets and prepare checksums" and s["conclusion"] == "success"
        for s in pub["steps"]), "Original publish job did not finish assembly")
    require(tag_sha(repo, request["tag"]) == sha, "Recovery tag does not match original candidate")
    release = matching_release(repo, request["tag"])
    require(release is not None and release["id"] == request["release_id"] and release["prerelease"],
            "Recovery draft identity differs")
    print("Original candidate qualification and assembly verified", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag")
    parser.add_argument("--sha")
    parser.add_argument("--directory", type=Path)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--recovery", type=Path)
    parser.add_argument("--verify-recovery", action="store_true")
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    request = json.loads(args.recovery.read_text(encoding="utf-8")) if args.recovery else None
    if args.verify_recovery:
        require(request is not None, "Recovery request required")
        verify_recovery_run(repo, request)
        return
    require(args.directory is not None and args.notes is not None, "Verified assets and notes required")
    if request:
        verify_recovery_run(repo, request)
        publish(repo, request["tag"], request["sha"], args.directory, args.notes, request["release_id"])
    else:
        require(args.tag and args.sha, "RC tag and candidate SHA required")
        publish(repo, args.tag, args.sha, args.directory, args.notes)


if __name__ == "__main__":
    main()
