"""Recompute content hashes recorded in the engine after relocation.

Runs inside the engine container (so site-packages and model paths resolve) with the model mounted
read-only. Two mechanisms, iterated to a fixpoint because recorded files also hash each other:

1. Hash substitution: every file whose bytes changed (relocation, or an earlier round of this tool)
   contributes old_sha256 -> new_sha256; each occurrence of old_sha256 in any engine text file is
   replaced. This covers arbitrary key names and hash literals in code.
2. Path binding (JSON): {"<path>": "<sha256>"} entries and {"x": "<path>", "x_sha256": ...} pairs
   are recomputed from the file at that path when it exists (covers library files outside the engine).

Files absent at build time (benchmark images, per-run outputs) keep their recorded hashes.

usage: refreeze.py ENGINE_ROOT STAGE_ROOT
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
STAGE = Path(sys.argv[2]).resolve()
HEX = re.compile(r"^[0-9a-f]{64}$")
TOKEN = re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])")
TEXT = {".py", ".json", ".jsonl", ".sh", ".txt", ".md", ".yaml", ".yml"}
_cache = {}


def sha(path):
    path = Path(path)
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _cache:
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(8 << 20), b""):
                h.update(block)
        _cache[key] = h.hexdigest()
    return _cache[key]


def resolve(value):
    if not isinstance(value, str) or len(value) > 4096 or "\n" in value:
        return None
    p = Path(value) if value.startswith("/") else ROOT / value
    try:
        return p if p.is_file() else None
    except OSError:
        return None


def fix(node):
    changes = 0
    if isinstance(node, dict):
        for key in list(node):
            value = node[key]
            if isinstance(value, str) and HEX.match(value):
                target = resolve(key)
                if target is None and key.endswith("_sha256"):
                    target = resolve(node.get(key[: -len("_sha256")]))
                if target is not None and sha(target) != value:
                    node[key] = sha(target)
                    changes += 1
            else:
                changes += fix(value)
    elif isinstance(node, list):
        for item in node:
            changes += fix(item)
    return changes


def main():
    files = sorted(p for p in ROOT.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    text_files = [p for p in files if p.suffix in TEXT and p.stat().st_size < 50_000_000]
    mapping = {}
    for p in files:
        original = STAGE / p.relative_to(ROOT)
        if original.is_file():
            old, new = sha(original), sha(p)
            if old != new:
                mapping[old] = new
    print(f"relocated files with changed bytes: {len(mapping)}", flush=True)
    history = []
    for round_ in range(200):
        before = {p: sha(p) for p in text_files}
        for p in text_files:
            data = p.read_text(errors="surrogateescape")
            new = TOKEN.sub(lambda m: mapping.get(m.group(0), m.group(0)), data)
            if p.suffix == ".json":
                try:
                    obj = json.loads(new)
                except ValueError:
                    obj = None
                if obj is not None and fix(obj):
                    new = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
            if new != data:
                p.write_text(new, errors="surrogateescape")
        changed = 0
        for p in text_files:
            after = sha(p)
            if after != before[p]:
                mapping[before[p]] = after
                changed += 1
        print(f"round {round_}: {changed} files updated", flush=True)
        if not changed:
            return
        history.append(changed)
        if len(history) >= 5 and len(set(history[-5:])) == 1:
            raise SystemExit("hash cycle detected")
    raise SystemExit("hash fixpoint not reached")


if __name__ == "__main__":
    main()
