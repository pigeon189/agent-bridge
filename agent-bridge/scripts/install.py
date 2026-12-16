#!/usr/bin/env python3
"""Install only this skill in explicitly selected destinations. No harness is launched."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

NAME = "agent-bridge"
MARKER = ".agent-bridge-install.json"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def payload(source):
    return {str(p.relative_to(source)): p for p in source.rglob("*") if p.is_file()
            and "__pycache__" not in p.parts and p.suffix != ".pyc" and p.name not in ("local.json", MARKER)}


def install(source, destinations, home):
    files = payload(source)
    plans = []
    # Preflight every destination before making changes anywhere.
    for target in destinations:
        target = target.expanduser().resolve()
        if target.name != NAME or target == source or source in target.parents or target in source.parents:
            raise ValueError(f"Unsafe destination: {target}")
        previous = {}
        if target.exists():
            marker = target / MARKER
            if not marker.is_file():
                raise ValueError(f"Existing unowned directory, left untouched: {target}")
            previous = json.loads(marker.read_text(encoding="utf-8"))["files"]
            for rel, old_hash in previous.items():
                current = (target / rel).resolve()
                if target not in current.parents:
                    raise ValueError("Invalid install manifest path")
                if current.exists() and digest(current) != old_hash:
                    raise ValueError(f"Locally modified file, left untouched: {current}")
        for rel in [*files, "local.json"]:
            current = target / rel
            if current.is_symlink() or (current.exists() and rel not in previous):
                raise ValueError(f"Unmanaged target file, left untouched: {current}")
            if target not in current.resolve().parents:
                raise ValueError(f"Destination escapes skill directory: {current}")
        plans.append(target)
    config = {"home": str(home), "python": sys.executable}
    installed = []
    for target in plans:
        target.mkdir(parents=True, exist_ok=True)
        old = target/"local.json"
        settings = json.loads(old.read_bytes()) if old.is_file() else {}
        settings.update(config)
        hashes = {}
        for rel, src in files.items():
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            hashes[rel] = digest(dst)
        (target / "local.json").write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        hashes["local.json"] = digest(target / "local.json")
        (target / MARKER).write_text(json.dumps({"version": 1, "files": hashes}, indent=2) + "\n", encoding="utf-8")
        installed.append(str(target))
    return {"installed": installed, "home": str(home), "python": sys.executable,
            "harness_configs_modified": False, "harnesses_launched": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", nargs="+", choices=["codex", "dsh", "zcode", "antigravity"], help="Only these explicitly named harness skill directories.")
    parser.add_argument("--destination", action="append", default=[], help="Additional explicitly chosen skill directory, ending in agent-bridge.")
    parser.add_argument("--home", required=True, help="One shared local data directory for every harness.")
    args = parser.parse_args()
    destinations = []
    for target in args.target or []:
        if target == "codex":
            root = Path(os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"))
        elif target == "zcode":
            root = Path.home() / ".zcode"
        elif target == "dsh":
            root = Path.home() / ".dsh"
        else:
            root = Path.home() / ".gemini" / "config"
        destinations.append(root / "skills" / NAME)
    destinations += [Path(p) for p in args.destination]
    if not destinations:
        parser.error("Choose --target or --destination explicitly.")
    source = Path(__file__).resolve().parent.parent
    try:
        result = install(source, destinations, Path(args.home).expanduser().resolve())
    except (OSError, ValueError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
