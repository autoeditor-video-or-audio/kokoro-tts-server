"""The same voice with less work per sentence.

The blocks of the sound generator, in the `kokoro` package, go over the whole
signal many times, and their weights are rebuilt on every sentence. Here the
result is computed in fewer passes, and the weights are built once per load.
"""

from __future__ import annotations

import hashlib
import inspect

import kokoro
import torch
from kokoro import istftnet, modules
from torch.nn.utils.weight_norm import WeightNorm, remove_weight_norm

# Source of what this module replaces, and of what `batch.py` computes by itself,
# in kokoro 0.9.4
_WRITTEN_FOR = {
    istftnet: {
        "AdaIN1d": "c7668bf40d8c5d307c08d681766a7b4aaedde09ccf441d06d6795ea0c7d54485",
        "AdaINResBlock1": "d2411f868f90330fff725ada4bc061619372e80d28ebb275b0ac96aea9680aff",
        "AdainResBlk1d": "aebc67d345af648a356c32090ee3b69bf83b7d7514900adf316f0acfe4a08a4e",
        "Decoder": "1fc200f283350b401bd6955369e037f1f4556adc64709e733772eaf61a6be393",
        "Generator": "0b8c9e1f35c42db5b93ec053feb7fcdd50b623250bb5591ee13ff220bad74658",
        "SineGen": "64464e15da97ff769bf559c92c59ee154c4d2c8ff0a098e6ae90d5ed018cd06e",
        "SourceModuleHnNSF": "ff9b5b918e3f1d26f599fb262bcd14a2e959d9937d2a03cbe1d9875a61187e10",
        "TorchSTFT": "ddcf0b1c099f15ec4b9267a603d1254dec6f47e10bf2f443da647fc19a314f10",
    },
    modules: {
        "TextEncoder": "54ba04984c7c3cb968dbbb94d0e4231ef6cbc88bd9ef5e190ae144d36e086388",
        "DurationEncoder": "6078039eb1fabb57c12147d4b4ac782a7b4a091612292c7a493575da419306a2",
        "ProsodyPredictor": "8f6fd097360b7ff0e5612a164fd0fa3b0a990326a4e8879b36edd7581fd6930f",
    },
    kokoro.model: {
        "KModel": "e1394c15bc84ccce2dc2f645b81207101c48332b191b9b75e818e35d14ecfafa",
    },
    kokoro.pipeline: {
        "KPipeline": "65ca15c762a67d4f29f1212675d20e8643fa8405f9b5e9647989f778725bca19",
    },
}


def _style_then_snake(x, style_layer, alpha, style):
    """`AdaIN1d` followed by `y + sin(alpha * y)^2 / alpha`, always in 32 bits."""
    norm = style_layer.norm
    gamma, beta = style_layer.fc(style).float().unsqueeze(-1).chunk(2, dim=1)
    x = x.float()
    y = x - x.mean(-1, keepdim=True)
    variance = torch.linalg.vector_norm(y, dim=-1, keepdim=True) ** 2 / x.shape[-1]
    scale = (1 + gamma) * norm.weight[:, None] * torch.rsqrt(variance + norm.eps)
    y.mul_(scale).add_((1 + gamma) * norm.bias[:, None] + beta)
    wave = (y * alpha).sin_().square_()
    return y.addcmul_(wave, 1 / alpha)


def _block_forward(self, x, s):
    for c1, c2, n1, n2, a1, a2 in zip(
        self.convs1, self.convs2, self.adain1, self.adain2, self.alpha1, self.alpha2
    ):
        y = c1(_style_then_snake(x, n1, a1, s))
        x = c2(_style_then_snake(y, n2, a2, s)) + x
    return x


def prepare(model: torch.nn.Module) -> None:
    """Build the weights once, instead of on every sentence."""
    layers = [
        layer
        for layer in model.modules()
        if any(isinstance(h, WeightNorm) for h in layer._forward_pre_hooks.values())
    ]
    if not layers:
        raise RuntimeError(
            "the kokoro package no longer normalises its weights as expected: "
            "review server_addons/model.py"
        )
    for layer in layers:
        remove_weight_norm(layer)


def install() -> None:
    """Replace the block, or stop the start when its code is another one."""
    for module, layers in _WRITTEN_FOR.items():
        for name, expected in layers.items():
            try:
                source = inspect.getsource(getattr(module, name))
            except (AttributeError, OSError):
                source = ""
            if hashlib.sha256(source.encode()).hexdigest() != expected:
                raise RuntimeError(
                    f"the code of {name} in the kokoro package is not the expected "
                    "one: review server_addons/model.py and server_addons/batch.py"
                )
    istftnet.AdaINResBlock1.forward = _block_forward
