"""Tests for process_dual_language.py. Run with: python3 -m unittest discover tests"""

import io
import json
import shutil
import stat
import struct
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import process_dual_language as dmt  # noqa: E402


def entry(key, old, new, status="translated"):
    return {"key": key, "old": old, "new": new, "status": status}


def subrecord(name, data):
    return name + struct.pack("<I", len(data)) + data


def esm_record(rtype, *subs):
    body = b"".join(subs)
    return rtype + struct.pack("<III", len(body), 0, 0) + body


def dial(name, kind=0):
    return esm_record(b"DIAL", subrecord(b"NAME", name.encode("latin-1") + b"\0"), subrecord(b"DATA", bytes([kind])))


def info(iid, text):
    return esm_record(b"INFO", subrecord(b"INAM", iid.encode() + b"\0"), subrecord(b"NAME", text.encode("latin-1")))


def esm(*records):
    return esm_record(b"TES3", subrecord(b"HEDR", b"\0" * 300)) + b"".join(records)


class MakeDualTests(unittest.TestCase):
    def dictionary(self):
        return {
            "FNAM": [entry("BOOK^bk_test", "The Book", "Das Buch")],
            "TEXT": [entry("bk_test", "English<BR>Line", "Deutsch<BR>Zeile")],
            "INDX": [entry("MGEF^000", "Water Breathing", "Wasseratmung"),
                     entry("SKIL^000", "Block", "Blocken")],
            "INFO": [entry("T^greeting^1", "Hello", "Hallo\r\nzweite Zeile"),
                     entry("T^rumors^2", "Gleich", "Gleich"),
                     entry("T^rumors^3", "", "Nur Deutsch", status="mismatch"),
                     entry("T^rumors^4", "English only", "English only", status="untranslated")],
            "DESC": [entry("CLAS^Mage", "Mages", "Magier")],
        }

    def test_types_get_both_languages(self):
        d = self.dictionary()
        stats = dmt.make_dual(d, dmt.MergeSettings())
        self.assertEqual(d["TEXT"][0]["new"], "Deutsch<BR>Zeile<BR>~ English<BR>Line")
        self.assertEqual(d["INDX"][0]["new"], "Wasseratmung\n~ Water Breathing")
        self.assertEqual(d["INFO"][0]["new"], "Hallo\r\nzweite Zeile\n~ Hello")
        self.assertEqual(d["FNAM"][0]["new"], "Das Buch")
        self.assertEqual(d["DESC"][0]["new"], "Magier")
        # Entries only in the primary edition (empty "old") are not counted.
        self.assertEqual((stats["INFO"].merged, stats["INFO"].identical, stats["INFO"].unpaired), (1, 1, 1))

    def test_untranslated_and_identical_entries_are_left_alone(self):
        d = self.dictionary()
        dmt.make_dual(d, dmt.MergeSettings())
        self.assertEqual(d["INFO"][1]["new"], "Gleich")
        self.assertEqual(d["INFO"][2]["new"], "Nur Deutsch")

    def test_secondary_first_and_custom_types(self):
        d = self.dictionary()
        dmt.make_dual(d, dmt.MergeSettings(types=("DESC",), secondary_first=True, sep_line=" / "))
        self.assertEqual(d["DESC"][0]["new"], "Mages / Magier")
        self.assertEqual(d["INDX"][1]["new"], "Blocken")

    def test_separators(self):
        settings = dmt.MergeSettings()
        join = dmt.join_texts
        self.assertEqual(join("Ja.", "Yes.", "INFO", settings), "Ja.\n~ Yes.")
        self.assertEqual(join("Zeile 1\nZeile 2", "Line", "INFO", settings), "Zeile 1\nZeile 2\n~ Line")
        self.assertEqual(join("Absatz 1\r\n\r\nAbsatz 2", "Text", "INDX", settings),
                         "Absatz 1\r\n\r\nAbsatz 2\n~\nText")
        self.assertEqual(join("Ja.\r\n\r\n", "Yes.", "INFO", settings), "Ja.\n~ Yes.")  # trailing only
        self.assertEqual(join("Eisendolch", "Iron Dagger", "FNAM", settings), "Eisendolch ~ Iron Dagger")
        self.assertEqual(join("Ja.", "Yes.", "INFO", dmt.MergeSettings(secondary_first=True)), "Yes.\n~ Ja.")

    def test_books(self):
        settings = dmt.MergeSettings()
        self.assertEqual(dmt.join_texts("Titel<BR>Text", "Title<BR>Text", "TEXT", settings),
                         "Titel<BR>Text<BR>~ Title<BR>Text")
        self.assertEqual(dmt.join_texts("Titel<BR>\r\n<br>Text", "Title", "TEXT", settings),
                         "Titel<BR>\r\n<br>Text<BR>~<BR>Title")

    def test_names_over_the_limit_and_format_strings_stay_primary(self):
        d = {"FNAM": [entry("WEAP^iron dagger", "Iron Dagger", "Eisendolch"),
                      entry("NPC_^x", "Ralen Hlaalo the Elder", "Ralen Hlaalo der Ältere")],
             "GMST": [entry("sYes", "Yes", "Ja"), entry("sNotify", "%s was added", "%s wurde hinzugefügt")]}
        stats = dmt.make_dual(d, dmt.MergeSettings(types=("FNAM", "GMST")))
        self.assertEqual([e["new"] for e in d["FNAM"]], ["Eisendolch ~ Iron Dagger", "Ralen Hlaalo der Ältere"])
        self.assertEqual([e["new"] for e in d["GMST"]], ["Ja ~ Yes", "%s wurde hinzugefügt"])
        self.assertEqual((stats["FNAM"].too_long, stats["GMST"].skipped), (1, 1))

    def test_menu_texts_used_as_names_stay_primary(self):
        d = {"GMST": [entry("sDefaultCellname", "Wilderness", "Wildnis"), entry("sYes", "Yes", "Ja")]}
        stats = dmt.make_dual(d, dmt.MergeSettings(types=("GMST",), reserved_names=frozenset({"wildnis"})))
        self.assertEqual([e["new"] for e in d["GMST"]], ["Wildnis", "Ja ~ Yes"])
        self.assertEqual(stats["GMST"].skipped, 1)

    def test_cell_names_are_collected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.esm"
            path.write_bytes(esm(dial("Hello"),
                                 esm_record(b"CELL", subrecord(b"NAME", b"Balmora\0")),
                                 esm_record(b"INFO", subrecord(b"INAM", b"1\0"), subrecord(b"ANAM", b"Wildnis\0"),
                                            subrecord(b"BNAM", b'Choice "Ja" 1')),
                                 script("s", 'if ( GetPCCell "Seyda Neen" )\nMessageBox "Ja"\n'
                                             ';PositionCell 0 0 0 0 "Kommentar"\n'
                                             'player->PositionCell 1 2 3 0 "Vivec, Arena"')))
            self.assertEqual(dmt.cell_names([path]), {"balmora", "wildnis", "seyda neen", "vivec, arena"})

    def test_dialogue_over_limit_stays_primary_only(self):
        d = self.dictionary()
        stats = dmt.make_dual(d, dmt.MergeSettings(max_info_bytes=20))
        self.assertEqual(d["INFO"][0]["new"], "Hallo\r\nzweite Zeile")
        self.assertEqual(stats["INFO"].too_long_keys, ["T^greeting^1"])

    def test_transcoding_between_code_pages(self):
        # cp1252 -> cp1251: "’" exists in both (0x92), "ß" and "é" do not.
        raw = "It\x92s Stra\xdfe caf\xe9"
        self.assertEqual(dmt.transcode(raw, "cp1252", "cp1251"), "It\x92s Strasse cafe")
        self.assertEqual(dmt.transcode(raw, "cp1252", "cp1252"), raw)
        # Cyrillic cannot be shown in a cp1252 game at all.
        self.assertEqual(dmt.transcode("\xc4\xe0", "cp1251", "cp1252"), "??")


