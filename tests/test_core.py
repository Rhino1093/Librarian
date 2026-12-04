"""Tests for the core engine, naming, paths, rules and scheduler XML.

Every test runs in its own scratch folder (LIBRARIAN_HOME is pointed at it), so
nothing touches the real install, OneDrive or ACC. Run with:

    python -m unittest discover -s tests -v
"""
import os
import shutil
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

# Must be set before librarian.paths is used anywhere.
_SCRATCH_HOME = tempfile.mkdtemp(prefix="librarian_test_home_")
os.environ["LIBRARIAN_HOME"] = _SCRATCH_HOME

from librarian import naming, paths, scheduler, system  # noqa: E402
from librarian.engine import Engine  # noqa: E402
from librarian.ledger import Ledger  # noqa: E402
from librarian.logs import History  # noqa: E402
from librarian.rules import Rule, RuleStore, duplicate, validate_rule  # noqa: E402

HOUR_AGO = time.time() - 3600


def make_file(path: Path, size: int = 200 * 1024, mtime: float = HOUR_AGO, fill: bytes = b"x") -> Path:
    """Create a file of a given size and modified time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(fill * size)
    os.utime(path, (mtime, mtime))
    return path


class EngineTestCase(unittest.TestCase):
    """Base: a scratch source/destination/staging per test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="librarian_test_"))
        self.src = self.tmp / "src"
        self.dst = self.tmp / "dst"
        self.src.mkdir()
        self.staging = self.tmp / "staging"
        self.staging.mkdir()
        self.ledger = Ledger(self.tmp / "state.db")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def engine(self):
        """An engine wired to the scratch folders, with the sync-client check off."""
        return Engine({}, ledger=self.ledger, history=History(), staging=self.staging,
                      check_sync_clients=False)

    def rule(self, **kw):
        """A rule from src to dst with test-friendly defaults."""
        defaults = dict(name="test", source=str(self.src), destination=str(self.dst),
                        min_age_minutes=10, min_size_kb=100)
        defaults.update(kw)
        return Rule(**defaults)

    def run_rule(self, rule):
        """Run one rule, return its result."""
        return self.engine().run([rule])[0]


