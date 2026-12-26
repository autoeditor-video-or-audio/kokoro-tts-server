# Design

## Decisions

- **Replace one method, not the model.** `AdaINResBlock1.forward`, from the
  `kokoro` package, holds the repeated work. The replacement keeps the
  parameters, so the weights load as before.
- **Same maths, fewer passes.** The normalisation, its own scale and the scale
  and shift of the style become one multiplication and one addition, and the
  work is done in place. Mean and variance stay in 32-bit floats.
- **Keep the sine of `sin²(ax)/a`.** The prototype used the equal
  `(1 − cos(2ax)) / 2a`. A few of the 9216 values of `a` in the model are close
  to zero, the smallest being 0.00009, and there the subtraction loses
  precision. The sine takes as many passes and does not.
- **Prepare the weights after `KokoroV1.load_model`.** Every load goes through
  it: the start, `/dev/reload` and the reload after an idle unload.
- **Compare the source of the replaced layers with a known hash.** `engine.py`
  checks that a replaced name exists. A changed formula would keep its name, and
  the replacement would then change the sound without an error. A load that
  finds no weights to prepare fails too, because it means that the package
  now stores them in another way.

## Relation to an earlier decision

`update-request-handling` left out the removal of the weight normalisation
because it brought no gain that could be told from noise. That still holds for
sentences of medium length. In alternating pairs on a CPU, on a sentence of
2 s, it gave 1.06 times alone, with a wide spread (0.98 to 1.13), and both
changes gave 1.09 and 1.11 times in two sessions.

## Alternatives not taken

- OpenVINO: 1205 ms against 1046 ms in the same precision, in single runs, and
  a dependency of 180 MB.
- Reduced precision on the CPU: faster still, with a larger difference in the
  sound. It is a decision of its own.

## Risks

- A small mistake changes the sound without an error. A test compares the
  replaced block with the original one, and the images are compared with fixed
  noise.
