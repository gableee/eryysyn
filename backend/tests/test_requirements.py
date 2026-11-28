"""The backend's dependency files must match what the code really imports."""

import ast
import re
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent


def normalise(name: str) -> str:
    """PEP 503: case-insensitive, and '-', '_' and '.' are the same."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_names(path: Path) -> set[str]:
    """Package names in a requirements file (skips comments, blanks, -r lines)."""
    names = set()
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith("-"):
            continue
        names.add(normalise(re.split(r"[\[=<>!~; ]", line, maxsplit=1)[0]))
    return names


def imported_top_level_modules() -> set[str]:
    modules = set()
    for file in (BACKEND / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import):
                modules |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules.add(node.module.split(".")[0])
    return modules - set(sys.stdlib_module_names) - {"app"}


def test_every_third_party_import_in_app_is_a_listed_dependency():
    listed = requirement_names(BACKEND / "requirements.in")
    owners = packages_distributions()
    missing = []
    for module in sorted(imported_top_level_modules()):
        distributions = {normalise(d) for d in owners.get(module, [])}
        if not distributions & listed:
            missing.append(module)
    assert missing == []


def test_every_listed_dependency_is_pinned_exactly_in_requirements_txt():
    pins = {}
    for line in (BACKEND / "requirements.txt").read_text().splitlines():
        match = re.fullmatch(r"([A-Za-z0-9._-]+)==(\S+)", line.split("#")[0].strip())
        if match:
            pins[normalise(match.group(1))] = match.group(2)
    unpinned = sorted(requirement_names(BACKEND / "requirements.in") - set(pins))
    assert unpinned == []
