"""Deterministic guardrails. These run in Python AFTER the model and cannot be bypassed by the prompt."""
import re
import unicodedata
from pathlib import Path


class GuardrailViolation(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code


# ---- denylist ---------------------------------------------------------------

def load_denylist(path: Path | None) -> list[str]:
    if path is None or not path.exists():
        return []
    terms = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            terms.append(line)
    return terms


def compile_denylist(terms: list[str]) -> re.Pattern | None:
    """Case-insensitive whole word/phrase match; whitespace inside phrases matches any whitespace."""
    if not terms:
        return None
    parts = [r"\s+".join(re.escape(w) for w in t.split()) for t in sorted(set(terms), key=len, reverse=True)]
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)", re.IGNORECASE)


def denylist_hit_count(pattern: re.Pattern | None, text: str) -> int:
    if pattern is None:
        return 0
    return len(pattern.findall(unicodedata.normalize("NFKC", text)))


# ---- summary ----------------------------------------------------------------

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize_summary(summary: str, max_len: int = 280) -> str:
    s = _CTRL_RE.sub(" ", summary or "")
    s = " ".join(s.split()).strip()
    if not s:
        raise GuardrailViolation("empty_summary")
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


# ---- mixed snippet: never a raw transcript ----------------------------------

_WORD_RE = re.compile(r"\w+", re.UNICODE)


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(unicodedata.normalize("NFKC", text))]


def _shingles(words: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)} if len(words) >= n else set()


def check_mixed_snippet(snippet: str, source_lines: list[str], max_chars: int = 3000,
                        min_utterance_words: int = 10, shingle: int = 8,
                        max_overlap: float = 0.35) -> str:
    """Raise GuardrailViolation unless the snippet is a short, paraphrased, redacted extract."""
    snippet = (snippet or "").strip()
    if not snippet:
        raise GuardrailViolation("empty_snippet")
    if len(snippet) > max_chars:
        raise GuardrailViolation("snippet_too_long")
    # strip "speaker: " prefixes from source lines for comparison
    texts = [ln.split(": ", 1)[1] if ": " in ln[:40] else ln for ln in source_lines]
    source_chars = sum(len(t) for t in texts)
    if source_chars and len(snippet) > max(400, int(0.5 * source_chars)):
        raise GuardrailViolation("snippet_too_large_vs_source")
    snip_words = _words(snippet)
    snip_norm = " " + " ".join(snip_words) + " "
    for t in texts:
        w = _words(t)
        if len(w) >= min_utterance_words and (" " + " ".join(w) + " ") in snip_norm:
            raise GuardrailViolation("verbatim_utterance")
    src_sh = _shingles(_words(" ".join(texts)), shingle)
    snip_sh = _shingles(snip_words, shingle)
    if snip_sh and src_sh and len(snip_sh & src_sh) / len(snip_sh) > max_overlap:
        raise GuardrailViolation("transcript_overlap")
    if re.search(r"(?m)^\s*-?\s*(speaker[ _]?\d+|unknown)\s*:", snippet, re.IGNORECASE):
        raise GuardrailViolation("transcript_format")
    return snippet


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]
