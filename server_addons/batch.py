"""Several sentences in one pass of the model, each as if it were alone.

`KModel` accepts one sentence. In a group the shorter ones are followed by empty
space, which its normalisation layers would take into their statistics, and
which would replace the edge that each layer expects at the end of a sentence.
So the parts that see time are computed here, with a mask. The others are
called as they are.
"""

from __future__ import annotations

from typing import NamedTuple

import torch
import torch.nn.functional as F
from torch.nn.utils.rnn import pack_padded_sequence, pad_packed_sequence


class Sentence(NamedTuple):
    tokens: torch.Tensor  # phonemes as numbers, with the 0 at both ends
    style: torch.Tensor  # 1 x 256
    speed: float


class _Extent(NamedTuple):
    """Where each sentence of the group has something, at one time scale."""

    mask: torch.Tensor  # group x 1 x time
    count: torch.Tensor  # group x 1 x 1


def _extent(lengths, longest, dtype=torch.float32) -> _Extent:
    steps = torch.arange(longest, device=lengths.device)
    mask = (steps < lengths[:, None])[:, None]
    return _Extent(mask.to(dtype), lengths[:, None, None].float())


@torch.inference_mode()
def speak_one(model, sentence: Sentence):
    """Audio and durations, by the code of the package."""
    audio, durations = model.forward_with_tokens(
        sentence.tokens[None].to(model.device),
        sentence.style.to(model.device),
        sentence.speed,
    )
    return audio.cpu(), durations.cpu()


@torch.inference_mode()
def speak_together(model, sentences: list[Sentence]):
    """Audio and durations of each sentence. The order is kept."""
    device, predictor = model.device, model.predictor
    sizes = torch.tensor([len(s.tokens) for s in sentences])
    most = int(sizes.max())
    tokens = torch.zeros(len(sentences), most, dtype=torch.long)
    for row, sentence in zip(tokens, sentences):
        row[: len(sentence.tokens)] = sentence.tokens
    tokens = tokens.to(device)
    empty = torch.arange(most, device=device) >= sizes.to(device)[:, None]
    voice = torch.cat([s.style for s in sentences]).to(device)
    timbre, style = voice[:, :128], voice[:, 128:]

    # how long each phoneme lasts
    text = model.bert_encoder(model.bert(tokens, attention_mask=(~empty).int()))
    text = predictor.text_encoder(text.transpose(-1, -2), style, sizes, empty)
    lasting = predictor.duration_proj(_recurrent(predictor.lstm, text, sizes, most))
    speed = torch.tensor([float(s.speed) for s in sentences], device=device)
    durations = torch.sigmoid(lasting).sum(-1) / speed[:, None]
    durations = torch.round(durations).clamp(min=1).long().masked_fill(empty, 0)
    durations_there = durations.cpu()
    frames_there = durations_there.sum(1)
    frames, longest = frames_there.to(device), int(frames_there.max())

    # which phoneme each frame belongs to
    ends = durations.cumsum(1)
    step = torch.arange(longest, device=device).repeat(len(sentences), 1)
    owner = torch.searchsorted(ends, step, right=True).clamp(max=most - 1)[:, None]
    here = _extent(frames, longest)

    def by_frame(x):
        return x.gather(2, owner.expand(-1, x.shape[1], -1)) * here.mask

    # pitch and loudness
    drawn = by_frame(text.transpose(-1, -2)).transpose(-1, -2)
    shared = _recurrent(predictor.shared, drawn, frames_there, longest)
    twice = _extent(2 * frames, 2 * longest)
    pitch = _curve(predictor.F0, predictor.F0_proj, shared, style, here, twice)
    loudness = _curve(predictor.N, predictor.N_proj, shared, style, here, twice)

    sound = by_frame(model.text_encoder(tokens, sizes, empty))
    # 16 bits only here, where nearly all the work is
    half = torch.float16 if device.type == "cuda" else torch.float32
    with torch.autocast(device.type, dtype=half, enabled=half is torch.float16):
        audio = _decode(
            model.decoder, sound, pitch, loudness, timbre, frames, longest, half
        )
    audio = audio.cpu()
    per_frame = audio.shape[1] // longest
    return [
        (audio[i, : per_frame * int(frames_there[i])].clone(), row[:size].clone())
        for i, (row, size) in enumerate(zip(durations_there, sizes.tolist()))
    ]


def _recurrent(layer, x, lengths, longest):
    packed = pack_padded_sequence(x, lengths, batch_first=True, enforce_sorted=False)
    x, _ = layer(packed)
    return pad_packed_sequence(x, batch_first=True, total_length=longest)[0]


def _curve(blocks, projection, x, style, here, twice):
    x = x.transpose(-1, -2)
    for block in blocks:
        after = here if block.upsample_type == "none" else twice
        x = _residual_block(block, x, style, here, after)
        here = after
    return projection(x) * here.mask


def _styled(x, layer, style, extent):
    """`AdaIN1d` over what each sentence has. Statistics are in 32 bits."""
    norm, dtype = layer.norm, x.dtype
    gamma, beta = layer.fc(style).float().unsqueeze(-1).chunk(2, dim=1)
    y = x * extent.mask
    mean = y.sum(-1, keepdim=True, dtype=torch.float32) / extent.count
    y.sub_(mean.to(dtype)).mul_(extent.mask)
    size = torch.linalg.vector_norm(y, dim=-1, keepdim=True, dtype=torch.float32)
    variance = size**2 / extent.count
    scale = (1 + gamma) * norm.weight[:, None] * torch.rsqrt(variance + norm.eps)
    shift = (1 + gamma) * norm.bias[:, None] + beta
    return y.mul_(scale.to(dtype)).add_(shift.to(dtype))


