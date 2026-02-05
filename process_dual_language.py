#!/usr/bin/env python3
"""
Unified Morrowind Dual Language File Processor

This script consolidates the messy 8-step manual workflow for creating
dual language files for Morrowind into a single, parameterized process.

Usage:
    python process_dual_language.py --lang-secondary EN --lang-primary DE --variant P
"""

import argparse
import re
import os
import sys
import tempfile
import shutil
from pathlib import Path


class DualLanguageProcessor:
    """Processes Morrowind dual language dictionary files."""
    
    
    
    def __init__(self, lang_secondary, lang_primary, variant, yampt_dir, keep_temp=False, secondary_first=False, sep_dialog="\n", sep_text="<BR>"):
        """
        Initialize the processor.
        
        Args:
            lang_secondary: Secondary language code (e.g., "EN")
            lang_primary: Primary language code (e.g., "DE")
            variant: Variant suffix (e.g., "P")
            yampt_dir: Path to yampt directory
            keep_temp: Whether to keep temporary files
            secondary_first: Whether to put secondary language first (default: Primary first)
            sep_dialog: Separator for Dialog/Info entries
            sep_text: Separator for Book/Text entries
        """
        self.lang_secondary = lang_secondary.upper()
        self.lang_primary = lang_primary.upper()
        self.variant = variant.upper()
        self.yampt_dir = Path(yampt_dir)
        self.keep_temp = keep_temp
        self.secondary_first = secondary_first
        self.sep_dialog = sep_dialog
        self.sep_text = sep_text
        
        # Construct file paths
        self.dict_base_dir = self.yampt_dir / "dict_base"
        self.dict_user_dir = self.yampt_dir / "dict_user"
        self.dict_user_dir.mkdir(exist_ok=True)
        
        filename_base = f"{self.lang_secondary}to{self.lang_primary}_{self.variant}"
        
        self.hyperlinks_file = self.dict_base_dir / f"{filename_base}_H.xml"
        self.base_file = self.dict_base_dir / f"{filename_base}.xml"
        self.output_file = self.dict_user_dir / "Morrowind.xml"
        
        # Create temp directory
        if self.keep_temp:
            self.temp_dir = Path("./temp_dual_language")
            self.temp_dir.mkdir(exist_ok=True)
        else:
            self.temp_dir = Path(tempfile.mkdtemp(prefix="dual_lang_"))
    
    def validate_inputs(self):
        """Validate that input files exist."""
        if not self.hyperlinks_file.exists():
            raise FileNotFoundError(f"Hyperlinks file not found: {self.hyperlinks_file}")
        if not self.base_file.exists():
            raise FileNotFoundError(f"Base file not found: {self.base_file}")
        print(f"✓ Found hyperlinks file: {self.hyperlinks_file.name}")
        print(f"✓ Found base file: {self.base_file.name}")
    
    def merge_dialogue_entries(self):
        """
        Merge hyperlinks file into base file for dialogue (INFO) records.
        
        Extracts values from hyperlinks file (secondary) and adds them
        to the corresponding entries in the base file (primary).
        
        Merges them directly into <val>Primary SEPARATOR Secondary</val> (or reversed).
        """
        print("\n[Dialogue] Merging dictionary files...")
        
        # Extract values from hyperlinks file
        # Note: Input files are in Windows-1252 (ANSI) encoding
        values_dict = {}
        with open(self.hyperlinks_file, 'r', encoding='cp1252') as f:
            lines = f.readlines()
            for i, line in enumerate(lines):
                # Look for keys like ^12345
                match = re.search(r'\^(\d{3,})', line)
                if match:
                    key = match.group(1)
                    # Get the value from next line
                    if i + 1 < len(lines):
                        val_match = re.search(r'<val>(.*?)</val>', lines[i + 1])
                        if val_match:
                            values_dict[key] = val_match.group(1)
        
        print(f"  Extracted {len(values_dict)} values from hyperlinks file")
        
        # Update base file with merged values
        merged_file = self.temp_dir / "merged.xml"
        with open(self.base_file, 'r', encoding='cp1252') as f:
            lines = f.readlines()
        
        with open(merged_file, 'w', encoding='cp1252') as f:
            skip_next = False
            merged_count = 0
            
            for i, line in enumerate(lines):
                if skip_next:
                    skip_next = False
                    continue
                
                f.write(line)
                
                # Look for keys like ^12345 (Dialogs/Infos)
                match = re.search(r'\^(\d+)', line)
                if match:
                    key = match.group(1)
                    if key in values_dict and i + 1 < len(lines):
                        # Get Base val (next line)
                        base_val_line = lines[i+1]
                        val_match = re.search(r'<val>(.*?)</val>', base_val_line)
                        
                        if val_match:
                            val_base = val_match.group(1)
                            val_h = values_dict[key]
                            
                            # Merge Logic
                            # H = Secondary (e.g. English), Base = Primary (e.g. German)
                            # Primary First is default.
                            
                            if self.secondary_first:
                                new_val = f"{val_h}{self.sep_dialog}{val_base}"
                            else:
                                new_val = f"{val_base}{self.sep_dialog}{val_h}"
                                
                            f.write(f'    <val>{new_val}</val>\n')
                            skip_next = True
                            merged_count += 1
        
        print(f"  ✓ Created merged file: {merged_file.name} ({merged_count} merged entries)")
        return merged_file
    
    def deprecated_regex_cleanup(self, input_file):
        """Deprecated step. Logic moved to primary merge. Returns input_file."""
        print("\n[Cleanup] Skipped (Merged in Merge step)")
        return input_file
    
    def extract_book_text(self, input_file):
        """
        Extract TEXT entries with keys and values for books.
        
        Parses the XML to find entries with <_id>TEXT</_id> and extracts
        their key-value pairs for later merging.
        """
        print("\n[Books] Extracting TEXT entries...")
        
        with open(input_file, 'r', encoding='cp1252') as f:
            content = f.read()
        
        # Find all TEXT entries with their keys
        key_pattern = re.compile(r'<_id>TEXT</_id>\n\t<key>(.*?)</key>', re.DOTALL)
        key_matches = list(key_pattern.finditer(content))
        
        print(f"  Found {len(key_matches)} TEXT entries")
        
        results = []
        
        for match in key_matches:
            key = match.group(1).strip()
            start_pos = match.end()
            
            # Copy everything from after </key> to the next </val>
            start_copy = start_pos
            end_copy = content.find('</val>', start_copy)
            if end_copy == -1:
                print(f"  Warning: Could not find </val> for key: {key}")
                continue
            
            text = content[start_copy:end_copy].strip()
            results.append((key, text))
        
        # Write extracted entries
        extracted_file = self.temp_dir / "extracted.txt"
        with open(extracted_file, 'w', encoding='cp1252') as f:
            for key, text in results:
                f.write(f'<key>{key}</key>\n{text}\n\n\n\n')
        
        print(f"  ✓ Extracted entries to: {extracted_file.name}")
        return extracted_file
    
    def inject_book_text(self, extracted_file, base_file):
        """
        Merge extracted TEXT entries back into the base file for books.
        
        Inserts the extracted dual-language text entries back into their
        corresponding locations in the merged dictionary file.
        """
        print("\n[Books] Merging TEXT entries back...")
        
        # Read extracted entries
        with open(extracted_file, 'r', encoding='cp1252') as f:
            lines = f.read()
        
        # Parse fragments
        fragments = []
        current_lines = lines.split('\n')
        
        i = 0
        while i < len(current_lines):
            line = current_lines[i]
            if '<key>' in line and '</key>' in line:
                key_line = line.strip()
                copied_text = ''
                i += 1
                empty_lines = 0
                
                while i < len(current_lines):
                    current = current_lines[i]
                    if current.strip() == '':
                        empty_lines += 1
                        if empty_lines >= 3:
                            break
                    else:
                        empty_lines = 0
                    copied_text += current + '\n'
                    i += 1
                
                fragments.append((key_line, copied_text.strip()))
            else:
                i += 1
        
        print(f"  Parsed {len(fragments)} fragments to merge")
        
        # Read base file content
        with open(base_file, 'r', encoding='cp1252') as f:
            content = f.read()
        
        # Merge fragments back into content
        replacements = []
        not_found = 0
        
        for key_tag, insert_text in fragments:
            # Find the key location
            key_index = content.find(key_tag)
            if key_index == -1:
                # print(f"  Warning: Could not find key: {key_tag}")
                not_found += 1
                continue
            
            # Find the val start/end after this key
            val_open_index = content.find('<val>', key_index)
            val_close_index = content.find('</val>', key_index)
            
            if val_close_index == -1:
                print(f"  Warning: Could not find </val> for: {key_tag}")
                continue
            
            if val_open_index == -1 or val_open_index > val_close_index:
                 # Should not happen in valid XML
                 continue
                 
            # Extract existing base value (Primary/DE)
            # content includes <val> and </val> in those indices? 
            # val_open_index points to '<', val_close_index points to '<'.
            val_base = content[val_open_index+5 : val_close_index]
            val_h = insert_text # From H (Secondary/EN)
            
            if self.secondary_first:
                 new_val = f"{val_h}{self.sep_text}{val_base}"
            else:
                 new_val = f"{val_base}{self.sep_text}{val_h}"
            
            # Replace the existing value content
            # We insert/replace at val_close_index?
            # Easiest: append replacement string to list of chunks, skipping the old val.
            # But here we are building `insertions` list for later application?
            # Wait. `insertions` list logic in Step 4 used `content[last_pos:pos]`.
            # If we want to REPLACE, we need (start, end, text).
            # The current logic appends text at `val_close_index`.
            # To REPLACE, I need to change logic to:
            # insertions.append( (val_open_index+5, val_close_index, new_val) )?
            # No, `insertions` format: `(pos, text)`. It inserts text at pos.
            # I cannot use the existing `insertions` logic to REPLACE.
            # I must use REPLACE logic.
            
            # Let's change `insertions` to `replacements`: (start, end, text)
            # And update builder loop.
            
            replacements.append((val_open_index + 5, val_close_index, new_val))
            
        if not_found > 0:
            print(f"  Warning: Could not find {not_found} keys in base file")
            
        print(f"  Applying {len(replacements)} merged entries...")
        
        # Sort replacements by position
        replacements.sort(key=lambda x: x[0])
        
        # Build new content
        new_content_parts = []
        last_pos = 0
        for start, end, text in replacements:
            new_content_parts.append(content[last_pos:start])
            new_content_parts.append(text)
            last_pos = end
        new_content_parts.append(content[last_pos:])
        
        final_content = "".join(new_content_parts)
        
        # Write final output
        final_file = self.temp_dir / "output2_modified.xml"
        with open(final_file, 'w', encoding='cp1252') as f:
            f.write(final_content)
        
        print(f"  ✓ Created merged output: {final_file.name}")
        return final_file
    
    def save_with_encoding(self, input_file):
        """
        Convert encoding to Windows-1252 and save as Morrowind.xml.
        """
        print("\n[Finalize] Converting encoding to Windows-1252...")
        
        # Read as cp1252 (same encoding as input)
        with open(input_file, 'r', encoding='cp1252') as f:
            content = f.read()
        
        # Write as Windows-1252 (cp1252)
        try:
            with open(self.output_file, 'w', encoding='cp1252') as f:
                f.write(content)
            print(f"  ✓ Created final output: {self.output_file}")
        except UnicodeEncodeError as e:
            print(f"  Warning: Some characters cannot be encoded in Windows-1252")
            print(f"  Falling back to UTF-8 with errors='replace'")
            with open(self.output_file, 'w', encoding='cp1252', errors='replace') as f:
                f.write(content)
            print(f"  ✓ Created output with character replacements: {self.output_file}")
    
    def execute_yampt_conversion(self, dictionary_file):
        """
        Run yampt.exe to convert the game files.
        """
        print("\n[YAMPT] Running conversion...")
        
        yampt_exe = self.yampt_dir / "yampt.exe"
        if not yampt_exe.exists():
            print(f"  Warning: yampt.exe not found at {yampt_exe}")
            return
            
        # Ensure executable permissions
        try:
            st = os.stat(yampt_exe)
            os.chmod(yampt_exe, st.st_mode | 0o111)
        except Exception:
            pass
        
        # 1. Find ESM/ESP files (using Linux paths for glob matching)
        input_dir = self.yampt_dir / "input"
        esm_files = list(input_dir.glob("*.esp")) + list(input_dir.glob("*.esm"))
        
        if not esm_files:
            print("  Warning: No .esp or .esm files found in yampt/input/")
            return
            
        print(f"  Found {len(esm_files)} input plugin(s)")
        
        # 2. Find User dictionaries (excluding the main dictionary we just generated)
        dict_user_dir = self.yampt_dir / "dict_user"
        user_dicts = [d for d in dict_user_dir.glob("*.xml") if d.name != dictionary_file.name]
        
        # Helper to convert paths for Windows binary if needed
        def to_win_arg(path_obj):
            # If we are in WSL and running a .exe, arguments need to be Windows paths
            # But the executable itself needs to be called via Linux path
            if shutil.which("wslpath"):
                import subprocess
                try:
                    res = subprocess.run(
                        ["wslpath", "-w", str(path_obj)], 
                        capture_output=True, text=True, check=True
                    )
                    return res.stdout.strip()
                except Exception:
                    pass
            return str(path_obj)
            
        # 3. Construct command
        # yampt.exe --convert --add-hyperlinks -f %ESM% -d "%BASE%\%DICT_N%" %DICT_U%
        
        # Provide the Linux path to the executable so WSL can run it
        cmd = [str(yampt_exe), "--convert", "--add-hyperlinks"]
        
        # Add -f inputs (Convert individual file paths to Windows format if needed)
        cmd.append("-f")
        for f in esm_files:
            cmd.append(to_win_arg(f))
            
        # Add -d dictionary
        cmd.append("-d")
        cmd.append(to_win_arg(dictionary_file))
        
        # Add user dicts
        for f in user_dicts:
            cmd.append(to_win_arg(f))
            
        print("  Executing yampt...")
        # print("  Command:", " ".join(cmd))
        
        import subprocess
        try:
            # Check if we assume WSL execution (Linux path to exe, Windows args)
            # Use text=False to handle potential non-UTF-8 output from Windows binary
            result = subprocess.run(cmd, check=True, capture_output=True)
            print("  ✓ YAMPT execution successful")
            
            output_dir = self.yampt_dir / "output"
            output_dir.mkdir(exist_ok=True)
            
            # Yampt likely outputted files to the Current Working Directory of the process?
            # Or the directory of the input files?
            # Usually tools output to CWD.
            # But since we passed Windows paths, verify where they land.
            # If inputs were C:\..., output might be alongside them.
            # Let's check both standard locations.
            
            moved_count = 0
            # Check current dir
            for ext in ["*.esm", "*.esp"]:
                for f in Path(".").glob(ext):
                    shutil.move(str(f), str(output_dir / f.name))
                    moved_count += 1
            
            # Check input dir (if yampt wrote there)
            if moved_count == 0:
                 for f in esm_files:
                     # Check if a modified version exists? Yampt might overwrite?
                     # The batch file says: "move /y *.esm output".
                     # This implies they are dropped in the root folder where the script ran.
                     pass

            if moved_count > 0:
                print(f"  ✓ Moved {moved_count} file(s) to {output_dir}")
            else:
                print(f"  (No output files found to move in current directory)")
                
        except subprocess.CalledProcessError as e:
            print(f"  ✗ YAMPT failed with exit code {e.returncode}")
            try:
                out = e.stdout.decode('cp1252', errors='replace') if e.stdout else ""
                err = e.stderr.decode('cp1252', errors='replace') if e.stderr else ""
            except Exception:
                out = str(e.stdout)
                err = str(e.stderr)
            print(f"  Stdout: {out}")
            print(f"  Stderr: {err}")
    
    def cleanup(self):
        """Clean up temporary files."""
        if not self.keep_temp and self.temp_dir.exists():
            shutil.rmtree(self.temp_dir)
            print(f"\n✓ Cleaned up temporary directory")
        elif self.keep_temp:
            print(f"\n✓ Temporary files kept in: {self.temp_dir}")
    
    def process(self, run_yampt=False):
        """Run the complete processing pipeline."""
        print("=" * 60)
        print(f"Morrowind Dual Language Processor")
        print(f"Language: Primary - {self.lang_primary} → Secondary - {self.lang_secondary} (Variant: {self.variant})")
        print("=" * 60)
        
        try:
            # Validate inputs
            self.validate_inputs()
            
            # Process Dialogues
            merged_file = self.merge_dialogue_entries()
            
            # Deprecated cleanup
            replaced_file = self.deprecated_regex_cleanup(merged_file)
            
            # Process Books
            extracted_file = self.extract_book_text(self.hyperlinks_file)
            final_file = self.inject_book_text(extracted_file, replaced_file)
            
            # Save output
            self.save_with_encoding(final_file)
            
            # Run YAMPT if requested
            if run_yampt:
                self.execute_yampt_conversion(self.output_file)
            
            print("\n" + "=" * 60)
            print("✓ Processing complete!")
            print(f"Output file: {self.output_file}")
            print("=" * 60)
            
        except Exception as e:
            print(f"\n✗ Error during processing: {e}", file=sys.stderr)
            raise
        finally:
            self.cleanup()


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description='Process Morrowind dual language dictionary files',
        formatter_class=argparse.RawDescriptionHelpFormatter
    )
    
    parser.add_argument(
        '--lang-primary',
        required=True,
        help='Primary language code (e.g., DE)'
    )
    
    parser.add_argument(
        '--lang-secondary',
        required=True,
        help='Secondary language code (e.g., EN)'
    )
    
    parser.add_argument(
        '--variant',
        default='P',
        help='Variant suffix (e.g., P, U, V)'
    )
    
    parser.add_argument(
        '--yampt-dir',
        default='./yampt',
        help='Path to yampt directory (default: ./yampt)'
    )
    
    parser.add_argument(
        '--no-keep-temp',
        action='store_false',
        dest='keep_temp',
        default=True,
        help='Do NOT keep temporary files for debugging'
    )
    
    parser.add_argument(
        '--secondary-first',
        action='store_true',
        default=False,
        help='Put secondary language first in the output (default: primary first)'
    )
    
    parser.add_argument(
        '--run-yampt',
        action='store_true',
        default=False,
        help='Run yampt.exe conversion after processing'
    )
    
    parser.add_argument(
        '--sep-dialog',
        default='\\n***\\n',
        help='Separator for Dialogs (default: newline *** newline)'
    )
    
    parser.add_argument(
        '--sep-text',
        default='<BR><BR>***<BR><BR>',
        help='Separator for Books (default: <BR><BR>***<BR><BR>)'
    )
    
    args = parser.parse_args()
    
    # Process escaped characters
    sep_dialog = args.sep_dialog.replace(r'\n', '\n').replace(r'\r', '\r').replace(r'\t', '\t')
    sep_text = args.sep_text.replace(r'\n', '\n').replace(r'\r', '\r').replace(r'\t', '\t')
    
    # Create processor and run
    processor = DualLanguageProcessor(
        lang_secondary=args.lang_secondary,
        lang_primary=args.lang_primary,
        variant=args.variant,
        yampt_dir=args.yampt_dir,
        keep_temp=args.keep_temp,
        secondary_first=args.secondary_first,
        sep_dialog=sep_dialog,
        sep_text=sep_text
    )
    
    processor.process(run_yampt=args.run_yampt)


if __name__ == '__main__':
    main()