class NamingTests(unittest.TestCase):
    def test_teams_utc_stamp_converted_to_local(self):
        name = "Pendry FOHAmenity RCP Coordination-20261203_140044UTC-Meeting Recording.mp4"
        when, source = naming.file_date(name, datetime(2000, 1, 1))
        expected = datetime(2026, 12, 3, 14, 0, 44, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(when, expected)
        self.assertIn("UTC", source)

    def test_local_stamp_without_utc(self):
        when, _ = naming.file_date("BIM Dev Talks-20261113_124631-Meeting Recording.mp4", datetime(2000, 1, 1))
        self.assertEqual(when, datetime(2026, 11, 13, 12, 46, 31))

    def test_falls_back_to_modified(self):
        modified = datetime(2026, 5, 6, 7, 8)
        self.assertEqual(naming.file_date("10MW Cedar Rapids.nwd", modified)[0], modified)

    def test_long_number_is_not_a_date(self):
        modified = datetime(2026, 5, 6, 7, 8)
        self.assertEqual(naming.file_date("Job 1234567890123456.pdf", modified)[0], modified)

    def test_render_with_date_time_and_auto_extension(self):
        src = Path(r"C:\x\Troubadour BIM Coordination-20260331_155733-Meeting Recording.mp4")
        self.assertEqual(naming.render_name("{date}_{time}_Troubadour-Coordination", src, datetime.now()),
                         "2026-03-31_1557_Troubadour-Coordination.mp4")

    def test_blank_template_keeps_name(self):
        self.assertEqual(naming.render_name("", Path("a.nwd"), datetime.now()), "a.nwd")

    def test_illegal_characters_replaced(self):
        self.assertEqual(naming.render_name("a:b?{ext}", Path("x.txt"), datetime.now()), "a-b-.txt")

    def test_template_problems(self):
        self.assertEqual(naming.template_problems("{date}_{name}{ext}"), [])
        self.assertTrue(naming.template_problems("{bogus}"))
        self.assertTrue(naming.template_problems("{name:%Y}"))
        self.assertTrue(naming.template_problems("{date"))
        self.assertTrue(naming.template_problems("sub\\{name}"))


class PathTests(unittest.TestCase):
    def test_tokenize_and_expand_round_trip(self):
        roots = {"ACCDocs": r"C:\Users\me\DC\ACCDocs", "Home": r"C:\Users\me"}
        real = r"C:\Users\me\DC\ACCDocs\PARIC LLC\Project Files"
        token = paths.tokenize(real, roots)
        self.assertEqual(token, r"{ACCDocs}\PARIC LLC\Project Files")
        self.assertEqual(paths.expand(token, roots), real)

    def test_tokenize_is_case_insensitive_and_prefers_specific_root(self):
        roots = {"ACCDocs": r"C:\Users\me\DC\ACCDocs", "Home": r"C:\Users\me"}
        self.assertTrue(paths.tokenize(r"c:\users\ME\dc\accdocs\X", roots).startswith("{ACCDocs}"))
        self.assertTrue(paths.tokenize(r"C:\Users\me\Desktop", roots).startswith("{Home}"))

    def test_path_outside_roots_unchanged(self):
        self.assertEqual(paths.tokenize(r"D:\Share\x", {"Home": r"C:\Users\me"}), r"D:\Share\x")

    def test_missing_root_is_a_clear_error(self):
        with self.assertRaises(paths.PathTokenError) as ctx:
            paths.expand(r"{OneDrive}\Recordings", {})
        self.assertIn("Settings", str(ctx.exception))


class RuleTests(EngineTestCase):
    def test_store_round_trip_export_import(self):
        store = RuleStore(self.tmp / "rules.json")
        rule = self.rule(name="A", rename="{date}{ext}")
        store.upsert(rule)
        self.assertEqual(store.load()[0].rename, "{date}{ext}")

        export = self.tmp / "export.json"
        store.export_rules(store.load(), export)
        imported = store.import_rules(export)
        rules = store.load()
        self.assertEqual(len(rules), 2)
        self.assertNotEqual(imported[0].id, rule.id)

    def test_unknown_keys_tolerated(self):
        rule = Rule.from_dict({"name": "x", "future_option": 1, "action": "nonsense"})
        self.assertEqual(rule.action, "copy")

    def test_duplicate_gets_new_id(self):
        rule = self.rule()
        self.assertNotEqual(duplicate(rule).id, rule.id)

    def test_destination_inside_source_with_subfolders_rejected(self):
        rule = self.rule(destination=str(self.src / "out"), include_subfolders=True)
        self.assertTrue(any("inside the source" in p for p in validate_rule(rule, {})))

    def test_missing_source_reported(self):
        rule = self.rule(source=str(self.tmp / "nope"))
        self.assertTrue(any("not found" in p for p in validate_rule(rule, {})))


class CopyTests(EngineTestCase):
    def test_copy_renames_preserves_mtime_and_cleans_staging(self):
        make_file(self.src / "Meeting-20261201_195908-Meeting Recording.mp4")
        result = self.run_rule(self.rule(rename="{date}_{time}_Proj"))
        self.assertEqual((result.copied, result.status), (1, "ok"))
        out = self.dst / "2026-12-01_1959_Proj.mp4"
        self.assertTrue(out.exists())
        self.assertAlmostEqual(out.stat().st_mtime, HOUR_AGO, delta=2)
        self.assertTrue((self.src / "Meeting-20261201_195908-Meeting Recording.mp4").exists())
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_second_run_skips_unchanged_file(self):
        make_file(self.src / "a.nwd")
        rule = self.rule(on_conflict="overwrite_if_newer")
        self.assertEqual(self.run_rule(rule).copied, 1)
        second = self.run_rule(rule)
        self.assertEqual((second.copied, second.unchanged), (0, 1))

    def test_new_version_of_source_replaces_destination(self):
        """The NWD case: same name, newer source -> overwrite."""
        rule = self.rule(on_conflict="overwrite_if_newer")
        make_file(self.src / "model.nwd", fill=b"1")
        self.run_rule(rule)
        make_file(self.src / "model.nwd", size=300 * 1024, mtime=HOUR_AGO + 600, fill=b"2")
        result = self.run_rule(rule)
        self.assertEqual(result.copied, 1)
        self.assertEqual((self.dst / "model.nwd").read_bytes()[:1], b"2")

    def test_overwrite_if_newer_keeps_newer_destination(self):
        make_file(self.src / "a.nwd", fill=b"1")
        make_file(self.dst / "a.nwd", size=300 * 1024, mtime=HOUR_AGO + 600, fill=b"2")
        result = self.run_rule(self.rule(on_conflict="overwrite_if_newer"))
        self.assertEqual((result.copied, result.skipped), (0, 1))
        self.assertEqual((self.dst / "a.nwd").read_bytes()[:1], b"2")

    def test_skip_policy_leaves_existing_file(self):
        make_file(self.src / "a.nwd", fill=b"1", mtime=HOUR_AGO + 600)
        make_file(self.dst / "a.nwd", size=300 * 1024, fill=b"2")
        result = self.run_rule(self.rule(on_conflict="skip"))
        self.assertEqual(result.skipped, 1)
        self.assertEqual((self.dst / "a.nwd").read_bytes()[:1], b"2")

    def test_always_overwrite(self):
        make_file(self.src / "a.nwd", fill=b"1")
        make_file(self.dst / "a.nwd", size=300 * 1024, mtime=HOUR_AGO + 600, fill=b"2")
        self.assertEqual(self.run_rule(self.rule(on_conflict="overwrite")).copied, 1)
        self.assertEqual((self.dst / "a.nwd").read_bytes()[:1], b"1")

    def test_keep_both_adds_suffix(self):
        make_file(self.src / "a.nwd", fill=b"1")
        make_file(self.dst / "a.nwd", size=300 * 1024, fill=b"2")
        self.run_rule(self.rule(on_conflict="keep_both"))
        self.assertTrue((self.dst / "a (2).nwd").exists())

    def test_identical_destination_is_not_recopied(self):
        make_file(self.src / "a.nwd")
        make_file(self.dst / "a.nwd")
        result = self.run_rule(self.rule(on_conflict="overwrite"))
        self.assertEqual((result.copied, result.unchanged), (0, 1))

    def test_same_day_names_collide_without_time(self):
        """The old Librarian bug: two recordings on one day overwrote each other."""
        make_file(self.src / "Mtg-20260331_155733UTC-Meeting Recording.mp4")
        make_file(self.src / "Mtg-20260331_170623UTC-Meeting Recording.mp4")
        result = self.run_rule(self.rule(rename="{date}_Proj", on_conflict="overwrite"))
        self.assertEqual((result.copied, result.failed), (1, 1))
        self.assertIn("{time}", result.problems[0])

    def test_same_day_names_unique_with_time(self):
        make_file(self.src / "Mtg-20260331_155733-Meeting Recording.mp4")
        make_file(self.src / "Mtg-20260331_170623-Meeting Recording.mp4")
        result = self.run_rule(self.rule(rename="{date}_{time}_Proj"))
        self.assertEqual(result.copied, 2)
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()),
                         ["2026-03-31_1557_Proj.mp4", "2026-03-31_1706_Proj.mp4"])

    def test_same_day_keep_both_numbers_them(self):
        make_file(self.src / "Mtg-20260331_155733-Meeting Recording.mp4")
        make_file(self.src / "Mtg-20260331_170623-Meeting Recording.mp4")
        self.run_rule(self.rule(rename="{date}_Proj", on_conflict="keep_both"))
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()),
                         ["2026-03-31_Proj (2).mp4", "2026-03-31_Proj.mp4"])

    def test_small_and_recent_files_skipped(self):
        make_file(self.src / "tiny.mp4", size=50 * 1024)
        make_file(self.src / "fresh.mp4", mtime=time.time() - 60)
        make_file(self.src / "ok.mp4", size=101 * 1024)
        result = self.run_rule(self.rule())
        self.assertEqual((result.copied, result.skipped, result.unchanged), (1, 1, 1))
        self.assertEqual([p.name for p in self.dst.iterdir()], ["ok.mp4"])

    def test_patterns_and_excludes(self):
        for name in ("Pendry A.mp4", "pendry b.MP4", "Other.mp4", "Pendry notes.txt", "Pendry draft.mp4"):
            make_file(self.src / name)
        self.run_rule(self.rule(patterns="*pendry*.mp4", exclude="*draft*"))
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["Pendry A.mp4", "pendry b.MP4"])

    def test_junk_files_ignored(self):
        make_file(self.src / "~$lock.docx")
        make_file(self.src / "desktop.ini")
        self.assertEqual(self.run_rule(self.rule()).copied, 0)

    def test_subfolders_flattened_or_kept(self):
        make_file(self.src / "a" / "one.nwd")
        make_file(self.src / "b" / "two.nwd")
        self.run_rule(self.rule(include_subfolders=True))
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["one.nwd", "two.nwd"])

        shutil.rmtree(self.dst)
        self.run_rule(self.rule(include_subfolders=True, keep_subfolders=True, id="other"))
        self.assertTrue((self.dst / "a" / "one.nwd").exists())
        self.assertTrue((self.dst / "b" / "two.nwd").exists())

    def test_missing_source_is_rule_error(self):
        result = self.run_rule(self.rule(source=str(self.tmp / "gone")))
        self.assertEqual(result.status, "error")
        self.assertIn("not found", result.message())

    def test_stop_mid_run_leaves_no_partial_files(self):
        for i in range(3):
            make_file(self.src / f"{i}.bin", size=2 * 1024 * 1024)
        stop = threading.Event()

        def progress(event):
            if event["type"] == "file_start":
                stop.set()

        result = self.engine().run([self.rule()], progress=progress, stop=stop)[0]
        self.assertTrue(result.stopped)
        self.assertFalse(self.dst.exists() and any(self.dst.iterdir()))
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_run_results_recorded(self):
        make_file(self.src / "a.nwd")
        rule = self.rule()
        self.run_rule(rule)
        self.assertEqual(self.ledger.last_runs()[rule.id]["copied"], 1)

    def test_preview_changes_nothing(self):
        make_file(self.src / "a.nwd")
        plan = self.engine().preview([self.rule(action="move")])[0]
        self.assertEqual(plan.count("move"), 1)
        self.assertTrue((self.src / "a.nwd").exists())
        self.assertFalse(self.dst.exists())