def _residual_block(block, x, style, here, after):
    """`AdainResBlk1d`. `after` differs from `here` when the block doubles the time."""
    y = block.actv(_styled(x, block.norm1, style, here)) * here.mask
    # doubling adds its bias past the end too
    y = block.conv1(block.pool(y) * after.mask)
    y = block.conv2(block.actv(_styled(y, block.norm2, style, after)) * after.mask)
    return (y + block._shortcut(x)) * 0.5**0.5


def _sound_block(block, x, style, here):
    """`AdaINResBlock1`."""

    def snake(x, layer, alpha):
        y = _styled(x, layer, style, here)
        alpha = alpha.to(y.dtype)
        wave = (y * alpha).sin_().square_()
        return y.addcmul_(wave, 1 / alpha).mul_(here.mask)

    for c1, c2, n1, n2, a1, a2 in zip(
        block.convs1,
        block.convs2,
        block.adain1,
        block.adain2,
        block.alpha1,
        block.alpha2,
    ):
        x = c2(snake(c1(snake(x, n1, a1)), n2, a2)) + x
    return x


def _decode(decoder, sound, pitch, loudness, style, frames, longest, dtype):
    """`Decoder` and its `Generator`, up to the audio."""
    here = _extent(frames, longest, dtype)
    twice = _extent(2 * frames, 2 * longest, dtype)
    low, high = decoder.F0_conv(pitch), decoder.N_conv(loudness)
    x = torch.cat([sound, low, high], 1)
    x = _residual_block(decoder.encode, x, style, here, here)
    beside = decoder.asr_res(sound)
    for block in decoder.decode:
        # the last one doubles the time, and nothing comes after it
        after = here if block.upsample_type == "none" else twice
        x = torch.cat([x, beside, low, high], 1)
        x = _residual_block(block, x, style, here, after)

    generator = decoder.generator
    hop = generator.stft.hop_length
    steps, last = 2 * frames, 2 * longest  # of the sound so far, per sentence
    rates = [up.stride[0] for up in generator.ups]
    fine = 2 * rates[0] * rates[1]  # steps of the last scale in one frame
    end = _extent(fine * frames + 1, fine * longest + 1, dtype)
    source = _source(generator, pitch, fine * hop * frames, fine * hop * longest)
    source = source * end.mask

    extent = twice
    for i, up in enumerate(generator.ups):
        x = up(F.leaky_relu(x, 0.1) * extent.mask)
        steps, last = steps * rates[i], last * rates[i]
        if i == len(rates) - 1:
            x, extent = generator.reflection_pad(x), end
        else:
            extent = _extent(steps, last, dtype)
        beside = generator.noise_convs[i](source)
        x = x + _sound_block(generator.noise_res[i], beside, style, extent)
        kernels = generator.num_kernels
        blocks = generator.resblocks[i * kernels : (i + 1) * kernels]
        x = sum(_sound_block(block, x, style, extent) for block in blocks) / kernels
    x = generator.conv_post(F.leaky_relu(x) * end.mask)
    return _to_audio(generator.stft, x, end.mask, fine * hop * frames)


def _source(generator, pitch, samples, longest):
    """What the voice is made from, as the spectrum of a wave at the pitch."""
    stft = generator.stft
    window, half = stft.window.to(pitch.device), stft.filter_length // 2
    with torch.autocast(pitch.device.type, enabled=False):
        wave, _, _ = generator.m_source(generator.f0_upsamp(pitch).transpose(1, 2))
        wave = wave.squeeze(-1) * _extent(samples, longest).mask[:, 0]
        # alone, the end of a sentence is followed by its reflection
        wave = F.pad(wave, (0, half))
        k = torch.arange(half, device=pitch.device)
        end = samples[:, None]
        wave = wave.scatter(1, end + k, wave.gather(1, end - 2 - k))
        wave = F.pad(wave[:, None], (half, 0), mode="reflect")[:, 0]
        spectrum = torch.stft(
            wave,
            stft.filter_length,
            stft.hop_length,
            stft.win_length,
            window=window,
            center=False,
            return_complex=True,
        )
        return torch.cat([torch.abs(spectrum), torch.angle(spectrum)], 1)


def _to_audio(stft, x, mask, samples):
    window, hop = stft.window.to(x.device), stft.hop_length
    half = stft.filter_length // 2
    with torch.autocast(x.device.type, enabled=False):
        x, mask = x.float(), mask.float()
        size, phase = torch.exp(x[:, : half + 1]), torch.sin(x[:, half + 1 :])
        audio = torch.istft(
            torch.polar(size, phase) * mask,
            stft.filter_length,
            hop,
            stft.win_length,
            window=window,
        )
        # The last samples were divided by the windows of steps that a sentence
        # alone does not have. Windows that reach each sample, all and existing:
        reach = (window**2).view(-1, hop).flip(0).cumsum(0).flip(0)
        existing = reach.flatten()[:half]
        fix = reach[0].repeat(half // hop) / existing
        fix = torch.where(samples[:, None] < audio.shape[1], fix, 1.0)
        place = samples[:, None] - half + torch.arange(half, device=x.device)
        return audio.scatter(1, place, audio.gather(1, place) * fix)
