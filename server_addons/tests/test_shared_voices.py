"""Instances that share the voices folder speak what another one saved."""

import os

import pytest
import torch

from api.src.inference.kokoro_v1 import KokoroV1
from server_addons import (
    main,  # noqa: F401  it installs the replacements
    router as addons,
)


@pytest.fixture
def backend():
    backend = KokoroV1()
    backend._device = "cpu"
    return backend


async def test_voice_replaced_on_disk_is_loaded_again(backend, tmp_path):
    path = tmp_path / "af_mix.pt"
    torch.save(torch.zeros(3), path)
    assert (await backend._get_voice_tensor(str(path))).sum() == 0

    # same size and written at once, the way another instance does it
    torch.save(torch.ones(3), tmp_path / "new")
    os.replace(tmp_path / "new", path)

    assert (await backend._get_voice_tensor(str(path))).sum() == 3
    assert len(backend._voice_cache) == 1


async def test_voice_that_did_not_change_is_loaded_once(backend, tmp_path):
    path = tmp_path / "af_mix.pt"
    torch.save(torch.zeros(3), path)

    first = await backend._get_voice_tensor(str(path))
    assert await backend._get_voice_tensor(str(path)) is first


def test_saved_voice_never_appears_half_written(client, voices_dir, monkeypatch):
    seen = []
    save = torch.save

    def watched_save(tensor, target, *args, **kwargs):
        save(tensor, target, *args, **kwargs)
        seen.append(sorted(p.stem for p in voices_dir.glob("*.pt")))

    monkeypatch.setattr(addons.torch, "save", watched_save)
    body = {"voices": ["pf_dora"], "name": "pf_mix"}

    assert client.post("/v1/voices/save-combined", json=body).status_code == 200
    assert seen == [["pf_dora", "pm_alex"]]
    assert sorted(p.name for p in voices_dir.iterdir()) == [
        "pf_dora.pt",
        "pf_mix.pt",
        "pm_alex.pt",
    ]


def test_failed_save_leaves_nothing_behind(client, voices_dir, monkeypatch):
    def broken_save(tensor, target, *args, **kwargs):
        with open(target, "wb") as file:
            file.write(b"half")
        raise OSError("disk full")

    monkeypatch.setattr(addons.torch, "save", broken_save)
    body = {"voices": ["pf_dora"], "name": "pf_mix"}

    assert client.post("/v1/voices/save-combined", json=body).status_code == 500
    assert sorted(p.name for p in voices_dir.iterdir()) == ["pf_dora.pt", "pm_alex.pt"]


async def test_loaded_voice_is_still_spoken_after_its_file_is_gone(backend, tmp_path):
    path = tmp_path / "af_mix.pt"
    torch.save(torch.ones(3), path)
    await backend._get_voice_tensor(str(path))
    path.unlink()

    assert (await backend._get_voice_tensor(str(path))).sum() == 3
