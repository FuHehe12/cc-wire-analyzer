"""Real abrupt process exit between disposable-root withdrawal and file deletion."""
from pathlib import Path
import subprocess
import sys


def test_prepared_cache_eviction_survives_os_exit(isolated_env):
    source = Path(__file__).resolve().parents[3]/"src"
    env = isolated_env.env | {"PYTHONPATH": str(source)}
    setup = """
import os
from pathlib import Path
from ccwa.store import CaptureStore
from ccwa.store.artifacts import ArtifactStore
from ccwa.store.derived import DerivedStore
from ccwa.core.ids import DayRef
raw = CaptureStore(Path(os.environ['CCWA_V05_HOME'])).start()
artifacts = ArtifactStore(raw.root).start()
derived = DerivedStore(raw.catalog, artifacts).start()
"""
    crash = setup + """
h = raw.begin({'line_id':'fixture','method':'POST','path':'/v1/messages','upstream_safe':'https://synthetic.invalid'})
raw.offer(h,'request',b'raw evidence preserved')
raw.finish(h,status_code=200)
assert raw.flush()
day = DayRef(raw.source_id,h.day)
generation = derived.create_generation(day,{'schema':1,'parser':'fixture','dialect':'fixture','known_set':'fixture'})
derived.publish_revision(day,generation,entities=[],raw_watermarks=raw.get_watermarks([day]))
def crash(point):
    assert point == 'prepared'
    os._exit(73)
derived.cache.evict(raw,day,fault=crash)
"""
    kwargs = {"env": env, "cwd": isolated_env.root, "capture_output": True, "text": True,
              "encoding": "utf-8", "timeout": 30}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    ended = subprocess.run([sys.executable, "-B", "-c", crash], **kwargs)
    assert ended.returncode == 73, ended.stderr
    recover = setup + """
day = DayRef(raw.source_id,raw.get_days()[0]['day'])
assert derived.get_generation(day) is None
assert derived._path(day).exists()
assert list(derived.cache.states().values())[0]['state'] == 'evicting'
derived.cache.recover(raw)
assert not derived._path(day).exists()
assert derived.cache.poll_days() == []
record = raw.list_exchanges()[0]
assert raw.read_raw(record['step_id'],'request').bytes == b'raw evidence preserved'
raw.close()
artifacts.close()
print('recovered cold cache; facts intact')
"""
    result = subprocess.run([sys.executable, "-B", "-c", recover], **kwargs)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "recovered cold cache; facts intact"
