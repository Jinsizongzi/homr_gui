# -*- coding: utf-8 -*-
"""mscx -> MuseScore 3.6.2 clipboard payload (application/musescore/stafflist).

Converts a .mscx score (as produced by `MuseScore3.exe input.musicxml -o
output.mscx`) into the XML that MuseScore 3.6.2 accepts on Ctrl+V.

Format contract derived from MuseScore 3.6.2 sources (libmscore/paste.cpp
pasteStaff, select.cpp staffMimeData, scorefile.cpp writeSegments,
location.cpp). Key rules:
  - Root: <StaffList version="3.02" tick="0" len="TICKS" staff="0" staves="N">
    where len MUST equal the total stream duration in ticks (480/quarter).
  - One <Staff id="k"> per source staff, k = 0-based; inside: <voiceOffset>
    first (it triggers makeGap at the destination), then a flat voice-major
    event stream with no <Measure>/<voice> wrappers.
  - The reader keeps ONE tick cursor across the whole payload (it is NOT
    reset per Staff); position jumps are written as relative
    <location><voices>dv</voices><fractions>dt</fractions></location>
    (fractions in whole-note units, may be negative). Track resets on each
    <Staff id> tag, so staff changes never need <staves>/<voices> tags.
  - Chord/Rest bodies from the .mscx are reused verbatim; only <linked>/
    <linkedMain> must be dropped and Spanner locations would need
    file->clipboard rebasing (homr output contains no spanners; they are
    dropped with a warning if ever encountered).

MIME type must be set via Qt (QMimeData.setData) from a live Qt process.
"""

import copy
import subprocess
import sys
import xml.etree.ElementTree as ET
from fractions import Fraction

DIVISION = 480  # ticks per quarter; Fraction(1,1) (whole note) = 4*DIVISION

