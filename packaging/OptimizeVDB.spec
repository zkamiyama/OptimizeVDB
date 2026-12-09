# One onedir payload, separate windowed and console entrypoints.
from pathlib import Path
import json
import sys
root = Path(SPECPATH).parent
a = Analysis([str(root / "scripts/gui_entry.py")],
             pathex=[str(root)], binaries=[], datas=[], hiddenimports=[],
             hookspath=[], runtime_hooks=[], excludes=[])
b = Analysis([str(root / "scripts/cli_entry.py")],
             pathex=[str(root)], binaries=[], datas=[], hiddenimports=[],
             hookspath=[], runtime_hooks=[], excludes=[])
# Record actual inputs, including Python modules hidden in the PYZ. Do not
# infer that an imported package is absent just because no .py is visible.
prefix = Path(sys.prefix).resolve()
origins = set()
for analysis in (a, b):
    for table in (analysis.pure, analysis.binaries, analysis.datas, analysis.scripts):
        for _, source, _ in table:
            if not source:
                continue
            path = Path(source)
            for candidate in (path.absolute(), path.resolve()):
                if candidate.is_file() and candidate.is_relative_to(prefix):
                    origins.add(candidate.relative_to(prefix).as_posix())
(root / "build").mkdir(exist_ok=True)
(root / "build/pyinstaller-conda-origins.json").write_text(
    json.dumps(sorted(origins), indent=2)+"\n", encoding="utf-8")
gui = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True,
          name="OptimizeVDB", console=False, debug=False, strip=False, upx=False)
cli = EXE(PYZ(b.pure), b.scripts, [], exclude_binaries=True,
          name="OptimizeVDB-cli", console=True, debug=False, strip=False, upx=False)
coll = COLLECT(gui, cli, a.binaries, a.datas, b.binaries, b.datas,
               strip=False, upx=False, name="OptimizeVDB")
