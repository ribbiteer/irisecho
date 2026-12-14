# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local HTTP API and web UI.

Security model (local mode):

* binds to 127.0.0.1 only;
* rejects requests whose Host header is not this machine (blocks DNS rebinding);
* the event socket also refuses a handshake whose Origin is not this server's own address;
* the page is served with a random per-run token in an HttpOnly, SameSite=Strict
  cookie, which every API call must carry;
* state-changing calls must also send the `X-IrisEcho` header, which a page on
  another origin cannot add without a CORS preflight this server never grants.

Phone and LAN access (lan.py) is a second, opt-in listener served by the same
app. Requests on it are marked in the ASGI scope; they need a paired device's
cookie instead, and may only make the calls on lan.DEVICE_ALLOWED.
"""

from __future__ import annotations

import asyncio
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import segno
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from irisecho_core import (
    __version__,
    credentials,
    guide,
    hardware,
    lan,
    loras,
    mesh3d,
    metadata,
    paths,
    presets,
    settings,
)
from irisecho_core.app import (
    App,
    Busy,
    FileInUse,
    JobConflict,
    NoSuchJob,
    NotReady,
    UnknownModel,
)
from irisecho_core.controls import ControlError

WEB = Path(__file__).parent / "web"
COOKIE = "irisecho_session"
MAX_UPLOAD = 64 << 20
MULTIPART_SLACK = 1 << 16  # what a form's boundaries and headers may add to the file
MAX_LIST = 500  # most jobs one /api/jobs call returns
# What the standard library may not know (Windows answers from the registry).
MEDIA_TYPES = {".glb": "model/gltf-binary", ".flac": "audio/flac"}
EXPORT_TYPES = {
    "glb": "model/gltf-binary",
    "stl": "model/stl",
    "3mf": "model/3mf",
    "ply": "application/octet-stream",
    "zip": "application/zip",
}


PNG_MAGIC = bytes.fromhex("89504e470d0a1a0a")
JPEG_MAGIC = bytes.fromhex("ffd8ff")


def sniff_upload(head: bytes) -> tuple[str, str] | None:
    """(media type, extension) from the first bytes of an upload; None for a kind we do not take."""
    riff = head[:4] == b"RIFF"
    if head[:8] == PNG_MAGIC:
        return "image/png", ".png"
    if head[:3] == JPEG_MAGIC:
        return "image/jpeg", ".jpg"
    if riff and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if riff and head[8:12] == b"WAVE":
        return "audio/wav", ".wav"
    if head[4:8] == b"ftyp":
        return "video/mp4", ".mp4"
    if head[:4] == b"fLaC":
        return "audio/flac", ".flac"
    if head[:4] == b"OggS":
        return "audio/ogg", ".ogg"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "audio/mpeg", ".mp3"
    return None


def error_response(message: str, code: int, /, **extra) -> JSONResponse:
    """The one shape every API error has: {"error": text, ...extras}.

    `detail` repeats `error` so scripts written against 0.2.2, which read either, keep
    working; it will go in a later release."""
    return JSONResponse({"error": message, "detail": message, **extra}, status_code=code)


async def read_body(request: Request) -> dict:
    """The request's JSON object; anything else is a 400 that says so."""
    try:
        body = await request.json()
    except ValueError:  # bad JSON, an empty body, or bytes that are not UTF-8
        raise HTTPException(400, "The request body must be JSON.") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body must be a JSON object.")
    return body


