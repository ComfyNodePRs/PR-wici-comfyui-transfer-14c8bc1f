"""Local browser uploads and authenticated receiver access are separate."""
import asyncio
from contextlib import nullcontext
import hmac
import json
import re

from aiohttp import web
from .uploads import CHUNK


def authorize(request, secret):
    value = request.headers.get("Authorization", "")
    if value.isascii() and hmac.compare_digest(value, "Bearer " + secret):
        return
    # Browser code never gets the receiver key. Match the loopback origin of
    # the private tunnel and reject cross-site forms, redirects and DNS aliases.
    if (request.headers.get("Sec-Fetch-Site") != "same-origin" or
            request.headers.get("X-WiCi-Upload") != "1" or
            not re.fullmatch(r"127\.0\.0\.1:\d{1,5}", request.host) or
            request.headers.get("Origin") != "http://" + request.host):
        raise web.HTTPForbidden()


def install_uploads(routes, store, secret, storage=None):
    gate = asyncio.Semaphore(2)

    async def handle(request, begin):
        authorize(request, secret)
        limit = 65536 if begin else CHUNK
        if request.content_length is None or not 0 < request.content_length <= limit or request.headers.get("Content-Encoding"):
            raise web.HTTPBadRequest()
        guard = storage.admit(0 if begin else request.content_length) if storage else nullcontext()
        async with gate, guard:
            try:
                if begin:
                    meta = json.loads(await request.read())
                    result = await asyncio.to_thread(store.begin, meta)
                else:
                    key = request.match_info["key"]
                    offset = request.match_info["offset"]
                    if not re.fullmatch("[0-9]{1,10}", offset):
                        raise web.HTTPBadRequest()
                    result = await asyncio.to_thread(store.append, key, int(offset), await request.read())
            except (FileExistsError, FileNotFoundError):
                raise web.HTTPConflict(text="Check the upload offset again")
            except (ValueError, RecursionError):
                raise web.HTTPBadRequest(text="Check the file type, filename and contents")
            return web.json_response(result, headers={"Cache-Control": "no-store"})

    @routes.post("/wici/transfer/uploads")
    async def start(request):
        return await handle(request, True)

    @routes.put("/wici/transfer/uploads/{key}/{offset}")
    async def append(request):
        return await handle(request, False)
