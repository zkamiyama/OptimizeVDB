# RC release automation

The official RC workflow is .github/workflows/release-rc.yml. It produces a GitHub **Pre-release**, never a stable or Latest release. It does not merge a branch or move an existing tag. Ordinary CI never uploads executable payloads.

## Before triggering

1. Review all bundled binaries and the exact per-platform app/renderer dependency lock files from the Development installer smoke report artifacts. Resolve license compatibility, third-party notices and applicable corresponding-source obligations, including Qt/PyInstaller/Cycles/OpenUSD/OpenVDB and their transitive dependencies. The existing GPL-3.0-or-later project policy is unchanged. The workflow checks an owner attestation; it cannot decide legal compliance.
2. Commit the reviewed materials under packaging/rc-compliance/v0.1.0-rc.1/ (adjust the tag). Include a nonempty README.md describing the approved versions, license texts/notices and how each corresponding source/relinking obligation is satisfied. Include any required distribution files in the directory. Source links alone may be insufficient; supply required source materials before approval. There is intentionally no placeholder approval in the repository.
3. In repository Settings > Secrets and variables > Actions > Variables, create or update RC_APPROVAL with JSON of this shape (replace every illustrative value):
   
   {
     "tag": "v0.1.0-rc.1",
     "sha": "<40-character approved candidate commit SHA>",
     "review_url": "https://github.com/zkamiyama/OptimizeVDB/issues/<review-record>",
     "locks": {
       "ubuntu-24.04": {"app": "<SHA-256 of pixi.lock>", "renderer": "<SHA-256 of renderer-pixi.lock>"},
       "windows-2022": {"app": "<SHA-256 of pixi.lock>", "renderer": "<SHA-256 of renderer-pixi.lock>", "python_runtime": "<SHA-256 of packaging/python-runtime-win64.json>"},
       "macos-15": {"app": "<SHA-256 of pixi.lock>", "renderer": "<SHA-256 of renderer-pixi.lock>"}
     }
   }

   Use the resolved lock files preserved in each platform's package-report artifact. The final build must resolve exactly the reviewed lock bytes, otherwise it cannot upload an installer. An approval is valid only for its exact tag and SHA.

## Start a release

After the workflow exists on the default branch, open Actions > RC release > Run workflow, choose the branch or tag that resolves to the approved SHA and enter the tag. Before merging the workflow to main, an authorized maintainer can trigger the same workflow on the development revision by explicitly pushing its RC tag:

    git tag v0.1.0-rc.1 <approved SHA>
    git push origin v0.1.0-rc.1

Do not push a tag until the review materials and RC_APPROVAL are ready. An existing tag must resolve to the approved commit. A tag-triggered failure can leave the tag but never publishes a release. The workflow refuses to overwrite an existing release or tag. If an upload fails and leaves a draft, inspect it before deleting the draft and starting a new workflow run; never replace published assets silently.

## Pipeline

- Exact SHA/tag and redistribution approval preflight.
- Run normal CI and Standalone Cycles CPU proof using the existing reusable workflows, each on Windows x64, Ubuntu 24.04 x64 and macOS ARM64.
- Build and smoke-test all three native installers using the existing package workflow; reuse the built workers for the real CPU render gate. Verify the actual tested installer SHA-256 and the approved per-runner lock hashes before collecting artifacts.
- The publish job depends on every gate. Only that job receives contents: write. Download all three same-run artifact sets, verify the candidate, names, sizes and hashes, generate SHA256SUMS.txt, create a draft, verify every uploaded asset's server-side SHA-256 and publish the prerelease.

## Assets and limitations

OptimizeVDB-0.1.0-rc.1-win64-setup.exe, OptimizeVDB-0.1.0-rc.1-amd64.deb, OptimizeVDB-0.1.0-rc.1-arm64.pkg, per-OS build evidence and manifests, SHA256SUMS.txt, the exact project source archive, patched Cycles source tree and approved redistribution materials. Debian package version uses 0.1.0~rc.1 so final 0.1.0 sorts higher. macOS bundle and receipt retain the numeric base version; RC identity is explicit in the filename and release. This remains unsigned, not notarized, CPU-only, and not certified on production VDBs/DCC versions or physical GPUs. macOS validates the extracted pkg payload, not a full clean-machine Installer session.

Keep the owner review, locks and source materials with every release. A passing CI is not legal clearance or a stable-release signoff.

Windows RC now additionally requires review of the exact standalone CPython archive and wheel hashes in packaging/python-runtime-win64.json, their licenses, Inno Setup, and the private runtime inventory. The old two-lock Windows approval is deliberately rejected. No release is triggered by this migration.

The Windows source SDK cross migration changes the Windows dependency review from the previous Pixi native locks. The RC workflow deliberately fails closed at the Windows cross gate until the cross SDK provenance, source/relinking and new approval schema are reviewed. Do not attempt an RC with the legacy approval or bypass the target-side proof.
