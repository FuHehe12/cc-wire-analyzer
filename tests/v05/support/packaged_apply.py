"""Manual Windows bridge: production apply with only frozen identity substituted.

The old/new service, copied helper, supervisor, worker and replacement native
window are real frozen processes. This bridge does not click the original GUI.
"""
import json
import os
from pathlib import Path
import sys
import time


def main():
    target, root, download_id, source = sys.argv[1:]
    root = Path(root)
    sys.path.insert(0, source)
    from ccwa.app.config import load_config
    from ccwa.app.desktop_session import DesktopSession
    from ccwa.app.desktop_update import apply
    from ccwa.app.files import read_json
    config = load_config(os.environ, user_home=root/"user", temp_home=root.parent)
    runtime = read_json(config.home/"runtime.json")
    session = DesktopSession(config, runtime).start()
    # Test boundary only: executable copied by prepare_helper is the actual old EXE.
    sys.frozen, sys.executable = True, target
    started = time.monotonic()
    try:
        state = session.client.get(session.origin+"/api/runtime").json()["data"]
        result = apply(session, {"download_id":download_id,
            "expected_runtime_revision":state["runtime_revision"]})
        (root/"apply-result.json").write_text(json.dumps({"result":result,
            "seconds":round(time.monotonic()-started,3)}),encoding="utf-8")
        assert result.get("scheduled") and not result.get("rolled_back"), result
    finally:
        session.service_stopped()


if __name__ == "__main__":
    main()
