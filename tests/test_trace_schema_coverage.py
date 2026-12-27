"""A static guard in addition to real-entry tests: no unregistered trace stations."""
import ast
import unittest
from pathlib import Path

from wxbot_framework.diagnostics.schema import LABELS, REFS, SCALARS
from wxbot_framework.diagnostics.stations import EDGES, PLUGINS, STATIONS, TAGS


ROOT = Path(__file__).resolve().parents[1]


class TraceSchemaCoverageTests(unittest.TestCase):
    def test_direct_producers_only_use_registered_shapes(self):
        failures = []
        total = 0
        recognized = LABELS | REFS | SCALARS | {"root", "parent", "subject", "scope", "scene"}
        for area in ("wxbot_framework", "plugins", "native"):
            for path in (ROOT / area).rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
                for node in ast.walk(tree):
                    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and isinstance(node.func.value, ast.Name) and node.func.value.id == "diag"
                            and node.func.attr == "emit"):
                        continue
                    total += 1
                    issues = []
                    if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value not in STATIONS:
                        issues.append(("unknown_station", node.args[0].value))
                    for item in node.keywords:
                        if item.arg and item.arg not in recognized:
                            issues.append(("unknown_field", item.arg))
                        if (item.arg in LABELS and isinstance(item.value, ast.Constant)
                                and isinstance(item.value.value, str)
                                and item.value.value not in {"plugin": PLUGINS, "edge": EDGES}.get(item.arg, TAGS)):
                            issues.append(("unknown_static_label", (item.arg, item.value.value)))
                    if issues:
                        failures.append((str(path.relative_to(ROOT)), node.lineno, issues))
        self.assertGreater(total, 35)
        self.assertEqual(failures, [])
