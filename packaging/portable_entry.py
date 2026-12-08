"""Start the private application in isolated (-I -B) CPython."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
mode = sys.argv.pop(1)
if mode == "gui":
    from optimizevdb.gui import main
elif mode == "cli":
    from optimizevdb.__main__ import main
else:
    raise SystemExit("Unknown OptimizeVDB entrypoint")
raise SystemExit(main())
