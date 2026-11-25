"""Language profiles (formerly packs): syntax and detection data for one language, in packs/<name>/*.json."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent / "packs"

# Syntax capabilities a profile can name. "python-ast": the standard library's ast module parses the profile's
# .py files, for exact stubs, assertions, mutants and symbol ranges. "braces": the profile's declaration patterns
# and brace matching, best effort.
PYTHON_AST = "python-ast"
BRACES = "braces"


def names():
    return sorted(p.name for p in ROOT.iterdir() if p.is_dir()) if ROOT.exists() else []


def load_pack(name):
    folder = ROOT / name
    if not folder.is_dir():
        return None
    pack = {"name": name}
    for part in sorted(folder.glob("*.json")):
        pack[part.stem] = json.loads(part.read_text())
    if isinstance(pack.get("tests"), dict):
        # Test integrity takes its static rules from the practice catalog by this profile name.
        pack["tests"]["profile"] = name
    return pack


def parses(pack, path=None):
    """True when the profile's parser capability is the stdlib ast, and path (if given) is a file it can parse."""
    return (pack or {}).get("parser") == PYTHON_AST and (path is None or path.endswith(".py"))


def symbols(pack):
    return (pack or {}).get("symbols")
