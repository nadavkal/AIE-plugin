"""Protected-path policy shared by the edit hook and Gate B. A repo overrides it in .sdlc/config.json."""
import json
from fnmatch import fnmatchcase
from pathlib import Path

DEFAULT_PROTECTED = [
    "**/auth/**", "**/billing/**", "**/migrations/**",
    "infra/**", "terraform/**", ".github/workflows/**", ".claude/hooks/**",
]
MAX_FILES = 10


def load(root) -> dict:
    p = Path(root, ".sdlc", "config.json")
    cfg = json.loads(p.read_text()) if p.exists() else {}
    return {"protected": cfg.get("protected", DEFAULT_PROTECTED), "max_files": cfg.get("max_files", MAX_FILES)}


def is_protected(path: str, globs) -> bool:
    path = path.replace("\\", "/").removeprefix("./")
    # "/" + path lets "**/auth/**" also match a top-level auth/ dir.
    return any(fnmatchcase(path, g) or fnmatchcase("/" + path, g) for g in globs)


def is_test(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    return (any(p in ("tests", "test", "__tests__") for p in parts[:-1]) or name.startswith("test_")
            or name.endswith(("_test.py", "_test.go")) or ".test." in name or ".spec." in name)
