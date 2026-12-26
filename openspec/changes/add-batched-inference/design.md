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
  nearest to it in expected length, up to 8 and up to a limit on the padded
  size. The expected length is the number of phonemes divided by the speed: a
  sentence at speed 0.5 gives twice the audio of the same one at speed 1.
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
  to its own request, where the retry of upstream still applies.
- **Constants, not settings.** The prototype measured the size of a group, 8. It
  counted its limit on the padded size in phonemes, at speed 1 only, so the
  limit is measured again in expected length, with slow speech included.
- **One lock for the phoneme library.** Upstream asks it for some word times, in
  Portuguese and others, from the event loop. On a GPU the phonemes of the next
  sentence can be under way at that moment, and the library does not accept two
  threads. Both take the same lock, held for the phonemes of one text at most.

## Alternatives not taken

- A process of its own for the model: no gain with two instances, more memory
  and new ways to fail.
- Waiting a few milliseconds to form larger groups: it delays who is alone, and
  under load the sentences are already waiting.
- Groups on the CPU: no gain measured.

## Risks

- The empty space leaks into the sound. A test compares groups of mixed lengths
  with the same sentences one by one, with fixed noise.
- Upstream clears the memory of the card, and waits for it in the event loop,
  before a sentence when more than 0.8 GB is in use. A group can pass that. The
  load test counts it, and the threshold is raised at the start if it happens.
- An update of the `kokoro` package changes one of the parts. The start check
  names it.
