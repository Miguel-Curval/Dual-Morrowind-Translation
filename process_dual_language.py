#!/usr/bin/env python3
"""
Dual Morrowind Translation (DMT)

Creates dual-language Morrowind masters from two installs of the game, using
YAMPT (Yet Another Morrowind Plugin Toolkit) v0.25 or newer:

  1. yampt --make-base pairs each secondary-language master with its
     primary-language version (one JSON dictionary per master).
  2. Dialogue lines YAMPT could not pair are repaired by INFO id.
  3. Dialogue, books and descriptions get both languages ("Hallo *** Hello").
  4. yampt --convert turns copies of the secondary masters into the result.
  5. The result is installed into the output folder (with backups) and
     optionally registered in openmw.cfg.

Your game folders are only read, never written.

Usage:
    python3 process_dual_language.py --yampt /mnt/c/Portable/YAMPT/yampt.exe \\
        --primary-dir "/mnt/c/GOG Games/Morrowind Deutsch/Data Files" --lang-primary DE \\
        --secondary-dir "/mnt/c/GOG Games/Morrowind/Data Files" --lang-secondary EN \\
        --output-dir "/mnt/c/Games/Morrowind Dual"
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

# YAMPT dictionaries are JSON holding the raw bytes of the game text (not
# UTF-8). Reading them as latin-1 maps every byte to exactly one character, so
# text round-trips byte for byte whatever code page the game uses.
RAW = "latin-1"

DEFAULT_PLUGINS = ("Morrowind.esm", "Tribunal.esm", "Bloodmoon.esm")

# Record types that can get both languages:
#   INFO = dialogue, TEXT = book content, INDX = skill and magic effect
#   descriptions, DESC = birthsign, class and race descriptions,
#   FNAM = names of items, NPCs, classes etc., GMST = menu and message texts.
# Books are HTML-like (<BR> for a new line); the others are plain text where
# "\n" starts a new line. Names and menu texts stay on one line.
MERGEABLE_TYPES = ("INFO", "TEXT", "INDX", "DESC", "FNAM", "GMST")
DEFAULT_TYPES = ("INFO", "TEXT", "INDX")
BOOK_TYPES = ("TEXT",)
SAME_LINE_TYPES = ("FNAM", "GMST")
TYPE_NAMES = {"INFO": "Dialogue", "TEXT": "Books", "INDX": "Skills/effects", "DESC": "Descriptions",
              "FNAM": "Names", "GMST": "Menu texts"}

# Byte limits YAMPT enforces (it leaves longer texts unconverted, which would
# show the secondary language only). Such entries stay primary-only.
BYTE_LIMITS = {"INFO": 1024, "FNAM": 31}
MAX_INFO_BYTES = BYTE_LIMITS["INFO"]

# Windows code page of each localized edition (YAMPT's languages.json, which
# is preferred when present, has the same data).
LANGUAGE_CODEPAGES = {
    "EN": 1252, "DE": 1252, "FR": 1252, "IT": 1252, "ES": 1252, "PT": 1252, "NL": 1252,
    "SV": 1252, "DA": 1252, "NB": 1252, "FI": 1252, "CA": 1252, "GL": 1252,
    "PL": 1250, "HU": 1250, "CS": 1250, "SK": 1250, "SL": 1250, "HR": 1250, "RO": 1250,
    "RU": 1251, "UK": 1251, "BG": 1251, "SR": 1251,
}

# Typographic characters that some code pages lack, mapped to plain ASCII.
ASCII_FALLBACKS = {
    "\u2018": "'", "\u2019": "'", "\u201a": ",", "\u201c": '"', "\u201d": '"',
    "\u201e": '"', "\u2013": "-", "\u2014": "-", "\u2026": "...", "\u00ab": '"',
    "\u00bb": '"', "\u2039": "<", "\u203a": ">", "\u00df": "ss",
}

MANIFEST = ".dmt-manifest.json"
PLUGIN_EXTENSIONS = {".esm", ".esp", ".omwgame", ".omwaddon"}


class DualLanguageError(Exception):
    """An expected failure with a message meant for the user."""


# --------------------------------------------------------------------------
# Reading plugins
# --------------------------------------------------------------------------

DIALOGUE_TYPES = "TVGPJ"  # DIAL DATA byte: topic, voice, greeting, persuasion, journal


def _cstr(data):
    return data.split(b"\0", 1)[0].decode(RAW)


def iter_records(data, types=None):
    """
    Yield (type, start, end, subrecords) for each record of the given types
    (all if None) in a TES3 plugin. A record is a 16-byte header (type, size, two flags words)
    followed by subrecords of 8-byte header (name, size) plus data.
    """
    pos = 0
    while pos + 16 <= len(data):
        rtype = data[pos:pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        start, body, pos = pos, pos + 16, pos + 16 + size
        if types is not None and rtype not in types:
            continue
        subs = {}
        while body + 8 <= pos:
            sub_size = struct.unpack_from("<I", data, body + 4)[0]
            subs.setdefault(data[body:body + 4], data[body + 8:body + 8 + sub_size])
            body += 8 + sub_size
        yield rtype, start, pos, subs


def read_dialogue(path):
    """
    Map INFO id -> (dictionary key, text) for every dialogue line of a plugin.
    The key has YAMPT's format: "<type>^<topic>^<INFO id>". Ids that occur
    more than once map to None.
    """
    lines = {}
    prefix = None
    for rtype, _, _, subs in iter_records(Path(path).read_bytes(), (b"DIAL", b"INFO")):
        if rtype == b"DIAL":
            kind = subs.get(b"DATA", b"\0")[:1]
            letter = DIALOGUE_TYPES[kind[0]] if kind and kind[0] < len(DIALOGUE_TYPES) else "?"
            prefix = f"{letter}^{_cstr(subs.get(b'NAME', b''))}"
        elif prefix and b"INAM" in subs and b"NAME" in subs:
            iid = _cstr(subs[b"INAM"])
            entry = (f"{prefix}^{iid}", _cstr(subs[b"NAME"]))
            lines[iid] = None if iid in lines else entry
    return lines


def script_records(data):
    """Map lower-case script name -> (start, end, subrecords) of each SCPT record."""
    return {
        _cstr(subs.get(b"SCHD", b"")[:32]).lower(): (start, end, subs)
        for _, start, end, subs in iter_records(data, (b"SCPT",))
    }


def dialogue_scripts(data):
    """Map INFO id -> (start, end, result script) of each INFO record with a result script (BNAM)."""
    return {
        _cstr(subs[b"INAM"]): (start, end, subs[b"BNAM"])
        for _, start, end, subs in iter_records(data, (b"INFO",))
        if b"INAM" in subs and b"BNAM" in subs
    }


def replace_subrecord(record, name, value):
    """Return a copy of a raw record with the first subrecord called name set to value."""
    out, pos, done = [], 16, False
    while pos + 8 <= len(record):
        sub_size = struct.unpack_from("<I", record, pos + 4)[0]
        sub, pos_next = record[pos:pos + 4], pos + 8 + sub_size
        if sub == name and not done:
            out.append(sub + struct.pack("<I", len(value)) + value)
            done = True
        else:
            out.append(record[pos:pos_next])
        pos = pos_next
    body = b"".join(out)
    return record[:4] + struct.pack("<I", len(body)) + record[8:16] + body


STRING_LITERAL = re.compile(rb'"[^"\r\n]*"')


def code_shape(script):
    """Script code with string contents and spacing removed, for comparing logic."""
    return re.sub(rb"\s+", b" ", STRING_LITERAL.sub(b'""', script)).strip().lower()


def use_primary_scripts(target, source, is_broken=lambda name: False, force=()):
    """
    YAMPT translates names inside scripts only for commands it knows, so
    scripts can keep English topic or cell names that no longer exist
    (e.g. GetPCRank "House Telvanni"), and answer choices stay English.
    Where a script, or a dialogue line's result script, has exactly the same
    code as in the primary edition and differs only in quoted strings, the
    primary edition's version is used: it is what that edition runs, with its
    own names. Some primary editions have broken names of their own (the
    German one refers to "Uvirith's Grave"), so a version with more names
    that do not exist (is_broken) is not taken. Scripts named in force (ones
    YAMPT failed on) are always taken.
    Returns (number of scripts, number of dialogue scripts, forced names) replaced.
    """
    data, src = target.read_bytes(), source.read_bytes()
    theirs_scpt, theirs_bnam = script_records(src), dialogue_scripts(src)
    force = {n.lower() for n in force}
    edits, forced = [], set()

    for name, (start, end, subs) in script_records(data).items():
        other = theirs_scpt.get(name)
        if other is None or subs.get(b"SCTX") == other[2].get(b"SCTX"):
            continue
        same_code = (code_shape(subs.get(b"SCTX", b"")) == code_shape(other[2].get(b"SCTX", b""))
                     and subs.get(b"SCVR") == other[2].get(b"SCVR"))
        better = count_broken(other[2].get(b"SCTX"), is_broken) <= count_broken(subs.get(b"SCTX"), is_broken)
        if (same_code and better) or name in force:
            edits.append((start, end, src[other[0]:other[1]], "SCPT"))
            forced |= {name} & force

    for iid, (start, end, bnam) in dialogue_scripts(data).items():
        other = theirs_bnam.get(iid)
        if (other is not None and bnam != other[2] and code_shape(bnam) == code_shape(other[2])
                and count_broken(other[2], is_broken) <= count_broken(bnam, is_broken)):
            edits.append((start, end, replace_subrecord(data[start:end], b"BNAM", other[2]), "BNAM"))

    edits.sort()
    parts, last = [], 0
    for start, end, record, _ in edits:
        parts += [data[last:start], record]
        last = end
    if edits:
        target.write_bytes(b"".join(parts) + data[last:])
    return sum(e[3] == "SCPT" for e in edits), sum(e[3] == "BNAM" for e in edits), forced


def record_names(data):
    """Lower-case NAME (record id, or topic/cell name) of every record."""
    names = set()
    for rtype, _, _, subs in iter_records(data):
        if rtype != b"INFO" and b"NAME" in subs:
            names.add(_cstr(subs[b"NAME"]).lower())
    return names


COMMENT = re.compile(rb'^((?:[^";\r\n]|"[^"\r\n]*")*);[^\r\n]*', re.MULTILINE)


def quoted_names(script):
    """Quoted strings in a script, leaving out comments (from ";" to the end of the line)."""
    code = COMMENT.sub(rb"\1", script or b"")
    return [m[1:-1].decode(RAW) for m in STRING_LITERAL.findall(code)]


def count_broken(script, is_broken):
    return sum(1 for name in quoted_names(script) if is_broken(name))


def reference_checker(converted, originals):
    """
    Return is_broken(name): true for a topic or cell name of the original
    plugins (either language) that no longer exists in the converted ones.
    A script using such a name makes the game show an error like
    'Unable to find dialogue id "House Telvanni"'.
    """
    old_names = set()
    for path in originals:
        for _, _, _, subs in iter_records(path.read_bytes(), (b"DIAL", b"CELL")):
            old_names.add(_cstr(subs.get(b"NAME", b"")).lower())
    known = set().union(*(record_names(p.read_bytes()) for p in converted))
    return lambda name: name.lower() in old_names and name.lower() not in known


CELL_COMMAND = re.compile(
    rb"\b(?:GetPCCell|PositionCell|PlaceItemCell|CenterOnCell|COC|AIEscortCell|AIFollowCell)\b", re.IGNORECASE)


def cell_names(paths):
    """
    Lower-case names the plugins use for cells: cell records, cell
    conditions of dialogue lines (ANAM) and the quoted arguments of cell
    commands in scripts. Unnamed exterior cells are called by the menu text
    sDefaultCellname ("Wildnis"), which only shows up in the last two.
    """
    names = set()

    def from_script(text):
        for line in COMMENT.sub(rb"\1", text or b"").splitlines():
            if CELL_COMMAND.search(line):
                names.update(m[1:-1].decode(RAW).lower() for m in STRING_LITERAL.findall(line))

    for path in paths:
        for rtype, _, _, subs in iter_records(path.read_bytes(), (b"CELL", b"INFO", b"SCPT")):
            if rtype == b"CELL":
                names.add(_cstr(subs.get(b"NAME", b"")).lower())
            elif rtype == b"INFO":
                if b"ANAM" in subs:
                    names.add(_cstr(subs[b"ANAM"]).lower())
                from_script(subs.get(b"BNAM"))
            else:
                from_script(subs.get(b"SCTX"))
    names.discard("")
    return frozenset(names)


def find_broken_references(converted, is_broken):
    """Map each broken name used in a script of the converted plugins to where it is used."""
    broken = {}
    for path in converted:
        for rtype, _, _, subs in iter_records(path.read_bytes(), (b"SCPT", b"INFO")):
            text = subs.get(b"SCTX") if rtype == b"SCPT" else subs.get(b"BNAM")
            for name in quoted_names(text):
                if is_broken(name):
                    where = (_cstr(subs[b"SCHD"][:32]) if rtype == b"SCPT"
                             else f"dialogue line {_cstr(subs.get(b'INAM', b''))}")
                    broken.setdefault(name, []).append(f"{path.name} {where}")
    return broken


# --------------------------------------------------------------------------
# Dictionaries
# --------------------------------------------------------------------------

def load_dict(path):
    with open(path, "r", encoding=RAW) as f:
        return json.load(f)


def save_dict(path, data):
    with open(path, "w", encoding=RAW, newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def repair_dialogue(dictionary, secondary_lines, primary_lines):
    """
    Add dialogue YAMPT could not pair (usually because it could not match the
    topic name across languages). INFO ids are identical in both editions, so
    a missed English line is paired with the German line of the same id.
    Returns the number of lines added.
    """
    infos = dictionary.setdefault("INFO", [])
    done = {e["key"] for e in infos if e.get("status") == "translated"}
    added = 0
    for iid, sec in secondary_lines.items():
        prim = primary_lines.get(iid)
        if sec is None or prim is None or sec[0] in done or not sec[1] or not prim[1]:
            continue
        infos.append({"key": sec[0], "old": sec[1], "new": prim[1], "status": "translated"})
        done.add(sec[0])
        added += 1
    return added


def transcode(raw_text, source_cp, target_cp):
    """Re-encode raw bytes from one code page to another, degrading gracefully."""
    if source_cp == target_cp:
        return raw_text
    text = raw_text.encode(RAW).decode(source_cp, errors="replace")
    out = []
    for ch in text:
        try:
            ch.encode(target_cp)
            out.append(ch)
            continue
        except UnicodeEncodeError:
            pass
        fallback = ASCII_FALLBACKS.get(ch)
        if fallback is None:
            # Strip accents ("é" -> "e"); characters without one become "?".
            fallback = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode() or "?"
        out.append(fallback)
    return "".join(out).encode(target_cp, errors="replace").decode(RAW)


@dataclass
class TypeStats:
    merged: int = 0
    unpaired: int = 0
    identical: int = 0
    too_long: int = 0
    too_long_keys: list = field(default_factory=list)
    skipped: int = 0


@dataclass
class MergeSettings:
    types: tuple = DEFAULT_TYPES
    secondary_first: bool = False
    sep_short: str = " ~ "    # names and menu texts
    sep_line: str = "\n~ "    # dialogue, descriptions, books
    sep_block: str = "\n~\n"  # texts that already contain blank lines
    codepage_primary: str = "cp1252"
    codepage_secondary: str = "cp1252"
    max_info_bytes: int = MAX_INFO_BYTES
    # Lower-case cell names (see cell_names); menu texts equal to one of them
    # stay primary-only.
    reserved_names: frozenset = frozenset()


def make_dual(dictionary, settings):
    """
    In place: append (or prepend) the secondary text ("old") to the primary
    text ("new") of every translated entry of the selected types.
    Returns {type: TypeStats}.
    """
    stats = {}
    for rtype in settings.types:
        st = stats[rtype] = TypeStats()
        for entry in dictionary.get(rtype, []):
            primary, secondary = entry.get("new", ""), entry.get("old", "")
            if not secondary.strip():
                continue  # only in the primary edition, so not in the converted plugin either
            if entry.get("status") != "translated" or not primary.strip():
                st.unpaired += 1
                continue
            secondary = transcode(secondary, settings.codepage_secondary, settings.codepage_primary)
            if secondary.strip() == primary.strip():
                st.identical += 1  # same text in both languages: showing it twice adds nothing
                continue
            if rtype == "GMST" and ("%" in primary or "%" in secondary
                                    or primary.strip().lower() in settings.reserved_names
                                    or secondary.strip().lower() in settings.reserved_names):
                # A format string (doubled placeholders could crash the game),
                # or a text the game uses as a cell name, like sDefaultCellname
                # "Wildnis": the name of every unnamed exterior cell, which
                # dialogue conditions and scripts compare against.
                st.skipped += 1
                continue
            dual = join_texts(primary, secondary, rtype, settings)
            limit = settings.max_info_bytes if rtype == "INFO" else BYTE_LIMITS.get(rtype)
            if limit and len(dual) > limit:
                st.too_long += 1
                st.too_long_keys.append(entry["key"])
                continue
            entry["new"] = dual
            st.merged += 1
    return stats


BLANK_LINE = re.compile(r"\n[ \t\r]*\n")
BOOK_BLANK_LINE = re.compile(r"<BR>\s*<BR>", re.IGNORECASE)


def join_texts(primary, secondary, rtype, settings):
    """
    Join the two languages. Names and menu texts stay on one line (" ~ "),
    other texts get the secondary language on the next line ("\n~ "), and
    texts that already contain blank lines get "~" on a line of its own.
    In books a line break is <BR>, so the separator's "\n" become <BR>.
    """
    first, second = (secondary, primary) if settings.secondary_first else (primary, secondary)
    if rtype in SAME_LINE_TYPES:
        return f"{first.strip()}{settings.sep_short}{second.strip()}"
    if rtype in BOOK_TYPES:
        blank = BOOK_BLANK_LINE.search(primary) or BOOK_BLANK_LINE.search(secondary)
        sep = (settings.sep_block if blank else settings.sep_line).replace("\r", "").replace("\n", "<BR>")
        return f"{first}{sep}{second}"
    blank = BLANK_LINE.search(primary.strip()) or BLANK_LINE.search(secondary.strip())
    sep = settings.sep_block if blank else settings.sep_line
    return f"{first.rstrip()}{sep}{second.lstrip()}"


def combine_dicts(dictionaries):
    """
    Merge per-master dictionaries into one, keeping only translated entries
    (YAMPT ignores the rest anyway). A later master wins on equal keys, like
    its records win in the game. Passing the raw dictionaries to YAMPT instead
    would let an unpaired entry from one master (e.g. a German Tribunal that
    is a different edition than the English one) hide a translated entry with
    the same key from another master.
    """
    combined = {}
    for dictionary in dictionaries:
        for rtype, entries in dictionary.items():
            if not isinstance(entries, list):
                continue
            chapter = combined.setdefault(rtype, {})
            for e in entries:
                if e.get("status") == "translated":
                    chapter[e["key"]] = e
    return {rtype: list(chapter.values()) for rtype, chapter in combined.items()}


# --------------------------------------------------------------------------
# Paths
# --------------------------------------------------------------------------

def is_wsl():
    return shutil.which("wslpath") is not None


def to_windows_path(path):
    """Under WSL, convert a Linux path to the Windows form a .exe understands."""
    path = Path(path).resolve()
    if is_wsl():
        try:
            res = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, check=True)
            return res.stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    return str(path)


def from_user_path(value):
    """Accept both "C:\\Games\\..." and "/mnt/c/Games/..." on WSL."""
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", value) and is_wsl():
        res = subprocess.run(["wslpath", "-u", value], capture_output=True, text=True)
        if res.returncode == 0:
            return Path(res.stdout.strip())
    return Path(value)


def find_file(folder, name):
    """Case-insensitive lookup of a file in a folder."""
    exact = folder / name
    if exact.is_file():
        return exact
    for p in folder.iterdir() if folder.is_dir() else ():
        if p.name.lower() == name.lower() and p.is_file():
            return p
    return None


def load_codepages(yampt_exe):
    """Language code -> Python codec name, from YAMPT's languages.json if present."""
    table = dict(LANGUAGE_CODEPAGES)
    languages = yampt_exe.parent / "languages.json"
    try:
        for lang in json.loads(languages.read_text(encoding="utf-8")):
            table[lang["code"].upper()] = int(lang["codepage"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {code: f"cp{cp}" for code, cp in table.items()}


# --------------------------------------------------------------------------
# YAMPT
# --------------------------------------------------------------------------

@dataclass
class YamptError:
    message: str
    plugin: str = ""
    script: str = ""
    line: str = ""

    def __str__(self):
        where = f"{self.plugin} {self.script}: " if self.script else ""
        return f"{where}{self.message} in: {self.line}" if self.line else f"{where}{self.message}"


def parse_yampt_error(lines, i):
    """
    In a --debug log, script conversion is logged in blocks: an empty line,
    the plugin name, the script name, then "<<<" (old) and ">>>" (new) lines.
    """
    start = i
    while start > 0 and lines[start - 1].strip():
        start -= 1
    block = [l.strip() for l in lines[start:i]]
    error = YamptError(lines[i].replace("[error]", "", 1).strip())
    if len(block) >= 2 and Path(block[0]).suffix.lower() in PLUGIN_EXTENSIONS:
        error.plugin, error.script = block[0], block[1]
    error.line = next((l[3:].strip() for l in reversed(block) if l.startswith("<<<")), "")
    return error


def run_yampt(yampt_exe, args, cwd, expect, check=None):
    """
    Run yampt.exe in cwd. It fails when an expected file is missing or the
    check returns a problem. YAMPT also exits with 1 for problems it only logs
    (e.g. one script it could not convert); then the run counts as done and
    the [error] lines are returned, as they are only visible with --debug.
    """
    for p in expect:
        p.unlink(missing_ok=True)
    old_logs = set(Path(cwd).glob("yampt_*.log"))
    try:
        result = subprocess.run([str(yampt_exe), *args, "--debug"], cwd=cwd, capture_output=True)
    except OSError as e:
        raise DualLanguageError(f"Could not start {yampt_exe}: {e}") from e
    # With --debug, details (including silent [error] lines) go to the log only.
    new_logs = sorted(set(Path(cwd).glob("yampt_*.log")) - old_logs)
    output = "".join(p.read_text(encoding=RAW) for p in new_logs) or \
        (result.stdout + result.stderr).decode("cp1252", errors="replace")
    lines = output.splitlines()
    errors = [parse_yampt_error(lines, i) for i, line in enumerate(lines) if line.startswith("[error]")]

    problem = None
    missing = [p.name for p in expect if not p.is_file()]
    if missing:
        problem = f"missing output: {', '.join(missing)}"
    elif check:
        problem = check()
    if result.returncode not in (0, 1) or problem or (result.returncode == 1 and not errors):
        details = [f"yampt.exe {args[0]} exited with code {result.returncode}"]
        if problem:
            details.append(problem)
        details += [str(e) for e in errors[-10:]] or [l for l in lines if not l.startswith(("<<<", "  "))][-15:]
        raise DualLanguageError("\n  ".join(details))
    return errors


def make_base(yampt_exe, secondary, primary, work_dir):
    out = work_dir / f"{secondary.stem}.BASE.json"
    errors = run_yampt(yampt_exe, ["--make-base", "-f", to_windows_path(secondary), to_windows_path(primary)],
                       cwd=work_dir, expect=[out])
    return out, errors


def convert(yampt_exe, pairs, dictionaries, staging):
    """
    Convert copies of the secondary plugins inside staging. Scripts YAMPT
    could not convert are taken from the primary plugin instead.
    Returns (converted files, replaced scripts, remaining YAMPT errors).
    """
    plugins = [sec for sec, _ in pairs]
    copies = []
    for p in plugins:
        copy = staging / p.name
        shutil.copy2(p, copy)
        copies.append(copy)
    args = ["--convert", "-f", *(to_windows_path(c) for c in copies),
            "-d", *(to_windows_path(d) for d in dictionaries)]
    # YAMPT writes the result under the plugin's file name into its working
    # directory, which is also where the copies are, so check they changed.
    before = {c: file_hash(c) for c in copies}

    def check():
        unchanged = [c.name for c in copies if file_hash(c) == before[c]]
        return f"not converted: {', '.join(unchanged)}" if unchanged else None

    errors = run_yampt(yampt_exe, args, cwd=staging, expect=[], check=check)

    is_broken = reference_checker(copies, [p for pair in pairs for p in pair])
    replaced = {}
    for (sec, prim), copy in zip(pairs, copies):
        failed = {e.script for e in errors if e.script and e.plugin.lower() == sec.name.lower()}
        scripts, results, fixed = use_primary_scripts(copy, prim, is_broken, force=failed)
        replaced[sec.name] = (scripts, results)
        errors = [e for e in errors if e.plugin.lower() != sec.name.lower() or e.script.lower() not in fixed]
        st = sec.stat()
        os.utime(copy, (st.st_atime, st.st_mtime))  # keep the original load order
    return copies, replaced, errors


# --------------------------------------------------------------------------
# Installing with backups
# --------------------------------------------------------------------------

def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(folder):
    """
    The manifest lists the files this tool wrote into a folder:
    {"files": {name: sha256}, "originals": {name: backup path relative to folder}}.
    """
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"files": {}, "originals": {}}
    if "files" not in manifest:  # first version: {name: sha256}
        manifest = {"files": manifest, "originals": {}}
    manifest.setdefault("originals", {})
    return manifest


def original_of(path):
    """
    The file to read as input for path. If path is a dual plugin this tool
    installed earlier (e.g. into the game's own folder), converting it again
    would add the secondary language twice, so its backed-up original is used.
    """
    manifest = load_manifest(path.parent)
    if manifest["files"].get(path.name) != file_hash(path):
        return path
    recorded = manifest["originals"].get(path.name)
    candidates = [path.parent / recorded] if recorded else []
    candidates += sorted(path.parent.glob(f"dmt-backup-*/{path.name}"))  # oldest first
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise DualLanguageError(f"{path} was created by this tool and its original is not in a dmt-backup folder; "
                            f"restore the original file first")


def install(files, output_dir):
    """
    Move the files into output_dir. A file already there is backed up first,
    unless it is one this tool wrote earlier (tracked in a manifest), so
    original game files are never lost and repeated runs do not pile up copies.
    Returns the backup folder, or None.
    """
    manifest = load_manifest(output_dir)
    backup_dir = None
    for f in files:
        target = output_dir / f.name
        if target.is_file() and file_hash(target) != manifest["files"].get(f.name):
            if backup_dir is None:
                backup_dir = output_dir / f"dmt-backup-{time.strftime('%Y%m%d-%H%M%S')}"
                backup_dir.mkdir(exist_ok=True)
            shutil.copy2(target, backup_dir / f.name)
            manifest["originals"][f.name] = f"{backup_dir.name}/{f.name}"
        os.replace(f, target)
        manifest["files"][f.name] = file_hash(target)

    (output_dir / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return backup_dir


# --------------------------------------------------------------------------
# OpenMW
# --------------------------------------------------------------------------

OPENMW_ENCODINGS = {"cp1250": "win1250", "cp1251": "win1251", "cp1252": "win1252"}


def register_with_openmw(cfg_path, data_dir, codepage_primary):
    """
    Add data_dir as the last data= entry in openmw.cfg. OpenMW takes a file
    from the last data folder that contains it, so the converted masters
    override the originals without touching them.
    """
    print("\n[OpenMW] Updating openmw.cfg...")
    if not cfg_path.is_file():
        raise DualLanguageError(f"openmw.cfg not found: {cfg_path}")

    with open(cfg_path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()

    win_dir = to_windows_path(data_dir)
    entry = f'data="{win_dir}"'

    def norm(line):
        return line.split("=", 1)[1].strip().strip('"').replace("/", "\\").rstrip("\\").lower()

    data_idx = [i for i, l in enumerate(lines) if l.strip().startswith("data=")]
    ours = [i for i in data_idx if norm(lines[i]) == win_dir.lower().rstrip("\\")]

    if ours and ours[-1] == data_idx[-1]:
        print(f"  ✓ Already registered: {entry}")
    else:
        backup = cfg_path.with_name(f"{cfg_path.name}.{time.strftime('%Y%m%d-%H%M%S')}.bak")
        shutil.copy2(cfg_path, backup)
        for i in reversed(ours):
            del lines[i]
        data_idx = [i for i, l in enumerate(lines) if l.strip().startswith("data=")]
        lines.insert(data_idx[-1] + 1 if data_idx else len(lines), entry)
        with open(cfg_path, "w", encoding="utf-8", newline="") as f:
            f.write(newline.join(lines) + newline)
        print(f"  ✓ Added {entry}")
        print(f"  Backup: {backup}")

    if win_dir.startswith("\\\\"):
        print("  Warning: the output folder is inside the WSL file system. OpenMW can only read it while")
        print("  WSL is running. Use an --output-dir on a Windows drive (e.g. /mnt/c/...).")

    for line in lines:
        if line.strip().startswith("data="):
            folder = line.split("=", 1)[1].strip().strip('"')
            local = from_user_path(folder) if is_wsl() else Path(folder)
            if not local.is_dir():
                print(f"  Warning: data folder does not exist: {folder}")

    expected = OPENMW_ENCODINGS.get(codepage_primary)
    current = next((l.split("=", 1)[1].strip() for l in lines if l.strip().startswith("encoding=")), None)
    if expected and current and current != expected:
        print(f"  Warning: openmw.cfg has encoding={current}, but the primary language needs encoding={expected}")


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def parse_separator(value):
    return value.replace("\\n", "\n").replace("\\r", "\r").replace("\\t", "\t")


def build_arg_parser():
    p = argparse.ArgumentParser(
        description="Create dual-language Morrowind masters from two installs of the game, using YAMPT.",
    )
    g = p.add_argument_group("required")
    g.add_argument("--yampt", required=True, help="Path to yampt.exe (v0.25 or newer)")
    g.add_argument("--primary-dir", required=True,
                   help='"Data Files" of the primary-language game, e.g. the German install')
    g.add_argument("--lang-primary", required=True, help="Primary language code, e.g. DE")
    g.add_argument("--secondary-dir", required=True,
                   help='"Data Files" of the secondary-language game, e.g. the English install')
    g.add_argument("--lang-secondary", required=True, help="Secondary language code, e.g. EN")
    g.add_argument("--output-dir", required=True,
                   help="Where the dual masters go. Existing files there are backed up first")

    o = p.add_argument_group("settings")
    o.add_argument("--plugins", nargs="+", default=None,
                   help=f"Masters to convert (default: those of {', '.join(DEFAULT_PLUGINS)} found in both folders)")
    o.add_argument("--work-dir", default="dmt-work", help="Folder for dictionaries and logs (default: ./dmt-work)")
    o.add_argument("--user-dict", nargs="+", default=[], metavar="JSON",
                   help="Extra YAMPT dictionaries; they take priority over the generated ones")
    o.add_argument("--secondary-first", action="store_true", help="Put the secondary language first")
    o.add_argument("--types", default=",".join(DEFAULT_TYPES),
                   help=f"Record types to make dual, from {', '.join(MERGEABLE_TYPES)} "
                        f"(default: {','.join(DEFAULT_TYPES)})")
    o.add_argument("--sep-short", default=" ~ ",
                   help='Separator for names and menu texts (default: " ~ ")')
    o.add_argument("--sep-line", default="\\n~ ",
                   help='Separator for dialogue, descriptions and books (default: "\\n~ ")')
    o.add_argument("--sep-block", default="\\n~\\n",
                   help='Separator for texts that already contain blank lines (default: "\\n~\\n"). '
                        'In books, \\n becomes <BR>')
    o.add_argument("--max-info-bytes", type=int, default=MAX_INFO_BYTES,
                   help=f"Longest dual dialogue line (default: {MAX_INFO_BYTES}, YAMPT's limit)")
    o.add_argument("--no-repair", action="store_true",
                   help="Do not add dialogue lines YAMPT could not pair")
    o.add_argument("--openmw-cfg", default=None,
                   help="Register --output-dir in this openmw.cfg (a backup is made)")
    return p


def print_yampt_errors(errors):
    if errors:
        print(f"  Warning: YAMPT logged {len(errors)} error(s):")
        for e in errors[:10]:
            print(f"    {e}")


def print_stats(name, repaired, stats, settings):
    print(f"  {name}: {repaired} dialogue lines repaired by INFO id")
    print(f"    {'':16}{'dual':>8}{'unpaired':>10}{'same':>7}{'too long':>10}")
    for rtype, st in stats.items():
        print(f"    {TYPE_NAMES[rtype]:16}{st.merged:>8}{st.unpaired:>10}{st.identical:>7}{st.too_long:>10}")
    for rtype, st in stats.items():
        if st.too_long:
            limit = settings.max_info_bytes if rtype == "INFO" else BYTE_LIMITS[rtype]
            print(f"    {st.too_long} {TYPE_NAMES[rtype].lower()} entries would exceed {limit} bytes and stay "
                  f"primary-only, e.g. {st.too_long_keys[0]}")
        if st.skipped:
            print(f"    {st.skipped} menu texts stay primary-only (placeholders like %s, or cell names)")


def main(argv=None):
    # A Windows console or a redirected stdout may not be able to show "✓".
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_arg_parser().parse_args(argv)
    try:
        return run(args)
    except DualLanguageError as e:
        print(f"\n✗ {e}", file=sys.stderr)
        return 1


def run(args):
    yampt_exe = from_user_path(args.yampt)
    primary_dir = from_user_path(args.primary_dir)
    secondary_dir = from_user_path(args.secondary_dir)
    output_dir = from_user_path(args.output_dir)
    work_dir = from_user_path(args.work_dir)
    user_dicts = [from_user_path(d) for d in args.user_dict]
    lang_primary, lang_secondary = args.lang_primary.upper(), args.lang_secondary.upper()

    types = tuple(t.strip().upper() for t in args.types.split(",") if t.strip())
    unknown = [t for t in types if t not in MERGEABLE_TYPES]
    if unknown:
        raise DualLanguageError(f"Unknown record type(s) {', '.join(unknown)}; choose from {', '.join(MERGEABLE_TYPES)}")
    if not yampt_exe.is_file():
        raise DualLanguageError(f"yampt.exe not found: {yampt_exe}")
    for d in (primary_dir, secondary_dir):
        if not d.is_dir():
            raise DualLanguageError(f"Folder not found: {d}")
    for d in user_dicts:
        if not d.is_file():
            raise DualLanguageError(f"Dictionary not found: {d}")
    if output_dir.resolve() in (primary_dir.resolve(), secondary_dir.resolve()):
        print("Note: the output folder is a game folder; the files replaced there are backed up first.")

    codepages = load_codepages(yampt_exe)
    settings = MergeSettings(
        types=types,
        secondary_first=args.secondary_first,
        sep_short=parse_separator(args.sep_short),
        sep_line=parse_separator(args.sep_line),
        sep_block=parse_separator(args.sep_block),
        codepage_primary=codepages.get(lang_primary, "cp1252"),
        codepage_secondary=codepages.get(lang_secondary, "cp1252"),
        max_info_bytes=args.max_info_bytes,
    )

    pairs = []
    for name in args.plugins or DEFAULT_PLUGINS:
        sec, prim = find_file(secondary_dir, name), find_file(primary_dir, name)
        if sec and prim:
            pair = (original_of(sec), original_of(prim))
            for given, used in zip((sec, prim), pair):
                if used != given:
                    print(f"Note: {given} is a dual file from an earlier run; reading the original {used} instead.")
            pairs.append(pair)
        elif args.plugins:
            raise DualLanguageError(f"{name} must exist in both {secondary_dir} and {primary_dir}")
    if not pairs:
        raise DualLanguageError(f"None of {', '.join(DEFAULT_PLUGINS)} found in both {secondary_dir} and {primary_dir}")

    first, second = (lang_secondary, lang_primary) if args.secondary_first else (lang_primary, lang_secondary)
    print("=" * 64)
    print("Dual Morrowind Translation")
    print(f"Primary {lang_primary} ({settings.codepage_primary}), secondary {lang_secondary} "
          f"({settings.codepage_secondary}), {first} first")
    print(f"Plugins: {', '.join(s.name for s, _ in pairs)}")
    print("=" * 64)

    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    print("\n[1/3] Building dual dictionaries...")
    dictionaries = []
    for sec, prim in pairs:
        base_file, errors = make_base(yampt_exe, sec, prim, work_dir)
        dictionary = load_dict(base_file)
        repaired = 0 if args.no_repair else repair_dialogue(dictionary, read_dialogue(sec), read_dialogue(prim))
        if "GMST" in settings.types and not settings.reserved_names:
            settings.reserved_names = cell_names([p for pair in pairs for p in pair])
        stats = make_dual(dictionary, settings)
        dictionaries.append(dictionary)
        print_stats(sec.name, repaired, stats, settings)
        print_yampt_errors(errors)
    dual_file = work_dir / "DUAL.json"
    save_dict(dual_file, combine_dicts(dictionaries))
    print(f"  ✓ {dual_file}")

    print("\n[2/3] Converting with YAMPT...")
    staging = Path(tempfile.mkdtemp(prefix=".dmt-staging-", dir=output_dir))
    try:
        converted, replaced, errors = convert(yampt_exe, pairs, [dual_file, *user_dicts], staging)
        print(f"  ✓ Converted {len(converted)} plugin(s)")
        for name, (scripts, results) in replaced.items():
            if scripts or results:
                    print(f"  ✓ {name}: {scripts} scripts and {results} dialogue scripts taken from the "
                          f"{lang_primary} edition (same code, names YAMPT missed)")
        print_yampt_errors(errors)

        originals = [p for pair in pairs for p in pair]
        primaries = [prim for _, prim in pairs]
        broken = find_broken_references(converted, reference_checker(converted, originals))
        inherited = find_broken_references(primaries, reference_checker(primaries, originals))
        new = {name: where for name, where in broken.items() if name not in inherited}
        if new:
            print(f"  Warning: {len(new)} name(s) in scripts no longer exist; the game may show errors:")
            for name, where in sorted(new.items())[:15]:
                print(f'    "{name}" in {", ".join(where[:3])}')
        if len(broken) > len(new):
            print(f"  Note: {len(broken) - len(new)} other broken name(s) in scripts are the same in the original "
                  f"{lang_primary} game: {', '.join(sorted(set(broken) - set(new)))}")

        print("\n[3/3] Installing...")
        backup_dir = install(converted, output_dir)
    finally:
        for log in staging.glob("yampt_*.log"):
            shutil.copy2(log, work_dir / log.name)
        shutil.rmtree(staging, ignore_errors=True)
    for f in converted:
        print(f"  ✓ {output_dir / f.name}")
    if backup_dir:
        print(f"  Previous files backed up to {backup_dir}")

    if args.openmw_cfg:
        register_with_openmw(from_user_path(args.openmw_cfg), output_dir, settings.codepage_primary)

    print("\n" + "=" * 64)
    print(f"✓ Done. Dictionaries and YAMPT logs are in {work_dir}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    sys.exit(main())