class DictionaryFileTests(unittest.TestCase):
    def test_raw_bytes_round_trip(self):
        # YAMPT stores game bytes (cp1252, cp1250...) unescaped in JSON.
        raw = b'{\n  "INFO": [\n    {"key": "T^a^1", "old": "x", "new": "K\xe4se \x8f\\r\\n", "status": "translated"}\n  ]\n}'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "d.json"
            path.write_bytes(raw)
            d = dmt.load_dict(path)
            self.assertEqual(d["INFO"][0]["new"], "K\xe4se \x8f\r\n")
            dmt.save_dict(path, d)
            out = path.read_bytes()
            self.assertIn(b"K\xe4se \x8f\\r\\n", out)
            self.assertEqual(dmt.load_dict(path), d)


class ReadDialogueTests(unittest.TestCase):
    def test_reads_keys_in_yampt_format(self):
        data = esm(dial("travel together"), info("11", "Let's go."), info("12", "Fine."),
                   dial("A1_Quest", kind=4), info("13", "Journal \xe4"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.esm"
            path.write_bytes(data)
            lines = dmt.read_dialogue(path)
        self.assertEqual(lines["11"], ("T^travel together^11", "Let's go."))
        self.assertEqual(lines["13"], ("J^A1_Quest^13", "Journal \xe4"))

    def test_duplicate_ids_are_ambiguous(self):
        data = esm(dial("a"), info("1", "x"), dial("b"), info("1", "y"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.esm"
            path.write_bytes(data)
            self.assertIsNone(dmt.read_dialogue(path)["1"])


class CombineTests(unittest.TestCase):
    def test_untranslated_entries_never_hide_translated_ones(self):
        morrowind = {"INFO": [entry("T^Hello^1", "Hi", "Hallo"), entry("T^Hello^2", "A", "B")],
                     "encoding": "cp1252"}
        tribunal = {"INFO": [entry("T^Hello^1", "", "Hallo!", status="mismatch"),
                             entry("T^Hello^2", "A", "C")]}
        combined = dmt.combine_dicts([morrowind, tribunal])
        self.assertEqual(combined, {"INFO": [entry("T^Hello^1", "Hi", "Hallo"), entry("T^Hello^2", "A", "C")]})


def script(name, text):
    return esm_record(b"SCPT", subrecord(b"SCHD", name.encode().ljust(32, b"\0") + b"\0" * 20),
                      subrecord(b"SCTX", text.encode("latin-1")))


class ScriptTests(unittest.TestCase):
    LOG = ["", "", "Bloodmoon.esm", "ColonyRugTrap", '<<< MessageBox "Trap!"', '>>> MessageBox "Falle!"',
           "", "", "Bloodmoon.esm", "ColonySeler", '<<< \t\tPositionCell "Raven Rock, Bar" 4480 0',
           '1: "Raven Rock, Bar" 4480 0', "2: 0", "[error] result is too short"]

    def test_parse_error_block(self):
        e = dmt.parse_yampt_error(self.LOG, len(self.LOG) - 1)
        self.assertEqual((e.plugin, e.script, e.message, e.line),
                         ("Bloodmoon.esm", "ColonySeler", "result is too short", 'PositionCell "Raven Rock, Bar" 4480 0'))
        self.assertEqual(dmt.parse_yampt_error(["[error] boom"], 0), dmt.YamptError("boom"))

    def write(self, tmp, target, source):
        t, src = Path(tmp) / "en.esm", Path(tmp) / "de.esm"
        t.write_bytes(esm(*target))
        src.write_bytes(esm(*source))
        return t, src

    def test_scripts_with_the_same_code_are_taken_from_the_primary_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            target, source = self.write(
                tmp,
                [script("menhir", 'set t to GetPCRank "House Telvanni"'), script("Logic", 'set x to 1'),
                 script("Same", "x"), dial("a"), info("1", "Hallo ~ Hello")],
                [script("menhir", 'set t to GetPCRank "Haus Telvanni"'), script("Logic", 'set x to 2'),
                 script("Same", "x")])
            self.assertEqual(dmt.use_primary_scripts(target, source), (1, 0, set()))
            self.assertEqual(target.read_bytes(), esm(
                script("menhir", 'set t to GetPCRank "Haus Telvanni"'), script("Logic", 'set x to 1'),
                script("Same", "x"), dial("a"), info("1", "Hallo ~ Hello")))

    def test_failed_scripts_are_always_taken(self):
        with tempfile.TemporaryDirectory() as tmp:
            target, source = self.write(tmp, [script("ColonySeler", 'PositionCell "Raven Rock, Bar"')],
                                        [script("ColonySeler", 'if x\nPositionCell "Rabenfels, Taverne"')])
            self.assertEqual(dmt.use_primary_scripts(target, source, force={"ColonySeler"}),
                             (1, 0, {"colonyseler"}))
            self.assertIn(b"Rabenfels", target.read_bytes())

    def test_dialogue_result_scripts(self):
        def line(iid, text, result):
            return esm_record(b"INFO", subrecord(b"INAM", iid.encode() + b"\0"),
                              subrecord(b"NAME", text.encode()), subrecord(b"BNAM", result.encode()))
        with tempfile.TemporaryDirectory() as tmp:
            target, source = self.write(
                tmp,
                [dial("a"), line("1", "Hallo ~ Hello", 'Choice "Go to Jail." 1'), line("2", "x", "Goodbye")],
                [dial("a"), line("1", "Hallo", 'Choice "Mitgehen." 1'), line("2", "y", "Goodbye\nJournal")])
            self.assertEqual(dmt.use_primary_scripts(target, source), (0, 1, set()))
            self.assertEqual(target.read_bytes(), esm(
                dial("a"), line("1", "Hallo ~ Hello", 'Choice "Mitgehen." 1'), line("2", "x", "Goodbye")))

    def test_broken_references_are_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig, conv = Path(tmp) / "orig.esm", Path(tmp) / "conv.esm"
            orig.write_bytes(esm(dial("House Telvanni"), dial("Fighters Guild")))
            conv.write_bytes(esm(dial("Haus Telvanni"),
                                 esm_record(b"FACT", subrecord(b"NAME", b"Fighters Guild\0")),
                                 script("menhir", 'GetPCRank "House Telvanni" GetPCRank "Fighters Guild"')))
            is_broken = dmt.reference_checker([conv], [orig])
            self.assertEqual(dmt.find_broken_references([conv], is_broken), {"House Telvanni": ["conv.esm menhir"]})

    def test_comments_are_ignored(self):
        self.assertEqual(dmt.quoted_names(b'Say "a;b" ; "c"\r\n;PositionCell "x"\nAddTopic "y"'), ["a;b", "y"])

    def test_primary_version_with_its_own_broken_names_is_not_taken(self):
        with tempfile.TemporaryDirectory() as tmp:
            target, source = self.write(tmp, [script("grave", 'PositionCell "Uviriths Grab"')],
                                        [script("grave", 'PositionCell "Uvirith\'s Grave"')])
            broken = {"uvirith's grave"}
            self.assertEqual(dmt.use_primary_scripts(target, source, lambda n: n.lower() in broken), (0, 0, set()))
            self.assertIn(b"Uviriths Grab", target.read_bytes())


class RepairTests(unittest.TestCase):
    def test_missed_lines_are_paired_by_info_id(self):
        d = {"INFO": [entry("T^greeting^1", "Hello", "Hallo"),
                      entry("T^gemeinsam reisen^2", "", "Gehen wir.", status="mismatch")]}
        secondary = {"1": ("T^greeting^1", "Hello"), "2": ("T^travel together^2", "Let's go."),
                     "3": ("T^only english^3", "Hi"), "4": None}
        primary = {"1": ("T^Begrüßung^1", "Hallo"), "2": ("T^gemeinsam reisen^2", "Gehen wir."),
                   "4": ("T^x^4", "y")}
        self.assertEqual(dmt.repair_dialogue(d, secondary, primary), 1)
        self.assertEqual(d["INFO"][-1], entry("T^travel together^2", "Let's go.", "Gehen wir."))
        self.assertEqual(len(d["INFO"]), 3)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out = self.tmp / "out"
        self.out.mkdir()

    def build(self, content):
        f = self.tmp / "staged" / "Morrowind.esm"
        f.parent.mkdir(exist_ok=True)
        f.write_text(content)
        return f

    def test_original_files_are_backed_up(self):
        (self.out / "Morrowind.esm").write_text("original")
        backup = dmt.install([self.build("dual 1")], self.out)
        self.assertEqual((backup / "Morrowind.esm").read_text(), "original")
        self.assertEqual((self.out / "Morrowind.esm").read_text(), "dual 1")

    def test_own_files_are_replaced_without_new_backups(self):
        dmt.install([self.build("dual 1")], self.out)
        self.assertIsNone(dmt.install([self.build("dual 2")], self.out))
        self.assertEqual((self.out / "Morrowind.esm").read_text(), "dual 2")

    def test_manifest_remembers_where_the_original_went(self):
        (self.out / "Morrowind.esm").write_text("original")
        backup = dmt.install([self.build("dual 1")], self.out)
        self.assertEqual(dmt.original_of(self.out / "Morrowind.esm"), self.out / backup.name / "Morrowind.esm")
        other = self.tmp / "Other.esm"
        other.write_text("x")
        self.assertEqual(dmt.original_of(other), other)

    def test_first_manifest_version_still_works(self):
        (self.out / "Morrowind.esm").write_text("dual")
        (self.out / dmt.MANIFEST).write_text(json.dumps({"Morrowind.esm": dmt.file_hash(self.out / "Morrowind.esm")}))
        (self.out / "dmt-backup-20260101-000000").mkdir()
        (self.out / "dmt-backup-20260101-000000" / "Morrowind.esm").write_text("original")
        self.assertEqual(dmt.original_of(self.out / "Morrowind.esm").read_text(), "original")
        self.assertIsNone(dmt.install([self.build("dual 2")], self.out))

    def test_files_changed_by_someone_else_are_backed_up(self):
        dmt.install([self.build("dual 1")], self.out)
        (self.out / "Morrowind.esm").write_text("edited by hand")
        backup = dmt.install([self.build("dual 2")], self.out)
        self.assertEqual((backup / "Morrowind.esm").read_text(), "edited by hand")


FAKE_YAMPT = textwrap.dedent("""\
    #!{python}
    # Stand-in for yampt.exe: --make-base writes a dictionary, --convert
    # applies INFO/TEXT entries by replacing "old" with "new" in the plugin.
    import json, os, sys
    args = [a for a in sys.argv[1:] if a != "--debug"]
    cmd = args[0]
    log = open("yampt_%d.log" % os.getpid(), "a")
    log.write(repr(args) + "\\n")
    if os.environ.get("FAKE_YAMPT_FAIL") == cmd:
        sys.exit(3)
    files = args[args.index("-f") + 1:args.index("-d") if "-d" in args else None]
    if cmd == "--make-base":
        sec, prim = (open(f, encoding="latin-1").read() for f in files)
        d = {{"INFO": [], "TEXT": []}}
        for s, p in zip(sec.splitlines(), prim.splitlines()):
            t, k, old = s.split("|"); _, _, new = p.split("|")
            if k == "missed":
                d["INFO"].append({{"key": "T^x^9", "old": "", "new": new, "status": "mismatch"}})
                continue
            d[t].append({{"key": k, "old": old, "new": new, "status": "translated"}})
        name = os.path.basename(files[0]).rsplit(".", 1)[0] + ".BASE.json"
        open(name, "w", encoding="latin-1").write(json.dumps(d, ensure_ascii=False))
    elif cmd == "--convert":
        dicts = args[args.index("-d") + 1:]
        repl = {{}}
        for path in dicts:
            for chapter in json.load(open(path, encoding="latin-1")).values():
                for e in chapter:
                    if e["status"] == "translated":
                        repl[e["old"]] = e["new"]
        for f in files:
            text = open(f, encoding="latin-1").read()
            for old, new in repl.items():
                text = text.replace("|" + old + "\\n", "|" + new + "\\n")
            open(os.path.basename(f), "w", encoding="latin-1", newline="").write(text)
        if os.environ.get("FAKE_YAMPT_SCRIPT_ERROR"):
            log.write("\\n\\nMorrowind.esm\\nColonySeler\\n<<< \\tPositionCell \\"Raven Rock, Bar\\"\\n"
                      "1: \\"Raven Rock, Bar\\"\\n[error] result is too short\\n")
            log.close()
            sys.exit(1)
""")


@mock.patch.object(dmt, "to_windows_path", lambda p: str(Path(p).resolve()))
@mock.patch.object(dmt, "read_dialogue", lambda p: {})
class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.en = self.tmp / "EN" / "Data Files"
        self.de = self.tmp / "DE" / "Data Files"
        self.out = self.tmp / "out"
        for d in (self.en, self.de):
            d.mkdir(parents=True)
        (self.en / "Morrowind.esm").write_text("INFO|T^a^1|Hello\nTEXT|bk|Book text\nINFO|missed|Lost\n")
        (self.de / "Morrowind.esm").write_text("INFO|T^a^1|Hallo\nTEXT|bk|Buchtext\nINFO|missed|Verloren\n")
        self.exe = self.tmp / "yampt" / "yampt.exe"
        self.exe.parent.mkdir()
        self.exe.write_text(FAKE_YAMPT.format(python=sys.executable))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IEXEC)

    def run_main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = dmt.main([
                "--yampt", str(self.exe),
                "--primary-dir", str(self.de), "--lang-primary", "de",
                "--secondary-dir", str(self.en), "--lang-secondary", "en",
                "--output-dir", str(self.out), "--work-dir", str(self.tmp / "work"), *extra])
        return code, out.getvalue(), err.getvalue()

    def test_full_run(self):
        en_before = (self.en / "Morrowind.esm").read_bytes()
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        result = (self.out / "Morrowind.esm").read_text()
        self.assertIn("INFO|T^a^1|Hallo\n~ Hello\n", result)
        self.assertIn("TEXT|bk|Buchtext<BR>~ Book text\n", result)
        # Game folders are never written.
        self.assertEqual((self.en / "Morrowind.esm").read_bytes(), en_before)
        self.assertEqual(sorted(p.name for p in self.en.iterdir()), ["Morrowind.esm"])
        # Load order: the result keeps the source's modification time.
        self.assertEqual((self.out / "Morrowind.esm").stat().st_mtime, (self.en / "Morrowind.esm").stat().st_mtime)
        # Only the plugin and the manifest are left in the output folder.
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), [".dmt-manifest.json", "Morrowind.esm"])
        self.assertTrue((self.tmp / "work" / "DUAL.json").is_file())

    def test_repair_uses_info_ids(self):
        lines = {"en": {"9": ("T^lost topic^9", "Lost")}, "de": {"9": ("T^x^9", "Verloren")}}
        with mock.patch.object(dmt, "read_dialogue", lambda p: lines["en" if "EN" in str(p) else "de"]):
            code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("1 dialogue lines repaired", out)
        self.assertIn("INFO|missed|Verloren\n~ Lost\n", (self.out / "Morrowind.esm").read_text())

    def test_user_dictionaries_come_last(self):
        user = self.tmp / "mine.json"
        user.write_text(json.dumps({"INFO": [entry("T^a^1", "Hello", "Servus")]}))
        code, out, err = self.run_main("--user-dict", str(user))
        self.assertEqual(code, 0, out + err)
        self.assertIn("INFO|T^a^1|Servus\n", (self.out / "Morrowind.esm").read_text())

    def test_yampt_failure_keeps_previous_output(self):
        self.out.mkdir()
        (self.out / "Morrowind.esm").write_text("previous")
        with mock.patch.dict("os.environ", {"FAKE_YAMPT_FAIL": "--convert"}):
            code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("exited with code 3", err)
        self.assertEqual((self.out / "Morrowind.esm").read_text(), "previous")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["Morrowind.esm"])

    def test_script_errors_are_reported_but_not_fatal(self):
        with mock.patch.dict("os.environ", {"FAKE_YAMPT_SCRIPT_ERROR": "1"}):
            code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        # The fake plugins are not real ESM files, so the script cannot be replaced.
        self.assertIn('Morrowind.esm ColonySeler: result is too short in: PositionCell "Raven Rock, Bar"', out)
        self.assertTrue((self.out / "Morrowind.esm").is_file())
        self.assertTrue(list((self.tmp / "work").glob("yampt_*.log")))

    def test_output_in_game_folder_backs_up_originals(self):
        original = (self.de / "Morrowind.esm").read_text()
        self.out = self.de
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        backups = list(self.de.glob("dmt-backup-*/Morrowind.esm"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), original)
        first = (self.de / "Morrowind.esm").read_text()
        self.assertIn("Hallo\n~ Hello\n", first)

        # A second run must read the backed-up original, not its own output
        # (which would add the English text a second time).
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("dual file from an earlier run", out)
        self.assertEqual((self.de / "Morrowind.esm").read_text(), first)
        self.assertEqual(len(list(self.de.glob("dmt-backup-*/Morrowind.esm"))), 1)

    def test_own_output_without_backup_is_refused(self):
        self.out = self.de
        self.assertEqual(self.run_main()[0], 0)
        for b in self.de.glob("dmt-backup-*"):
            shutil.rmtree(b)
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("restore the original file first", err)

    def test_missing_inputs_give_clear_errors(self):
        (self.de / "Morrowind.esm").unlink()
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("found in both", err)
        code, _, err = self.run_main("--types", "INFO,FOO")
        self.assertIn("Unknown record type", err)