class Guard(BaseHTTPMiddleware):
    def __init__(self, app, token: str, devices: lan.Devices):
        super().__init__(app)
        self.token = token
        self.devices = devices

    @staticmethod
    def forbidden_host(path: str) -> Response:
        if path.startswith("/api/"):
            return error_response("Forbidden host", 403)
        return Response("Forbidden host", status_code=403)

    async def dispatch(self, request: Request, call_next):
        on_lan = bool(request.scope.get("irisecho_lan"))
        host_header = request.headers.get("host") or ""
        path = request.url.path
        request.state.device = None
        if on_lan:
            if not lan.host_ok(host_header):
                return self.forbidden_host(path)
            request.state.device = self.devices.find(request.cookies.get(lan.DEVICE_COOKIE))
        else:
            if not lan.loopback_host(host_header):
                return self.forbidden_host(path)
        if path.startswith("/api/"):
            if on_lan:
                if request.state.device is None:
                    return error_response("This device is not paired.", 401, pair=True)
                if not lan.device_may(request.method, path):
                    return error_response(
                        "That can only be done on the computer running IrisEcho.", 403
                    )
            elif request.cookies.get(COOKIE) != self.token:
                return error_response("Reload the page to reconnect.", 401)
            if request.method not in ("GET", "HEAD") and request.headers.get("x-irisecho") != "1":
                return error_response("missing request header", 403)
        return await call_next(request)


def qr_svg(text: str) -> str:
    """A QR code as inline SVG that scales to whatever box it is put in.

    segno's inline SVG has a fixed width and height and no viewBox, so a page that
    resizes it crops the code instead of shrinking it. Four modules of quiet zone
    are what scanners expect.
    """
    svg = segno.make(text, error="m").svg_inline(scale=1, border=4, dark="#0E0B16", light="#ffffff")
    size = re.search(r'width="(\d+)" height="(\d+)"', svg)
    assert size
    return svg.replace(
        size.group(0),
        f'viewBox="0 0 {size.group(1)} {size.group(2)}" shape-rendering="crispEdges"',
        1,
    )


def pair_page(message: str = "", code: str = "") -> HTMLResponse:
    note = f'<p class="err">{message}</p>' if message else ""
    code = html.escape(code[:24], quote=True)
    intro = (
        "Tap Pair to connect this device to IrisEcho."
        if code
        else "On the computer running IrisEcho, open Settings, then Phone and network access, "
        "and choose Pair a phone. Type the code shown there."
    )
    return HTMLResponse(
        "<!doctype html><html lang=en><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width,initial-scale=1'>"
        "<link rel=apple-touch-icon href=/apple-touch-icon.png sizes=180x180>"
        "<title>Pair with IrisEcho</title><style>"
        "body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0E0B16;"
        "color:#F3F0FA;font:16px/1.5 system-ui,sans-serif}main{width:min(92vw,380px)}"
        "h1{font-size:26px;margin:0 0 6px}p{color:#F3F0FAB3;margin:0 0 18px}"
        "input,button{width:100%;box-sizing:border-box;font:inherit;padding:14px;border-radius:12px;"
        "border:1px solid #ffffff2e}input{background:#141020;color:inherit;letter-spacing:.25em;"
        "text-transform:uppercase;text-align:center;font-size:22px}"
        "button{margin-top:12px;background:#6B5BD6;color:#fff;border:0;font-weight:600}"
        ".err{color:#F7A1A9}small{display:block;margin-top:18px;color:#F3F0FA77}"
        "</style><main><h1>Pair this device</h1>"
        f"<p>{intro}</p>"
        f"{note}<form method=post action=/pair>"
        f"<input name=code value='{code}' autocomplete=off autocapitalize=characters "
        "maxlength=12 placeholder='CODE' aria-label='Pairing code' autofocus>"
        "<button>Pair</button></form>"
        "<small>This connection is not encrypted. Use it only on a network you trust.</small>"
        "</main></html>",
        headers={"Cache-Control": "no-store"},
        status_code=401 if message else 200,
    )


FILE_MANAGER = [
    "--session",
    "--dest",
    "org.freedesktop.FileManager1",
    "--object-path",
    "/org/freedesktop/FileManager1",
    "--method",
    "org.freedesktop.FileManager1.ShowItems",
]


