"""Fail if personal, company, or product-specific tokens reappear in the tree.

The needles are concatenated so this file does not contain them literally.
The Apache License text uses one English word that contains this product-name
substring. That word is ignored in LICENSE only. A standalone token still fails.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", ".terraform", ".mypy_cache", ".ruff_cache"}
NAME_FILES = {"LICENSE", "NOTICE"}


def _join(*parts: str) -> str:
    return "".join(parts)


def _needles() -> list[str]:
    return [
        _join("be", "sharp"),
        _join("be ", "sharp"),
        _join("aws", "server"),
        _join("proj_", "cwb"),
        _join("588752", "323160"),
        _join("tin", "ker"),
        _join("bass and ", "bytes"),
        _join("vault", ".sh"),
        _join("home", "server"),
        _join("no", "ta"),
    ]


def _names() -> list[str]:
    return [_join("dami", "ano"), _join("gior", "gi")]


def _files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def _text(path: Path) -> str:
    data = path.read_bytes()
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def test_banned_tokens_stay_out_of_the_tree():
    import re

    needles = _needles()
    names = _names()
    product = needles[-1]
    word = _join("an", "no", "ta", "tions")
    standalone = re.compile(r"\b" + re.escape(product) + r"\b", re.IGNORECASE)
    hits: list[str] = []
    for path in _files():
        lowered = _text(path).lower()
        scanned = lowered.replace(word, "") if path.name == "LICENSE" else lowered
        relative = path.relative_to(ROOT).as_posix()
        if standalone.search(lowered):
            hits.append(f"{relative}: standalone {product}")
        for needle in needles:
            haystack = scanned if needle == product else lowered
            if needle in haystack:
                hits.append(f"{relative}: {needle}")
        if path.name not in NAME_FILES:
            for name in names:
                if name in lowered:
                    hits.append(f"{relative}: {name}")
    assert hits == []
