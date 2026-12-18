import stat
from pathlib import Path

import pytest

from nova import llamacpp
from nova.cli import main

GIB = 1024**3


def test_gpu_memory_is_the_largest_card(tmp_path):
    for card, size in (("card0", 512), ("card1", 17179869184), ("renderD128", 99)):
        (tmp_path / card / "device").mkdir(parents=True)
        (tmp_path / card / "device" / "mem_info_vram_total").write_text(f"{size}\n")
    assert llamacpp.gpu_memory(tmp_path) == 17179869184
    assert llamacpp.gpu_memory(tmp_path / "nowhere") is None


def test_pick_ctx_takes_the_largest_window_whose_cache_fits():
    # a 16 GB GPU with 11.9 GB of weights: 65536 fits (measured)
    assert llamacpp.pick_ctx(11_900_000_000, 16 * GIB) == 65536
    assert llamacpp.pick_ctx(11_900_000_000, 15 * GIB) == 32768
    assert llamacpp.pick_ctx(11_900_000_000, 14 * GIB) == 16384
    assert llamacpp.pick_ctx(11_900_000_000, 13 * GIB) == 8192  # nothing fits
    assert llamacpp.pick_ctx(1, None) == 8192  # no GPU


def test_physical_cores_counts_distinct_core_pairs(tmp_path):
    info = tmp_path / "cpuinfo"
    info.write_text("".join(f"processor : {i}\nphysical id : 0\ncore id : {i % 2}\n\n" for i in range(4)))
    assert llamacpp.physical_cores(info) == 2
    info.write_text("processor : 0\n\n")
    assert llamacpp.physical_cores(info) == (__import__("os").cpu_count() // 2 or 1)


def unit(**over):
    args = dict(model=Path("/m/qwen4/Qwen4-00001-of-00002.gguf"), alias="qwen4", ctx=65536, port=8092, threads=8,
                gpu=True, image="ghcr.io/ggml-org/llama.cpp:server-vulkan")
    return llamacpp.unit_text(**{**args, **over})


def test_unit_text_is_the_tested_quadlet():
    assert unit() == """[Unit]
Description=llama.cpp server for NOVA (qwen4)

[Container]
ContainerName=nova-llamacpp
Image=ghcr.io/ggml-org/llama.cpp:server-vulkan
AddDevice=/dev/dri
PublishPort=127.0.0.1:8092:8092
Volume=/m/qwen4:/models:ro
SecurityLabelDisable=true
DropCapability=all
NoNewPrivileges=true
Exec=--host 0.0.0.0 --port 8092 -m /models/Qwen4-00001-of-00002.gguf --alias qwen4 -c 65536 -np 1 --jinja -fa on --no-webui --cors-origins localhost --no-slots --threads 8

[Service]
Restart=on-failure
TimeoutStartSec=900

[Install]
WantedBy=default.target
"""
    assert "AddDevice" not in unit(gpu=False)


@pytest.mark.parametrize("over", [{"alias": "a b"}, {"alias": ""}, {"alias": "x\nExec=y"}, {"alias": "-x"}, {"alias": ".x"},
                                  {"image": "-v"}, {"image": "a b"}, {"image": "x\ny"}, {"image": ""},
                                  *({"model": Path(f"/m/x{c}.gguf")} for c in ':"\'\\$'),
                                  {"model": Path("/m/a b/x.gguf")}, {"model": Path("/m/x%h.gguf")},
                                  {"model": Path("/m/x\n.gguf")},
                                  {"port": 99999}, {"port": 80}, {"port": 0}, {"ctx": -1}, {"ctx": 512}])
def test_unit_text_refuses_what_would_break_the_unit_file(over):
    with pytest.raises(ValueError):
        unit(**over)


class Fake:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw.get("check")))


@pytest.fixture
def machine(tmp_path):
    model = tmp_path / "models" / "q.gguf"
    model.parent.mkdir()
    model.write_bytes(b"x" * 1000)
    dri = tmp_path / "dri"
    dri.mkdir()
    return {"model": model, "home": tmp_path / "home", "dri": dri, "drm": tmp_path / "nodrm", "run": Fake(),
            "which": lambda name: f"/usr/bin/{name}", "system": "Linux"}


def install(m, **over):
    args = dict(model=m["model"], alias="local", ctx=None, port=8092, image=None, dry_run=False, run=m["run"],
                home=m["home"], which=m["which"], system=m["system"], dri=m["dri"], drm=m["drm"])
    return llamacpp.install(**{**args, **over})


def test_install_writes_the_unit_reloads_restarts_and_says_what_to_add_to_nova_toml(machine):
    out = install(machine)
    path = machine["home"] / ".config/containers/systemd/nova-llamacpp.container"
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    text = path.read_text()
    assert "Image=ghcr.io/ggml-org/llama.cpp:server-vulkan" in text and "AddDevice=/dev/dri" in text
    assert "-c 8192 " in text  # no GPU memory found: the smallest window
    assert machine["run"].calls == [(["systemctl", "--user", "daemon-reload"], True),
                                    (["systemctl", "--user", "restart", "--no-block", "nova-llamacpp.service"], True)]
    assert str(path) in out and 'url = "http://127.0.0.1:8092"' in out and 'boot = "llamacpp:local"' in out
    assert "[llamacpp]" in out and "[brain]" in out


def test_install_without_a_gpu_uses_the_plain_image_and_an_explicit_ctx_and_image(machine):
    machine["dri"].rmdir()
    install(machine, ctx=4096)
    text = (machine["home"] / ".config/containers/systemd/nova-llamacpp.container").read_text()
    assert "Image=ghcr.io/ggml-org/llama.cpp:server\n" in text and "AddDevice" not in text and "-c 4096 " in text
    install(machine, image="example/llama:1")
    assert "Image=example/llama:1\n" in (machine["home"] / ".config/containers/systemd/nova-llamacpp.container").read_text()


def test_dry_run_prints_the_unit_and_changes_nothing(machine):
    out = install(machine, dry_run=True)
    assert "[Container]" in out and not machine["home"].exists() and machine["run"].calls == []


def test_install_refuses_with_a_plain_sentence(machine):
    with pytest.raises(ValueError, match="Linux"):
        install(machine, system="Darwin")
    with pytest.raises(ValueError, match="podman"):
        install(machine, which=lambda name: None if name == "podman" else "/bin/x")
    with pytest.raises(ValueError, match="systemctl"):
        install(machine, which=lambda name: None if name == "systemctl" else "/bin/x")
    with pytest.raises(ValueError, match="does not exist"):
        install(machine, model=machine["model"].with_name("nope.gguf"))
    assert not machine["home"].exists() and machine["run"].calls == []


def test_uninstall_stops_removes_the_unit_and_reloads(machine):
    install(machine)
    machine["run"].calls.clear()
    llamacpp.uninstall(run=machine["run"], home=machine["home"])
    assert not (machine["home"] / ".config/containers/systemd/nova-llamacpp.container").exists()
    assert machine["run"].calls == [(["systemctl", "--user", "stop", "nova-llamacpp.service"], False),
                                    (["systemctl", "--user", "daemon-reload"], True)]
    llamacpp.uninstall(run=machine["run"], home=machine["home"])  # nothing left: still fine


def test_the_cli_has_llamacpp_install_and_uninstall(capsys):
    with pytest.raises(SystemExit):
        main(["llamacpp", "install"])  # --model is required
    assert "--model" in capsys.readouterr().err