class MoveTests(EngineTestCase):
    def test_move_removes_original_after_copy(self):
        make_file(self.src / "a.mp4")
        result = self.run_rule(self.rule(action="move"))
        self.assertEqual(result.moved, 1)
        self.assertFalse((self.src / "a.mp4").exists())
        self.assertTrue((self.dst / "a.mp4").exists())

    def test_move_with_identical_destination_just_removes_original(self):
        make_file(self.src / "a.mp4")
        make_file(self.dst / "a.mp4")
        result = self.run_rule(self.rule(action="move", on_conflict="skip"))
        self.assertEqual(result.moved, 1)
        self.assertFalse((self.src / "a.mp4").exists())

    def test_locked_original_is_finished_next_run(self):
        src_file = make_file(self.src / "a.mp4")
        rule = self.rule(action="move")
        os.chmod(src_file, 0o444)  # read-only: delete fails, copy succeeds
        try:
            first = self.run_rule(rule)
            self.assertEqual((first.copied, first.moved, first.status), (1, 0, "warning"))
            self.assertTrue((self.dst / "a.mp4").exists())
        finally:
            os.chmod(src_file, 0o666)
        second = self.run_rule(rule)
        self.assertEqual(second.moved, 1)
        self.assertFalse(src_file.exists())


class ReviewRegressionTests(EngineTestCase):
    """One test per data-loss / corruption scenario found in code review."""

    def test_copy_rule_edited_to_move_elsewhere_delivers_before_deleting(self):
        make_file(self.src / "a.mp4")
        rule = self.rule(destination=str(self.tmp / "A"))
        self.run_rule(rule)
        rule.action, rule.destination = "move", str(self.tmp / "B")
        result = self.run_rule(rule)
        self.assertEqual(result.moved, 1)
        self.assertTrue((self.tmp / "B" / "a.mp4").exists(), "source deleted without reaching the new destination")

    def test_copy_rule_with_new_destination_copies_again(self):
        make_file(self.src / "a.nwd")
        rule = self.rule(destination=str(self.tmp / "A"))
        self.run_rule(rule)
        rule.destination = str(self.tmp / "B")
        self.assertEqual(self.run_rule(rule).copied, 1)
        self.assertTrue((self.tmp / "B" / "a.nwd").exists())

    def test_unfinished_move_destination_is_reserved(self):
        x = make_file(self.src / "x-20261201_0900.mp4", fill=b"X")
        rule = self.rule(action="move", rename="{date}", on_conflict="overwrite")
        os.chmod(x, 0o444)
        self.run_rule(rule)                      # copied, original not deleted
        os.chmod(x, 0o666)
        make_file(self.src / "y-20261201_1000.mp4", mtime=HOUR_AGO + 60, fill=b"Y")
        result = self.run_rule(rule)
        self.assertEqual((self.dst / "2026-12-01.mp4").read_bytes()[:1], b"X", "X was overwritten")
        self.assertTrue((self.src / "y-20261201_1000.mp4").exists(), "Y deleted without a home")
        self.assertEqual((result.moved, result.failed), (1, 1))

    def test_two_rules_cannot_write_the_same_destination(self):
        (self.tmp / "src2").mkdir()
        make_file(self.src / "same.nwd", fill=b"A")
        make_file(self.tmp / "src2" / "same.nwd", mtime=HOUR_AGO + 600, fill=b"B")
        rule_a = self.rule(name="A", action="move", on_conflict="overwrite_if_newer")
        rule_b = self.rule(name="B", source=str(self.tmp / "src2"), action="move", on_conflict="overwrite_if_newer")
        a, b = self.engine().run([rule_a, rule_b])
        self.assertEqual((a.moved, b.failed), (1, 1))
        self.assertEqual((self.dst / "same.nwd").read_bytes()[:1], b"A")
        self.assertTrue((self.tmp / "src2" / "same.nwd").exists())

    def test_same_folder_rename_never_overwrites_a_sibling(self):
        make_file(self.src / "2026-12-01.mp4", fill=b"1")
        make_file(self.src / "a_20261201_1500.mp4", mtime=HOUR_AGO + 600, fill=b"2")
        self.run_rule(self.rule(destination=str(self.src), action="move", rename="{date}",
                                on_conflict="overwrite_if_newer"))
        self.assertEqual((self.src / "2026-12-01.mp4").read_bytes()[:1], b"1")
        self.assertTrue((self.src / "a_20261201_1500.mp4").exists())

    def test_finish_move_keeps_source_edited_after_planning(self):
        x = make_file(self.src / "a.mp4")
        rule = self.rule(action="move")
        os.chmod(x, 0o444)
        self.run_rule(rule)
        os.chmod(x, 0o666)
        engine = self.engine()
        plan = engine.plan(rule)
        self.assertTrue(plan.actions[0].finish_move)
        make_file(x, size=300 * 1024, fill=b"E")  # user saves an edit mid-run
        engine.execute(plan, "t", "test")
        self.assertTrue(x.exists(), "edited original was deleted")

    def test_replace_skipped_if_destination_changed_after_planning(self):
        make_file(self.src / "a.nwd", mtime=HOUR_AGO + 600, fill=b"S")
        dest = make_file(self.dst / "a.nwd", size=300 * 1024, fill=b"D")
        engine = self.engine()
        plan = engine.plan(self.rule(on_conflict="overwrite_if_newer"))
        self.assertTrue(plan.actions[0].replace)
        make_file(dest, size=400 * 1024, mtime=time.time(), fill=b"N")  # colleague's newer version
        result = engine.execute(plan, "t", "test")
        self.assertEqual(result.failed, 1)
        self.assertEqual(dest.read_bytes()[:1], b"N")

    def test_lookalike_destination_not_trusted_for_move(self):
        make_file(self.src / "a.mp4", fill=b"1")
        make_file(self.dst / "a.mp4", fill=b"2")   # same name, size, mtime - different bytes
        result = self.run_rule(self.rule(action="move"))
        self.assertEqual(result.failed, 1)
        self.assertTrue((self.src / "a.mp4").exists())
        self.assertEqual((self.dst / "a.mp4").read_bytes()[:1], b"2")

    def test_failed_rename_into_place_leaves_no_partial_file(self):
        from unittest import mock
        make_file(self.src / "a.nwd")
        with mock.patch("librarian.engine.os.replace", side_effect=PermissionError(13, "locked")):
            result = self.run_rule(self.rule())
        self.assertEqual(result.failed, 1)
        self.assertFalse((self.dst / "a.nwd").exists())
        self.assertEqual(list(self.staging.iterdir()), [])

    def test_rule_never_feeds_on_its_own_output(self):
        make_file(self.src / "a.mp4")
        rule = self.rule(destination=str(self.src), rename="{name} copy")
        for _ in range(3):
            self.run_rule(rule)
        self.assertEqual(sorted(p.name for p in self.src.iterdir()), ["a copy.mp4", "a.mp4"])

    def test_junction_loops_not_followed(self):
        import subprocess
        make_file(self.src / "a.nwd")
        link = self.src / "loop"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.src)],
                              capture_output=True).returncode == 0
        if not made:
            self.skipTest("couldn't create a junction here")
        try:
            result = self.run_rule(self.rule(include_subfolders=True, keep_subfolders=True))
            self.assertEqual(result.copied, 1)
        finally:
            os.rmdir(link)


