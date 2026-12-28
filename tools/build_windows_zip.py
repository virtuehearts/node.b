#!/usr/bin/env python3
"""Build dist/node.b-windows-v<version>.zip — by darknet.ca Labs.

Deterministic-ish (fixed timestamps), CRLF forced for .cmd files
inside the zip, and a hard manifest: no identity/state/secrets,
no __pycache__, no .git, no dist. Prints size + sha256.
"""
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from nodeb import __version__  # noqa: E402

INCLUDE_FILES = ["README.md", "SPEC.md", "AGENTS.md", ".gitignore",
                 "demo.py", ".gitattributes", "docs/windows-client.png"]
INCLUDE_DIRS = ["nodeb", "windows", "tests", "tools"]
FORBIDDEN_PARTS = {"__pycache__", ".git", "dist", "nodeb-data", "data"}
FORBIDDEN_SUFFIXES = {".dat", ".macaroon", ".key", ".pem", ".cert",
                      ".pyc", ".zip"}
FORBIDDEN_NAMES = {"state.json", "policy.json", ".env"}


def manifest(root=ROOT):
    files = []
    for rel in INCLUDE_FILES:
        if (root / rel).exists():
            files.append(rel)
    for d in INCLUDE_DIRS:
        for p in sorted((root / d).rglob("*")):
            if p.is_file():
                files.append(p.relative_to(root).as_posix())
    out = []
    for rel in sorted(set(files)):
        parts = set(Path(rel).parts)
        if parts & FORBIDDEN_PARTS:
            continue
        if Path(rel).suffix in FORBIDDEN_SUFFIXES:
            continue
        if Path(rel).name in FORBIDDEN_NAMES:
            continue
        out.append(rel)
    return out


def build(root=ROOT, out_path=None):
    out_path = Path(out_path or root / "dist" /
                    f"node.b-windows-v{__version__}.zip")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    names = manifest(root)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in names:
            data = (root / rel).read_bytes()
            if rel.endswith(".cmd"):
                data = data.replace(b"\r\n", b"\n").replace(
                    b"\n", b"\r\n")
            info = zipfile.ZipInfo(rel, date_time=(2026, 12, 28,
                                                   0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    blob = out_path.read_bytes()
    return {"path": str(out_path), "files": names,
            "size": len(blob),
            "sha256": hashlib.sha256(blob).hexdigest()}


if __name__ == "__main__":
    r = build()
    print(f"{r['path']}\nfiles={len(r['files'])} size={r['size']} "
          f"sha256={r['sha256']}")
    for n in r["files"]:
        print(" ", n)
