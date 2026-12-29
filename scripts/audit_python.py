"""Export locked runtime dependencies and run pip-audit against them."""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    with tempfile.TemporaryDirectory() as directory:
        requirements = Path(directory) / "requirements.txt"
        subprocess.run(
            [
                "uv",
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-project",
                "--format",
                "requirements-txt",
                "--output-file",
                str(requirements),
            ],
            check=True,
        )
        result = subprocess.run(
            [sys.executable, "-m", "pip_audit", "--requirement", str(requirements)],
            check=False,
        )
        return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
