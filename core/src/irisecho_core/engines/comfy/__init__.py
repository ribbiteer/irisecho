# SPDX-License-Identifier: AGPL-3.0-or-later
"""Image and video engine: a private, pinned, headless ComfyUI.

IrisEcho installs its own ComfyUI under <data>/engines/comfy, runs it on a
random local port with its own input/output/temp folders and database, and
talks to it over its HTTP and websocket API. It never uses or touches a
ComfyUI the person already has; their model folders can be linked read-only.
"""

from __future__ import annotations

import asyncio
import glob
import json
import os
import random
import shutil
import socket
import struct
import sys
import time
import uuid
from collections import deque
from pathlib import Path

import httpx

from irisecho_core import controls, hardware, loras, mesh3d, paths
from irisecho_core.engines import uvenv
from irisecho_core.engines.base import (
    Engine,
    EngineLog,
    EngineStartError,
    RunContext,
    output_lines,
)
from irisecho_core.engines.comfy import graphs, sourcepatch

# Versions proven together. Bump install_version when changing any of them.
COMFY = ("Comfy-Org/ComfyUI", "6b747c0428c343e1417219641db93a4fb7cb69ae")  # v0.38.0
CUSTOM_NODES = {
    "ComfyUI-nunchaku": (
        "nunchaku-ai/ComfyUI-nunchaku",
        "c71cc259355658e87bc418095c3ef1a65b8f115b",
    ),
    "ComfyUI-GGUF": ("city96/ComfyUI-GGUF", "6ea2651e7df66d7585f6ffee804b20e92fb38b8a"),
}
TORCH = "torch==2.11.0"
# ComfyUI 0.38's requirements.txt pins comfy-kitchen==0.2.36, which lacks the mesh kernels
# that PR 16805's solid remesh (patches/) calls, so 3D took a slow fallback. This replaces
# that one pin; constraints.txt records the same version (a test keeps the two equal).
KITCHEN_OVERRIDE = "comfy-kitchen==0.2.43"
# The wheel's host is written "nunchux-ai" and the custom node's repo above "nunchaku-ai" (as
# THIRD_PARTY_NOTICES.md lists both). Each wheel is pinned by hash, so a different owner could
# not change what is installed; the owner should confirm the two are the same upstream.
NUNCHAKU = "https://github.com/nunchux-ai/nunchaku/releases/download/v1.2.1/"
NUNCHAKU_WHEELS = {
    ("win32", "cu130"): (
        "nunchaku-1.2.1+cu13.0torch2.11-cp313-cp313-win_amd64.whl",
        "722a365a362bd57fd4e6c583ac7a00dfeecd89b658a50f2011c42d5359fc92b6",
    ),
    ("win32", "cu128"): (
        "nunchaku-1.2.1+cu12.8torch2.11-cp313-cp313-win_amd64.whl",
        "20b95cb6415bdc71c65afeb9d401d03e8d7629534987196d235cb865343929cb",
    ),
    ("linux", "cu130"): (
        "nunchaku-1.2.1+cu13.0torch2.11-cp313-cp313-linux_x86_64.whl",
        "b2a2aa30ad9077b6d589a74a52001b032fcdb33d72005381092253ad79139379",
    ),
    ("linux", "cu128"): (
        "nunchaku-1.2.1+cu12.8torch2.11-cp313-cp313-linux_x86_64.whl",
        "149e9d8ec015a9c63f384c271a894ce667171325468271c9536d888ec7af5c2e",
    ),
}
# ComfyUI-nunchaku's face-identity features (PuLID) need packages without
# Windows wheels; IrisEcho does not use them.
NUNCHAKU_NODE_DEPS = [
    "diffusers>=0.35",
    "transformers>=4.54",
    "sentencepiece",
    "protobuf",
    "huggingface_hub>=0.34",
    "tomli",
    "peft>=0.17",
    "accelerate>=1.10",
    "timm",
]
# ComfyUI-nunchaku has not followed ComfyUI since v0.28: from v0.3x, ModelPatcher.clone
# passes fast_disk to the subclass, and the Z-Image patcher does not take it.
# (file, text to find, replacement); install fails if the text is gone.
NUNCHAKU_PATCHES = [
    (
        "model_patcher/zimage.py",
        "def __init__(self, model, load_device, offload_device, size=0, "
        "weight_inplace_update=False):",
        "def __init__(self, model, load_device, offload_device, size=0, "
        "weight_inplace_update=False, fast_disk=False):",
    ),
    (
        "model_patcher/zimage.py",
        "super().__init__(model, load_device, offload_device, size, weight_inplace_update=False)",
        "super().__init__(\n"
        "            model, load_device, offload_device, size, weight_inplace_update=False,"
        " fast_disk=fast_disk\n"
        "        )",
    ),
]


