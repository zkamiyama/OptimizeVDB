"""Select the next unused RC for the current development version."""
from pathlib import Path
import re
import sys
import tomllib


def next_rc_tag(version, existing):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", version):
        raise ValueError(f"Expected a three-part SemVer version: {version!r}")
    existing = set(existing)
    base = f"v{version}"
    if base in existing:
        raise ValueError(f"{base} is already released; update the development version first")
    pattern = re.compile(re.escape(base) + r"-rc\.([1-9][0-9]*)")
    numbers = [int(match.group(1)) for name in existing if (match := pattern.fullmatch(name))]
    return f"{base}-rc.{max(numbers, default=0) + 1}"


def main():
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pixi.toml").read_text(encoding="utf-8"))["workspace"]["version"]
    print(next_rc_tag(version, (line.strip() for line in sys.stdin)))


if __name__ == "__main__":
    main()
