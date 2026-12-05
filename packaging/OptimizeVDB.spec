# One onedir payload, separate windowed and console entrypoints.
from pathlib import Path
root = Path(SPECPATH).parent
a = Analysis([str(root / "scripts/gui_entry.py")],
             pathex=[str(root)], binaries=[], datas=[], hiddenimports=[],
             hookspath=[], runtime_hooks=[], excludes=[])
b = Analysis([str(root / "scripts/cli_entry.py")],
             pathex=[str(root)], binaries=[], datas=[], hiddenimports=[],
             hookspath=[], runtime_hooks=[], excludes=[])
gui = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True,
          name="OptimizeVDB", console=False, debug=False, strip=False, upx=False)
cli = EXE(PYZ(b.pure), b.scripts, [], exclude_binaries=True,
          name="OptimizeVDB-cli", console=True, debug=False, strip=False, upx=False)
coll = COLLECT(gui, cli, a.binaries, a.datas, b.binaries, b.datas,
               strip=False, upx=False, name="OptimizeVDB")