# Upstream ComfyUI changes not yet in a release, as git diffs (patches/). Each is
# applied strictly: the files must be the pinned release's, and come out as the
# change's own versions (see sourcepatch).
#
# PR 16805 (Comfy-Org/ComfyUI, head 22e5e90f): a "solid" remesh that leaves one
# closed shell instead of an outer surface plus an inverted inner copy, so 3D
# models print as solids. Its faster kernels (comfy-kitchen) are optional.
#
# MOSS-Image (first released in ComfyUI v0.42): Comfy-Org/ComfyUI PRs 17095, 17099, 17172,
# 17206, 17296, 17320 and 17338, picked onto v0.38 (commits e087d8f6..067f8533). The node file
# is exactly v0.45.4's. The model file is too, but for one line: its feed-forward activation
# runs before the int8 down projection instead of inside it, which needs comfy-kitchen 0.2.39
# while v0.38 pins 0.2.36 (and every other int8 model here was tested on 0.2.36). The text
# encoder lacks only PR 17121's MTP head, used for text generation, not by IrisEcho.
COMFY_PATCHES = ("comfyui-pr16805-remesh.diff", "comfyui-moss-image.diff")
PATCH_DIR = Path(__file__).parent / "patches"

# IrisEcho's own nodes, copied into ComfyUI's custom_nodes on every start.
OWN_NODES = {"irisecho_watchdog": "watchdog_node.py", "irisecho_3d": "threed_nodes.py"}


def patch_comfy(src: Path) -> None:
    if not (src / "comfy").is_dir():
        return  # not a ComfyUI tree (a stand-in in the tests): nothing to patch
    for name in COMFY_PATCHES:
        try:
            sourcepatch.apply(src, (PATCH_DIR / name).read_text(encoding="utf-8"))
        except sourcepatch.PatchError as e:
            raise RuntimeError(f"Cannot apply {name} to ComfyUI: {e}") from e


def patch_sources(root: Path, patches: list[tuple[str, str, str]]) -> None:
    for rel, old, new in patches:
        path = root / rel
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise RuntimeError(f"Cannot patch {rel}: the code it fixes has changed.")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")


