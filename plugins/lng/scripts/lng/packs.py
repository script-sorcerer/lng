import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent / "packs"


def names():
    return sorted(p.name for p in ROOT.iterdir() if p.is_dir()) if ROOT.exists() else []


def load_pack(name):
    folder = ROOT / name
    if not folder.is_dir():
        return None
    pack = {"name": name}
    for part in sorted(folder.glob("*.json")):
        pack[part.stem] = json.loads(part.read_text())
    return pack
