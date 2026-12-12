"""Actual concurrent traffic to two upstreams must not cross routes or headers."""
from concurrent.futures import ThreadPoolExecutor
import json
import httpx
from support.upstream import FakeUpstream
from support.protocol_samples import PATHS
from test_capture_http import line, start
from test_query_http import eventually


def test_two_upstreams_keep_eighteen_concurrent_protocol_requests_separate(server, isolated_env):
    token = server.exchange()["ui_token"]
    with FakeUpstream() as first, FakeUpstream() as second:
        upstreams = [first,second]
        lines = [line(server,u.url,token) for u in upstreams]
        assert start(server,[x["line_id"] for x in lines],token).status_code == 200
        requests = []
        for route in range(2):
            for protocol,path in PATHS.items():
                for index in range(3):
                    marker=f"route-{route}-{protocol}-{index}"
                    body=json.dumps({"model":"synthetic", "stream":False,
                        "input" if protocol=="responses" else "messages":[{"role":"user","content":marker}],
                        "max_tokens":32},ensure_ascii=False).encode()
                    requests.append((route,path+"?fixture="+marker,body))
        def send(item):
            route,path,body=item
            with httpx.Client(trust_env=False,timeout=15) as client:
                response=client.post(lines[route]["proxy_url"]+path,content=body,
                    headers={"Content-Type":"application/json","Authorization":f"Bearer synthetic-route-{route}"})
                assert response.status_code == 200
        with ThreadPoolExecutor(max_workers=18) as executor:
            list(executor.map(send,requests))
        for route,upstream in enumerate(upstreams):
            received=[upstream.received.get(timeout=2) for _ in range(9)]
            assert {(r["target"],r["body"]) for r in received} == {(p,b) for n,p,b in requests if n==route}
            assert all(dict((k.lower(),v) for k,v in r["headers"])["authorization"]==f"Bearer synthetic-route-{route}" for r in received)
            assert upstream.received.empty()
        response=server.request("GET","/api/steps?limit=30&max_bytes=65536")
        assert response.status_code in (200,202)
        # The preceding query can publish a derived root and advance the catalog
        # revision beyond the number of captures. Wait for the recorder to drain;
        # the paginated public records below remain the exact-count assertion.
        def recorded_and_drained(result):
            state = result["data"]
            capture = state["health"]["capture"]
            return state["catalog_revision"] >= len(requests) and all(
                capture[field] == 0 for field in ("active", "queue_bytes", "queue_segments"))
        eventually(server, "/api/runtime", recorded_and_drained)
        response=server.request("GET","/api/steps?limit=30&max_bytes=65536")
        rows=[]
        while True:
            assert response.status_code in (200,202)
            page=response.json()
            rows.extend(page["data"]["items"])
            if not page["next"]["page"]:break
            response=server.request("GET",page["next"]["page"])
        assert len(rows) == len({row["step_id"] for row in rows}) == len(requests) == 18
        health=server.request("GET","/api/runtime").json()["data"]["health"]
        assert health["capture"]["failed_count"] == 0 and health["capture"]["dropped_count"] == 0
        assert health["derivation"]["failed_count"] == 0
        assert health["capture"]["oldest_recovery_ms"] is None
        assert health["derivation"]["expired_snapshot_reads"] == 0
        assert health["derivation"]["expired_snapshots_removed"] == 0
        isolated_env.assert_untouched()
