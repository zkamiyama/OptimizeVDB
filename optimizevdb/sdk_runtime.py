"""Runtime layout contract shared by both native worker processes."""
from pathlib import Path

MARKER = "sdk-runtime.json"


def is_sdk(root):
    return (Path(root) / MARKER).is_file()


def worker_root(app, legacy):
    root = Path(app) / "sdk"
    if root.exists():
        if not is_sdk(root):
            raise RuntimeError(f"Incomplete native SDK runtime: {root}")
        return root
    return Path(app) / legacy


def library_dirs(root):
    root = Path(root)
    return [root, root / "bin", root / "lib"] if is_sdk(root) else [root]


def plugin_dirs(root):
    root = Path(root)
    if is_sdk(root):
        return [root / p for p in ("hydra", "bin/usd", "lib/usd", "plugin/usd")]
    return [root / "hydra", root / "usd-resources"]
