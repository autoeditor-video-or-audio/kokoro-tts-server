# Speak several waiting sentences together on the GPU

## Why

The server speaks one sentence at a time, even with many people waiting. With
short and medium sentences the GPU spends more than half of that time waiting
for the processor to send it small operations, and more instances only compete
for the same card. A prototype that speaks the waiting sentences together
carried 1.5 to 1.8 times more requests, and under heavy traffic the wait for the
first audio fell to less than half. Tracked in issue #18.

## What Changes

- On a GPU, when the model is free, it speaks the oldest waiting sentence
  together with others of similar length, up to 8. Nobody is held back to form
  a group, and a sentence that is alone is spoken as today.
- A group that fails, or does not fit in the memory of the card, is spoken one
  sentence at a time, so an error reaches only the sentence that caused it.
- The start check covers every part of the `kokoro` package that the fork now
  computes by itself.
- On a GPU, limits for what PyTorch keeps in memory for each size of audio.
- The CPU keeps the current path.

Not in this change: groups on the CPU, groups larger than 8, `torch.compile`, a
process of its own for the model, the number of instances, a release.

## Impact

- Affected specs: `kokoro-tts-server`
- Affected code: `server_addons/batch.py` (new), `server_addons/engine.py`,
  `server_addons/model.py`, `server_addons/tests/`, `README-fork.md`,
  `NOTICE-fork.md`, `Dockerfile.gpu`
- Memory: an instance used 2.0 to 2.3 GB in the prototype, against 1.6 to 1.9 GB,
  and about 1.7 GB of video memory against 1.2 GB.
