import asyncio
from base64 import b64decode

import httpx2

from buymeapie_api.storage import Credentials
from buymeapie_api.upstream import BuyMeAPie


def test_concurrent_requests_keep_upstream_sessions_separate():
    async def run():
        both_authenticating = asyncio.Event()
        usernames = set()

        async def respond(request):
            auth = request.headers["authorization"].split()[1]
            username = b64decode(auth).decode().split(":", 1)[0]
            if request.url.path == "/bauth":
                assert "cookie" not in request.headers
                usernames.add(username)
                if len(usernames) == 2:
                    both_authenticating.set()
                await both_authenticating.wait()
                return httpx2.Response(
                    200, headers={"set-cookie": f"session={username}; Path=/"}
                )
            assert request.url.path == "/lists"
            assert request.headers["cookie"] == f"session={username}"
            return httpx2.Response(200, json=[{"id": 1, "name": username}])

        upstream = BuyMeAPie(httpx2.MockTransport(respond))
        alice, bob = await asyncio.wait_for(
            asyncio.gather(
                upstream.lists(
                    Credentials("alice", "0159"), verify_login=True
                ),
                upstream.lists(Credentials("bob", "0159"), verify_login=True),
            ),
            timeout=5,
        )
        assert alice[0].name == "alice"
        assert bob[0].name == "bob"

    asyncio.run(run())
