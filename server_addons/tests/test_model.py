"""The replaced layers against the original ones, with no model file."""

import inspect
from types import SimpleNamespace

import pytest
import torch
from kokoro import istftnet
from torch.nn.utils import weight_norm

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


def spread_like_the_real_ones(alpha):
    """The voice model has 9216 of them, from -0.026 to 2.33, some near zero."""
    alpha.uniform_(0.05, 2.4)
    alpha[0, :4, 0] = torch.tensor([-9.476e-05, 0.0014, -0.026, 0.01])


def block(module, channels, kernel):
    torch.manual_seed(channels + kernel)
    made = module.AdaINResBlock1(channels, kernel, (1, 3, 5), 128).eval()
    with torch.no_grad():
        for name, value in made.named_parameters():
            if "alpha" in name:
                spread_like_the_real_ones(value)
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


def test_smallest_real_alpha_keeps_its_precision(original):
    layer = original.AdaIN1d(128, 128)
    alpha = torch.full((1, 128, 1), -9.476e-05)
    sound, style = torch.randn(1, 128, 700) * 3, torch.randn(1, 128)
    with torch.no_grad():
        y = layer(sound, style)
        expected = y + (1 / alpha) * torch.sin(alpha * y) ** 2
        given = model._style_then_snake(sound, layer, alpha, style)
    assert (given - expected).norm() < 1e-5 * expected.norm()


def test_each_item_of_a_batch_keeps_its_own_style(original):
    before, after = block(original, 128, 3), block(istftnet, 128, 3)
    sound = torch.randn(3, 128, 500) * torch.tensor([0.1, 1, 10])[:, None, None]
    style = torch.randn(3, 128)
    with torch.no_grad():
        expected, given = before(sound, style), after(sound, style)
    for one, other in zip(given, expected):
        assert (one - other).norm() < 1e-4 * other.norm()


def test_statistics_stay_in_32_bits(original):
    before, after = block(original, 128, 3), block(istftnet, 128, 3)
    sound, style = torch.randn(1, 128, 500), torch.randn(1, 128)
    with torch.no_grad(), torch.autocast("cpu", dtype=torch.bfloat16):
        expected, given = before(sound, style), after(sound, style)
    assert given.dtype == expected.dtype == torch.float32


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


@pytest.fixture
def load(monkeypatch, tmp_path):
    """Loads, through the backend of the server, a small model with these layers."""
    (tmp_path / "config.json").touch()

    async def found(_):
        return str(tmp_path / "model.pth")

    monkeypatch.setattr("api.src.inference.kokoro_v1.paths.get_model_path", found)
    backend = KokoroV1()
    backend._device = "cpu"

    async def load_with(make):
        monkeypatch.setattr("api.src.inference.kokoro_v1.KModel", lambda **_: make())
        await backend.load_model("model.pth")
        return backend

    return load_with


async def test_every_load_prepares_all_the_weights(load):
    def make():
        return torch.nn.Sequential(
            block(istftnet, 128, 3), weight_norm(torch.nn.ConvTranspose1d(8, 8, 4))
        )

    for _ in range(2):
        backend = await load(make)
        assert not any(m._forward_pre_hooks for m in backend._model.modules())
        backend.unload()


async def test_load_fails_when_the_weights_cannot_be_prepared(load):
    with pytest.raises(RuntimeError, match="weights"):
        await load(lambda: torch.nn.Conv1d(4, 4, 3))


# --- start ---------------------------------------------------------------


@pytest.mark.parametrize(
    "module, name",
    [
        (module, name)
        for module, layers in model._WRITTEN_FOR.items()
        for name in layers
    ],
)
def test_start_stops_when_a_layer_changed(monkeypatch, module, name):
    class Changed(torch.nn.Module):
        def forward(self, x, s):
            return x

    own_forward = Changed.forward
    monkeypatch.setattr(module, name, Changed)
    with pytest.raises(RuntimeError, match=name):
        model.install()
    assert Changed.forward is own_forward


def test_start_names_the_layer_when_its_source_is_missing(monkeypatch):
    def missing(_):
        raise OSError("could not get source code")

    monkeypatch.setattr(inspect, "getsource", missing)
    with pytest.raises(RuntimeError, match="AdaIN1d"):
        model.install()


@pytest.mark.parametrize(
    "module, name",
    [
        (module, name)
        for module, layers in model._WRITTEN_FOR.items()
        for name in layers
    ],
)
def test_start_names_a_layer_that_is_gone(monkeypatch, module, name):
    monkeypatch.delattr(module, name)
    with pytest.raises(RuntimeError, match=name):
        model.install()
