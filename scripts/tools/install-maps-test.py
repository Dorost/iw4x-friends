# /// script
# requires-python = ">=3.13"
# ///
"""Tests of install-maps.sh and install-maps.ps1 on made-up game folders.

Every test runs once per script: the shell one in bash (not on Windows), the PowerShell one in
Windows PowerShell on Windows, else in pwsh when it's installed. Each gets its own temporary
game and home folder and a tiny pack with the real pack's layout, so nothing is downloaded and
no real install is touched.

  uv run scripts/tools/install-maps-test.py            all tests
  uv run scripts/tools/install-maps-test.py -k NAME    only the tests with NAME in their name
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
MARK = ".iw4x-maps-installed-v3"
STIMULUS = ["mp_compact", "mp_complex", "mp_crash", "mp_overgrown", "mp_storm"]
RESURGENCE = ["mp_abandon", "mp_fuel2", "mp_strike", "mp_trailerpark", "mp_vacant"]
DLC = sorted(f"{m}{end}.ff" for m in STIMULUS + RESURGENCE for end in ("", "_load"))
OLD = 1_600_000_000  # a file time in the past, to see that files are moved and not made anew


class Game:
    """A game folder with IW4x, and one of the two scripts to run on it."""

    def __init__(self, shell: str, root: Path):
        self.shell, self.root = shell, root
        self.dir = root / "Call of Duty (MW2) game"
        self.dlc = self.dir / "zone" / "dlc"
        self.x86 = self.dir / "zone" / "iw4x" / "x86" / "dlc"
        self.home = root / "home"
        (self.home / "Downloads").mkdir(parents=True)
        self.put(self.dir / "iw4x.exe")
        self.put(self.dir / "zone" / "english" / "patch_mp.ff", "disc")

    def put(self, path: Path, text: str = "x") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (OLD, OLD))

    def put_dlc(self, folder: Path, text: str = "installed", skip: tuple = ()) -> None:
        for name in DLC:
            if name not in skip:
                self.put(folder / name, f"{text} {name}")

    def put_installed(self) -> None:
        """What an earlier run of the script leaves besides the DLC maps."""
        self.put(self.dir / "usermaps" / "mp_custom" / "mp_custom.ff")
        self.put(self.dir / MARK)

    def pack(self, patch: bool = True) -> Path:
        path = self.root / "pack.zip"
        with zipfile.ZipFile(path, "w") as z:
            for folder in ("usermaps/", "userraw/", "main/", "zone/", "zone/dlc/"):
                z.writestr(folder, "")
            for map_name in ("mp_custom", "mp_backlot"):
                z.writestr(f"usermaps/{map_name}/{map_name}.ff", "pack")
            z.writestr("userraw/scripts/bots.gsc", "pack")
            z.writestr("main/iw_23.iwd", "pack")
            for name in DLC:
                z.writestr(f"zone/dlc/{name}", f"pack {name}")
            if patch:
                z.writestr("zone/english/patch_mp.ff", "pack")
        return path

    def run(self, zip: Path | None = None, force: bool = False, fails: bool = False) -> str:
        """Run the script and return what it printed."""
        if self.shell == "bash":
            cmd = ["/bin/bash", str(SCRIPTS / "mac" / "install-maps.sh"), "--dir", str(self.dir)]
            cmd += ["--zip", str(zip)] if zip else []
            cmd += ["--force"] if force else []
        else:
            cmd = [self.shell, "-NoProfile", "-NonInteractive"]
            cmd += ["-ExecutionPolicy", "Bypass"] if os.name == "nt" else []
            cmd += ["-File", str(SCRIPTS / "windows" / "install-maps.ps1")]
            cmd += ["-InstallDir", str(self.dir)]
            cmd += ["-Zip", str(zip)] if zip else []
            cmd += ["-Force"] if force else []
        env = os.environ | {"HOME": str(self.home), "USERPROFILE": str(self.home)}
        env.pop("MW_MAPS_URL", None)
        r = subprocess.run(
            cmd,
            check=False,  # some tests expect a failure
            cwd=self.root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )
        out = r.stdout + r.stderr
        assert (r.returncode != 0) == fails, f"exit code {r.returncode}:\n{out}"
        return out


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def texts(folder: Path) -> set[str]:
    """The first word of the DLC files in a folder: where they came from."""
    return {(folder / n).read_text().split()[0] for n in DLC if (folder / n).is_file()}


# ---- the tests: each gets a new Game


def test_new_install(g: Game):
    out = g.run(g.pack())
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}
    assert (g.dir / "zone/english/patch_mp.ff").read_text() == "pack"
    assert (g.dir / "main/iw_23.iwd").is_file()
    assert (g.dir / "userraw/scripts/bots.gsc").is_file()
    assert names(g.dir / "usermaps") == ["mp_backlot", "mp_custom"]
    assert (g.dir / MARK).is_file()
    assert "10 DLC maps" in out
    assert (g.root / "pack.zip").is_file()  # a zip that was passed in is kept


def test_other_files_in_the_dlc_folders_stay(g: Game):
    g.put(g.dlc / "mine.ff", "mine")
    g.put(g.x86 / "mp_crash_tropical.ff", "iw4x")
    g.run(g.pack())
    assert (g.dlc / "mine.ff").read_text() == "mine"
    assert (g.x86 / "mp_crash_tropical.ff").read_text() == "iw4x"


def test_maps_iw4x_ships_are_removed_from_usermaps(g: Game):
    g.put(g.x86 / "mp_backlot.ff", "iw4x")
    g.run(g.pack())
    assert names(g.dir / "usermaps") == ["mp_custom"]
    g.put(g.dir / "usermaps/mp_backlot/mp_backlot.ff")  # and on a run that installs nothing
    out = g.run()
    assert names(g.dir / "usermaps") == ["mp_custom"]
    assert "already installed" in out


def test_older_pack_is_refused(g: Game):
    out = g.run(g.pack(patch=False), fails=True)
    assert "older maps pack" in out
    assert not (g.dir / MARK).exists() and not g.dlc.exists()


def test_new_install_with_iw4x_folders(g: Game):
    g.put(g.x86 / "mp_backlot.ff", "iw4x")
    g.run(g.pack())
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}
    assert names(g.x86) == ["mp_backlot.ff"]


def test_force_keeps_the_dlc_maps_in_zone_dlc(g: Game):
    g.put_dlc(g.dlc)  # copied there by hand, or by 32-bit IW4x the other way around
    g.put_dlc(g.x86)
    g.put_installed()
    g.run(g.pack(), force=True)
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}
    assert names(g.x86) == []  # 32-bit IW4x would keep using these older ones


def test_force_leaves_no_second_copy(g: Game):
    g.put_dlc(g.x86)
    g.put_installed()
    g.run(g.pack(), force=True)
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}
    assert names(g.x86) == []


def link(path: Path, to: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(to), str(path))
    else:
        path.symlink_to(to)


def test_force_when_zone_dlc_is_a_link_to_iw4x_folder(g: Game):
    g.put_dlc(g.x86)
    link(g.dlc, to=g.x86)
    g.put_installed()
    g.run(g.pack(), force=True)
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}


def test_force_when_iw4x_folder_is_a_link_to_zone_dlc(g: Game):
    g.put_dlc(g.dlc)
    link(g.x86, to=g.dlc)
    g.put_installed()
    g.run(g.pack(), force=True)
    assert names(g.dlc) == DLC and texts(g.dlc) == {"pack"}


def test_an_install_that_stops_loses_nothing(g: Game):
    g.put_dlc(g.x86)
    g.put_installed()
    locked = g.dir / "usermaps/mp_custom/mp_custom.ff"
    locked.chmod(0o444)
    g.run(g.pack(), force=True, fails=True)
    locked.chmod(0o644)
    assert set(names(g.x86) + names(g.dlc)) == set(DLC)
    if os.name != "nt":  # there chmod doesn't make a folder read-only
        g.dlc.mkdir(exist_ok=True)
        g.dlc.chmod(0o555)
        g.run(g.pack(), force=True, fails=True)
        g.dlc.chmod(0o755)
        assert len(names(g.x86) + names(g.dlc)) >= 19  # at most the one being replaced
    out = g.run(g.pack())  # not "already installed" on what may be half a pack
    assert "10 DLC maps" in out and texts(g.dlc) == {"pack"}


def test_installed_dlc_maps_move_to_zone_dlc(g: Game):
    g.put_dlc(g.x86)
    g.put(g.x86 / "mp_crash_tropical.ff", "iw4x")
    g.put_installed()
    out = g.run()  # no pack: nothing is downloaded
    assert names(g.dlc) == DLC and texts(g.dlc) == {"installed"}
    assert {int((g.dlc / n).stat().st_mtime) for n in DLC} == {OLD}  # IW4x converts by file time
    assert names(g.x86) == ["mp_crash_tropical.ff"]
    assert "moved 20 DLC map files to zone" in out and "already installed" in out
    assert "not installed" not in out
    out = g.run()
    assert names(g.dlc) == DLC and "moved" not in out and "already installed" in out


def test_half_copied_dlc_maps_are_completed(g: Game):
    g.put_dlc(g.dlc, "copied", skip=("mp_fuel2_load.ff", "mp_vacant.ff"))
    g.put_dlc(g.x86)
    g.put_installed()
    out = g.run()
    assert names(g.dlc) == DLC
    assert (g.dlc / "mp_fuel2_load.ff").read_text() == "installed mp_fuel2_load.ff"
    assert (g.dlc / "mp_crash.ff").read_text() == "copied mp_crash.ff"  # there already: left alone
    assert "moved 2 DLC map files" in out


def test_missing_dlc_maps_are_named(g: Game):
    g.put_dlc(g.x86, skip=("mp_crash.ff", "mp_vacant_load.ff"))
    g.put_installed()
    out = g.run()  # says so, but doesn't stop a game start or download 2 GB by itself
    assert "not installed: mp_crash.ff mp_vacant_load.ff" in out
    assert "install-maps again with" in out  # the setup scripts have a --force of their own
    assert ("--force" if g.shell == "bash" else "-Force") in out
    assert "already installed" not in out
    assert len(names(g.dlc)) == 18


def test_a_failed_move_says_what_to_do(g: Game):
    g.put_dlc(g.x86)
    g.put_installed()
    if os.name == "nt":
        with open(g.x86 / "mp_crash.ff"):  # as a running game has it
            out = g.run(fails=True)
    else:
        g.x86.chmod(0o555)
        out = g.run(fails=True)
        g.x86.chmod(0o755)
    assert "Close the game" in out and "already installed" not in out


def test_custom_maps_stay_when_iw4x_has_converted_them(g: Game):
    """64-bit IW4x converts every map to zone/iw4x/stage, the custom ones too."""
    g.put_dlc(g.dlc)
    g.put_installed()
    g.put(g.dir / "usermaps/mp_backlot/mp_backlot.ff")
    g.put(g.x86 / "mp_backlot.ff", "iw4x")
    stage = g.dir / "zone/iw4x/stage"
    g.put(stage / "dlc/mp_backlot.ff", "converted")
    g.put(stage / "usermaps/mp_custom/mp_custom.ff", "converted")
    out = g.run()
    assert names(g.dir / "usermaps") == ["mp_custom"]  # IW4x's own Backlot still goes
    assert "already installed" in out
    g.run(g.pack(), force=True)
    assert names(g.dir / "usermaps") == ["mp_custom"]


def test_deleted_custom_maps_are_named(g: Game):
    """The version before the test above deleted them all."""
    g.put_dlc(g.dlc)
    g.put(g.dir / MARK)
    for _ in range(2):  # without a usermaps folder, and with an empty one
        out = g.run()
        assert "not installed: the custom maps" in out
        assert "already installed" not in out
        (g.dir / "usermaps").mkdir(exist_ok=True)
    g.run(g.pack(), force=True)
    assert "already installed" in g.run()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "-k", default="", metavar="NAME", help="only the tests with this in their name"
    )
    args = parser.parse_args()
    shells = ["powershell"] if os.name == "nt" else ["bash"]
    if os.name != "nt" and shutil.which("pwsh"):
        shells.append("pwsh")
    tests = [t for n, t in globals().items() if n.startswith("test_") and args.k in n]

    def run(job) -> str:
        shell, test = job
        with tempfile.TemporaryDirectory(prefix="install-maps-test-") as tmp:
            try:
                test(Game(shell, Path(tmp)))
            except Exception:  # noqa: BLE001 (any error fails that one test)
                return traceback.format_exc()
        return ""

    jobs = [(s, t) for s in shells for t in tests]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, jobs))
    for (shell, test), error in zip(jobs, results):
        print(f"{'FAIL' if error else 'ok  '} {shell}: {test.__name__}\n{error}".rstrip())
    failed = sum(map(bool, results))
    print(f"{len(jobs) - failed} passed, {failed} failed ({', '.join(shells)})")
    return 1 if failed or not jobs else 0


if __name__ == "__main__":
    sys.exit(main())
