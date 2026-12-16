"""agent-disk-hygiene: a daily cleanup of what AI coding agents leave on a Windows drive.

It deletes only things that are throwaway by design:
  - Cargo build folders (`target`, `*-target`, `*_target`) that carry Cargo's own
    CACHEDIR.TAG file and were not built for some days
  - entries in your Temp folder that nothing changed for some days
  - old files with the endings you list, in the folders you list (crash dumps, logs)
  - uv cache entries that no environment uses (`uv cache prune`), once a week

It never deletes a git repository, anything that contains one, or anything reached
through a link. See README.md for the full list.

Usage:
  python hygiene.py            preview: list what would be deleted, delete nothing
  python hygiene.py --delete   delete. The first run, and the first run after you
                               change config.toml, is still only a preview.
"""
from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import json
import ntpath
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib

DAY = 86400
GB = 1024 ** 3
KEEP_FILE = ".hygiene-keep"
LEFTOVER = ".deleting-by-disk-hygiene"  # a folder gets this ending just before it is deleted
CACHE_TAG = b"Signature: 8a477f597d28d172789f06886806bc55"
SKIP_SEARCH = {".git", "node_modules", ".venv", "venv", "site-packages", "__pycache__"}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
LOG_KEEP_DAYS = 60
SMALL = 1024 ** 2  # smaller items go to the log file only
SMALL_IN_LOG = 10000  # and after this many, they are only counted
KEPT_IN_LOG = 1000  # the same for old items that had to be kept

# config.toml repeats these values with explanations; a test keeps the two in step.
DEFAULTS = {
    "build_folders": {"enabled": True, "roots": [], "idle_days": 3, "max_depth": 7},
    "temp": {"enabled": True, "folder": "%TEMP%", "idle_days": 7,
             "agent_folders": ["claude"], "agent_idle_days": 14},
    "old_files": [{"folder": "%TEMP%\\wsl-crashes", "extensions": [".dmp"], "idle_days": 1}],
    "uv_cache": {"enabled": True, "weekday": "sunday"},
    "low_space": {"enabled": True, "warn_below_gb": 50},
    "protect": {"folders": []},
}


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------- configuration

def _same_type(value, default):
    if isinstance(default, bool) or isinstance(value, bool):
        return isinstance(default, bool) and isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, (int, float))
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return isinstance(value, type(default))


def _merge(section, given, defaults):
    if not isinstance(given, dict):
        raise ConfigError(f"[{section}] must be a section")
    for key, value in given.items():
        if key not in defaults:
            raise ConfigError(f"[{section}] has an unknown setting: {key}")
        if not _same_type(value, defaults[key]):
            raise ConfigError(f"[{section}] {key} has the wrong kind of value: {value!r}")
        if key.endswith("idle_days") and not value >= 1:
            raise ConfigError(f"[{section}] {key} must be 1 or more")
    return {**defaults, **given}


def expand(path):
    """Turn `%TEMP%\\x` or `~\\x` into a full path. Anything not absolute is an error."""
    full = os.path.expanduser(os.path.expandvars(path))
    if not ntpath.splitdrive(full)[0] or not os.path.isabs(full) or "%" in full and "%" in path:
        raise ConfigError(f"not a full path: {path!r}")
    return os.path.normpath(full)


