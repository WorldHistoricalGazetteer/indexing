"""Read-only census of editorial notation and non-names in staged toponyms (place#249).

One run per namespace; writes ``<out>/<ns>.json``. Changes nothing.

    python scripts/toponym_audit.py census --staged /vast/ishi/staged --ns pl --out DIR
    python scripts/toponym_audit.py report --out DIR
"""
from __future__ import annotations

import argparse
import json
import random
import re
import unicodedata
from collections import Counter
from pathlib import Path

SAMPLES = 12

_PATTERNS = {
    "lacuna": re.compile(r"\.\.\.|…|---|\[\s*-|-\s*\]"),
    "parenthetical": re.compile(r"[()（）]"),
    "square": re.compile(r"[\[\]［］【】]"),
    "brace_or_angle": re.compile(r"[{}<>⟨⟩]"),
    "question": re.compile(r"[?？]"),
    "comma": re.compile(r"[,，]"),
    "slash": re.compile(r"/"),
    "semicolon": re.compile(r"[;；]"),
}
_DOUBLE_DASH = re.compile(r"(?<!-)--(?!-)")
# Parentheses touching a letter of the same word: k(a)stel(l)u(m).
_EXPANSION = re.compile(r"(?<=[^\W\d_])\(([^\W\d_]{1,8})\)|\(([^\W\d_]{1,8})\)(?=[^\W\d_])")
_GROUP = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}|（[^（）]*）|【[^【】]*】|⟨[^⟨⟩]*⟩|<[^<>]*>")
# Apostrophe-like marks that begin a name in several transliterations.
_LEADING_LETTERLIKE = "'’‘ʼʻʿʾ`´"
# A square-bracket group written against a letter marks damage inside the word
# (``.[...]ari``) or describes a glyph (``[艹汾]川县``): what is left is not the name.
_INSIDE_WORD = re.compile(r"(?<=[^\W\d_])[\[［]|[\]］](?=[^\W\d_])")
_PLACEHOLDERS = {"unnamed", "no name", "noname", "unknown", "untitled", "name unknown",
                 "not known", "n/a", "none", "?", "??", "???", "tbd", "fixme"}


def script_of(name: str) -> str:
    for c in name:
        if c.isalpha():
            return unicodedata.name(c, "UNKNOWN").split()[0]
    return "NONE"


def patterns(name: str) -> set[str]:
    return {k for k, rx in _PATTERNS.items() if rx.search(name)}


def derive(name: str) -> tuple[str | None, str]:
    """A searchable form for a name that carries notation, and how it was got.

    ``(None, "fragment")`` where the source text is damaged inside a word, and
    ``(None, "empty")`` where nothing name-like is left.
    """
    s = name
    how = []
    if _INSIDE_WORD.search(s):
        return None, "fragment"

    def lacunal(m):
        inner = m.group(0)[1:-1]
        return "" if not any(c.isalpha() for c in inner) else m.group(0)

    t = _GROUP.sub(lacunal, s)
    if t != s:
        how.append("drop-empty-group")
        s = t
    t = _EXPANSION.sub(lambda m: m.group(1) or m.group(2), s)
    if t != s:
        how.append("expand")
        s = t
    t = _GROUP.sub(" ", s)
    if t != s:
        how.append("drop-group")
        s = t
    if _PATTERNS["lacuna"].search(s) or re.search(r"[\[\]]", s):
        return None, "fragment"
    for rx in (_PATTERNS["comma"], _PATTERNS["semicolon"], _PATTERNS["slash"]):
        if rx.search(s):
            s = next((p for p in rx.split(s) if any(c.isalpha() for c in p)), "")
            how.append("first-part")
    s = re.sub(r"[?？(){}<>（）]", "", s)
    s = " ".join(s.split()).strip(" -–.:;'\"")
    letters = sum(c.isalpha() for c in s)
    if letters == 0 or (letters == 1 and script_of(s) not in ("CJK", "HANGUL")):
        return None, "empty"
    return s, "+".join(how) or "punctuation"


class Reservoir:
    def __init__(self, rng):
        self.rng, self.items, self.seen = rng, {}, Counter()

    def add(self, key, value, k=SAMPLES):
        self.seen[key] += 1
        bucket = self.items.setdefault(key, [])
        if len(bucket) < k:
            bucket.append(value)
        else:
            i = self.rng.randrange(self.seen[key])
            if i < k:
                bucket[i] = value