# A cold start is normally well under a minute; the first one after installing is slower.
START_TIMEOUT = 300
CATEGORIES = (
    "diffusion_models",
    "text_encoders",
    "vae",
    "loras",
    "upscale_models",
    "frame_interpolation",
    "clip_vision",
    "latent_upscale_models",
    "background_removal",
    "model_patches",
    "geometry_estimation",
    "checkpoints",
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def finished_entry(history, wait: float = 60.0, every: float = 0.25) -> dict:
    """A finished job's history entry. ComfyUI announces success before it records
    the job, and after a long video the record can lag by seconds; reading it at
    once found no outputs and failed jobs whose files were already written."""
    entry: dict = {}
    for _ in range(max(1, int(wait / every))):
        entry = await history()
        if entry.get("status"):
            break
        await asyncio.sleep(every)
    return entry


class EngineOutOfMemory(RuntimeError):
    """ComfyUI caught an out-of-memory error itself and failed the job."""


def memory_error(error: dict) -> bool:
    """Whether an execution_error is about memory: torch.OutOfMemoryError, or a CUDA
    error such as cudaErrorMemoryAllocation, which reaches Python as AcceleratorError."""
    kind = str(error.get("exception_type") or "")
    return "OutOfMemory" in kind or out_of_memory(RuntimeError(error.get("exception_message")))


# After a cancel: how often, and how many times, to look whether the prompt is still there.
CANCEL_CHECK_EVERY = 0.5
CANCEL_CHECKS = 4


def queued(items, prompt_id: str) -> bool:
    """Whether a list from ComfyUI's /queue ([number, prompt id, ...] each) has the prompt."""
    return any(len(item) > 1 and item[1] == prompt_id for item in items or [])


# What ComfyUI still holds once its models are unloaded (about 0.1 GB).
RELEASED_BYTES = 1 << 30


async def until_released(stats, wait: float = 15.0, every: float = 0.25) -> bool:
    """Wait until ComfyUI has given its memory back. /free only asks: its worker
    thread unloads a moment later, and the next engine would start before that."""
    for _ in range(max(1, int(wait / every))):
        devices = (await stats()).get("devices") or []
        if max((d.get("torch_vram_total") or 0 for d in devices), default=0) < RELEASED_BYTES:
            return True
        await asyncio.sleep(every)
    return False


def out_of_memory(e: BaseException) -> bool:
    text = str(e).lower()
    return "out of memory" in text or "would exceed allowed memory" in text


def ui_value(outputs: dict, node: str, key: str) -> float | None:
    """A number an IrisEcho node reported, e.g. the mirror check's score."""
    for item in (outputs.get(node) or {}).get("irisecho") or []:
        if key in item:
            return float(item[key])
    return None


def png_size(path: Path) -> tuple[int, int] | None:
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", head[16:24])


# The most pixels the picture upscaler is asked to produce (4096 x 4096).
UPSCALE_MAX_PIXELS = 4096 * 4096


def check_upscale_size(width: int, height: int, scale: int, retain: bool) -> None:
    """Refuse an enlargement that would run for ages or run out of memory."""
    pixels = width * height * scale * scale
    if pixels > UPSCALE_MAX_PIXELS and not retain:
        raise ValueError(
            f"A {scale}x enlargement of a {width} x {height} picture would be "
            f"{width * scale} x {height * scale}, more than the {UPSCALE_MAX_PIXELS / 1e6:.1f} "
            "megapixels this can make. Choose a smaller scale or a smaller picture, "
            "or keep the original size."
        )


def check_upscale_input(path: Path, params: dict) -> None:
    from PIL import Image

    try:
        with Image.open(path) as im:
            width, height = im.size
    except Exception:  # unreadable here: let the image engine report it
        return
    check_upscale_size(width, height, int(params.get("scale") or 2), bool(params.get("retain")))


def lora_hint(ctx: RunContext, error: str) -> str:
    """A failed job that used add-ons most often failed because one does not fit the model
    (a FLUX.1 dev add-on on schnell, for example). Say so instead of only ComfyUI's words."""
    if not ctx.params.get("loras"):
        return error
    names = ", ".join(
        Path(e.get("file") or e.get("high") or e.get("low") or "").stem for e in ctx.params["loras"]
    )
    return (
        f"An add-on probably does not fit {ctx.model.name} ({names}). Try it without, or with an "
        f"add-on made for this model. ComfyUI said: {error.strip()}"
    )


# Several marked areas are circled in these colours, in order: the colours of Qwen's
# own example ("the watch in the blue circle, the hair in the red circle ...").
AREA_COLOURS = ((255, 0, 0), (0, 90, 255), (0, 200, 60))


def boxes_of(box) -> list[tuple[float, float, float, float]]:
    """One [x0, y0, x1, y1] (fractions) or a list of them."""
    many = box if box and isinstance(box[0], (list, tuple)) else [box]
    out = []
    for b in many:
        try:
            x0, y0, x1, y1 = (float(v) for v in b)
        except (TypeError, ValueError):
            raise ValueError(
                "box takes four numbers: left, top, right, bottom, from 0 to 1."
            ) from None
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            raise ValueError("box takes four numbers: left, top, right, bottom, from 0 to 1.")
        out.append((x0, y0, x1, y1))
    return out


def box_mask(picture: Path, box, dest: Path) -> None:
    """A mask the size of the picture, white inside every box."""
    from PIL import Image, ImageDraw

    boxes = boxes_of(box)
    with Image.open(picture) as im:
        w, h = im.size
    mask = Image.new("L", (w, h), 0)
    for x0, y0, x1, y1 in boxes:
        ImageDraw.Draw(mask).rectangle(
            [round(x0 * w), round(y0 * h), max(round(x1 * w) - 1, 0), max(round(y1 * h) - 1, 0)],
            fill=255,
        )
    mask.save(dest)


def mark_areas(picture: Path, box, dest: Path) -> None:
    """The picture with an ellipse through the corners of each box, red, blue, green.

    Qwen-Image 2.1 reads coloured circles as "edit here" and removes them as it edits;
    an ellipse through the corners made it replace the boxed object rather than add one
    beside it (tested 2026-10-14). Transparency is kept for the model to see.
    """
    from PIL import Image, ImageDraw

    with Image.open(picture) as im:
        im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
    w, h = im.size
    width = max(4, round(0.005 * max(w, h)))
    draw = ImageDraw.Draw(im)
    for (x0, y0, x1, y1), colour in zip(boxes_of(box), AREA_COLOURS, strict=False):
        cx, cy = (x0 + x1) / 2 * w, (y0 + y1) / 2 * h
        rx = max((x1 - x0) / 2 * w * 2**0.5 - width / 2, 1)
        ry = max((y1 - y0) / 2 * h * 2**0.5 - width / 2, 1)
        draw.ellipse(
            [cx - rx, cy - ry, cx + rx, cy + ry],
            outline=colour + ((255,) if im.mode == "RGBA" else ()),
            width=width,
        )
    im.save(dest)


class ComfyEngine(Engine):
    id = "comfy"
    name = "ComfyUI"
    # 2: comfy-kitchen 0.2.43 (0.3.1). Its mesh kernels are what PR 16805's solid remesh
    # calls; 0.2.36 lacked them, so 3D fell back to a slow path. A rebuild gets it everywhere.
    install_version = 2
    python_version = "3.13"

    def __init__(self, hardware, app):
        super().__init__(hardware)
        self.app = app
        self.venv = self.home / ".venv"
        self.src = self.home / "ComfyUI"
        self.io = self.home / "io"
        self.proc: asyncio.subprocess.Process | None = None
        self.port = 0
        self.paths_key = ""
        self.dynamic_vram = False  # the memory mode the running engine was started in
        self.log_tail: deque[str] = deque(maxlen=80)
        self._start_lock = asyncio.Lock()
        self.prompt_of: dict[str, str] = {}  # job id -> prompt id
        self._log_task: asyncio.Task | None = None

    # --- installation ------------------------------------------------------

    def supported(self) -> bool:
        if self.hw.backend == "cuda":
            return (sys.platform, self.hw.cuda_tag) in NUNCHAKU_WHEELS
        return self.hw.backend == "mps"

    def install_key(self) -> str:
        return f"{super().install_key()}:{COMFY[1][:12]}"

    async def install(self, log) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        await uvenv.fetch_source(*COMFY, self.src, log, 120)
        patch_comfy(self.src)
        for name, (repo, sha) in CUSTOM_NODES.items():
            if name == "ComfyUI-nunchaku" and self.hw.backend != "cuda":
                continue
            await uvenv.fetch_source(repo, sha, self.src / "custom_nodes" / name, log, 120)
            if name == "ComfyUI-nunchaku":
                patch_sources(self.src / "custom_nodes" / name, NUNCHAKU_PATCHES)

        await uvenv.create_venv(self.venv, self.python_version, log)
        packages = [
            TORCH,
            "torchvision",
            "torchaudio",
            "-r",
            str(self.src / "requirements.txt"),
            "gguf>=0.13.0",
        ]
        if self.hw.backend == "cuda":
            wheel, sha = NUNCHAKU_WHEELS[(sys.platform, self.hw.cuda_tag)]
            packages += [f"nunchaku @ {NUNCHAKU}{wheel.replace('+', '%2B')}#sha256={sha}"]
            packages += NUNCHAKU_NODE_DEPS
        overrides = self.home / "overrides.txt"
        overrides.write_text(KITCHEN_OVERRIDE + "\n", encoding="utf-8")
        log("Installing PyTorch, ComfyUI and nunchaku (several GB, one time)")
        await uvenv.pip_install(
            self.venv,
            packages,
            log,
            *uvenv.torch_backend_args(self.hw.backend, self.hw.cuda_tag),
            "--override",
            str(overrides),
            constraints=self.constraints,
        )
        self.mark_installed()

    # --- process -----------------------------------------------------------

    def _model_paths_yaml(self) -> str:
        lines = ["irisecho:"]
        for cat in CATEGORIES:
            dirs = self.app.store.category_dirs(cat)
            (dirs[0]).mkdir(parents=True, exist_ok=True)
            lines.append(f"  {cat}: |")
            lines += [f"    {d}" for d in dirs]
        return "\n".join(lines) + "\n"

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def ensure_running(
        self, report, cancelled: asyncio.Event | None = None, dynamic_vram: bool = False
    ) -> None:
        """Start ComfyUI, or restart it when the model folders or the memory mode changed.

        Dynamic VRAM (weights streamed from their files) is for the video workflows
        only: it keeps a 31 GB machine out of swap there, but Nunchaku's Z-Image
        loader reads weights that it has not loaded yet."""
        async with self._start_lock:
            yaml_text = self._model_paths_yaml()
            key = f"{yaml_text}dynamic={dynamic_vram}"
            if self.alive and key == self.paths_key:
                return
            if self.alive:
                await self.stop()
            self.dynamic_vram = dynamic_vram
            report(None, "Starting the image engine")
            self.state = "starting"
            for sub in ("input", "output", "temp", "user"):
                (self.io / sub).mkdir(parents=True, exist_ok=True)
            for folder, source in OWN_NODES.items():
                dest = self.src / "custom_nodes" / folder
                dest.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(__file__).parent / source, dest / "__init__.py")
            # IrisEchoLoudness levels sound with the code the audio engines use.
            shutil.copyfile(
                Path(__file__).parent.parent / "protocol" / "irisecho_audio.py",
                self.src / "custom_nodes" / "irisecho_3d" / "irisecho_audio.py",
            )
            try:
                # Installs from before a patch was added get it here, without a reinstall.
                patch_comfy(self.src)
            except RuntimeError as e:
                self.state = "error"
                raise EngineStartError(str(e)) from e
            cfg = self.home / "extra_model_paths.yaml"
            cfg.write_text(yaml_text, encoding="utf-8")
            self.paths_key = key
            self.port = _free_port()
            args = [
                str(uvenv.venv_python(self.venv)),
                "-s",
                str(self.src / "main.py"),
                "--listen",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--disable-auto-launch",
                "--disable-metadata",
                "--extra-model-paths-config",
                str(cfg),
                "--input-directory",
                str(self.io / "input"),
                "--output-directory",
                str(self.io / "output"),
                "--temp-directory",
                str(self.io / "temp"),
                "--user-directory",
                str(self.io / "user"),
                "--database-url",
                f"sqlite:///{(self.io / 'comfyui.db').as_posix()}",
            ]
            if not dynamic_vram:
                args.append("--disable-dynamic-vram")
            env = os.environ.copy()
            env.update(
                {
                    "PYTHONIOENCODING": "utf-8",
                    "HF_HUB_OFFLINE": "1",
                    "HF_HUB_DISABLE_TELEMETRY": "1",
                    "DO_NOT_TRACK": "1",
                    "IRISECHO_PARENT_PID": str(os.getpid()),
                    **hardware.gpu_env(self.hw),
                }
            )
            self.proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=str(self.src),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
            self.log_tail.clear()
            self._log_task = asyncio.create_task(self._pump_log())
            try:
                await self._wait_until_up(report, cancelled)
            except BaseException:
                # Never leave a half-started engine behind: the next job starts a fresh one.
                await self.stop()
                raise
            self.state = "ready"

    async def _wait_until_up(self, report, cancelled: asyncio.Event | None) -> None:
        started = time.monotonic()
        told = 0
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            while (waited := time.monotonic() - started) < START_TIMEOUT:
                if cancelled is not None and cancelled.is_set():
                    raise asyncio.CancelledError
                if not self.alive:
                    if self._log_task:  # let its last words arrive before quoting them
                        await asyncio.wait({self._log_task}, timeout=2)
                    raise EngineStartError(
                        self._crash_message("The image engine stopped while starting.")
                    )
                try:
                    r = await client.get(self.url("/system_stats"))
                    if r.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                if waited - told >= 10:
                    told = int(waited)
                    report(None, f"Starting the image engine · {told} s")
                await asyncio.sleep(0.5)
        raise EngineStartError(
            self._crash_message(
                f"The image engine did not start within {START_TIMEOUT // 60} minutes."
            )
        )

    async def _pump_log(self) -> None:
        assert self.proc and self.proc.stdout
        log = EngineLog(paths.sub("logs") / "comfy.log")
        try:
            async for line in output_lines(self.proc.stdout):
                self.log_tail.append(line)
                log.write(line)
        finally:
            log.close()

    def _crash_message(self, head: str) -> str:
        tail = [x for x in self.log_tail if x.strip()][-10:]
        return head + ("\n" + "\n".join(tail) if tail else "")

    async def _lost_message(self, e: BaseException) -> str:
        """What to say when the engine went away, or went quiet, in the middle of a job."""
        proc = self.proc
        if proc and proc.returncode is None:
            try:  # a process that just died has not been collected yet
                await asyncio.wait_for(proc.wait(), 2)
            except TimeoutError:
                return f"The image engine stopped answering ({str(e) or type(e).__name__})."
        if self._log_task:  # let its last words arrive before quoting them
            await asyncio.wait({self._log_task}, timeout=2)
        return self._crash_message("The image engine stopped in the middle of the job.")

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    async def stop(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 10)
            except TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        if self._log_task:
            self._log_task.cancel()
        self.proc = None
        self.state = "idle"

    # --- jobs --------------------------------------------------------------

    async def run(self, ctx: RunContext) -> list[dict]:
        try:
            return await self._run(ctx)
        finally:
            self._sweep(ctx.job_id)

    def _sweep(self, job_id: str) -> None:
        """Remove what a job left in ComfyUI's folders: its staged pictures, and
        anything it saved that was not moved out (a job that failed or was cancelled
        moves nothing). Only files that carry the job's own id are touched."""
        job = glob.escape(job_id)
        saved = self.io / "output" / "irisecho"
        for folder, pattern in (
            (self.io / "input", f"irisecho_{job}_*"),
            (saved, f"{job}_*"),
            (saved, f"{job}-*"),
        ):
            for path in folder.glob(pattern):
                try:
                    if path.is_file():
                        path.unlink()
                except OSError:
                    pass  # still open in the engine; nothing to be done about it here

    async def _run(self, ctx: RunContext) -> list[dict]:
        workflow = ctx.variant.workflow
        if workflow == "views3d":
            return await self._run_views(ctx)
        builder = graphs.BUILDERS.get(workflow)
        if builder is None:
            raise RuntimeError(f"no workflow {workflow!r}")
        prompt = (ctx.params.get("prompt") or "").strip()
        if not prompt and workflow not in graphs.PROMPT_OPTIONAL:
            raise ValueError("Describe what you want first.")
        seed = ctx.params.get("seed")
        if seed is None:
            seed = random.randrange(2**50)
        names = {fid: path.name for fid, path in ctx.files.items()}
        self._check_loras(ctx)
        staged = self._stage_inputs(ctx, workflow)

        def build(params: dict) -> tuple[dict, str]:
            return builder(
                prompt=prompt,
                seed=int(seed),
                aspect=params.get("aspect", "1:1"),
                names=names,
                settings=ctx.model.settings,
                hw=self.hw,
                prefix=f"irisecho/{ctx.job_id}",
                images={k: p.name for k, p in staged.items()},
                params=params,
            )

        if workflow in graphs.MUSIC:
            return await self._run_music(ctx, build, int(seed), workflow)
        try:
            if workflow == "seedvr2" and "image1" in staged:
                check_upscale_input(staged["image1"], ctx.params)
            graph, save_node = build(ctx.params)
            await self.ensure_running(ctx.report, ctx.cancelled, workflow in graphs.DYNAMIC_VRAM)
            self.state = "busy"
            try:
                if workflow in graphs.MODEL3D:
                    return await self._run_model3d(ctx, build, int(seed))
                try:
                    found = await self._execute(ctx, graph)
                except RuntimeError as e:
                    raise RuntimeError(lora_hint(ctx, str(e))) from e
            finally:
                self.state = "ready" if self.alive else "idle"
        finally:
            for p in staged.values():
                p.unlink(missing_ok=True)
        files = self._saved(found, save_node)
        if not files:
            raise RuntimeError("The image engine finished without an image.")
        outputs = []
        for i, src in enumerate(files):
            ext = src.suffix.lstrip(".").lower() or "png"
            dest = ctx.output(i, ext)
            shutil.move(str(src), dest)
            if ext in ("mp4", "webm", "mov"):
                outputs.append({"path": str(dest), "type": "video", "seed": int(seed)})
                continue
            outputs.append(self._image_out(dest, int(seed)))
        ctx.params["seed"] = int(seed)
        return outputs

    async def _run_music(self, ctx: RunContext, build, seed: int, workflow: str) -> list[dict]:
        """Make each take as its own graph (take 2 uses the seed plus one, as in ACE-Step)."""
        takes = int(ctx.params.get("takes") or controls.declared(ctx.model.settings, "takes"))
        outputs: list[dict] = []
        await self.ensure_running(ctx.report, ctx.cancelled, workflow in graphs.DYNAMIC_VRAM)
        self.state = "busy"
        try:
            for i in range(takes):
                graph, save_node = build(ctx.params)
                for node in graph.values():
                    if "seed" in node["inputs"]:
                        node["inputs"]["seed"] = seed + i
                label = f"take {i + 1} of {takes} · " if takes > 1 else ""
                plan = {
                    nid: (
                        (i + lo) / takes,
                        (i + hi) / takes,
                        f"{label}{msg}" + (f" {ctx.model.name}" if msg == "Loading" else ""),
                    )
                    for nid, (lo, hi, msg) in graphs.MUSIC_PLAN.items()
                    if nid in graph
                }
                found = await self._execute(ctx, graph, plan)
                items = (found.get(save_node) or {}).get("audio") or []
                if not items:
                    raise RuntimeError(f"{ctx.model.name} finished without any music.")
                item = items[0]
                src = (
                    self.io
                    / item.get("type", "output")
                    / item.get("subfolder", "")
                    / item["filename"]
                )
                dest = ctx.output(i, src.suffix.lstrip(".").lower())
                shutil.move(str(src), dest)
                outputs.append(
                    {
                        "path": str(dest),
                        "type": "audio",
                        "duration": item.get("seconds"),
                        "seed": seed + i,
                    }
                )
        finally:
            self.state = "ready" if self.alive else "idle"
        ctx.params["seed"] = seed
        return outputs

    def _check_loras(self, ctx: RunContext) -> None:
        """Every add-on a job names must be in an add-on folder and fit the model."""
        chosen = ctx.params.get("loras")
        control = ctx.model.control("loras")
        if not chosen:
            return
        if control is None:
            raise ValueError(f"{ctx.model.name} does not take add-ons.")
        dirs = ctx.category_dirs("loras")
        for entry in chosen:
            for key in ("file", "high", "low"):
                if entry.get(key):
                    loras.resolve(dirs, entry[key], control.family)

    async def _run_model3d(self, ctx: RunContext, build, seed: int) -> list[dict]:
        """Build a 3D model. When High detail does not fit in graphics memory, step
        down (upstream lowers the resolution the same way when a shape is too large)."""
        wanted = graphs.DETAIL.get(ctx.params.get("detail", "standard"), 1024)
        tries = list(dict.fromkeys(r for r in (wanted, 1280, 1024) if r <= wanted))
        for n, res in enumerate(tries):
            graph, save_node = build({**ctx.params, "resolution": res})
            try:
                found = await self._execute(ctx, graph, graphs.MODEL3D_PROGRESS, retry_oom=False)
                break
            except RuntimeError as e:
                if not out_of_memory(e) or n == len(tries) - 1:
                    raise
                ctx.report(0.02, f"Not enough graphics memory at {res}; trying {tries[n + 1]}")
                await self.release()
        model = self._saved(found, save_node)
        if not model:
            raise RuntimeError("The image engine finished without a model.")
        dest = ctx.output(0, "glb")
        shutil.move(str(model[0]), dest)
        out = {"path": str(dest), "type": "model3d", "seed": seed, "resolution": res}
        ctx.report(0.99, "Checking the model")
        try:
            out["mesh"] = await asyncio.to_thread(mesh3d.inspect, dest)
        except Exception as e:  # a model that cannot be measured is still a model
            out["mesh"] = {"error": str(e) or type(e).__name__}
        thumb = self._saved(found, "thumb")
        if thumb:
            preview = ctx.out_dir / f"{ctx.stem}.preview.png"
            shutil.move(str(thumb[0]), preview)
            out["preview"] = str(preview)
        ctx.params["seed"] = seed
        return [out]

    async def _run_views(self, ctx: RunContext) -> list[dict]:
        """Front and back views for Pixal3D, made from one picture with Qwen Edit.

        level "auto": if an eye-level edit barely changes the picture, it already is
        level and becomes the front; otherwise the eye-level version comes back on
        its own (role "level") for the person to choose. "best" goes on with the
        eye-level version in that case; "keep" uses the picture as the front as it is,
        without checking. The back is drawn up to three times, until it passes the
        mirror check."""
        mode = ctx.params.get("level", "auto")
        if mode not in ("auto", "best", "keep"):
            raise ValueError("level must be auto, best or keep.")
        seed = ctx.params.get("seed")
        seed = int(seed) if seed is not None else random.randrange(2**50)
        names = {fid: path.name for fid, path in ctx.files.items()}
        staged = self._stage_inputs(ctx, "views3d")
        if "image1" not in staged:
            raise ValueError("Add a picture of the object.")
        made: Path | None = None
        outputs: list[dict] = []
        try:
            await self.ensure_running(ctx.report, ctx.cancelled, True)
            self.state = "busy"
            front, source, similarity = staged["image1"].name, "yours", None
            if mode in ("auto", "best"):
                graph = graphs.views_level(
                    names=names, image=front, seed=seed, prefix=f"irisecho/{ctx.job_id}-level"
                )
                found = await self._execute(
                    ctx, graph, {"sample": (0.05, 0.3, "Checking the camera angle")}
                )
                level_file = self._saved(found, "save")[0]
                similarity = ui_value(found, "same", "similarity")
                angled = similarity is not None and similarity < graphs.LEVEL_SAME
                if mode == "auto" and angled:
                    dest = ctx.output(0, "png")
                    shutil.move(str(level_file), dest)
                    ctx.params["seed"] = seed
                    return [self._image_out(dest, seed, role="level", similarity=similarity)]
                if angled:
                    made = self.io / "input" / f"irisecho_{ctx.job_id}_level.png"
                    shutil.move(str(level_file), made)
                    front, source = made.name, "made"
                else:
                    level_file.unlink(missing_ok=True)
            best: tuple[float, list[Path]] | None = None
            for attempt in range(3):
                lo = 0.3 + attempt * 0.23
                graph = graphs.views_back(
                    names=names,
                    image=front,
                    attempt=attempt,
                    seed=seed + attempt,
                    prefix=f"irisecho/{ctx.job_id}-{attempt}",
                    back_words=ctx.params.get("back_words"),
                )
                found = await self._execute(
                    ctx, graph, {"sample": (lo, lo + 0.2, "Drawing the back")}
                )
                score = ui_value(found, "check", "mirror_iou") or 0.0
                files = self._saved(found, "save_front") + self._saved(found, "save_back")
                if best is None or score > best[0]:
                    for f in best[1] if best else []:
                        f.unlink(missing_ok=True)
                    best = (score, files)
                else:
                    for f in files:
                        f.unlink(missing_ok=True)
                if score >= graphs.MIRROR_OK:
                    break
                ctx.report(None, "The back did not match the front; drawing it again")
            assert best is not None
            score, (front_file, back_file) = best
            for i, (src, role) in enumerate(((front_file, "front"), (back_file, "back"))):
                dest = ctx.output(i, "png")
                shutil.move(str(src), dest)
                extra: dict = {"source": source} if role == "front" else {}
                if role == "back":
                    extra |= {"mirror_iou": score, "matched": score >= graphs.MIRROR_OK}
                if similarity is not None:
                    extra["similarity"] = similarity
                outputs.append(self._image_out(dest, seed, role=role, **extra))
        finally:
            self.state = "ready" if self.alive else "idle"
            for p in staged.values():
                p.unlink(missing_ok=True)
            if made:
                made.unlink(missing_ok=True)
        ctx.params["seed"] = seed
        return outputs

    @staticmethod
    def _image_out(path: Path, seed: int, **extra) -> dict:
        size = png_size(path)
        return {
            "path": str(path),
            "type": "image",
            "width": size[0] if size else None,
            "height": size[1] if size else None,
            "seed": seed,
            **extra,
        }

    def _saved(self, outputs: dict, node: str) -> list[Path]:
        """Files a save node wrote: pictures and clips under "images", models under "3d"."""
        found = []
        for key in ("images", "3d"):
            for item in (outputs.get(node) or {}).get(key) or []:
                base = self.io / item.get("type", "output")
                found.append(base / item.get("subfolder", "") / item["filename"])
        return found

    def _stage_inputs(self, ctx: RunContext, workflow: str) -> dict[str, Path]:
        """Copy the job's uploaded pictures into ComfyUI's private input folder."""
        staged: dict[str, Path] = {}
        (self.io / "input").mkdir(parents=True, exist_ok=True)
        for key in graphs.IMAGE_INPUTS.get(workflow, ()):
            name = ctx.params.get(key)
            if not name:
                continue
            src = paths.upload(name, "picture")
            if not src.is_file():
                raise ValueError("A picture you added is no longer available; add it again.")
            dest = self.io / "input" / f"irisecho_{ctx.job_id}_{key}{src.suffix.lower()}"
            shutil.copyfile(src, dest)
            staged[key] = dest
        box = ctx.params.get("box")
        if box is not None and "mask" not in staged and "image1" in staged:
            staged["mask"] = self.io / "input" / f"irisecho_{ctx.job_id}_mask.png"
            box_mask(staged["image1"], box, staged["mask"])
            if "mark" in graphs.IMAGE_INPUTS.get(workflow, ()):
                staged["mark"] = self.io / "input" / f"irisecho_{ctx.job_id}_mark.png"
                mark_areas(staged["image1"], box, staged["mark"])
        return staged

    async def _execute(
        self, ctx: RunContext, graph: dict, plan: dict | None = None, retry_oom: bool = True
    ) -> dict:
        """Run one graph; returns its history outputs (node id -> what it saved or reported).

        plan maps node ids to (start, end, message) for progress; without one, the
        sampler's steps drive it. retry_oom=False leaves running out of memory to the
        caller, which has a smaller try of its own."""
        import websockets

        # Once more on a fresh engine when this one ran out of memory or died. A long
        # session leaves memory behind (an LTX-2.5 queue after MOSS-Image pictures ran
        # out on its third clip on 2026-11-19, and the next seven ran fine after a
        # restart), and a queue left to an agent then carries on by itself.
        for attempt in (1, 2):
            try:
                return await self._execute_graph(ctx, graph, plan)
            except EngineOutOfMemory as e:
                if not retry_oom:
                    raise RuntimeError(str(e)) from e
                if attempt == 2 or ctx.cancelled.is_set():
                    first = str(e).strip().splitlines()[0]
                    raise RuntimeError(
                        f"Ran out of graphics memory, also after starting the engine afresh "
                        f"({first}). Try a smaller size or a shorter clip."
                    ) from e
                why = "ran out of memory"
                await self.stop()  # a CUDA error can leave the process unfit to go on
            except (websockets.WebSocketException, httpx.HTTPError, OSError) as e:
                # The engine died (out of memory, most often) or no longer answers.
                message = await self._lost_message(e)
                if attempt == 2 or ctx.cancelled.is_set() or self.alive:
                    raise RuntimeError(message) from e
                why = "stopped"
            print(
                f"comfy: the engine {why} during job {ctx.job_id}; running it again",
                file=sys.stderr,
                flush=True,
            )
            ctx.report(None, f"The image engine {why}; starting it again")
            await self.ensure_running(ctx.report, ctx.cancelled, self.dynamic_vram)
            self.state = "busy"
        raise AssertionError("unreachable")

    async def _execute_graph(self, ctx: RunContext, graph: dict, plan: dict | None) -> dict:
        import websockets

        client_id = uuid.uuid4().hex
        labels = graphs.stage_labels(graph)
        first_load = True
        reached = 0.0  # a plan's progress never goes back, whatever order nodes run in

        def advance(value: float, message: str) -> None:
            nonlocal reached
            reached = max(reached, value)
            ctx.report(reached, message)

        async with websockets.connect(
            f"ws://127.0.0.1:{self.port}/ws?clientId={client_id}", max_size=None
        ) as ws:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                r = await client.post(
                    self.url("/prompt"), json={"prompt": graph, "client_id": client_id}
                )
                try:
                    data = r.json()
                except ValueError:
                    data = {"error": {"message": r.text[:300] or f"HTTP {r.status_code}"}}
                if r.status_code != 200 or data.get("node_errors") or "prompt_id" not in data:
                    raise RuntimeError(
                        f"The image engine rejected the job: {graphs.describe_error(data)}"
                    )
                prompt_id = data["prompt_id"]
                self.prompt_of[ctx.job_id] = prompt_id
                try:
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            continue  # live previews
                        msg = json.loads(raw)
                        kind, d = msg.get("type"), msg.get("data") or {}
                        if d.get("prompt_id") not in (None, prompt_id):
                            continue
                        if kind == "executing":
                            node = d.get("node")
                            if node is None:
                                break
                            label = labels.get(node)
                            if plan is not None and node in plan:
                                advance(plan[node][0], plan[node][2])
                            elif label == "load" and first_load:
                                ctx.report(None if plan else 0.03, f"Loading {ctx.model.name}")
                                first_load = False
                            elif plan is None and label == "sample":
                                ctx.report(0.1, "Drawing")
                            elif plan is None and label == "decode":
                                ctx.report(0.95, "Finishing")
                        elif kind == "progress":
                            node = str(d.get("node"))
                            value, total = d.get("value", 0), max(1, d.get("max", 1))
                            if plan is not None and node in plan:
                                lo, hi, message = plan[node]
                                advance(lo + (hi - lo) * value / total, message)
                            elif plan is None and labels.get(node) == "sample":
                                ctx.report(
                                    0.1 + 0.85 * value / total, f"Drawing · step {value} of {total}"
                                )
                        elif kind == "execution_error":
                            text = d.get("exception_message") or "The image engine failed."
                            if memory_error(d):
                                raise EngineOutOfMemory(text)
                            raise RuntimeError(text)
                        elif kind == "execution_interrupted":
                            raise asyncio.CancelledError
                        elif kind == "execution_success":
                            break
                    else:
                        # The connection closed with the job unfinished.
                        if not ctx.cancelled.is_set():
                            raise ConnectionError("the connection closed")
                    if ctx.cancelled.is_set():
                        raise asyncio.CancelledError

                    async def history() -> dict:
                        if not self.alive:
                            raise ConnectionError("the engine is gone")
                        r = await client.get(self.url(f"/history/{prompt_id}"))
                        try:
                            return r.json().get(prompt_id) or {}
                        except ValueError:
                            return {}

                    entry = await finished_entry(history)
                    status = entry.get("status") or {}
                    if status.get("status_str") == "error":
                        raise RuntimeError(graphs.history_error(status))
                    # Leave nothing behind in ComfyUI's own history.
                    await client.post(self.url("/history"), json={"delete": [prompt_id]})
                    return entry.get("outputs") or {}
                finally:
                    self.prompt_of.pop(ctx.job_id, None)

    async def cancel(self, job_id: str) -> None:
        prompt_id = self.prompt_of.get(job_id)
        if not prompt_id or not self.alive:
            return
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            await client.post(self.url("/queue"), json={"delete": [prompt_id]})
            await client.post(self.url("/interrupt"), json={"prompt_id": prompt_id})
            # ComfyUI clears its interrupt flag as a prompt begins to execute, so an
            # interrupt that lands just after the prompt left the queue is lost.
            # Ask again while the prompt is still there; it names the prompt, so it
            # can stop no other.
            for _ in range(CANCEL_CHECKS):
                await asyncio.sleep(CANCEL_CHECK_EVERY)
                if self.prompt_of.get(job_id) != prompt_id:
                    return  # the job has ended
                try:
                    queue = (await client.get(self.url("/queue"))).json()
                except (httpx.HTTPError, ValueError):
                    return
                if queued(queue.get("queue_pending"), prompt_id):
                    await client.post(self.url("/queue"), json={"delete": [prompt_id]})
                elif queued(queue.get("queue_running"), prompt_id):
                    await client.post(self.url("/interrupt"), json={"prompt_id": prompt_id})
                else:
                    return

    async def release(self) -> None:
        """Unload models so another engine can use the GPU; the process stays up."""
        if not self.alive:
            return
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                await client.post(
                    self.url("/free"), json={"unload_models": True, "free_memory": True}
                )

                async def stats() -> dict:
                    return (await client.get(self.url("/system_stats"))).json()

                await until_released(stats)
        except httpx.HTTPError:
            await self.stop()

    async def shutdown(self) -> None:
        await self.stop()