# TDuration names -> nominal fraction of a whole note (durationtype.cpp)
DURATION_FRACTIONS = {
    "long": Fraction(4, 1),
    "breve": Fraction(2, 1),
    "whole": Fraction(1, 1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
    "128th": Fraction(1, 128),
    "256th": Fraction(1, 256),
    "512th": Fraction(1, 512),
    "1024th": Fraction(1, 1024),
}

# Stream-level elements we deliberately do not carry into the clipboard:
# the destination score keeps its own clefs/keys/meters, and paste ignores
# KeySig/TimeSig/BarLine anyway (paste.cpp:423-429).
SKIP_STREAM_TAGS = {"Clef", "KeySig", "TimeSig", "BarLine", "Breath"}

VOICES = 4


class MscxError(Exception):
    pass


def _parse_fraction(text):
    text = text.strip()
    if "/" in text:
        num, den = text.split("/")
        return Fraction(int(num), int(den))
    # bare int = raw ticks (xmlreader.cpp readFraction)
    return Fraction(int(text), 4 * DIVISION)


def _format_fraction(frac):
    frac = Fraction(frac)
    return f"{frac.numerator}/{frac.denominator}"


def _cr_nominal_fraction(el, measure_len):
    """Duration fraction of a Chord/Rest element, before tuplet scaling."""
    dtype = el.findtext("durationType")
    if dtype is None:
        raise MscxError(f"<{el.tag}> without durationType")
    dtype = dtype.strip()
    dots = int(el.findtext("dots", "0"))
    dur = el.find("duration")
    if dur is not None:
        return _parse_fraction(dur.text)
    if dtype == "measure":
        # full-measure rest without explicit duration: measure length
        return measure_len
    base = DURATION_FRACTIONS.get(dtype)
    if base is None:
        raise MscxError(f"unknown durationType {dtype!r}")
    return base * (Fraction(2) - Fraction(1, 2 ** dots))


def _is_grace_chord(el):
    return el.tag == "Chord" and any(
        el.find(t) is not None
        for t in ("acciaccatura", "appoggiatura", "grace4", "grace16",
                  "grace32", "grace8after", "grace16after", "grace32after")
    )


def _rebase_spanner(spanner, measure_idx, starts, warnings):
    """Rewrite a Tie/Slur <Spanner> endpoint location from file mode to
    clipboard mode.

    File mode (.mscx) writes endpoint deltas as measure-relative rtick
    fractions plus a <measures> index delta; clipboard mode expects a single
    absolute tick delta in <fractions> and no <measures> (location.cpp
    fillForElement absfrac split). With dm = <measures>, df = <fractions>:
    abs delta = starts[m+dm] - starts[m] + df. Returns False for endpoints
    pointing outside the score (dangling; caller drops the spanner).
    """
    for endpoint_tag in ("next", "prev"):
        endpoint = spanner.find(endpoint_tag)
        if endpoint is None:
            continue
        loc = endpoint.find("location")
        if loc is None:
            continue
        meas_el = loc.find("measures")
        dm = int(meas_el.text) if meas_el is not None else 0
        if dm == 0:
            continue  # same measure: rtick delta == absolute delta already
        target = measure_idx + dm
        if target < 0 or target >= len(starts):
            return False
        fr_el = loc.find("fractions")
        df = _parse_fraction(fr_el.text) if fr_el is not None else Fraction(0)
        df += starts[target] - starts[measure_idx]
        loc.remove(meas_el)
        if fr_el is None:
            fr_el = ET.SubElement(loc, "fractions")
        fr_el.text = _format_fraction(df)
    return True


def _clean_event(el, warnings, measure_idx=None, starts=None):
    """Copy a Chord/Rest/Tuplet element, dropping clipboard-unsafe children
    and rebasing Tie/Slur spanner locations to clipboard semantics."""
    el = copy.deepcopy(el)
    for parent in el.iter():
        for child in list(parent):
            if child.tag in ("linked", "linkedMain", "lid"):
                parent.remove(child)
            elif child.tag == "Spanner":
                ok = (measure_idx is not None
                      and _rebase_spanner(child, measure_idx, starts, warnings))
                if not ok:
                    stype = child.get("type", "?")
                    warnings.append(f"dropped <Spanner type={stype}>")
                    parent.remove(child)
    if el.tag == "Tuplet" and "id" in el.attrib:
        del el.attrib["id"]
    return el


class _Event:
    __slots__ = ("kind", "tick", "advance", "element")

    def __init__(self, kind, tick, advance, element):
        self.kind = kind          # 'cr' | 'tuplet' | 'endTuplet'
        self.tick = tick          # Fraction, absolute (whole-note units)
        self.advance = advance    # Fraction cursor advance (0 for markers)
        self.element = element    # cleaned ET element or None (endTuplet)


def _parse_staff(staff_el, warnings):
    """Parse one <Staff> content section -> (voices dict, total_len).

    voices: {voice_index: [_Event, ...]} with absolute ticks.
    """
    voices = {}
    nominal = Fraction(4, 4)  # default 4/4 when no TimeSig anywhere

    # pass 1: measure start table (needed to rebase spanner endpoints)
    measures = [m for m in staff_el if m.tag != "VBox" and m.tag == "Measure"]
    starts, lens = [], []
    tick = Fraction(0)
    for measure in measures:
        # sigN/sigD of an in-measure TimeSig updates the nominal length
        ts = measure.find(".//TimeSig")
        if ts is not None:
            sig_n, sig_d = ts.findtext("sigN"), ts.findtext("sigD")
            if sig_n and sig_d:
                nominal = Fraction(int(sig_n), int(sig_d))
        m_len = measure.get("len")
        starts.append(tick)
        lens.append(_parse_fraction(m_len) if m_len else nominal)
        tick += lens[-1]

    # pass 2: event streams
    for m_idx, measure in enumerate(measures):
        measure_start = starts[m_idx]
        measure_len = lens[m_idx]

        for v_idx, voice_el in enumerate(m for m in measure if m.tag == "voice"):
            if v_idx >= VOICES:
                warnings.append("more than 4 voices in a measure; extras dropped")
                break
            cursor = measure_start
            tuplet_ratio = []  # stack of Fraction(normal, actual)
            events = voices.setdefault(v_idx, [])
            for el in voice_el:
                tag = el.tag
                if tag == "location":
                    fr = el.find("fractions")
                    if fr is not None:
                        cursor += _parse_fraction(fr.text)
                elif tag == "Tuplet":
                    normal = int(el.findtext("normalNotes"))
                    actual = int(el.findtext("actualNotes"))
                    tuplet_ratio.append(Fraction(normal, actual))
                    events.append(_Event("tuplet", cursor, Fraction(0),
                                         _clean_event(el, warnings)))
                elif tag == "endTuplet":
                    if tuplet_ratio:
                        tuplet_ratio.pop()
                    events.append(_Event("endTuplet", cursor, Fraction(0), None))
                elif tag in ("Chord", "Rest", "RepeatMeasure"):
                    if _is_grace_chord(el):
                        # grace chords ride at the next CR's tick, no advance
                        events.append(_Event("cr", cursor, Fraction(0),
                                             _clean_event(el, warnings, m_idx, starts)))
                        continue
                    frac = _cr_nominal_fraction(el, measure_len)
                    for ratio in tuplet_ratio:
                        frac *= ratio
                    events.append(_Event("cr", cursor, frac,
                                         _clean_event(el, warnings, m_idx, starts)))
                    cursor += frac
                elif tag in SKIP_STREAM_TAGS:
                    continue
                else:
                    warnings.append(f"skipped stream element <{tag}>")

    total = (starts[-1] + lens[-1]) if starts else Fraction(0)
    return voices, total


def _indent_xml(el, level):
    pad = "  " * level
    lines = []
    attrs = "".join(f' {k}="{v}"' for k, v in el.attrib.items())
    children = list(el)
    text = (el.text or "").strip()
    if not children and not text:
        lines.append(f"{pad}<{el.tag}{attrs}/>")
    elif not children:
        lines.append(f"{pad}<{el.tag}{attrs}>{text}</{el.tag}>")
    else:
        lines.append(f"{pad}<{el.tag}{attrs}>")
        for child in children:
            lines.extend(_indent_xml(child, level + 1))
        lines.append(f"{pad}  </{el.tag}>")  # MuseScore closes at child indent
    return lines


def mscx_to_stafflist(mscx_source):
    """Convert .mscx (path or XML string) to stafflist payload bytes.

    Returns (payload_bytes, warnings:list[str]).
    """
    warnings = []
    if "<" in str(mscx_source)[:50]:
        root = ET.fromstring(mscx_source)
    else:
        root = ET.parse(mscx_source).getroot()
    score = root.find("Score")
    if score is None:
        raise MscxError("no <Score> in mscx")
    division = int(score.findtext("Division", str(DIVISION)))
    if division != DIVISION:
        raise MscxError(f"unexpected Division {division}")

    # Content sections: <Staff id="k"> directly under Score, in vertical order
    staff_sections = [s for s in score if s.tag == "Staff"]
    if not staff_sections:
        raise MscxError("no staff content in mscx")

    staves = []
    total_len = None
    for staff_el in staff_sections:
        voices, staff_len = _parse_staff(staff_el, warnings)
        staves.append(voices)
        if total_len is None or staff_len > total_len:
            total_len = staff_len

    len_ticks = int(total_len * 4 * DIVISION)

    out = ['<?xml version="1.0" encoding="UTF-8"?>']
    out.append(
        f'<StaffList version="3.02" tick="0" len="{len_ticks}" '
        f'staff="0" staves="{len(staves)}">'
    )
    cur_tick = Fraction(0)  # single cursor across the WHOLE payload
    for staff_idx, voices in enumerate(staves):
        out.append(f'  <Staff id="{staff_idx}">')
        out.append("    <voiceOffset>")
        for v in sorted(voices):
            if not voices[v]:
                continue
            offset = int(voices[v][0].tick * 4 * DIVISION)
            out.append(f'      <voice id="{v}">{offset}</voice>')
        out.append("      </voiceOffset>")
        cur_voice = 0  # reader resets track at each <Staff id>
        for v in sorted(voices):
            for ev in voices[v]:
                if ev.kind == "endTuplet":
                    out.append("    <endTuplet/>")
                    continue
                if ev.tick != cur_tick or v != cur_voice:
                    out.append("    <location>")
                    if v != cur_voice:
                        out.append(f"      <voices>{v - cur_voice}</voices>")
                    if ev.tick != cur_tick:
                        delta = _format_fraction(ev.tick - cur_tick)
                        out.append(f"      <fractions>{delta}</fractions>")
                    out.append("      </location>")
                    cur_tick = ev.tick
                    cur_voice = v
                out.extend(_indent_xml(ev.element, 2))
                cur_tick += ev.advance
        out.append("    </Staff>")
    out.append("  </StaffList>")
    out.append("")
    return "\n".join(out).encode("utf-8"), warnings


def musicxml_to_stafflist(musicxml_path, musescore_exe, work_dir=None):
    """Full chain: .musicxml -> (MuseScore3 CLI) -> .mscx -> payload bytes."""
    import os
    import tempfile

    if work_dir is None:
        work_dir = tempfile.gettempdir()
    mscx_path = os.path.join(
        work_dir,
        os.path.splitext(os.path.basename(musicxml_path))[0] + "_clip.mscx",
    )
    subprocess.run(
        [musescore_exe, musicxml_path, "-o", mscx_path],
        check=True, capture_output=True, timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return mscx_to_stafflist(mscx_path)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: stafflist.py score.mscx [out.xml]")
        sys.exit(1)
    payload, warns = mscx_to_stafflist(sys.argv[1])
    for w in warns:
        print(f"warning: {w}", file=sys.stderr)
    if len(sys.argv) > 2:
        with open(sys.argv[2], "wb") as f:
            f.write(payload)
        print(f"wrote {len(payload)} bytes -> {sys.argv[2]}")
    else:
        sys.stdout.buffer.write(payload)
