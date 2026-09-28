"""A controlled pending query passes through the real HTTP representation layer."""
import asyncio
from pathlib import Path
import tempfile

import httpx

from ccwa.app.config import load_config
from ccwa.app.resources import Resources
from ccwa.app.services import build_services
from support.environment import free_port


def test_pending_query_uses_202_in_json_markdown_and_html(isolated_env):
    async def run():
        config = load_config(isolated_env.env, user_home=Path(isolated_env.env["HOME"]),
            temp_home=Path(tempfile.gettempdir()), test_mode=True, test_root=str(isolated_env.root), port=free_port())
        services = build_services(config, Resources("dev", "test", "test"))
        try:
            ready = await services.start()
            # Hold the domain result at a known job state; exercise actual routing,
            # representation negotiation, response status and usage middleware.
            async def pending(*args, **kwargs):
                return {"coverage": {"selected": None, "scanned": 0, "parsed": 0, "partial": 0,
                    "unavailable": 0, "pending": 1, "complete": False, "reasons": ["scan_pending"]},
                    "snapshot_id": "qs_fixture", "as_of": "2026-09-28T00:00:00Z", "truncated": False,
                    "data": {"job": {"job_id": "job_fixture", "state": "running", "phase": "scan"}},
                    "next": {"page": "/api/search?cursor=fixture", "parts": []}}
            services.registry.execute_call = pending
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{ready['port']}", trust_env=False) as client:
                for format_name in ("json", "markdown", "html"):
                    response = await client.get("/api/search", params={"q": "fixture", "format": format_name})
                    assert response.status_code == 202, (format_name, response.status_code, response.text[:200])
        finally:
            await services.close()
    asyncio.run(run())