def load_config(path):
    """Read config.toml over the defaults. A typo stops the run: nothing is guessed."""
    given = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as fh:  # Notepad may add a byte order mark
            try:
                given = tomllib.loads(fh.read())
            except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
                raise ConfigError(f"{path}: {exc}") from exc
    config = copy.deepcopy(DEFAULTS)
    for section, value in given.items():
        if section not in DEFAULTS:
            raise ConfigError(f"unknown section: [{section}]")
        if section == "old_files":
            if not isinstance(value, list):
                raise ConfigError("old_files must be written as [[old_files]]")
            config[section] = [_merge(section, item, DEFAULTS[section][0]) for item in value]
            for item, merged in zip(value, config[section]):
                if set(item) != set(DEFAULTS[section][0]):
                    raise ConfigError("[[old_files]] needs folder, extensions and idle_days")
                if not merged["extensions"] or not all(
                        re.fullmatch(r"\.\w[\w.-]*", e) for e in merged["extensions"]):
                    raise ConfigError("[[old_files]] extensions must look like \".dmp\"")
        else:
            config[section] = _merge(section, value, DEFAULTS[section])

    if config["uv_cache"]["weekday"].lower() not in WEEKDAYS:
        raise ConfigError("[uv_cache] weekday must be a day such as \"sunday\"")
    for name in config["temp"]["agent_folders"]:
        if not name or name in (".", "..") or re.search(r'[\\/:*?"<>|]', name):
            raise ConfigError(f"[temp] agent_folders takes plain folder names, not {name!r}")

    config["build_folders"]["roots"] = [expand(p) for p in config["build_folders"]["roots"]]
    config["protect"]["folders"] = [expand(p) for p in config["protect"]["folders"]]
    for item in config["old_files"]:
        item["folder"] = expand(item["folder"])
    temp = config["temp"]["folder"] = expand(config["temp"]["folder"])
    # Everything old in this folder goes, so a wrong path here would be a disaster.
    if os.path.basename(temp).lower() not in ("temp", "tmp"):
        raise ConfigError(f"[temp] folder must be a folder named Temp or tmp, not {temp}")
    return config


# ---------------------------------------------------------------- path helpers

def long(path):
    """Windows needs this prefix for paths over 260 characters."""
    return path if path.startswith("\\\\") else "\\\\?\\" + path


def real(path):
    return os.path.realpath(path)


def key(path):
    return os.path.normcase(os.path.normpath(path))


def within(path, folder):
    """True when path is folder itself or lies inside it."""
    path, folder = key(path), key(folder).rstrip("\\")
    return path == folder or path.startswith(folder + "\\")


def is_link(st):
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in (
        stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT)


def changed(st):
    """Last change. Creation time counts too: a copied file keeps its old modified time."""
    return max(st.st_mtime, st.st_ctime)


def human(size):
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def is_cargo_build_folder(path):
    try:
        with open(long(os.path.join(path, "CACHEDIR.TAG")), "rb") as fh:
            return fh.read(len(CACHE_TAG)) == CACHE_TAG
    except OSError:
        return False


def desktop_folder():
    import winreg
    name = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name) as reg:
            return os.path.expandvars(winreg.QueryValueEx(reg, "Desktop")[0])
    except OSError:
        return os.path.join(os.path.expanduser("~"), "Desktop")


# ---------------------------------------------------------------- the cleaner

