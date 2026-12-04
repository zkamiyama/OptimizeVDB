# Agent instructions

- Read docs/architecture.md and docs/roadmap.md before architectural changes.
- Preserve source VDBs; never write into an input file. Default output is Optimized/ beside the source files. Never silently overwrite existing output.
- The CLI and GUI must call the same Python application service and C++ OpenVDB core. Do not substitute vdb_tool for the product core.
- Preserve grid names, transforms, classes, vector semantics, file/grid metadata and unsupported grid types; fail visibly rather than silently dropping data. File size may grow; report actual bytes.
- Lossy behavior must be explicit. Validate half precision eligibility and range; do not assume volume density is the only grid.
- Use Pixi for supported dependencies and commit pixi.lock once resolved. Separate GPU SDK environments; never download CUDA/HIP/oneAPI/Metal toolchains for ordinary CPU tests.
- GitHub Actions: test Linux, Windows, macOS; use focused PRs after bootstrap. Do not claim a build is successful without a green run. Do not merge failing PRs. GPU hardware and host-application compatibility are separate acceptance gates.
- Record material decisions and unresolved work in issues/docs. Escalate only irreversible/product-policy decisions (license, signing credentials, distribution scope, material quality defaults). Do not store credentials or actual production caches in the repo.
