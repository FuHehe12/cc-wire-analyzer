"""Real child-process loss preserves committed phases and discards partial work."""
from pathlib import Path
import subprocess
import sys


def test_timeline_phase_checkpoint_survives_process_loss(isolated_env):
    source = Path(__file__).resolve().parents[3]/"src"
    env = isolated_env.env | {"PYTHONPATH": str(source)}
    setup = """
import os
from pathlib import Path
from ccwa.store.timeline_spool import TimelineSpool
from ccwa.timeline.codec import encode, decode
parent = Path(os.environ['CCWA_V05_HOME'])/'.timeline-work'
work = TimelineSpool(parent, encode, decode, identity={'frozen_roots': 'synthetic'})
"""
    crash = setup + """
with work:
    work.phase('indexed', lambda: work.put('members', 'recorded', {'session': 'fixture'}))
    work.put('partial', 'uncommitted', True)
    os._exit(73)
"""
    kwargs = {"env": env, "cwd": isolated_env.root, "capture_output": True, "text": True,
        "encoding": "utf-8", "timeout": 30}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    stopped = subprocess.run([sys.executable, "-B", "-c", crash], **kwargs)
    assert stopped.returncode == 73, stopped.stderr
    recover = setup + """
with work:
    assert work.get('members', 'recorded') == {'session': 'fixture'}
    assert not work.has('partial', 'uncommitted')
    def must_not_rebuild():
        raise AssertionError('committed stage was lost')
    work.phase('indexed', must_not_rebuild)
    work.phase('next', lambda: work.put('members', 'next', True))
    work.complete = True
assert not list(parent.glob('*.sqlite'))
print('resumed committed stage; partial stage discarded')
"""
    recovered = subprocess.run([sys.executable, "-B", "-c", recover], **kwargs)
    assert recovered.returncode == 0, recovered.stderr
    assert recovered.stdout.strip() == "resumed committed stage; partial stage discarded"