class Cleaner:
    def __init__(self, config, base, delete=False, now=None, desktop=None):
        self.config = config
        self.base = base  # the folder with config.toml, the logs and the preview record
        self.delete = delete
        self.now = time.time() if now is None else now
        self.desktop = desktop or desktop_folder()
        self.totals = {}  # reason -> [count, bytes]
        self.gone = set()  # counted by a preview, so not to be counted again
        self.small = 0
        self.kept = 0
        self.failed_steps = 0
        env = os.environ.get
        here = os.path.dirname(os.path.abspath(__file__))
        self.home = real(os.path.expanduser("~"))
        # Nothing inside these is deleted, and nothing that contains one of them.
        self.protected = [real(p) for p in (
            *config["protect"]["folders"], base, here, sys.prefix, sys.base_prefix,
            env("SystemRoot"), env("ProgramFiles"), env("ProgramFiles(x86)"), env("ProgramData"),
            env("OneDrive"), env("OneDriveConsumer"), env("OneDriveCommercial")) if p]
        # These may hold throwaway things, but are never deleted themselves.
        self.containers = [self.home, real(config["temp"]["folder"])] + [
            real(p) for p in config["build_folders"]["roots"]]
        self.log_dir = os.path.join(base, "logs")
        os.makedirs(self.log_dir, exist_ok=True)
        self.log_path = os.path.join(self.log_dir, time.strftime("%Y-%m-%d") + ".log")
        # A Temp folder can hold a million entries, all with the same parent.
        self.real_parent = functools.lru_cache(maxsize=1024)(real)
        self.in_repo = functools.lru_cache(maxsize=1024)(self.find_repo_above)

    def log(self, message, console=True):
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%H:%M:%S ") + message + "\n")
        if console and sys.stdout:  # pythonw has no console
            print(message)

    # ---- safety

    def refusal(self, path, root, inside_repo_ok):
        """Why this path must not be deleted, judged by where it is. None when it may be."""
        parent = os.path.dirname(path)
        if is_link(os.lstat(long(path))) or key(self.real_parent(parent)) != key(parent):
            return "reached through a link"
        if not within(path, root) or key(path) == key(root):
            return "outside the folder being cleaned"
        if any(within(folder, path) for folder in self.containers):
            return "holds a main folder"
        if any(within(path, p) or within(p, path) for p in self.protected):
            return "protected folder"
        if not inside_repo_ok and self.in_repo(parent):
            return "inside a git repository"
        return None

    def find_repo_above(self, folder):
        """True when folder is in a git repository. The home folder itself does not count:
        some people keep their settings files in one there."""
        while folder != os.path.dirname(folder) and key(folder) != key(self.home):
            if os.path.lexists(os.path.join(folder, ".git")):
                return True
            folder = os.path.dirname(folder)
        return False

    def inspect(self, path, cutoff):
        """Look at everything inside path. Returns (idle, veto, size)."""
        size = 0
        st = os.lstat(long(path))
        if changed(st) > cutoff:
            return False, None, 0
        if not stat.S_ISDIR(st.st_mode):
            return True, None, st.st_size
        stack = [path]
        while stack:
            folder = stack.pop()
            names = set()
            try:
                with os.scandir(long(folder)) as entries:
                    for entry in entries:
                        names.add(entry.name.lower())
                        info = entry.stat(follow_symlinks=False)
                        if changed(info) > cutoff:
                            return False, None, 0
                        if is_link(info):
                            continue
                        child = os.path.join(folder, entry.name)
                        if self.gone and key(child) in self.gone:
                            continue
                        if stat.S_ISDIR(info.st_mode):
                            stack.append(child)
                        else:
                            size += info.st_size
            except OSError as exc:
                return True, f"cannot read all of it: {exc.strerror}", 0
            if ".git" in names or {"head", "objects", "refs"} <= names:
                return True, "contains a git repository", 0
            if KEEP_FILE in names:
                return True, f"contains {KEEP_FILE}", 0
        return True, None, size

    # ---- deleting: every deletion in this program goes through consider()

    def consider(self, path, root, idle_days, why, inside_repo_ok=False):
        """Delete path if it is idle and nothing speaks against it."""
        if key(path) in self.gone:
            return
        try:
            if is_link(os.lstat(long(path))):
                return
            idle, veto, size = self.inspect(path, self.now - idle_days * DAY)
            if not idle:
                return
            veto = self.refusal(path, root, inside_repo_ok) or veto
        except OSError:
            return  # vanished, or not readable: leave it
        if veto:
            self.kept += 1
            if self.kept <= KEPT_IN_LOG:
                self.log(f"KEPT          {path}  ({veto})")
            return
        reason = f"{why}, unchanged for {idle_days:g}+ days"
        if self.delete:
            error = self.remove(path)
            if error:
                self.log(f"NOT DELETED   {path}  ({error})")
                return
        else:
            self.gone.add(key(path))
        total = self.totals.setdefault(why, [0, 0])
        total[0] += 1
        total[1] += size
        self.small += size < SMALL
        verb = "DELETED      " if self.delete else "WOULD DELETE "
        if size >= SMALL or self.small <= SMALL_IN_LOG:
            self.log(f"{verb} {human(size):>8}  {path}  ({reason})", console=size >= SMALL)
        if size < SMALL and self.small == SMALL_IN_LOG:
            self.log("NOTE          more items under 1 MB follow, they are counted but not listed", False)

    def remove(self, path):
        """Delete one file or folder for good. Returns an error text, or None."""
        def retry(function, name, _=None):
            try:
                if not is_link(os.lstat(name)):
                    os.chmod(name, stat.S_IWRITE)  # read-only files, common in caches
                function(name)
            except OSError:
                pass

        if not os.path.isdir(long(path)):
            try:
                os.remove(long(path))
            except OSError as exc:
                retry(os.remove, long(path))
                if os.path.lexists(long(path)):
                    return f"in use or locked: {exc.strerror}"
            return None
        # Windows refuses to rename a folder while a program has a file in it open.
        # So the rename makes it all or nothing: a folder in use stays complete.
        doomed = path
        if not path.endswith(LEFTOVER):
            doomed = path + LEFTOVER
            try:
                os.rename(long(path), long(doomed))
            except OSError as exc:
                return f"in use or locked: {exc.strerror}"

        hook = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(long(doomed), **{hook: retry})
        if os.path.lexists(long(doomed)):
            return f"only partly deleted, the rest is in {doomed}"
        return None

    # ---- what to look at

    def build_folders(self):
        settings = self.config["build_folders"]
        if not settings["enabled"]:
            return
        roots = list(settings["roots"])
        if self.config["temp"]["enabled"]:
            roots.append(self.config["temp"]["folder"])
        for root in roots:
            if not os.path.isdir(root):
                self.log(f"NOTE          folder not found: {root}")
                continue
            root = real(root)
            stack = [(root, 0)]
            while stack:
                folder, depth = stack.pop()
                if any(within(folder, p) for p in self.protected):
                    continue
                try:
                    with os.scandir(long(folder)) as entries:
                        names = [e.name for e in entries
                                 if e.is_dir(follow_symlinks=False)
                                 and not is_link(e.stat(follow_symlinks=False))]
                except OSError:
                    continue
                for name in names:
                    path, low = os.path.join(folder, name), name.lower()
                    if key(path) in self.gone:
                        continue
                    if low.endswith(LEFTOVER):
                        self.consider(path, root, settings["idle_days"],
                                      "left over from an interrupted cleanup", True)
                    elif (low == "target" or low.endswith(("-target", "_target"))) \
                            and is_cargo_build_folder(path):
                        self.consider(path, root, settings["idle_days"], "Cargo build folder", True)
                    elif low not in SKIP_SEARCH and depth + 1 < settings["max_depth"]:
                        stack.append((path, depth + 1))

    def temp(self):
        settings = self.config["temp"]
        if not settings["enabled"] or not os.path.isdir(settings["folder"]):
            return
        root = real(settings["folder"])
        agents = {name.lower() for name in settings["agent_folders"]}
        for name in os.listdir(root):
            path = os.path.join(root, name)
            if name.lower() not in agents:
                self.consider(path, root, settings["idle_days"], "Temp entry")
                continue
            # Agent folders are laid out as <agent>\<project>\<session>.
            for project in self.real_subfolders(path):
                for session in self.real_subfolders(project):
                    self.consider(session, root, settings["agent_idle_days"], "agent session folder")

    @staticmethod
    def real_subfolders(path):
        try:
            if is_link(os.lstat(path)):
                return []
            with os.scandir(path) as entries:
                return [e.path for e in entries if e.is_dir(follow_symlinks=False)
                        and not is_link(e.stat(follow_symlinks=False))]
        except OSError:
            return []

    def old_files(self):
        for item in self.config["old_files"]:
            if not os.path.isdir(item["folder"]):
                continue
            root = real(item["folder"])
            endings = tuple(e.lower() for e in item["extensions"])
            for name in os.listdir(root):
                path = os.path.join(root, name)
                if name.lower().endswith(endings) and os.path.isfile(path):
                    self.consider(path, root, item["idle_days"], f"old {'/'.join(endings)} file")

    def uv_cache(self):
        settings = self.config["uv_cache"]
        today = WEEKDAYS[time.localtime(self.now).tm_wday]
        uv = shutil.which("uv")
        if not settings["enabled"] or not uv or today != settings["weekday"].lower():
            return
        if not self.delete:
            self.log("WOULD RUN     uv cache prune  (removes cache entries no environment uses)")
            return
        result = subprocess.run([uv, "cache", "prune"], capture_output=True, text=True,
                                errors="replace", timeout=1800,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.log(f"RAN           uv cache prune: {(result.stderr or result.stdout).strip()}")

    def own_logs(self):
        for name in os.listdir(self.log_dir) if self.delete else ():
            path = os.path.join(self.log_dir, name)
            if path != self.log_path and re.fullmatch(r"\d{4}-\d\d-\d\d\.log", name) \
                    and self.now - os.path.getmtime(path) > LOG_KEEP_DAYS * DAY:
                os.remove(path)

    def low_space(self):
        settings = self.config["low_space"]
        paths = [self.home, self.config["temp"]["folder"], *self.config["build_folders"]["roots"]]
        for drive in sorted({os.path.splitdrive(p)[0].upper() for p in paths}):
            if not re.fullmatch("[A-Z]:", drive) or not os.path.isdir(drive + "\\"):
                continue
            free = shutil.disk_usage(drive + "\\").free / GB
            self.log(f"FREE          {drive} {free:.1f} GB")
            if not self.delete:
                continue
            note = os.path.join(self.desktop, f"DISK_SPACE_LOW_{drive[0]}.txt")
            if settings["enabled"] and free < settings["warn_below_gb"]:
                with open(note, "w", encoding="utf-8") as fh:
                    fh.write(f"Drive {drive} has only {free:.0f} GB free "
                             f"({time.strftime('%Y-%m-%d')}).\nCleanup logs: {self.log_dir}\n"
                             "This note disappears when there is enough space again.\n")
            elif os.path.exists(note):
                os.remove(note)

    # ---- one run

    def run(self):
        record = os.path.join(self.base, "preview-done.txt")
        wanted = hashlib.sha256(json.dumps(self.config, sort_keys=True).encode()).hexdigest()
        if self.delete:
            try:
                with open(record, encoding="utf-8") as fh:
                    self.delete = fh.read().strip() == wanted
            except OSError:
                self.delete = False
            if not self.delete:
                self.log("First run with these settings, so this is only a preview. "
                         "The next --delete run deletes.")
        self.log("START         " + ("deleting" if self.delete else "preview, nothing is deleted"))
        # Quick steps first. Temp comes before the search for build folders, which then has
        # less to search. The free space is measured at the end.
        for step in (self.old_files, self.own_logs, self.uv_cache, self.temp,
                     self.build_folders, self.low_space):
            try:
                step()
            except Exception as exc:  # one failing step must not stop the others
                self.failed_steps += 1
                self.log(f"STEP FAILED   {step.__name__}: {exc!r}")
        if self.small:
            self.log(f"              {self.small} of the items are under 1 MB, see {self.log_path}")
        for why, (count, size) in sorted(self.totals.items()):
            self.log(f"TOTAL         {human(size):>8} in {count} x {why}")
        if self.kept:
            self.log(f"KEPT          {self.kept} old items, for the reasons above")
        size = sum(t[1] for t in self.totals.values())
        self.log(f"DONE          {'deleted' if self.delete else 'would delete'} about {human(size)}")
        if not self.delete and not self.failed_steps:
            with open(record, "w", encoding="utf-8") as fh:
                fh.write(wanted + "\n")
        return 1 if self.failed_steps else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Delete what AI coding agents leave behind. "
                                                 "Without --delete it only shows a preview.")
    parser.add_argument("--delete", action="store_true", help="really delete")
    parser.add_argument("--config", help="settings file (default: config.toml next to this script)")
    args = parser.parse_args(argv)
    if os.name != "nt":
        sys.exit("agent-disk-hygiene supports only Windows for now.")
    if sys.stdout:
        sys.stdout.reconfigure(errors="replace")  # file names the console cannot show
    path = os.path.abspath(args.config or os.path.join(os.path.dirname(__file__), "config.toml"))
    base = os.path.dirname(path)
    try:
        config = load_config(path)
    except ConfigError as exc:
        # The scheduled run has no console, so the log must show it too.
        os.makedirs(os.path.join(base, "logs"), exist_ok=True)
        name = os.path.join(base, "logs", time.strftime("%Y-%m-%d") + ".log")
        with open(name, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} STOPPED, nothing deleted. Config error: {exc}\n")
        if sys.stderr:
            print(f"Config error: {exc}", file=sys.stderr)
        return 2
    return Cleaner(config, base, args.delete).run()


if __name__ == "__main__":
    sys.exit(main())
