"""Run a llama.cpp server for NOVA as a Podman Quadlet user unit, tuned a little from the hardware."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

GIB = 1024**3
CACHE_PER_TOKEN = 40 * 1024  # bytes of GPU memory one token of context costs
UNIT_NAME = "nova-llamacpp"
IMAGE_GPU = "ghcr.io/ggml-org/llama.cpp:server-vulkan"
IMAGE_CPU = "ghcr.io/ggml-org/llama.cpp:server"


def gpu_memory(root: Path = Path("/sys/class/drm")) -> int | None:
    sizes = []
    for total in root.glob("card*/device/mem_info_vram_total"):
        try:
            sizes.append(int(total.read_text()))
        except (OSError, ValueError):
            pass
    return max(sizes, default=None)


def pick_ctx(model_bytes: int, gpu_bytes: int | None) -> int:
    if gpu_bytes is not None:
        room = gpu_bytes - model_bytes - 2 * GIB
        for ctx in (65536, 32768, 16384, 8192):
            if ctx * CACHE_PER_TOKEN <= room:
                return ctx
    return 8192


def physical_cores(cpuinfo: Path = Path("/proc/cpuinfo")) -> int:
    pairs, physical = set(), None
    try:
        lines = cpuinfo.read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        key, _, value = line.partition(":")
        if key.strip() == "physical id":
            physical = value.strip()
        elif key.strip() == "core id":
            pairs.add((physical, value.strip()))
    return len(pairs) or (os.cpu_count() or 2) // 2 or 1


def unit_text(model: Path, alias: str, ctx: int, port: int, threads: int, gpu: bool, image: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", alias):
        raise ValueError(f"The alias {alias!r} must start with a letter or digit and have only letters, digits, "
                         "dots, dashes and underscores.")
    if not re.fullmatch(r"[A-Za-z0-9._/:@-]+", image) or image.startswith("-"):
        raise ValueError(f"The image {image!r} is not a container image name.")
    if re.search(r"[\s%:\"'\\$]", str(model)):
        raise ValueError(f"The model path {str(model)!r} has a space, newline or one of % : \" ' \\ $ in it; move the file.")
    if not 1024 <= port <= 65535:
        raise ValueError(f"The port {port} must be between 1024 and 65535.")
    if not 1024 <= ctx <= 1048576:
        raise ValueError(f"The context window {ctx} must be between 1024 and 1048576 tokens.")
    # by default llama-server lets any web page in the owner's browser read it, and /slots shows the prompts
    lines = ["[Unit]", f"Description=llama.cpp server for NOVA ({alias})", "", "[Container]",
             f"ContainerName={UNIT_NAME}", f"Image={image}"]
    if gpu:
        lines.append("AddDevice=/dev/dri")
    lines += [f"PublishPort=127.0.0.1:{port}:{port}", f"Volume={model.parent}:/models:ro",
              "SecurityLabelDisable=true", "DropCapability=all", "NoNewPrivileges=true",
              f"Exec=--host 0.0.0.0 --port {port} -m /models/{model.name} --alias {alias} -c {ctx} -np 1 --jinja"
              f" -fa on --no-webui --cors-origins localhost --no-slots --threads {threads}",
              "", "[Service]", "Restart=on-failure", "TimeoutStartSec=900", "", "[Install]",
              "WantedBy=default.target", ""]
    return "\n".join(lines)


def _unit_path(home: Path) -> Path:
    return home / ".config" / "containers" / "systemd" / f"{UNIT_NAME}.container"


def install(model: Path, alias: str, ctx: int | None, port: int, image: str | None, dry_run: bool,
            run=subprocess.run, home: Path = Path.home(), which=shutil.which, system: str = platform.system(),
            dri: Path = Path("/dev/dri"), drm: Path = Path("/sys/class/drm")) -> str:
    """Write the unit and start it; returns what to tell the owner. Refuses with a ValueError sentence."""
    if system != "Linux":
        raise ValueError("The llama.cpp unit is for Linux with Podman; start a llama.cpp server yourself here.")
    for tool in ("podman", "systemctl"):
        if not which(tool):
            raise ValueError(f"{tool} is not installed, so NOVA cannot run the llama.cpp server as a service.")
    if not model.is_file():
        raise ValueError(f"The model file {model} does not exist.")
    gpu = dri.exists()
    ctx = ctx or pick_ctx(model.stat().st_size, gpu_memory(drm))
    threads = physical_cores()
    image = image or (IMAGE_GPU if gpu else IMAGE_CPU)
    text = unit_text(model.resolve(), alias, ctx, port, threads, gpu, image)
    if dry_run:
        return text
    path = _unit_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o644)
    run(["systemctl", "--user", "daemon-reload"], check=True)
    run(["systemctl", "--user", "restart", "--no-block", f"{UNIT_NAME}.service"], check=True)
    return (f"Wrote {path} and started it (the first start pulls the image).\n"
            f"Window {ctx}, {threads} threads, image {image}.\n\n"
            f"Add this to ~/.config/nova/nova.toml:\n\n[llamacpp]\nurl = \"http://127.0.0.1:{port}\"\n\n"
            f"and, to make it the brain NOVA starts on:\n\n[brain]\nboot = \"llamacpp:{alias}\"\n")


def uninstall(run=subprocess.run, home: Path = Path.home()) -> str:
    run(["systemctl", "--user", "stop", f"{UNIT_NAME}.service"], check=False)
    _unit_path(home).unlink(missing_ok=True)
    run(["systemctl", "--user", "daemon-reload"], check=True)
    return "Removed the llama.cpp unit. Take [llamacpp] out of nova.toml if you no longer use it."
