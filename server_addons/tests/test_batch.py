"""A group of sentences against the same sentences one by one, with no model file."""

import pytest
import torch
from kokoro import KModel

from server_addons import (
    batch,
    main,  # noqa: F401  it installs the replacements
    model,
)

# The shape of the real model where the sound is made, and small before that
CONFIG = {
    "vocab": {},
    "n_token": 178,
    "hidden_dim": 512,
    "style_dim": 128,
    "n_layer": 1,
    "max_dur": 50,
    "dropout": 0.2,
    "text_encoder_kernel_size": 5,
    "n_mels": 80,
    "plbert": {
        "hidden_size": 32,
        "embedding_size": 16,
        "num_attention_heads": 2,
        "intermediate_size": 64,
        "max_position_embeddings": 512,
        "num_hidden_layers": 1,
    },
    "istftnet": {
        "upsample_kernel_sizes": [20, 12],
        "upsample_rates": [10, 6],
        "gen_istft_hop_size": 5,
        "gen_istft_n_fft": 20,
        "resblock_dilation_sizes": [[1, 3, 5], [1, 3, 5], [1, 3, 5]],
        "resblock_kernel_sizes": [3, 7, 11],
        "upsample_initial_channel": 512,
    },
}
SAMPLES_PER_FRAME = 600


@pytest.fixture(scope="module")
def voice_model(tmp_path_factory):
    no_weights = tmp_path_factory.mktemp("model") / "empty.pth"
    torch.save({}, no_weights)
    torch.manual_seed(3)
    made = KModel(repo_id="none", config=CONFIG, model=str(no_weights)).eval()
    with torch.no_grad():
        for name, value in made.named_parameters():
            if "alpha" in name:
                value.uniform_(0.05, 2.4)
                value[0, :4, 0] = torch.tensor([-9.476e-05, 0.0014, -0.026, 0.01])
        # a pitch around 150 Hz
        made.predictor.F0_proj.weight.mul_(20)
        made.predictor.F0_proj.bias.fill_(150)
        # about 5 frames for each phoneme, as in speech
        made.predictor.duration_proj.linear_layer.bias.fill_(-2.2)
    model.prepare(made)
    return made


@pytest.fixture(autouse=True)
def steady_source(voice_model, monkeypatch):
    """Two parts that `batch` only calls, replaced by ones that can be compared.

    The real ones add noise and turn a rounding error into another sound: the
    wave comes from a phase of thousands of radians, and an angle jumps from +pi
    to -pi. The sound of the real model is measured apart, on an image.
    """
    noise = torch.randn(400_000, generator=torch.Generator().manual_seed(7))

    def source(pitch):
        return noise[: pitch.shape[1], None] * pitch / 150, None, None

    monkeypatch.setattr(voice_model.decoder.generator.m_source, "forward", source)
    monkeypatch.setattr(torch, "angle", lambda x: x.imag / (x.abs() + 0.1))


def sentence(length, speed, seed=0):
    source = torch.Generator().manual_seed(seed + length)
    tokens = torch.randint(1, 178, (length,), generator=source)
    tokens[0] = tokens[-1] = 0
    return batch.Sentence(tokens, torch.randn(1, 256, generator=source), speed)


def difference(given, expected):
    return float((given - expected).norm() / expected.norm())


@pytest.mark.parametrize(
    "shapes",
    [
        [(12, 1), (31, 1), (20, 1)],  # lengths
        [(20, 0.5), (20, 4), (20, 1)],  # speeds
        [(3, 1), (40, 1)],  # one phoneme beside a long one
        [(18, 1), (18, 1)],  # nothing to fill
    ],
)
def test_group_gives_what_each_sentence_gives_alone(voice_model, shapes):
    group = [sentence(*shape, seed=i) for i, shape in enumerate(shapes)]
    alone = [batch.speak_one(voice_model, one) for one in group]
    together = batch.speak_together(voice_model, group)

    assert len(together) == len(group)
    for (audio, durations), (expected, expected_durations) in zip(together, alone):
        assert torch.equal(durations, expected_durations)
        assert audio.shape == expected.shape
        assert len(audio) == SAMPLES_PER_FRAME * int(durations.sum())
        assert audio.dtype == torch.float32
        assert difference(audio, expected) < 1e-3  # 60 dB
        # the end is where the empty space would show
        end = SAMPLES_PER_FRAME
        assert difference(audio[-end:], expected[-end:]) < 1e-3
        assert difference(audio[-10:], expected[-10:]) < 1e-2


def test_order_of_the_group_does_not_matter(voice_model):
    group = [sentence(12, 1, 1), sentence(31, 1, 2)]
    first, second = batch.speak_together(voice_model, group)
    second_too, first_too = batch.speak_together(voice_model, group[::-1])
    assert difference(first_too[0], first[0]) < 1e-3
    assert difference(second_too[0], second[0]) < 1e-3


def test_sentence_alone_is_what_the_package_gives(voice_model):
    one = sentence(15, 1)
    audio, durations = batch.speak_one(voice_model, one)
    expected, expected_durations = voice_model.forward_with_tokens(
        one.tokens[None], one.style, one.speed
    )
    assert torch.equal(audio, expected)
    assert torch.equal(durations, expected_durations)


def test_nothing_is_kept_between_groups(voice_model):
    one = sentence(15, 1)
    before, _ = batch.speak_one(voice_model, one)
    batch.speak_together(voice_model, [sentence(15, 1, 5), sentence(29, 1, 6)])
    after, _ = batch.speak_one(voice_model, one)
    assert torch.equal(before, after)
