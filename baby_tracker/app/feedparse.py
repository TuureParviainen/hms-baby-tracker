"""Recover breast/pump side + minutes from free-text notes (one-time backfill).

Before the feed sheet existed, parents typed the side and length into the note:
"L, 13mins", "R,30mins", "L, 15m", "R. 5m", "Left 10", "13 min L". This module
parses those so the history shows up in the analytics. It only ever *fills*
empty fields (side IS NULL) and never touches the note itself. It runs on
request with a preview first (POST /api/backfill/notes?apply=false), never at
startup, so a value a parent cleared on purpose is not silently put back.
"""
from __future__ import annotations

import re

# Finnish vasen/oikea (v/o) are accepted alongside English l/r/left/right.
_SIDE_WORDS = {"l": "L", "left": "L", "v": "L", "vasen": "L",
               "r": "R", "right": "R", "o": "R", "oikea": "R"}
_SIDE = r"(?P<side>left|right|vasen|oikea|l|r|v|o)(?![a-zäö])"
# (?!\d) stops "60ml" backtracking to "6"; an amount in ml is never minutes.
# Unit = any word starting with "m" (min, mins, minutes, minuuttia, typo "mibs").
_MIN = r"(?P<min>\d{1,3})(?!\d)(?!\s*ml)\s*(?:m[a-zäö]*)?(?![a-zäö])"
_SEP = r"[\s,.:;/-]*"

SIDE_FIRST = re.compile(rf"^\s*{_SIDE}{_SEP}(?:{_MIN})?", re.I)
MIN_FIRST = re.compile(rf"^\s*{_MIN}{_SEP}{_SIDE}", re.I)
MIN_ONLY = re.compile(r"^\s*(?P<min>\d{1,3})(?!\d)(?!\s*ml)\s*m[a-zäö]*", re.I)
# "28min+ 15min", "15mins + 8 mins + 10mins": several sessions summed with "+".
_PLUS_MIN = re.compile(r"\+\s*(\d{1,3})(?!\d)(?!\s*ml)\s*m[a-zäö]*", re.I)
_ANY_SIDE = re.compile(r"(?<![a-zäö])(left|right|vasen|oikea|l|r|v|o)(?![a-zäö])", re.I)

MAX_PLAUSIBLE_MIN = 90


def parse_note(note: str | None) -> dict | None:
    """{side, duration_min, flag} from a note, or None when nothing is found.

    `flag` is set (and nothing should be applied) when the note is ambiguous:
    two sides in one note ("L 10 R 5") or an implausible length (> 90 min).
    """
    if not note:
        return None
    text = note.strip()
    m = SIDE_FIRST.match(text) or MIN_FIRST.match(text)
    if m:
        side = _SIDE_WORDS[m.group("side").lower()]
        minutes = int(m.group("min")) if m.group("min") else None
    else:
        m = MIN_ONLY.match(text)
        if not m:
            return None
        side, minutes = None, int(m.group("min"))
    if minutes is not None and "+" in text:
        minutes += sum(int(x) for x in _PLUS_MIN.findall(text[m.end("min"):]))
    flag = None
    sides = {_SIDE_WORDS[s.lower()] for s in _ANY_SIDE.findall(text)}
    if len(sides) > 1:
        flag = "both sides in one note"
    elif minutes is not None and minutes > MAX_PLAUSIBLE_MIN:
        flag = f"{minutes} min looks too long"
    return {"side": side, "duration_min": float(minutes) if minutes is not None else None,
            "flag": flag}


def candidates(rows: list[dict]) -> list[dict]:
    """Breast feeds / pumps whose note yields a side or minutes they don't have yet."""
    out = []
    for r in rows:
        is_breast = r.get("event_type") == "feed" and r.get("event_subtype") == "breast"
        is_pump = r.get("event_type") == "pump"
        if not (is_breast or is_pump):
            continue
        p = parse_note(r.get("note"))
        if not p:
            continue
        fill = {}
        if is_breast and r.get("side") is None and p["side"]:
            fill["side"] = p["side"]
        if r.get("duration_min") is None and p["duration_min"] is not None:
            fill["duration_min"] = p["duration_min"]
        if not fill and not p["flag"]:
            continue
        out.append({"id": r["id"], "logged_at": r["logged_at"], "event_type": r["event_type"],
                    "note": r.get("note"), "fill": {} if p["flag"] else fill,
                    "flag": p["flag"]})
    return out
