"""Route an exact set of public GETs to real, short-lived loopback HTTP."""
import asyncio
import sys
from contextlib import asynccontextmanager
from unittest.mock import patch

import aiohttp
from aiohttp import web


@asynccontextmanager
async def local_responses(case, routes):
    original = aiohttp.ClientSession._request
    requested, sessions, connectors, responses, received = [], [], [], [], []
    ready = asyncio.Event()

    async def serve(request):
        index = int(request.match_info["index"])
        received.append(index)
        if len(received) == len(routes):
            ready.set()
        status, body = list(routes.values())[index]
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_get("/{index}", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]

        async def route(client, method, url, **kwargs):
            requested.append((method, str(url)))
            sessions.append(client)
            connectors.append(client.connector)
            case.assertEqual(method, "GET")
            case.assertIn(str(url), routes)
            case.assertIs(kwargs.get("allow_redirects"), False)
            index = list(routes).index(str(url))
            sys.audit("fiyu.mock_http")
            response = await original(client, method, f"http://127.0.0.1:{port}/{index}", **kwargs)
            responses.append(response)
            return response

        with patch.object(aiohttp.ClientSession, "_request", route):
            yield ready
    finally:
        await runner.cleanup()
    # Check again outside background tasks whose error handlers may catch assertions.
    case.assertCountEqual(requested, [("GET", url) for url in routes])
    case.assertCountEqual(received, range(len(routes)))
    case.assertEqual(len(responses), len(routes))
    for resource in [*sessions, *connectors, *responses]:
        case.assertTrue(resource.closed, type(resource).__name__)
