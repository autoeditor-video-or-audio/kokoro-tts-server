# Design

## Decisions

- **One queue of sentences, not one thread per request.** The prototype kept a
  thread waiting for each request. Here a sentence goes through two workers of
  one thread each: the first turns text into phonemes, the second runs the
  model. The pipeline of the `kokoro` package receives an object in place of the
  model, which only notes what it was asked to speak. The audio, the durations
  and the word times are filled in afterwards.
- **A sentence is a future.** Each one can be cancelled until its group is
  taken. That is how a client that left is skipped today, so the same code
  serves both paths.
- **The oldest sentence is always in the next group.** The others are the
  nearest to it in expected length, up to 8, up to a limit on the padded size,
  and never more than three times as long as the shortest. The expected length
  is the number of phonemes divided by the speed: a sentence at speed 0.5 gives
  twice the audio of the same one at speed 1. Above speed 2 it stops falling,
  because a phoneme lasts one step at least.
- **Its own function for a group.** The model accepts one sentence, and its
  normalisation layers would take the empty space after the shorter ones into
  their statistics. `batch.py` calls the parts of the model with a mask, and
  gives each end of a sentence what it would have alone. It replaces no method
  and keeps nothing between calls.
- **16 bits only in the sound generator, and only in groups.** Durations, pitch
  and the statistics of the normalisation stay in 32 bits. A sentence alone goes
  through the same code as today.
- **A group that fails is spoken one by one.** This covers the memory of the
  card and any error that one sentence causes. The error of a sentence alone goes
  to its own request, where the retry of upstream still applies. An error keeps
  none of the memory it was using, and a card that cannot be cleaned does not
  leave anyone without an answer.
- **A chunk is delivered when all of its sentences are spoken.** This is what
  happens today. The model can be unloaded as soon as whoever listens stops, so
  nothing may be left in the queue by then.
- **Constants, not settings.** The prototype measured the size of a group, 8. It
  counted its limit on the padded size in phonemes, at speed 1 only. Measured
  again in expected length, at speeds 0.5 and 1, the same limit holds: about a
  quarter of a second and 2 GB of video memory for the largest group.
- **One lock for the phoneme library.** Upstream asks it for some word times, in
  Portuguese and others, from the event loop. On a GPU the phonemes of the next
  sentence can be under way at that moment, and the library does not accept two
  threads. Both take the same lock, held for the phonemes of one text at most:
  the word times keep it for all of their words.
- **No memory check before a sentence, on a GPU.** Upstream clears the memory of
  the card, and waits for it in the event loop, when more than 0.8 GB is in use.
  A group of 8 passes that from 80 phonemes on, so each request that arrives
  would stop the server until the group ends. The queue clears the memory when
  it is short.

- **Limits for what PyTorch keeps, on a GPU.** Every group has a size of its own,
  and PyTorch keeps something for each. The first run of 30 minutes grew all the
  way, to 2.7 GB of memory and 3.5 GB of video memory. Three limits: 2,000 plans of convolutions instead of 10,000,
  `expandable_segments`, so that video memory is not left in pieces that fit
  nothing else, and 100 plans of the Fourier transform instead of 4,096. PyTorch
  reads the first two from the environment, so they are in the GPU image. The
  third is set when the model loads. The image with and without the first two,
  alternating, gave the same: 23.5 short requests per second at 12 at once, the
  median of three runs each. The third was only measured as part of the whole.

## Alternatives not taken

- A process of its own for the model: no gain with two instances, more memory
  and new ways to fail.
- Waiting a few milliseconds to form larger groups: it delays who is alone, and
  under load the sentences are already waiting.
- Groups on the CPU: no gain measured.

## Risks

- The empty space leaks into the sound. A test compares groups of mixed lengths
  with the same sentences one by one, with fixed noise.
- The memory that PyTorch keeps for later grows without the check of upstream.
  The run of 30 minutes watches it, and found it: see the next decision.
- An update of the `kokoro` package changes one of the parts. The start check
  names it.
