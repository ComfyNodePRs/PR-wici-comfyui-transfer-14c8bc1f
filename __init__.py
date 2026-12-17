"""WiCi Transfer node and a receiver-initiated delivery queue."""
import asyncio
import contextlib
import hmac
import logging
import os
import re
from pathlib import Path

from aiohttp import web
import folder_paths
from nodes import LoadImage, SaveImage
from server import PromptServer
from .outbox import Outbox
from .thumbnail import thumbnail
from .uploads import image_path, stored_images, Uploads
from .upload_api import authorize as authorize_browser, install_uploads

WEB_DIRECTORY = "./web"


class WiCiLoadImage(LoadImage):
    CATEGORY = "WiCi"
    DESCRIPTION = "Choose an image on this PC. Reusing an upload requires both the same filename and the same bytes."
    SEARCH_ALIASES = ["WiCi", "load image", "upload"]

    @classmethod
    def INPUT_TYPES(cls):
        items = sorted(stored_images(folder_paths.get_input_directory()))
        return {"required": {"image": (items or [""],)}}

    @classmethod
    def VALIDATE_INPUTS(cls, image):
        try:
            image_path(folder_paths.get_input_directory(), image)
        except ValueError as error:
            return str(error)
        return True

    @classmethod
    def IS_CHANGED(cls, image):
        # The label includes the full filename and content identity.
        return image

    def load_image(self, image):
        return super().load_image(image_path(folder_paths.get_input_directory(), image))


class WiCiSaveImage(SaveImage):
    CATEGORY = "WiCi"
    DESCRIPTION = "Save an original image and queue it for the paired Windows receiver."


NODE_CLASS_MAPPINGS = {"WiCiSaveImage": WiCiSaveImage, "WiCiLoadImage": WiCiLoadImage}
NODE_DISPLAY_NAME_MAPPINGS = {"WiCiSaveImage": "WiCi Save to Windows", "WiCiLoadImage": "WiCi Load Image"}


def install(server, state):
    secret = (state / "receiver.key").read_text(encoding="ascii").strip()
    if len(secret) != 64:
        raise ValueError("Invalid WiCi receiver key")
    queue = Outbox(folder_paths.get_output_directory(), state / "outbox.sqlite3")
    all_outputs = os.getenv("WICI_TRANSFER_ALL") == "1"
    install_uploads(server.routes, Uploads(folder_paths.get_input_directory(), state), secret)

    if os.getenv("WICI_LOCAL_WORKFLOWS") == "1":
        # --disable-api-nodes restricts browser requests to the editor origin.
        # Opt in only on this paired editor's HTML, never on file previews.
        async def editor_policy(request, response):
            if (request.host != "127.0.0.1:8189" or request.path != "/" or
                    response.content_type != "text/html"):
                return
            header = "Content-Security-Policy"
            default = "connect-src 'self' data:;"
            policy = response.headers.get(header, "")
            if default in policy:
                response.headers[header] = policy.replace(
                    default, "connect-src 'self' data: http://127.0.0.1:18189/workflows;", 1)
        server.app.on_response_prepare.append(editor_policy)

    # Prove pairing to the Windows library without sending it a receiver key.
    # Only the public challenge crosses this boundary, never the local graph.
    @server.routes.post("/wici/transfer/workflow-proof")
    async def workflow_proof(request):
        if os.getenv("WICI_LOCAL_WORKFLOWS") != "1":
            raise web.HTTPForbidden()
        authorize_browser(request, secret)
        if request.content_length != 129 or request.headers.get("Content-Encoding"):
            raise web.HTTPBadRequest()
        challenge = await request.read()
        if not re.fullmatch(b"[a-f0-9]{64}:[a-f0-9]{64}", challenge):
            raise web.HTTPBadRequest()
        nonce, signature = challenge.split(b":")
        expected = hmac.new(secret.encode(), b"wici-local:" + nonce, "sha256").hexdigest()
        if not hmac.compare_digest(signature, expected.encode()):
            raise web.HTTPForbidden()
        proof = hmac.new(secret.encode(), b"wici-workflows:" + nonce, "sha256").hexdigest()
        return web.json_response({"proof": proof}, headers={"Cache-Control": "no-store"})

    async def monitor():
        while True:
            try:
                histories = server.prompt_queue.get_history()
                await asyncio.to_thread(queue.collect, histories, all_outputs)
            except Exception:
                logging.exception("WiCi output collector failed")
            await asyncio.sleep(2)

    async def lifecycle(app):
        task = asyncio.create_task(monitor())
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    server.app.cleanup_ctx.append(lifecycle)

    preview_gate = asyncio.Semaphore(1)

    @server.routes.get("/wici/transfer/thumbnail/{job}")
    async def result_thumbnail(request):
        job = request.match_info["job"]
        if not re.fullmatch("[a-f0-9-]{36}", job):
            raise web.HTTPBadRequest()
        def images(record):
            return record["outputs"] if record["status"]["completed"] else {}
        outputs = server.prompt_queue.get_history(prompt_id=job, map_function=images).get(job)
        if not outputs:
            raise web.HTTPNotFound()
        async with preview_gate:
            data = await asyncio.to_thread(thumbnail, outputs, queue.source)
        if data is None:
            raise web.HTTPNoContent()
        return web.Response(body=data, content_type="image/webp", headers={"Cache-Control": "no-store"})

    # Public, operator-assigned routing marker. The pinned SSH tunnel authenticates
    # the peer. This value never authorizes a download or exposes a pairing secret.
    marker = os.getenv("WICI_TRANSFER_INSTANCE", "")
    if re.fullmatch("[a-f0-9]{32}", marker):
        @server.routes.get("/wici/transfer/instance")
        async def instance(request):
            return web.json_response({"instance": marker}, headers={"Cache-Control": "no-store"})

    def authorize(request):
        value = request.headers.get("Authorization", "")
        if not value.isascii() or not hmac.compare_digest(value, "Bearer " + secret):
            raise web.HTTPUnauthorized()

    @server.routes.get("/wici/transfer/pending")
    async def pending(request):
        authorize(request)
        cursor = request.query.get("after", "0")
        if not cursor.isascii() or not cursor.isdigit() or len(cursor) > 16:
            raise web.HTTPBadRequest()
        return web.json_response(await asyncio.to_thread(queue.pending, int(cursor)),
                                 headers={"Cache-Control": "no-store"})

    @server.routes.get("/wici/transfer/file/{key}")
    async def download(request):
        authorize(request)
        source = await asyncio.to_thread(queue.file, request.match_info["key"])
        if not source:
            raise web.HTTPNotFound()
        return web.FileResponse(source, headers={"Cache-Control": "no-store"})

    @server.routes.post("/wici/transfer/ack/{key}/{sha}")
    async def ack(request):
        authorize(request)
        ok = await asyncio.to_thread(queue.acknowledge, request.match_info["key"], request.match_info["sha"])
        return web.Response(status=204 if ok else 409)


if os.getenv("WICI_TRANSFER_STATE"):
    install(PromptServer.instance, Path(os.environ["WICI_TRANSFER_STATE"]))
else:
    logging.warning("WiCi Transfer has no receiver configured. Images stay on this server.")
