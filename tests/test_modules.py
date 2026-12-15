"""The package's modules, taken together."""

import ast
import importlib
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "tuimux"


def test_no_module_uses_a_name_another_module_does_not_have():
    # `files.py` once called `hosts._setting` after it had moved to `config.py`:
    # nothing failed until you pressed the key. Lint does not see through `x.y`.
    missing = []
    for path in sorted(SRC.glob("*.py")):
        tree = ast.parse(path.read_text())
        mods = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and not node.module:
                for a in node.names:
                    mods[a.asname or a.name] = importlib.import_module(
                        f"tuimux.{a.name}"
                    )
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.ctx, ast.Load)
                and isinstance(node.value, ast.Name)
                and node.value.id in mods
                and not hasattr(mods[node.value.id], node.attr)
            ):
                missing.append(f"{path.name}:{node.lineno} {node.value.id}.{node.attr}")
    assert not missing, missing
