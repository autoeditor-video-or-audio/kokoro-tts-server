"""The replaced layers against the original ones, with no model file."""

import inspect
from types import SimpleNamespace

import pytest
import torch
from kokoro import istftnet

from api.src.inference.kokoro_v1 import KokoroV1
from server_addons import (
    main,  # noqa: F401  it installs the replacements
    model,
)


@pytest.fixture(scope="module")
def original():
    """A second copy of the package's module, which nothing has replaced."""
    source = inspect.getsource(istftnet)
    module = {"__name__": "original_istftnet"}
    exec(compile(source, istftnet.__file__, "exec"), module)  # noqa: S102
    return SimpleNamespace(**module)


def block(module, channels, kernel):
    torch.manual_seed(channels + kernel)
    made = module.AdaINResBlock1(channels, kernel, (1, 3, 5), 128).eval()
    with torch.no_grad():
        for name, value in made.named_parameters():
            if "alpha" in name:
                value.uniform_(0.2, 8)
            elif name.endswith(("norm.weight", "norm.bias")):
                value.uniform_(0.5, 1.5)
    return made


# --- same sound ----------------------------------------------------------


@pytest.mark.parametrize("channels", [256, 128])
@pytest.mark.parametrize("kernel", [3, 7, 11])
@pytest.mark.parametrize("offset", [0, 30])
def test_block_gives_the_original_output(original, channels, kernel, offset):
    before = block(original, channels, kernel)
    after = block(istftnet, channels, kernel)
    after.load_state_dict(before.state_dict())
    sound, style = torch.randn(1, channels, 700) * 3 + offset, torch.randn(1, 128)
    untouched = sound.clone()
    with torch.no_grad():
        expected = before(sound, style)
        model.prepare(after)
        given = after(sound, style)

    assert istftnet.AdaINResBlock1.forward is not original.AdaINResBlock1.forward
    assert given.dtype == expected.dtype
    # 80 dB, stricter than the 60 dB asked from the whole model
    assert (given - expected).norm() < 1e-4 * expected.norm()
    assert torch.equal(sound, untouched)


def test_silence_stays_finite(original):
    before, after = block(original, 128, 3), block(istftnet, 128, 3)
    silence, style = torch.zeros(1, 128, 200), torch.randn(1, 128)
    with torch.no_grad():
        expected, given = before(silence, style), after(silence, style)
    assert torch.isfinite(given).all()
    torch.testing.assert_close(given, expected, atol=1e-3, rtol=1e-3)


# --- weights prepared once -----------------------------------------------


def test_prepared_weights_are_the_same_and_no_longer_rebuilt():
    layers = block(istftnet, 128, 3)
    layers.convs1[0](torch.randn(1, 128, 20))  # builds the weight
    before = layers.convs1[0].weight.detach().clone()
    model.prepare(layers)
    assert not [name for name, _ in layers.named_parameters() if "weight_g" in name]
    assert not layers.convs1[0]._forward_pre_hooks
    torch.testing.assert_close(layers.convs1[0].weight, before)


def test_model_without_the_expected_weights_is_refused():
    with pytest.raises(RuntimeError, match="weight"):
        model.prepare(torch.nn.Conv1d(4, 4, 3))


async def test_every_load_prepares_the_weights(monkeypatch, tmp_path):
    class SmallModel(torch.nn.Module):
        def __init__(self, **_):
            super().__init__()
            self.layer = block(istftnet, 128, 3)

    (tmp_path / "config.json").touch()

    async def found(_):
        return str(tmp_path / "model.pth")

    monkeypatch.setattr("api.src.inference.kokoro_v1.KModel", SmallModel)
    monkeypatch.setattr("api.src.inference.kokoro_v1.paths.get_model_path", found)
    backend = KokoroV1()
    backend._device = "cpu"
    for _ in range(2):
        await backend.load_model("model.pth")
        assert not backend._model.layer.convs1[0]._forward_pre_hooks
        backend.unload()


# --- start ---------------------------------------------------------------


@pytest.mark.parametrize("name", ["AdaIN1d", "AdaINResBlock1"])
def test_start_stops_when_a_layer_changed(monkeypatch, name):
    class Changed(torch.nn.Module):
        pass

    monkeypatch.setattr(istftnet, name, Changed)
    with pytest.raises(RuntimeError, match=name):
        model.install()
