"""Read actual file access permissions without requiring pywin32."""
import os
from pathlib import Path
import re
import subprocess
import sys


def permissions(path: Path):
    if sys.platform == "win32":
        environment = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
            "(Get-Acl -LiteralPath $env:CCWA_ACL_TEST_FILE).Sddl"],
            env=environment | {"CCWA_ACL_TEST_FILE": str(path)}, capture_output=True,
            timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
        assert result.returncode == 0, result.stderr.decode(errors="replace")
        # AUTO_INHERITED marks that Windows recomputed inheritance; it does not
        # change access. Compare owner/group, protection, every ACE and ACE flag.
        return re.sub(rb"(?<=D:)(P)?AI", rb"\1", result.stdout.strip())
    return path.stat().st_mode & 0o7777
