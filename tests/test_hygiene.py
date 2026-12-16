"""Tests for the delete rules. They work only in a fresh temporary folder.

Run from the repository folder:  python -m unittest discover tests

Windows cannot set a file's creation time from Python, so the tests move the clock
instead: the cleaner is told that today is 100 days from now. Everything the tests
create is therefore 100 days old, and fresh() gives a file a new date.
"""
import contextlib
import copy
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import hygiene  # noqa: E402

NOW = time.time() + 100 * hygiene.DAY


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp(prefix="hygiene-test-"))
        self.addCleanup(self.clean)
        self.tool, self.temp, self.dev, self.desktop = (
            self.folder(n) for n in ("tool", "Temp", "dev", "Desktop"))
        self.config = copy.deepcopy(hygiene.DEFAULTS)
        self.config["build_folders"]["roots"] = [self.dev]
        self.config["temp"]["folder"] = self.temp
        self.config["old_files"] = []
        self.config["uv_cache"]["enabled"] = False
        self.config["low_space"]["enabled"] = False

    def clean(self):
        def writable(function, path, _):
            os.chmod(path, stat.S_IWRITE)
            function(path)
        shutil.rmtree("\\\\?\\" + self.top, onerror=writable)

    def folder(self, *parts):
        path = os.path.join(self.top, *parts)
        os.makedirs(path, exist_ok=True)
        return path

    def file(self, *parts, data=b"x"):
        path = os.path.join(self.top, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def fresh(self, path, days=0):
        os.utime(path, (NOW - days * hygiene.DAY,) * 2)

    def cargo(self, *parts):
        """A build folder as Cargo makes it."""
        self.file(*parts, "CACHEDIR.TAG", data=hygiene.CACHE_TAG + b"\n# cargo\n")
        self.file(*parts, "debug", "deps", "app.rlib", data=b"x" * 5000)
        return os.path.join(self.top, *parts)

    def run_once(self, delete=True):
        cleaner = hygiene.Cleaner(self.config, self.tool, delete, NOW, self.desktop)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.code = cleaner.run()
        return out.getvalue()

    def clean_up(self):
        """Preview, then delete. Returns the log of the delete run."""
        self.run_once(delete=False)
        before = len(self.read_log())
        self.run_once()
        self.assertEqual(self.code, 0, self.read_log())
        return self.read_log()[before:]

    def read_log(self):
        logs = os.path.join(self.tool, "logs")
        text = ""
        for name in sorted(os.listdir(logs)):
            with open(os.path.join(logs, name), encoding="utf-8") as fh:
                text += fh.read()
        return text

    def assertGone(self, *paths):
        for path in paths:
            self.assertFalse(os.path.lexists(path), f"should be deleted: {path}")

    def assertKept(self, *paths):
        for path in paths:
            self.assertTrue(os.path.lexists(path), f"should be kept: {path}")


class BuildFolders(Sandbox):
    def test_idle_cargo_folders_go_and_the_source_stays(self):
        source = self.file("dev", "app", "src", "main.rs")
        self.folder("dev", "app", ".git")
        head = self.file("dev", "app", ".git", "HEAD")
        targets = [self.cargo("dev", "app", "target"), self.cargo("dev", "app-target"),
                   self.cargo("dev", "app_target")]
        log = self.clean_up()
        self.assertGone(*targets)
        self.assertKept(source, head)
        self.assertIn("DELETED", log)
        self.assertIn("Cargo build folder, unchanged for 3+ days", log)

    def test_recent_build_stays(self):
        target = self.cargo("dev", "app", "target")
        self.fresh(os.path.join(target, "debug", "deps", "app.rlib"), days=1)
        self.clean_up()
        self.assertKept(target)

    def test_target_without_cargo_tag_stays(self):
        plain = self.file("dev", "app", "target", "notes.txt")
        fake = self.file("dev", "other", "target", "CACHEDIR.TAG", data=b"my own file")
        self.clean_up()
        self.assertKept(plain, fake)

    def test_cargo_tag_under_another_name_stays(self):
        self.assertKept(self.cargo("dev", "app", "results"))
        self.clean_up()
        self.assertKept(os.path.join(self.dev, "app", "results", "CACHEDIR.TAG"))

    def test_outside_the_roots_stays(self):
        target = self.cargo("elsewhere", "app", "target")
        self.clean_up()
        self.assertKept(target)

    def test_deeper_than_max_depth_stays(self):
        self.config["build_folders"]["max_depth"] = 2
        near, deep = self.cargo("dev", "a", "target"), self.cargo("dev", "a", "b", "target")
        self.clean_up()
        self.assertGone(near)
        self.assertKept(deep)

    def test_git_repository_inside_a_build_folder_stays(self):
        target = self.cargo("dev", "app", "target")
        self.file("dev", "app", "target", "debug", "checkout", ".git", "HEAD")
        self.assertIn("contains a git repository", self.clean_up())
        self.assertKept(os.path.join(target, "debug", "deps", "app.rlib"))

    def test_disabled(self):
        self.config["build_folders"]["enabled"] = False
        target = self.cargo("dev", "app", "target")
        self.clean_up()
        self.assertKept(target)

    def test_leftover_of_an_interrupted_run_is_finished(self):
        left = self.file("dev", "app", "target" + hygiene.LEFTOVER, "debug", "x.rlib")
        self.clean_up()
        self.assertGone(os.path.dirname(os.path.dirname(left)))


class Temp(Sandbox):
    def test_old_entries_go_and_new_ones_stay(self):
        old_file, old_folder = self.file("Temp", "a.tmp"), self.file("Temp", "copy", "x", "y.txt")
        new_file, new_deep = self.file("Temp", "b.tmp"), self.file("Temp", "work", "x", "y", "z.txt")
        self.fresh(new_file, days=6)
        self.fresh(new_deep, days=6)
        self.clean_up()
        self.assertGone(old_file, os.path.join(self.temp, "copy"))
        self.assertKept(new_file, new_deep, self.temp)

    def test_git_repositories_and_worktrees_stay(self):
        clone = self.file("Temp", "clone", "deep", "er", ".git", "HEAD")
        worktree = self.file("Temp", "worktree", ".git", data=b"gitdir: elsewhere")
        bare = self.file("Temp", "bare", "HEAD")
        self.folder("Temp", "bare", "objects")
        self.folder("Temp", "bare", "refs")
        log = self.clean_up()
        self.assertKept(clone, worktree, bare)
        self.assertEqual(log.count("contains a git repository"), 3)

    def test_temp_folder_inside_a_git_repository_is_left_alone(self):
        self.file("Temp", ".git", "HEAD")
        entry = self.file("Temp", "a.tmp")
        self.assertIn("inside a git repository", self.clean_up())
        self.assertKept(entry, os.path.join(self.temp, ".git", "HEAD"))

    def test_keep_file_protects_a_folder(self):
        kept = self.file("Temp", "mine", "data.txt")
        self.file("Temp", "mine", hygiene.KEEP_FILE)
        self.clean_up()
        self.assertKept(kept)

    def test_folder_that_cannot_be_read_fully_stays(self):
        entry = self.file("Temp", "closed", "secret", "a.txt")
        scandir = os.scandir

        def deny(path):
            if str(path).endswith("secret"):
                raise PermissionError(13, "Access is denied")
            return scandir(path)

        with unittest.mock.patch.object(hygiene.os, "scandir", deny):
            log = self.clean_up()
        self.assertIn("cannot read all of it", log)
        self.assertKept(entry)

    def test_agent_sessions_get_more_time(self):
        old = self.file("Temp", "claude", "project", "old", "a", "b.txt")
        resumed = self.file("Temp", "claude", "project", "resumed", "a", "b.txt")
        self.fresh(resumed, days=10)
        self.clean_up()
        self.assertGone(os.path.join(self.temp, "claude", "project", "old"))
        self.assertKept(resumed)
        self.assertGone(old)

    def test_links_are_not_followed(self):
        precious = self.file("precious", "thesis.txt")
        self.folder("Temp", "old")
        for link in (os.path.join(self.temp, "link"), os.path.join(self.temp, "old", "link"),
                     os.path.join(self.dev, "link")):
            subprocess.run(["cmd", "/c", "mklink", "/J", link, os.path.dirname(precious)],
                           check=True, capture_output=True)
        target = self.cargo("precious", "target")
        self.clean_up()
        self.assertGone(os.path.join(self.temp, "old"))
        self.assertKept(precious, target)

    def test_refusal_stands_on_its_own(self):
        """The last check before a delete works even if the search step lets something through."""
        self.file("precious", "sub", "thesis.txt")
        link = os.path.join(self.temp, "link")
        subprocess.run(["cmd", "/c", "mklink", "/J", link, os.path.join(self.top, "precious")],
                       check=True, capture_output=True)
        cleaner = hygiene.Cleaner(self.config, self.tool, True, NOW, self.desktop)
        self.assertIn("link", cleaner.refusal(os.path.join(link, "sub"), self.temp, True))
        outside = os.path.join(self.top, "precious", "sub")
        self.assertIn("outside", cleaner.refusal(outside, self.temp, True))
        self.assertIsNotNone(cleaner.refusal(self.top[:3], self.top[:3], True))
        self.assertIsNotNone(cleaner.refusal(os.path.expanduser("~"), self.top[:3], True))

    def test_folder_with_an_open_file_stays_complete(self):
        first, used = self.file("Temp", "busy", "a.txt"), self.file("Temp", "busy", "sub", "b.txt")
        with open(used, "rb"):
            log = self.clean_up()
        self.assertIn("NOT DELETED", log)
        self.assertKept(first, used)

    def test_read_only_files_long_paths_and_odd_names(self):
        single = self.file("Temp", "single.txt")
        for path in (single, self.file("Temp", "ro", "a.txt")):
            os.chmod(path, stat.S_IREAD)
        odd = self.file("Temp", "a&b %PATH% عربي", "x.txt")
        deep = "\\\\?\\" + os.path.join(self.temp, "long", *["d" * 60] * 6)
        os.makedirs(deep)
        self.clean_up()
        self.assertGone(single, os.path.join(self.temp, "ro"), os.path.dirname(odd),
                        os.path.join(self.temp, "long"))

    def test_protected_folders_stay(self):
        inside, sibling = self.file("Temp", "box", "keep", "a.txt"), self.file("Temp", "gone", "a.txt")
        self.config["protect"]["folders"] = [os.path.join(self.temp, "box", "keep")]
        self.assertIn("protected folder", self.clean_up())
        self.assertKept(inside)
        self.assertGone(sibling)

    def test_onedrive_stays(self):
        inside = self.file("Temp", "OneDrive", "a.txt")
        old = os.environ.get("OneDrive")
        os.environ["OneDrive"] = os.path.dirname(inside)
        try:
            self.clean_up()
        finally:
            os.environ.pop("OneDrive")
            if old is not None:
                os.environ["OneDrive"] = old
        self.assertKept(inside)

    def test_the_tool_and_the_roots_stay(self):
        self.tool = self.folder("Temp", "tool")
        root = self.folder("Temp", "projects")
        self.config["build_folders"]["roots"] = [root]
        # Make the tool folder look idle: its log must not be what saves it.
        cleaner = hygiene.Cleaner(self.config, self.tool, True, NOW, self.desktop)
        for path in (self.tool, root, self.temp):
            self.assertIsNotNone(cleaner.refusal(path, self.temp, True), path)


class OldFiles(Sandbox):
    def test_only_listed_endings_in_that_folder(self):
        self.config["old_files"] = [
            {"folder": self.folder("dumps"), "extensions": [".dmp"], "idle_days": 2}]
        old, new = self.file("dumps", "a.DMP"), self.file("dumps", "b.dmp")
        other, deeper = self.file("dumps", "c.txt"), self.file("dumps", "sub", "d.dmp")
        self.fresh(new, days=1)
        self.clean_up()
        self.assertGone(old)
        self.assertKept(new, other, deeper)

    def test_files_of_a_git_repository_stay(self):
        self.config["old_files"] = [
            {"folder": self.folder("repo", "logs"), "extensions": [".log"], "idle_days": 1}]
        self.file("repo", ".git", "HEAD")
        log = self.file("repo", "logs", "a.log")
        self.clean_up()
        self.assertKept(log)


class PreviewAndLog(Sandbox):
    def test_preview_deletes_nothing_and_names_the_reason(self):
        target, entry = self.cargo("dev", "app", "target"), self.file("Temp", "a.tmp")
        self.run_once(delete=False)
        self.run_once(delete=False)
        self.assertKept(target, entry)
        self.assertIn(f"{entry}  (Temp entry, unchanged for 7+ days)", self.read_log())
        self.assertNotIn("DELETED ", self.read_log())

    def test_first_delete_run_is_only_a_preview(self):
        entry = self.file("Temp", "a.tmp")
        self.run_once()
        self.assertKept(entry)
        self.run_once()
        self.assertGone(entry)

    def test_changed_settings_need_a_new_preview(self):
        self.clean_up()
        entry = self.file("Temp", "a.tmp")
        self.config["temp"]["idle_days"] = 5
        self.run_once()
        self.assertKept(entry)
        self.run_once()
        self.assertGone(entry)

    def test_nested_folder_is_counted_once(self):
        self.cargo("Temp", "app", "target")
        out = self.run_once(delete=False)
        self.assertIn("would delete about 5 KB", out)

    def test_many_small_items_are_counted_but_not_all_listed(self):
        for n in range(8):
            self.file("Temp", f"{n}.tmp")
        with unittest.mock.patch.object(hygiene, "SMALL_IN_LOG", 5):
            log = self.clean_up()
        self.assertEqual(os.listdir(self.temp), [])
        self.assertEqual(log.count("DELETED "), 5)
        self.assertIn("in 8 x Temp entry", log)

    def test_low_space_note_comes_and_goes(self):
        note = os.path.join(self.desktop, f"DISK_SPACE_LOW_{self.top[0].upper()}.txt")
        self.config["low_space"] = {"enabled": True, "warn_below_gb": 10 ** 9}
        self.run_once(delete=False)
        self.assertGone(note)
        self.run_once()
        self.assertKept(note)
        self.config["low_space"]["warn_below_gb"] = 0
        self.clean_up()
        self.assertGone(note)

    def test_old_logs_of_the_tool_go(self):
        old, other = self.file("tool", "logs", "2020-01-01.log"), self.file("tool", "logs", "my.log")
        self.clean_up()
        self.assertGone(old)
        self.assertKept(other)


class Config(Sandbox):
    def load(self, text, **kwargs):
        path = self.file("tool", "config.toml", data=text.encode(**kwargs))
        return hygiene.load_config(path)

    def test_shipped_config_equals_the_built_in_defaults(self):
        shipped = hygiene.load_config(os.path.join(REPO, "config.toml"))
        self.assertEqual(shipped, self.load(""))
        self.assertEqual(shipped["build_folders"]["roots"], [])

    def test_notepad_byte_order_mark(self):
        config = self.load("[temp]\nidle_days = 9\n", encoding="utf-8-sig")
        self.assertEqual(config["temp"]["idle_days"], 9)

    def test_mistakes_stop_the_run(self):
        for text in ("[temp]\nidel_days = 3", "[tmep]\nidle_days = 3", "[temp]\nidle_days = 0",
                     "[temp]\nidle_days = nan", "[temp]\nidle_days = '3'", "[temp]\nenabled = 1",
                     "[temp]\nfolder = 'C:\\Users'", "[temp]\nfolder = '%NO_SUCH_THING%\\Temp'",
                     "[temp]\nfolder = 'Temp'", "[temp]\nagent_folders = ['..']",
                     "[temp]\nagent_folders = ['a\\b']", "[build_folders]\nroots = 'C:\\dev'",
                     "[build_folders]\nroots = ['dev']", "[uv_cache]\nweekday = 'someday'",
                     "[[old_files]]\nfolder = 'C:\\x'\nidle_days = 3",
                     "[[old_files]]\nfolder = 'C:\\x'\nextensions = ['']\nidle_days = 3",
                     "[[old_files]]\nfolder = 'C:\\x'\nextensions = ['.']\nidle_days = 3",
                     "old_files = 3", "temp = 3", "not toml"):
            with self.subTest(text), self.assertRaises(hygiene.ConfigError):
                self.load(text)

    def test_command_line_with_a_broken_config_deletes_nothing_and_logs_it(self):
        config = self.file("tool", "config.toml", data=b"[temp]\nidel_days = 3\n")
        done = subprocess.run([sys.executable, "-I", os.path.join(REPO, "hygiene.py"), "--delete",
                               "--config", config], capture_output=True, text=True)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("idel_days", done.stderr)
        self.assertIn("STOPPED, nothing deleted", self.read_log())


if __name__ == "__main__":
    unittest.main()
