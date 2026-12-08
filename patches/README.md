# Upstream patches

One manifest, one format, one application path. No additional patch tooling.

- OpenUSD: source pins in ../sdk/sources.json.
- Cycles: revision in ../renderer/cycles-pin.txt; the SDK-only stack follows the common stack.
- vcpkg: sdk/sources.json and sdk/vcpkg.json must select the same baseline. Each patched port's tree in manifest.toml must match that baseline. Overlay ports are generated from those exact trees. Existing vcpkg-native source helpers stay inside the port patches.
- Apply with Git, using --check --index before each --index application. Build checkouts reset to their pin before applying a stack. Never auto-accept conflicts or silently skip a redundant patch.

Run the fast source-only gate (Python 3.12+, Git, network; no Microsoft SDK):

```sh
python -m scripts.patches check
```

## Updating upstream

1. Create a dependency-update branch. Check out the old pinned revision in a scratch Git checkout, apply the listed patches in order and commit each patch. Fetch the candidate upstream revision.
2. Rebase the patch commits onto the candidate revision using Git (or use git apply --3way when the patch has full preimage object IDs). Resolve conflicts deliberately. If upstream already fixed an issue, remove the redundant patch only after verifying the intended behavior.
3. Regenerate the reviewed diffs with git diff --full-index --binary or git format-patch. For vcpkg, regenerate each changed port against the candidate baseline's actual port tree and update its tree entry in the manifest. Never retain an old overlay to hide a baseline version change. Update the source pins and any required Pixi locks together.
4. Run the source-only check, then the existing full CI/Windows execution/renderer/installer gates. Passing patch application is not proof of semantic compatibility. Do not auto-merge a patch or dependency update that has not passed qualification.

The source-only check runs on patch/pin PRs and is a prerequisite of the development installer smoke workflow. Patch contents and ordering participate in build cache fingerprints. No release or automatic dependency update bot is enabled by this patch manager.