def census(docs, ns: str) -> dict:
    rng = random.Random(249)
    res = Reservoir(rng)
    c = Counter()
    pat, scripts, single, outcome, junk = Counter(), Counter(), Counter(), Counter(), Counter()
    for doc in docs:
        c["places"] += 1
        names = []
        for t in doc.get("toponyms") or []:
            tid = t.get("toponym_id") or ""
            name = tid.rsplit("@", 1)[0].strip()
            if name:
                names.append(name)
        if not names:
            c["places_without_names"] += 1
            continue
        c["places_with_names"] += 1
        marked = []
        for name in names:
            c["names"] += 1
            pid = doc.get("place_id")
            if not any(ch.isalpha() for ch in name):
                kind = "digits" if any(ch.isdigit() for ch in name) else "punctuation"
                junk[f"no-letters:{kind}"] += 1
                res.add(f"junk:no-letters:{kind}", [pid, name])
            if name.casefold() in _PLACEHOLDERS:
                junk["placeholder"] += 1
                res.add("junk:placeholder", [pid, name])
            if len(name) == 1 and name.isalpha():
                single[script_of(name)] += 1
                res.add(f"single:{script_of(name)}", [pid, name], 5)
            found = patterns(name)
            if _DOUBLE_DASH.search(name):
                pat["double_dash"] += 1
            if _EXPANSION.search(name) and script_of(name) in ("LATIN", "GREEK"):
                pat["expansion"] += 1
                res.add("pattern:expansion", [pid, name])
            if not name[0].isalnum() and name[0] not in _LEADING_LETTERLIKE:
                pat["leading_punctuation"] += 1
                res.add("pattern:leading_punctuation", [pid, name])
            if found:
                c["names_with_notation"] += 1
                marked.append((name, found))
                scripts[script_of(name)] += 1
                for p in found:
                    pat[p] += 1
                    res.add(f"pattern:{p}", [pid, name])
        if marked and len(marked) == len(names):
            c["places_notation_only"] += 1
            results = [(n, f, derive(n)) for n, f in marked]
            good = next((r for r in results if r[2][0]), None)
            name, found, (form, how) = good or results[0]
            outcome[how] += 1
            for p in found:
                outcome[f"pattern:{p}"] += 1
            if form:
                c["notation_only_derivable"] += 1
                res.add("derivable", [doc.get("place_id"), name, form, how], 40)
            else:
                res.add(f"underivable:{how}", [doc.get("place_id"), name])
    return {"ns": ns, "counts": dict(c), "patterns": dict(pat), "scripts_of_marked": dict(scripts),
            "single_character_names": dict(single), "notation_only_outcome": dict(outcome),
            "non_names": dict(junk), "samples": res.items}


def _read(path: Path):
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def report(out: Path) -> str:
    rows = [json.loads(p.read_text()) for p in sorted(out.glob("*.json"))]
    cols = ["places_with_names", "names", "names_with_notation", "places_notation_only",
            "notation_only_derivable"]
    lines = ["| ns | " + " | ".join(cols) + " | no-letter names |",
             "|---|" + "---|" * (len(cols) + 1)]
    total = Counter()
    for r in sorted(rows, key=lambda r: -r["counts"].get("places_notation_only", 0)):
        junk = sum(v for k, v in r["non_names"].items() if k.startswith("no-letters"))
        for k in cols:
            total[k] += r["counts"].get(k, 0)
        total["junk"] += junk
        lines.append(f"| {r['ns']} | " + " | ".join(f"{r['counts'].get(k, 0):,}" for k in cols)
                     + f" | {junk:,} |")
    lines.append("| **all** | " + " | ".join(f"{total[k]:,}" for k in cols) + f" | {total['junk']:,} |")
    for field in ("patterns", "notation_only_outcome", "single_character_names", "non_names"):
        agg = Counter()
        for r in rows:
            agg.update(r[field])
        lines += ["", f"**{field}** (all namespaces): "
                  + ", ".join(f"{k} {v:,}" for k, v in agg.most_common(30))]
    return "\n".join(lines) + f"\n\nnamespaces read: {len(rows)}\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["census", "report"])
    ap.add_argument("--staged", type=Path)
    ap.add_argument("--ns")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if a.action == "report":
        print(report(a.out))
        return
    path = a.staged / a.ns / "final" / "places.jsonl"
    result = census(_read(path), a.ns)
    result["source"] = {"path": str(path), "bytes": path.stat().st_size,
                        "mtime": int(path.stat().st_mtime)}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"{a.ns}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(a.ns, result["counts"])


if __name__ == "__main__":
    main()
