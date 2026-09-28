"""H-08/M-07: local listener evidence, credential expiry, safe remediation."""
import json
import socket

from ccwa.launch.health import claude_health
from test_takeover import guard


def report(config, **extra):
    return claude_health(config, {}, [('127.0.0.1',5000)], revision='fixed', checked_at='now', **extra)


def test_only_confirmed_dead_local_port_is_an_error():
    config={'env':{'ANTHROPIC_BASE_URL':'http://127.0.0.1:6551'}}
    for state in (True,None):
        findings=report(config, local_port_open=state)['findings']
        assert not any(f['code']=='dead_local_port' for f in findings)
    finding=next(f for f in report(config, local_port_open=False)['findings'] if f['code']=='dead_local_port')
    assert finding['severity']=='error' and finding['remediation_action']['kind']=='open_history'


def test_expired_subscription_login_does_not_misreport_api_key_authentication():
    oauth={'present':True,'expires_at_ms':1000}
    expired=report({}, oauth=oauth, now_ms=2000)
    assert any(f['code']=='login_expired' and f['remediation_action'] for f in expired['findings'])
    for config in ({'env':{'ANTHROPIC_API_KEY':'private'}},{'env':{'CLAUDE_CODE_OAUTH_TOKEN':'private'}},
                   {'env':{'ANTHROPIC_BASE_URL':'https://other.invalid'}}):
        value=report(config, oauth=oauth, now_ms=2000)
        assert not any(f['code']=='login_expired' for f in value['findings'])
        assert 'private' not in json.dumps(value)


def test_takeover_preserves_upstream_loopback_warning(tmp_path):
    subject=guard(tmp_path)
    subject.target_check=lambda address:('loopback_upstream',)
    try:
        lease=subject.acquire('http://127.0.0.1:5000/r/test','owner','session')
        assert lease['warnings']==['loopback_upstream']
    finally:subject.release()


def test_successful_takeover_clears_prior_external_change_notice(tmp_path):
    subject=guard(tmp_path)
    subject.acquire('http://127.0.0.1:5000/r/test','owner','first')
    subject.path.write_text('{"env":{"ANTHROPIC_BASE_URL":"https://changed.invalid"}}')
    assert subject.release()['status']=='external_change'
    try:
        subject.acquire('http://127.0.0.1:5000/r/test','owner','second')
        assert subject.last_result is None
    finally:subject.release()


def test_local_listener_probe_uses_actual_socket_and_never_probes_remote_host(monkeypatch):
    from ccwa.app.client_health import local_listener
    listener=socket.socket()
    listener.bind(('127.0.0.1',0));listener.listen()
    port=listener.getsockname()[1]
    config={'env':{'ANTHROPIC_BASE_URL':f'http://127.0.0.1:{port}'}}
    try:assert local_listener(config,{}) is True
    finally:listener.close()
    assert local_listener(config,{}) is False
    # Socket fallback on platforms without Windows listener enumeration.
    monkeypatch.setattr('ccwa.app.client_health.sys.platform','linux')
    def timeout(*args,**kwargs):raise TimeoutError('unknown listener state')
    monkeypatch.setattr(socket,'create_connection',timeout)
    assert local_listener(config,{}) is None
    def forbidden(*args,**kwargs):raise AssertionError('remote probe not allowed')
    monkeypatch.setattr(socket,'create_connection',forbidden)
    assert local_listener({'env':{'ANTHROPIC_BASE_URL':'https://remote.invalid'}},{}) is None


def test_oauth_file_probe_returns_only_expiry_metadata(tmp_path):
    from ccwa.app.client_health import oauth_summary
    path=tmp_path/'credentials.json'
    path.write_text(json.dumps({'claudeAiOauth':{'accessToken':'must-not-leak','refreshToken':'private','expiresAt':10}}))
    assert oauth_summary(path)=={'present':True,'expires_at_ms':10}
    path.write_text('{partial')
    assert oauth_summary(path)=={'present':False,'expires_at_ms':None}