@mock.patch.object(dmt, "to_windows_path", lambda p: "C:\\Games\\Dual Output")
class OpenMWTests(unittest.TestCase):
    CFG = ("encoding=win1252\r\n"
           'data="C:\\GOG Games\\Morrowind GER\\Data Files"\r\n'
           "content=Morrowind.esm\r\n"
           "content=Tribunal.esm\r\n")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg = self.tmp / "openmw.cfg"
        self.cfg.write_bytes(self.CFG.encode())

    def register(self, cp="cp1252"):
        out = io.StringIO()
        with redirect_stdout(out):
            dmt.register_with_openmw(self.cfg, self.tmp / "unused", cp)
        return out.getvalue()

    def test_adds_data_line_after_existing_ones_and_backs_up(self):
        self.register()
        lines = self.cfg.read_bytes().decode().split("\r\n")
        self.assertEqual(lines[2], 'data="C:\\Games\\Dual Output"')
        self.assertEqual(lines[3], "content=Morrowind.esm")
        self.assertEqual(len(list(self.tmp.glob("openmw.cfg.*.bak"))), 1)

    def test_is_idempotent(self):
        self.register()
        before = self.cfg.read_bytes()
        self.assertIn("Already registered", self.register())
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_moves_our_entry_to_the_end(self):
        self.cfg.write_bytes(('data="C:\\Games\\Dual Output"\r\n' + self.CFG).encode())
        self.register()
        data = [l for l in self.cfg.read_bytes().decode().split("\r\n") if l.startswith("data=")]
        self.assertEqual(data, ['data="C:\\GOG Games\\Morrowind GER\\Data Files"', 'data="C:\\Games\\Dual Output"'])

    def test_warns_about_wrong_encoding(self):
        self.assertIn("encoding=win1251", self.register(cp="cp1251"))


if __name__ == "__main__":
    unittest.main()
