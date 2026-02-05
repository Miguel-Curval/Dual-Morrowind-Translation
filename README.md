# Dual Morrowind Translation

DMT for short. This project provides a unified tool for creating dual-language plugins for The Elder Scrolls III: Morrowind.

## Overview

The tool adds a secondary language to Morrowind. It supports both dialogue and books, menus are in the main language.

## Features

- **Bi-directional Support**: Handles `EN -> DE` or any other language combination supported by your dictionaries.
- **Language Order Control**: Choose which language appears first using the `--secondary-first` flag (default: Primary language first).
- **Custom Separators**: Use different separators for dialogs and books.
- **YAMPT Integration**: Automatically runs the YAMPT (Yet Another Morrowind Translation Tool) conversion process.
- **Automatic Encoding Handling**: Correctly processes Windows-1252 (ANSI) files.

## Prerequisites

- **Python 3.x**
- **YAMPT**: The script assumes a `yampt` directory structure is present.

## Installation

1. Clone or download this repository.
2. Ensure your YAMPT folder is in the same folder as this script (or specify its location with `--yampt-dir`).
3. Copy Morrowind.esm, Tribunal.esm, and Bloodmoon.esm to the `yampt/input` folder.

## Usage

The tool produces a dual-language dictionary by merging a primary dictionary with a secondary language "hyperlinks" file.

### Basic Command (Primary language first)

```bash
python3 process_dual_language.py --lang-secondary EN --lang-primary DE
```

### Advanced Usage

```bash
# Order Control: Show Secondary (English) first, then Primary (German)
python3 process_dual_language.py --lang-primary DE --lang-secondary EN --secondary-first

# Full pipeline: Merge dictionaries and run YAMPT conversion automatically
python3 process_dual_language.py --lang-primary DE --lang-secondary EN --run-yampt

# Custom separators
python3 process_dual_language.py --lang-primary DE --lang-secondary EN --sep-dialog "\n---\n" --sep-text "<BR>---<BR>"
```

### Arguments

- `--lang-secondary`: Secondary language code (e.g., EN).
- `--lang-primary`: Primary language code (e.g., DE).
- `--variant`: Dictionary variant suffix (default: `P`).
- `--yampt-dir`: Path to your YAMPT folder.
- `--secondary-first`: Makes the secondary language go before the primary language.
- `--run-yampt`: Automatically executes `yampt.exe` after generating the dictionary.
- `--sep-dialog`: The separator used for dialogue entries (default: `\n***\n`).
- `--sep-text`: The separator used for book entries (default: `<BR><BR>***<BR><BR>`).
- `--keep-temp`: Keeps intermediate files in a local folder for debugging.

