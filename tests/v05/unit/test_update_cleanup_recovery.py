# feature_ids: APP-01, NFR-07
"""Terminal cleanup can be explicitly archived without changing installed files."""
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ccwa.app import update_cleanup, update_journal, updates
from ccwa.app.files import HomeLock
from ccwa.core.errors import AppError


@pytest.fixture
def completed(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    root = home / 'updates'
    root.mkdir(parents=True)
    target = tmp_path / 'installed.exe'
    target.write_bytes(b'healthy installed executable, never executed')
    backup = tmp_path / 'unverified-old.exe'
    backup.write_bytes(b'preserve unknown backup')
    ticket, download = str(uuid4()), str(uuid4())
    state = {'format': 1, 'ticket': ticket, 'phase': 'completed', 'error': None, 'history': []}
    (root / 'install-state.json').write_text(json.dumps(state))
    payload = b'verified synthetic next update, never executed'
    (root / (download + '.verified')).write_bytes(payload)
    for module in (update_cleanup, update_journal, updates):
        monkeypatch.setattr(module, 'write_json', lambda path, value, sid: path.write_text(json.dumps(value)))
    monkeypatch.setattr(update_journal, 'write_bytes', lambda path, value, sid: path.write_bytes(value))
    monkeypatch.setattr(update_cleanup, 'current_user_sid', lambda: 'synthetic')
    monkeypatch.setattr(update_journal, 'current_user_sid', lambda: 'synthetic')
    monkeypatch.setattr(updates.sys, 'executable', str(target))
    app = updates.Updates(home, 'synthetic', '0.5.0', None, frozen=True, platform='win32')
    app.ready = {'download_id': download, 'version': '0.5.1', 'platform': 'win32',
                 'sha256': hashlib.sha256(payload).hexdigest(),
                 'asset': {'name': 'synthetic.exe', 'size': len(payload)}}
    app.phase = 'ready'
    return SimpleNamespace(home=home, root=root, target=target, backup=backup, app=app, download=download)


@pytest.mark.parametrize('damage', ['missing', 'invalid'])
def test_terminal_cleanup_failure_has_explicit_recovery_and_next_update(completed, damage):
    f = completed
    if damage == 'invalid':
        (f.root / 'install.json').write_bytes(b'{invalid plan')
    assert update_cleanup.cleanup_terminal(f.home) is False
    state = f.app.status()
    assert state['install_phase'] == 'completed'  # Never rewrite successful installation.
    assert state['recovery_required'] and not state['can_apply']
    assert state['install_error']
    before = (f.root / 'install-state.json').read_bytes()
    update_journal.acknowledge_recovery(f.home, state['install_error'], 'synthetic')
    archived = list(f.root.glob('recovery-*/install-state.json'))
    assert len(archived) == 1 and archived[0].read_bytes() == before
    if damage == 'invalid':
        assert (archived[0].parent / 'install.json').read_bytes() == b'{invalid plan'
    assert f.target.read_bytes() == b'healthy installed executable, never executed'
    assert f.backup.read_bytes() == b'preserve unknown backup'
    assert not f.app.status()['recovery_required'] and f.app.status()['can_apply']
    plan = f.app.prepare_install(f.download, 'new-boot')
    assert plan['download_id'] == f.download
    assert json.loads((f.root / 'install-state.json').read_bytes())['phase'] == 'prepared'


def test_terminal_archive_requires_current_error_and_idle_helpers(completed):
    f = completed
    assert not update_cleanup.cleanup_terminal(f.home)
    error = f.app.status()['install_error']
    with pytest.raises(AppError) as failure:
        update_journal.acknowledge_recovery(f.home, 'outdated', 'synthetic')
    assert failure.value.code == 'revision_conflict'
    lock = HomeLock(f.root / 'install-worker.lock')
    assert lock.acquire()
    try:
        with pytest.raises(AppError) as failure:
            update_journal.acknowledge_recovery(f.home, error, 'synthetic')
        assert failure.value.code == 'busy'
    finally:
        lock.close()
    assert not list(f.root.glob('recovery-*'))


def test_archive_write_failure_keeps_blocked_terminal_state(completed, monkeypatch):
    f = completed
    assert not update_cleanup.cleanup_terminal(f.home)
    before = (f.root / 'install-state.json').read_bytes()
    def fail(*args):
        raise OSError('injected archive media failure')
    monkeypatch.setattr(update_journal, 'write_bytes', fail)
    with pytest.raises(OSError):
        update_journal.acknowledge_recovery(f.home, f.app.status()['install_error'], 'synthetic')
    assert (f.root / 'install-state.json').read_bytes() == before
    assert f.app.status()['recovery_required']


def test_healthy_completed_update_does_not_offer_recovery(completed):
    assert not completed.app.status()['recovery_required']
    with pytest.raises(AppError) as failure:
        update_journal.acknowledge_recovery(completed.home, None, 'synthetic')
    assert failure.value.code == 'revision_conflict'
