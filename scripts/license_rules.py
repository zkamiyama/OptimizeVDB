"""SPDX obligation planning. Unknown or custom terms remain unresolved."""
import re

NOTICE = frozenset({
    "0BSD", "MIT", "MIT-open-group", "BSD-2-Clause", "BSD-3-Clause",
    "BSD-3-Clause-Attribution", "BSL-1.0", "ISC", "Zlib", "Apache-2.0",
    "Apache-2.0 WITH LLVM-exception", "CC0-1.0", "FTL", "IJG", "libpng-2.0",
    "libtiff", "bzip2-1.0.6", "curl", "PostgreSQL", "HPND", "HPND-sell-variant",
    "NCSA", "TCL", "X11", "PSF-2.0", "Python-2.0", "zlib-acknowledgement",
    "OFL-1.1", "SGI-B-2.0", "OLDAP-2.8", "JasPer-2.0",
})
# Source obligations are not a determination of every GPL combination.
SOURCE = frozenset({
    "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later",
    "LGPL-2.0-only", "LGPL-2.0-or-later", "LGPL-2.1-only",
    "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later",
    "GPL-3.0-only WITH GCC-exception-3.1",
    "GPL-2.0-or-later WITH Bootloader-exception", "MPL-2.0",
})


def license_choices(expression):
    if not isinstance(expression, str) or not expression.strip():
        return None
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9.+-]*|[()]", expression)
    if re.sub(r"\s+", "", expression) != "".join(tokens):
        return None
    i = 0

    def take(word):
        nonlocal i
        if i < len(tokens) and tokens[i].upper() == word:
            i += 1
            return True
        return False

    def atom():
        nonlocal i
        if take("("):
            result = either()
            if not take(")"):
                raise ValueError()
            return result
        if i == len(tokens) or tokens[i].upper() in {"AND", "OR", "WITH", ")", "("}:
            raise ValueError()
        leaf = tokens[i]
        i += 1
        if take("WITH"):
            if i == len(tokens) or tokens[i].upper() in {"AND", "OR", "WITH", ")", "("}:
                raise ValueError()
            leaf += " WITH " + tokens[i]
            i += 1
        return [frozenset({leaf})]

    def both():
        result = atom()
        while take("AND"):
            other = atom()
            if len(result) * len(other) > 256:
                raise ValueError()
            result = [a | b for a in result for b in other]
        return result

    def either():
        result = both()
        while take("OR"):
            result += both()
            if len(result) > 256:
                raise ValueError()
        return result
    try:
        options = either()
        if i != len(tokens):
            return None
    except (ValueError, RecursionError):
        return None
    eligible = [option for option in options if option <= NOTICE | SOURCE]
    if not eligible:
        return None
    selected = min(eligible, key=lambda option: (len(option & SOURCE), len(option), sorted(option)))
    return {"selected": " AND ".join(sorted(selected)),
            "obligation": "source" if selected & SOURCE else "notice",
            "terms": sorted(selected)}