def show_in_file_manager(path: Path) -> None:
    """Open the file's folder with the file selected (Linux).

    The file manager's D-Bus ShowItems call (Dolphin, Nautilus, Nemo and others
    answer it); without gdbus or a file manager that answers, the folder alone.
    """
    gdbus = shutil.which("gdbus")
    if gdbus:
        # as_uri() percent-encodes quotes, so the GVariant text below stays well formed.
        args = [gdbus, "call", *FILE_MANAGER, f"['{path.as_uri()}']", ""]
        try:
            shown = subprocess.run(
                args, stdin=subprocess.DEVNULL, capture_output=True, timeout=10
            ).returncode
        except (OSError, subprocess.TimeoutExpired):
            shown = 1
        if shown == 0:
            return
    subprocess.Popen(["xdg-open", str(path.parent)], stdin=subprocess.DEVNULL)


def create_app(app: App | None = None, token: str | None = None) -> FastAPI:
    core = app or App()
    session = token or secrets.token_urlsafe(32)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await core.start()
        if core.settings.lan_enabled:
            await listener.start()
        yield
        await listener.stop()
        await core.stop()

    api = FastAPI(
        title="IrisEcho", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None
    )
    devices = lan.Devices()
    codes = lan.PairingCodes()
    listener = lan.LanListener(api)
    device_sockets: dict[str, set[WebSocket]] = {}
    api.add_middleware(Guard, token=session, devices=devices)
    api.state.core = core
    api.state.token = session
    api.state.devices = devices
    api.state.listener = listener
    api.state.pairing = codes

    @api.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, e: StarletteHTTPException):
        return error_response(str(e.detail), e.status_code)

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, e: RequestValidationError):
        first = e.errors()[0] if e.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ())[1:])
        return error_response(f"{where}: {first.get('msg', 'invalid value')}".strip(": "), 422)

    @api.exception_handler(NotReady)
    async def not_ready(_: Request, e: NotReady):
        return error_response(str(e), 409, needs=e.needs)

    @api.exception_handler(ControlError)
    async def bad_value(_: Request, e: ControlError):
        return error_response(str(e), 400)

    @api.exception_handler(UnknownModel)
    async def unknown_model(_: Request, e: UnknownModel):
        return error_response(str(e), 404)

    @api.exception_handler(NoSuchJob)
    async def no_such_job(_: Request, e: NoSuchJob):
        return error_response(str(e), 404)

    @api.exception_handler(JobConflict)
    async def job_conflict(_: Request, e: JobConflict):
        return error_response(str(e), 409, status=e.status)

    @api.exception_handler(FileInUse)
    async def file_in_use(_: Request, e: FileInUse):
        return error_response(str(e), 409)

    @api.exception_handler(Exception)
    async def unexpected(_: Request, e: Exception):
        return error_response("IrisEcho hit a problem it did not expect; see the logs.", 500)

    # --- overview ----------------------------------------------------------

    def remote(request: Request) -> bool:
        return request.state.device is not None

    def public_settings(request: Request) -> dict:
        data = core.settings.public()
        if remote(request):  # a phone has no use for the computer's folder names
            for key in ("models_dir", "outputs_dir", "models_path", "outputs_path"):
                data[key] = ""
            data["linked_model_dirs"] = []
        return data

    def public_system(request: Request) -> dict:
        data = core.system()
        if remote(request):
            data["data_dir"] = ""
        return data

    def public_guide(request: Request) -> dict:
        if remote(request):  # the command line is for the computer itself
            return {"cli": "", "path": ""}
        return {"cli": guide.cli_command(), "path": str(paths.data_dir() / guide.NAME)}

    @api.get("/api/bootstrap")
    async def bootstrap(request: Request):
        await core.refresh_hardware()
        await asyncio.to_thread(hardware.vram_usage)  # read it off the event loop
        return {
            "version": __version__,
            "remote": remote(request),
            "system": public_system(request),
            "settings": public_settings(request),
            "engines": core.engines_public(),
            "models": core.models(),
            "jobs": core.db.list(limit=80),
            "downloads": core.downloads.snapshot(),
            "scan": {"state": "scanning" if core.scanning else "idle"},
            "guide": public_guide(request),
            "credentials": {
                "huggingface": bool(credentials.get()),
                # where that token comes from: "environment", "saved" or null
                "huggingface_source": credentials.source(),
                "keychain": credentials.available(),
            },
        }

    @api.get("/api/system")
    async def system(request: Request):
        await core.refresh_hardware()
        await asyncio.to_thread(hardware.vram_usage)  # read it off the event loop
        return public_system(request)

    @api.post("/api/system/unload")
    async def unload(request: Request):
        try:
            await core.unload()
        except Busy as e:
            raise HTTPException(409, str(e)) from None
        await asyncio.to_thread(hardware.vram_usage, 0)  # the earlier reading is stale
        return public_system(request)

    def model_id_of(body: dict) -> str:
        model_id = body.get("model")
        if not isinstance(model_id, str) or not model_id:
            raise HTTPException(
                400, 'model is required: the id of a model, as in {"model": "id", "params": {}}.'
            )
        return model_id

    # --- models ------------------------------------------------------------

    @api.get("/api/models")
    async def models():
        return core.models()

    @api.get("/api/presets")
    async def get_presets():
        return presets.load()

    @api.put("/api/presets")
    async def put_preset(request: Request):
        body = await read_body(request)
        model = core.model(model_id_of(body))
        return presets.put(model, body.get("name", ""), body.get("values") or {})

    @api.delete("/api/presets")
    async def delete_preset(model: str, name: str):
        return presets.delete(model, name)

    @api.get("/api/loras")
    async def lora_files(family: str = ""):
        found = await asyncio.to_thread(loras.scan, core.store.category_dirs("loras"))
        if family:
            found = [e for e in found if e["family"] in (family, "unknown")]
        return found

    @api.post("/api/models/{model_id}/prepare")
    async def prepare(model_id: str):
        return core.prepare(model_id)

    @api.delete("/api/models/{model_id}/files")
    async def remove_model(model_id: str):
        try:
            return {"freed": await core.remove_model(model_id)}
        except KeyError as e:
            raise HTTPException(404, str(e)) from None
        except FileInUse as e:
            raise HTTPException(409, str(e)) from None

    @api.post("/api/models/{model_id}/verify")
    async def verify_model(model_id: str):
        try:
            return await core.verify_model(model_id)
        except KeyError as e:
            raise HTTPException(404, str(e)) from None

    @api.post("/api/licenses/{license_id}/accept")
    async def accept(license_id: str):
        try:
            core.accept_license(license_id)
        except KeyError:
            raise HTTPException(404, "unknown license") from None
        return {"ok": True}

    @api.post("/api/downloads/{file_id:path}/cancel")
    async def cancel_download(file_id: str):
        return {"ok": core.downloads.cancel(file_id)}

    # --- engines -----------------------------------------------------------

    @api.get("/api/engines")
    async def engines():
        return core.engines_public()

    @api.post("/api/engines/{engine_id}/install")
    async def install(engine_id: str):
        if engine_id not in core.engines:
            raise HTTPException(404, "unknown engine")
        core.install_engine(engine_id)
        return {"ok": True}

    @api.get("/api/engines/{engine_id}/log")
    async def engine_log(engine_id: str):
        return {"lines": list(core.install_logs.get(engine_id, []))}

    # --- jobs --------------------------------------------------------------

    @api.get("/api/jobs")
    async def jobs(
        kind: str | None = None,
        favorite: bool | None = None,
        limit: int = 100,
        before: float | None = None,
        after: float | None = None,
        model: str | None = None,
        q: str | None = None,
    ):
        if not 1 <= limit <= MAX_LIST:
            raise HTTPException(400, f"limit must be between 1 and {MAX_LIST}.")
        return core.db.list(
            kind=kind,
            favorite=favorite,
            limit=limit,
            before=before,
            after=after,
            model=model,
            q=q,
        )

    @api.get("/api/jobs/count")
    async def jobs_count(
        kind: str | None = None,
        status: str | None = None,
        favorite: bool | None = None,
        before: float | None = None,
        after: float | None = None,
        model: str | None = None,
        q: str | None = None,
    ):
        """How many jobs a /api/jobs search would find in all, for paging."""
        return {
            "total": core.db.count(
                kind=kind,
                status=status,
                favorite=favorite,
                before=before,
                after=after,
                model=model,
                q=q,
            )
        }

    @api.post("/api/jobs")
    async def submit(request: Request):
        body = await read_body(request)
        params = body.get("params")
        return core.submit(model_id_of(body), {} if params is None else params)

    @api.get("/api/jobs/{job_id}")
    async def job(job_id: str):
        found = core.db.get(job_id)
        if not found:
            raise HTTPException(404, "no such job")
        return found

    @api.post("/api/jobs/{job_id}/cancel")
    async def cancel(job_id: str):
        await core.cancel(job_id)
        return {"ok": True}

    @api.post("/api/jobs/{job_id}/favorite")
    async def favorite(job_id: str, request: Request):
        body = await read_body(request)
        core.favorite(job_id, bool(body.get("favorite")))
        return {"ok": True}

    @api.delete("/api/jobs/{job_id}")
    async def delete(job_id: str):
        core.delete_job(job_id)
        return {"ok": True}

    def output_path(job_id: str, n: int) -> Path:
        found = core.db.get(job_id)
        if not found or n >= len(found["outputs"]):
            raise HTTPException(404, "no such output")
        path = Path(found["outputs"][n]["path"])
        if not path.is_file():
            raise HTTPException(410, "the file has been moved or deleted")
        return path

    @api.get("/api/jobs/{job_id}/outputs/{n}")
    def output(job_id: str, n: int, download: bool = False):
        path = output_path(job_id, n)
        return FileResponse(
            path,
            filename=path.name if download else None,
            media_type=MEDIA_TYPES.get(path.suffix.lower()),
            headers={"Cache-Control": "private, max-age=31536000, immutable"},
        )

    @api.get("/api/jobs/{job_id}/outputs/{n}/export")
    async def output_export(job_id: str, n: int, format: str = "glb", height_mm: float = 0):
        """A 3D model in another format; printing formats are scaled to height_mm."""
        path = output_path(job_id, n)
        if path.suffix.lower() != ".glb":
            raise HTTPException(400, "only 3D models can be exported")
        if height_mm and not 1 <= height_mm <= 2000:
            raise HTTPException(400, "height_mm must be between 1 and 2000")
        try:
            data, ext = await asyncio.to_thread(mesh3d.export, path, format, height_mm or None)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        name = f"{path.stem}.{ext}"
        return Response(
            data,
            media_type=EXPORT_TYPES.get(ext, "application/octet-stream"),
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @api.get("/api/jobs/{job_id}/outputs/{n}/preview")
    def output_preview(job_id: str, n: int):
        """The still picture shown for a 3D model in the library."""
        found = core.db.get(job_id)
        if not found or n >= len(found["outputs"]) or not found["outputs"][n].get("preview"):
            raise HTTPException(404, "no preview")
        path = Path(found["outputs"][n]["preview"])
        if not path.is_file():
            raise HTTPException(410, "the file has been moved or deleted")
        return FileResponse(path, headers={"Cache-Control": "private, max-age=31536000, immutable"})

    @api.post("/api/jobs/{job_id}/outputs/{n}/reveal")
    def reveal(job_id: str, n: int):
        reveal_file(output_path(job_id, n))
        return {"ok": True}

    def reveal_file(path: Path) -> None:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", str(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)])
        else:
            show_in_file_manager(path)

    @api.post("/api/open/guide")
    def open_guide():
        """Show the guide for scripts and coding agents in the file manager."""
        reveal_file(guide.write())
        return {"ok": True}

    @api.post("/api/open/{target}")
    async def open_folder(target: str):
        folders = {
            "outputs": core.settings.outputs_path,
            "models": core.settings.models_path,
            "data": paths.data_dir(),
            "logs": paths.sub("logs"),
        }
        folder = folders.get(target)
        if folder is None:
            raise HTTPException(404, "unknown folder")
        if sys.platform == "win32":
            os.startfile(folder)  # noqa: S606 - opens a folder IrisEcho owns
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)], stdin=subprocess.DEVNULL)
        return {"ok": True}

    # --- uploads (reference images, voice samples) -------------------------

    class TooLarge(Exception):
        pass

    @api.post("/api/uploads")
    async def upload(request: Request):
        too_big = HTTPException(413, f"That file is larger than {MAX_UPLOAD >> 20} MB.")
        # Refused on the size it announces, before a byte of it is read ...
        try:
            announced = int(request.headers.get("content-length") or 0)
        except ValueError:
            raise HTTPException(400, "The request is malformed.") from None
        if announced > MAX_UPLOAD + MULTIPART_SLACK:
            raise too_big
        seen = 0

        async def receive():
            # ... and, for a body that does not announce its size, as it arrives.
            nonlocal seen
            message = await request.receive()
            seen += len(message.get("body", b""))
            if seen > MAX_UPLOAD + MULTIPART_SLACK:
                raise TooLarge
            return message

        try:
            form = await Request(request.scope, receive).form()
        except TooLarge:
            raise too_big from None
        except Exception:
            raise HTTPException(400, "Send the file as a form with a field named file.") from None
        try:
            file = form.get("file")
            if not hasattr(file, "read"):
                raise HTTPException(400, "Send the file as a form with a field named file.")
            data = await file.read(MAX_UPLOAD + 1)
        finally:
            await form.close()
        if len(data) > MAX_UPLOAD:
            raise too_big
        # The kind of file comes from its first bytes, not from what the client calls it.
        kind = sniff_upload(data[:32])
        if not kind:
            raise HTTPException(
                415, "Use a PNG, JPEG or WebP image, an MP4 clip, or a WAV, MP3, FLAC or OGG sound."
            )
        mime, ext = kind
        name = f"{uuid.uuid4().hex}{ext}"
        (paths.sub("uploads") / name).write_bytes(data)
        await asyncio.to_thread(core.prune_uploads)
        return {"id": name, "type": mime, "size": len(data)}

    def upload_file(name: str) -> Path:
        try:
            path = paths.upload(name)
        except ValueError:
            raise HTTPException(404, "no such upload") from None
        if not path.is_file():
            raise HTTPException(404, "no such upload")
        return path

    @api.get("/api/uploads/{name}")
    def get_upload(name: str):
        return FileResponse(upload_file(name))

    @api.get("/api/uploads/{name}/settings")
    def upload_settings(name: str):
        """The settings written into an uploaded picture (IrisEcho's own or A1111's)."""
        found = metadata.read(upload_file(name))
        if not found:
            raise HTTPException(404, "This picture has no settings in it.")
        if found.get("model") and found["model"] not in core.registry.models:
            found["model"] = None
        return found

    # --- settings ----------------------------------------------------------

    @api.get("/api/settings")
    async def get_settings(request: Request):
        return public_settings(request)

    @api.patch("/api/settings")
    async def patch_settings(request: Request):
        body = await read_body(request)
        allowed = {"outputs_dir", "models_dir", "strip_metadata", "advanced"}
        changes = {k: v for k, v in body.items() if k in allowed}
        if "advanced" in changes:
            changes["advanced"] = changes["advanced"] is True
        # Everything is checked before anything is changed.
        for key in ("outputs_dir", "models_dir"):
            if changes.get(key):
                try:
                    settings.check_folder(changes[key])
                except ValueError as e:
                    raise HTTPException(400, str(e)) from e
        if changes.get("models_dir"):
            try:
                settings.check_models_and_links(
                    Path(changes["models_dir"]), core.settings.linked_model_dirs
                )
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
        if "gpu" in body and body["gpu"] != core.settings.gpu:
            try:
                await core.set_gpu(str(body["gpu"] or ""))
            except Busy as e:
                raise HTTPException(409, str(e)) from None
            except ValueError as e:
                raise HTTPException(400, str(e)) from None
        settings.update(core.settings, changes)
        if "models_dir" in changes:
            await core.downloads.move_to(core.settings.models_path)
            core.bus.publish("models", {})
        return core.settings.public()

    @api.post("/api/settings/linked-dirs")
    async def linked_dirs(request: Request):
        body = await read_body(request)
        dirs = [str(d) for d in body.get("dirs") or []]
        missing = [d for d in dirs if not Path(d).is_dir()]
        if missing:
            raise HTTPException(400, f"Folder not found: {missing[0]}")
        try:
            core.set_linked_dirs(dirs)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        return core.settings.public()

    @api.post("/api/settings/rescan")
    async def rescan():
        core.scan_links()
        return {"ok": True}

    @api.put("/api/credentials/huggingface")
    async def set_hf_token(request: Request):
        body = await read_body(request)
        token = (body.get("token") or "").strip()
        if not token.startswith("hf_"):
            raise HTTPException(400, "Hugging Face tokens start with hf_.")
        # No keychain: 501 (this computer cannot do it). Offline or Hugging Face down: 503 / 502.
        if not credentials.available():
            raise HTTPException(
                501,
                "This computer has no secure storage to keep the token in. "
                "Set the HF_TOKEN environment variable instead.",
            )
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get(
                    "https://huggingface.co/api/whoami-v2",
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError:
            raise HTTPException(
                503,
                "Could not reach Hugging Face to check the token. Check the internet connection.",
            ) from None
        if r.status_code in (401, 403):
            raise HTTPException(400, "Hugging Face did not accept that token.")
        if r.status_code != 200:
            raise HTTPException(
                502, "Hugging Face could not check the token just now. Try again later."
            )
        try:
            credentials.store(credentials.HF, token)
        except credentials.NoKeychain as e:
            raise HTTPException(501, str(e)) from None
        return {"ok": True, "account": r.json().get("name")}

    @api.delete("/api/credentials/huggingface")
    async def delete_hf_token():
        credentials.delete(credentials.HF)
        return {"ok": True}

    # --- phone and LAN access ----------------------------------------------

    def lan_status() -> dict:
        addrs = lan.lan_addresses()
        return {
            "enabled": core.settings.lan_enabled,
            "active": listener.active,
            "port": listener.port,
            "error": listener.error,
            "addresses": addrs,
            "urls": [f"http://{a}:{listener.port}/" for a in addrs] if listener.active else [],
            "devices": devices.public(),
        }

    @api.get("/api/lan")
    async def lan_get():
        return lan_status()

    @api.post("/api/lan")
    async def lan_set(request: Request):
        body = await read_body(request)
        enabled = bool(body.get("enabled"))
        settings.update(core.settings, {"lan_enabled": enabled})
        if enabled:
            await listener.start()
        else:
            await listener.stop()
        return lan_status()

    @api.post("/api/lan/pair-code")
    async def lan_pair_code():
        if not listener.active:
            raise HTTPException(409, "Turn on network access first.")
        addrs = lan.lan_addresses()
        if not addrs:
            raise HTTPException(409, "This computer is not on a network.")
        code, ttl = codes.create()
        urls = [f"http://{a}:{listener.port}/pair?code={code}" for a in addrs]
        return {
            "code": code,
            "expires_in": ttl,
            "url": urls[0],
            "address": f"http://{addrs[0]}:{listener.port}/pair",
            "qr": qr_svg(urls[0]),
        }

    @api.delete("/api/lan/devices/{device_id}")
    async def lan_revoke(device_id: str):
        ok = devices.revoke(device_id)
        for ws in list(device_sockets.pop(device_id, set())):
            try:
                await ws.close(code=4401)
            except RuntimeError:
                pass
        return {"ok": ok}

    def client_of(request: Request) -> str:
        return request.client.host if request.client else ""

    async def redeem(request: Request, code: str) -> Response:
        if not request.scope.get("irisecho_lan"):
            raise HTTPException(404, "not found")
        who = client_of(request)
        if codes.locked(who):
            return pair_page("Too many wrong codes. Wait a minute and try again.")
        if not codes.redeem(code, who):
            return pair_page("That code was not right, or it has expired.")
        device, token = devices.add(lan.device_name(request.headers.get("user-agent", "")))
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            lan.DEVICE_COOKIE,
            token,
            httponly=True,
            samesite="strict",
            max_age=60 * 60 * 24 * 365 * 5,
            path="/",
        )
        return resp

    @api.get("/pair")
    async def pair_get(request: Request, code: str = ""):
        """The page to pair on. A code in the link only fills the box: a link previewer that
        fetches the page cannot use it up, so pairing takes a tap on the button (POST)."""
        if not request.scope.get("irisecho_lan"):
            raise HTTPException(404, "not found")
        if request.state.device and not code:
            return RedirectResponse("/", status_code=303)
        return pair_page(code=code)

    @api.post("/pair")
    async def pair_post(request: Request):
        form = await request.form()
        return await redeem(request, str(form.get("code") or ""))

    # --- live events -------------------------------------------------------

    @api.websocket("/api/events")
    async def events(ws: WebSocket):
        device = None
        host_header = ws.headers.get("host") or ""
        # Cookies ignore ports, so a page from another local server would carry ours.
        # A browser always names its page's origin on a socket; it must be this address.
        if not lan.origin_ok(ws.headers.get("origin"), host_header):
            await ws.close(code=4403)
            return
        if ws.scope.get("irisecho_lan"):
            device = devices.find(ws.cookies.get(lan.DEVICE_COOKIE))
            if device is None or not lan.host_ok(host_header):
                await ws.close(code=4401)
                return
        elif ws.cookies.get(COOKIE) != session or not lan.loopback_host(host_header):
            await ws.close(code=4401)
            return
        await ws.accept()
        if device:
            device_sockets.setdefault(device.id, set()).add(ws)
        q = core.bus.subscribe()
        try:
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20)
                    await ws.send_text(json.dumps(event))
                except TimeoutError:
                    await ws.send_text('{"type":"ping"}')
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            core.bus.unsubscribe(q)
            if device:
                device_sockets.get(device.id, set()).discard(ws)

    # --- the web UI --------------------------------------------------------

    def index(request: Request) -> Response:
        if request.scope.get("irisecho_lan") and request.state.device is None:
            return RedirectResponse("/pair", status_code=303)
        page = WEB / "index.html"
        if page.is_file():
            html = page.read_text(encoding="utf-8")
        else:
            html = (
                "<!doctype html><meta charset=utf-8><title>IrisEcho</title>"
                "<body style='font-family:sans-serif;background:#0E0B16;"
                "color:#F3F0FA;padding:3rem'>"
                "<h1>IrisEcho is running</h1><p>The interface has not been built. "
                "Run <code>npm run build</code> in <code>ui/</code>.</p>"
            )
        resp = HTMLResponse(html, headers={"Cache-Control": "no-store"})
        if not request.scope.get("irisecho_lan"):
            resp.set_cookie(COOKIE, session, httponly=True, samesite="strict", path="/")
        return resp

    @api.get("/agents.md")
    def agents_guide(request: Request):
        if request.scope.get("irisecho_lan"):  # it names folders on this computer
            raise HTTPException(404, "not found")
        return Response(
            guide.text(),
            media_type="text/markdown; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @api.get("/")
    def root(request: Request):
        return index(request)

    @api.get("/{path:path}")
    def static(path: str, request: Request):
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        target = (WEB / path).resolve()
        if target.is_file() and target.is_relative_to(WEB.resolve()):
            return FileResponse(target, headers={"Cache-Control": "public, max-age=3600"})
        return index(request)

    return api


def write_server_info(port: int, token: str) -> Path:
    info = paths.data_dir() / "server.json"
    info.write_text(
        json.dumps({"port": port, "token": token, "pid": os.getpid()}), encoding="utf-8"
    )
    if sys.platform != "win32":
        info.chmod(0o600)
    return info
