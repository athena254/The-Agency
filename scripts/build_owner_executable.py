"""Build and smoke-test the standalone owner launcher on the current platform."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, required=True)
    output = parser.parse_args().out_dir.resolve()
    source = Path(__file__).resolve().parents[1] / "src"
    assets = source / "agency" / "prototype" / "static"
    with tempfile.TemporaryDirectory(prefix="agency-native-build-") as work:
        entrypoint = Path(work) / "owner_entrypoint.py"
        entrypoint.write_text(
            "from multiprocessing import freeze_support\n"
            "from agency.prototype.pilot_launcher import main\n\n"
            "if __name__ == '__main__':\n"
            "    freeze_support()\n"
            "    raise SystemExit(main())\n",
            encoding="utf-8",
        )
        subprocess.run(
            [
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--onefile",
                "--name",
                "theagency-owner",
                "--paths",
                str(source),
                "--add-data",
                f"{assets}:agency/prototype/static",
                "--distpath",
                str(output),
                "--workpath",
                work,
                "--specpath",
                work,
                str(entrypoint),
            ],
            check=True,
        )
    executable = output / ("theagency-owner.exe" if sys.platform == "win32" else "theagency-owner")
    subprocess.run([str(executable), "--help"], check=True, timeout=60)


if __name__ == "__main__":
    main()
