# Dual Morrowind Translation

DMT for short. This tool creates dual-language versions of The Elder Scrolls III: Morrowind's masters (Morrowind, Tribunal, Bloodmoon), for both the original engine and OpenMW.

## Overview

Dialogue, books and skill/magic effect descriptions show both languages. Names and menu texts can be made dual too (see `--types`); by default they stay in the primary language.

```
Ich fand Saprius Entius.
~ I found Saprius Entius.
```

The separator depends on the kind of text:

| Text | Separator | Example |
| --- | --- | --- |
| Names and menu texts | `" ~ "` | `Krieger ~ Warrior` |
| Dialogue, descriptions, books | `"\n~ "` | as above |
| Texts that already contain blank lines | `"\n~\n"` | `~` on a line of its own |

In books a line break is `<BR>`, so there the separators become `<BR>~ ` and `<BR>~<BR>`. Colors are not used: books could show them, but dialogue and descriptions cannot (neither engine supports color markup there), and a mix would be inconsistent.

## What you need

- **Python 3.8+** (no extra packages). On Windows it runs under WSL or with a native Python.
- **[YAMPT](https://www.nexusmods.com/morrowind/mods/44518) v0.25 or newer** (Yet Another Morrowind Plugin Toolkit; `yampt.exe` is its command-line tool).
- **Two installs of Morrowind** with Tribunal and Bloodmoon: one in the primary language (e.g. German) and one in the secondary language (e.g. English).

## How it works

1. `yampt --make-base` pairs each master of the secondary edition with the primary edition.
2. Dialogue lines YAMPT could not pair (it misses some topics, e.g. "travel together" / "gemeinsam reisen") are paired by their INFO id, which is the same in every edition.
3. The paired texts are joined into one dual dictionary.
4. `yampt --convert` turns copies of the secondary masters into primary-language masters with the dual texts.
5. YAMPT translates names inside scripts only for commands it knows, so some scripts keep English topic or cell names that no longer exist (e.g. `GetPCRank "House Telvanni"`, which makes the game show "Unable to find dialogue id"). Scripts and dialogue result scripts with the same code as in the primary edition are therefore taken from the primary edition, unless that version has more broken names than YAMPT's (the German edition has a few of its own). Scripts YAMPT cannot convert at all are also taken from the primary edition.
6. A final check lists any quoted topic or cell name in a script that no longer exists, separately from those that are already broken in the original primary-language game.
7. The masters are installed into the output folder and, optionally, registered with OpenMW.

## Usage

```bash
python3 process_dual_language.py \
    --yampt "C:\Portable\YAMPT\yampt.exe" \
    --primary-dir "C:\GOG Games\Morrowind Deutsch\Data Files" --lang-primary DE \
    --secondary-dir "C:\GOG Games\Morrowind\Data Files" --lang-secondary EN \
    --output-dir "C:\Games\Morrowind Dual"
```

Windows paths (`C:\...`) and WSL paths (`/mnt/c/...`) both work. A run takes about 15 seconds and prints, per master, how many entries became dual, how many YAMPT could not pair, how many are identical in both languages (not duplicated) and how many are too long (see below).

### Installing the result

**OpenMW** (recommended, nothing is overwritten): add `--openmw-cfg` with the path to your `openmw.cfg`, usually `C:\Users\<you>\Documents\My Games\OpenMW\openmw.cfg`.

This adds `data="<output folder>"` after the other `data=` lines (a timestamped backup of `openmw.cfg` is made first). OpenMW loads each file from the last data folder that contains it, so the dual masters replace the originals while those stay untouched. Keep the primary-language `Data Files` as the folder before it, so its BSA archives (voices, textures) are used. To go back, delete the line. The script warns when a data folder does not exist or `encoding=` does not match the primary language.

**Original engine**: use the primary-language game's `Data Files` as `--output-dir`. The originals are backed up into `Data Files/dmt-backup-<date>/` first.

### Safety

- Game folders given as `--primary-dir` and `--secondary-dir` are only read. YAMPT works on copies in a staging folder.
- Files in the output folder are backed up before they are replaced, unless this tool wrote them itself (it keeps a `.dmt-manifest.json` there). Repeated runs therefore do not pile up backups, and an original is never lost.
- If YAMPT fails, the output folder is left as it was.
- Converted masters keep the original file dates, so the load order of the original engine is unchanged.
- Running again with a game folder as output is safe: the tool recognizes the dual masters it installed there and reads the backed-up originals instead, so the secondary language is never added twice.

### Limits

- YAMPT rejects dialogue lines over 1024 bytes. A line that would exceed this with both languages stays in the primary language only (with the default separators, none in the base game).
- When the two editions differ (the German Tribunal, for example, contains thousands of lines the English one lacks), only lines that exist in the secondary edition can be in the result.

### Arguments

| Argument | Description |
| --- | --- |
| `--yampt` | Path to `yampt.exe`. Required. |
| `--primary-dir`, `--lang-primary` | `Data Files` and language code (e.g. `DE`) of the primary-language game. Required. |
| `--secondary-dir`, `--lang-secondary` | `Data Files` and language code (e.g. `EN`) of the secondary-language game. Required. |
| `--output-dir` | Where the dual masters go. Required. |
| `--openmw-cfg` | Register the output folder in this `openmw.cfg`. |
| `--plugins` | Masters to convert (default: Morrowind.esm, Tribunal.esm and Bloodmoon.esm, as far as both installs have them). |
| `--secondary-first` | Put the secondary language before the primary one. |
| `--types` | Record types to make dual (default: `INFO,TEXT,INDX`). `INFO` = dialogue, `TEXT` = books, `INDX` = skill and magic effect descriptions, `DESC` = birthsign, class and race descriptions, `FNAM` = names of items, NPCs, factions etc. (only those that fit YAMPT's 31-byte limit together; in the base game that is fewer than half), `GMST` = menu and message texts. Texts with `%` placeholders stay primary-only (doubled placeholders can crash the game), and so do texts the game uses as cell names, like `sDefaultCellname` ("Wildnis", the name of every unnamed outdoor area, which dialogue conditions and scripts check for). Long texts may not fit their buttons. |
| `--sep-short` | Separator for names and menu texts (default: `" ~ "`). |
| `--sep-line` | Separator for dialogue, descriptions and books (default: `"\n~ "`). |
| `--sep-block` | Separator for texts that already contain blank lines (default: `"\n~\n"`). |
| `--user-dict` | Extra YAMPT JSON dictionaries; they take priority over the generated one. |
| `--work-dir` | Where dictionaries and YAMPT logs are kept (default: `./dmt-work`). |
| `--max-info-bytes` | Longest dual dialogue line (default: `1024`, YAMPT's limit). |
| `--no-repair` | Do not pair missed dialogue lines by INFO id. |

Code pages come from YAMPT's `languages.json` (cp1252 for most western languages, cp1250 for central European, cp1251 for Cyrillic). Text that does not exist in the primary language's code page is simplified (e.g. `é` becomes `e`).

## Development

```bash
python3 -m unittest discover tests
```

The tests use a stand-in for `yampt.exe`, so they run anywhere.