class NamingReviewTests(unittest.TestCase):
    """Date parsing cases found in code review."""

    M = datetime(2000, 1, 1, 7, 8)

    def test_word_starting_with_z_is_not_utc(self):
        self.assertEqual(naming.file_date("Recording 20261201_195908 Zoom.mp4", self.M)[0],
                         datetime(2026, 12, 1, 19, 59, 8))
        self.assertEqual(naming.file_date("x_20261201_1959Zone B.mp4", self.M)[0], datetime(2026, 12, 1, 19, 59))

    def test_sequence_number_is_not_a_time(self):
        self.assertEqual(naming.file_date("Invoice 20261201-0042.pdf", self.M)[0], datetime(2026, 12, 1, 7, 8))

    def test_later_stamp_found_after_a_fake_one(self):
        when, _ = naming.file_date("Proj 99999999_123456 - 20261201_195908.mp4", self.M)
        self.assertEqual(when, datetime(2026, 12, 1, 19, 59, 8))

    def test_zoom_gmt_prefix_is_utc(self):
        when, source = naming.file_date("GMT20261201-195908_Recording.mp4", self.M)
        expected = datetime(2026, 12, 1, 19, 59, 8, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
        self.assertEqual(when, expected)
        self.assertIn("UTC", source)


class SystemTests(unittest.TestCase):
    def test_run_lock_is_exclusive(self):
        lock_path = Path(_SCRATCH_HOME) / "test.lock"
        first, second = system.RunLock(lock_path), system.RunLock(lock_path)
        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())
        first.release()
        self.assertTrue(second.acquire())
        second.release()

    def test_idle_helpers_return_numbers(self):
        self.assertGreaterEqual(system.seconds_since_input(), 0)
        self.assertTrue(0 <= system.cpu_percent(0.2) <= 100)

    def test_missing_sync_client_detected(self):
        self.assertEqual(system.missing_sync_clients(["ACCDocs"], {"explorer.exe"}),
                         ["Autodesk Desktop Connector"])
        self.assertEqual(system.missing_sync_clients(["ACCDocs"],
                                                     {"desktopconnector.applications.tray.exe"}), [])
        self.assertEqual(system.missing_sync_clients(["Home"], {"explorer.exe"}), [])


class SchedulerTests(unittest.TestCase):
    def test_task_xml_is_valid(self):
        xml = scheduler.build_task_xml(12, 30, r"C:\A & B\app.exe", "--scheduled", r"C:\A & B", user=r"D\u")
        root = ET.fromstring(xml.split("\n", 1)[1])  # drop the encoding declaration
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertTrue(root.find(".//t:StartBoundary", ns).text.endswith("T12:30:00"))
        self.assertEqual(root.find(".//t:Command", ns).text, r"C:\A & B\app.exe")
        self.assertEqual(root.find(".//t:StartWhenAvailable", ns).text, "true")


if __name__ == "__main__":
    unittest.main()
