"""Remove regenerable, Git-ignored bytecode from project source directories."""

import argparse
import errno
import os
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = (
    ".", "01_Sensing_Interface", "02_Perception", "04_V2V_Communication",
    "05_Agentic_Reasoning", "05_Shared_Environment", "scripts", "tests",
)
BYTECODE = re.compile(r".+\.cpython-[0-9]+[a-z]*(?:\.opt-[0-9]+)?\.pyc")


def clean(root, preview):
    root = root.resolve()
    cache_dirs = [root / folder / "__pycache__" for folder in SOURCE_DIRS]
    patterns = [f":(top,glob){p.relative_to(root).as_posix()}/*.pyc" for p in cache_dirs]
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", *patterns],
        cwd=root,
    )
    count = 0
    touched = set()
    for name in listed.split(b"\0"):
        if not name:
            continue
        path = root / os.fsdecode(name)
        if path.parent not in cache_dirs or not BYTECODE.fullmatch(path.name):
            continue
        if path.resolve() != path or not path.is_file():
            continue
        try:
            with path.open("rb") as cached:
                header = cached.read(16)
        except FileNotFoundError:
            continue
        if len(header) < 16 or header[2:4] != b"\r\n":
            continue
        if preview:
            print(path.relative_to(root))
        else:
            path.unlink(missing_ok=True)
            touched.add(path.parent)
        count += 1
    for directory in touched:
        try:
            directory.rmdir()
        except OSError as error:
            if error.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                raise
    print(f"{'Eligible' if preview else 'Removed'} bytecode files: {count}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preview", action="store_true", help="only list eligible files")
    clean(ROOT, parser.parse_args().preview)
