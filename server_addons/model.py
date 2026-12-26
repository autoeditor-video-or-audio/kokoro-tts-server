"""The same voice with less work per sentence.

The blocks of the sound generator, in the `kokoro` package, go over the whole
signal many times, and their weights are rebuilt on every sentence. Here the
result is computed in fewer passes, and the weights are built once per load.
"""

from __future__ import annotations

import hashlib
import inspect

import torch
from kokoro import istftnet
from torch.nn.utils.weight_norm import WeightNorm, remove_weight_norm

# Source of the layers this module was written for, in kokoro 0.9.4
_WRITTEN_FOR = {
    "AdaIN1d": "c7668bf40d8c5d307c08d681766a7b4aaedde09ccf441d06d6795ea0c7d54485",
    "AdaINResBlock1": "d2411f868f90330fff725ada4bc061619372e80d28ebb275b0ac96aea9680aff",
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
    for name, expected in _WRITTEN_FOR.items():
        try:
            source = inspect.getsource(getattr(istftnet, name))
        except (AttributeError, OSError):
            source = ""
        if hashlib.sha256(source.encode()).hexdigest() != expected:
            raise RuntimeError(
                f"the code of {name} in the kokoro package is not the expected one: "
                "review server_addons/model.py"
            )
    istftnet.AdaINResBlock1.forward = _block_forward
