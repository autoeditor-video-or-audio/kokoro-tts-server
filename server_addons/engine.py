"""Keeps the upstream server answering while it speaks.

Upstream files are never patched, so this module replaces the functions
involved when the fork starts:

- the model runs on a thread of its own, and a client that reads slowly holds
  nobody back. A CPU speaks one sentence at a time, in order of arrival. A GPU
  speaks the ones that are waiting in groups (`batch.py`);
- encoding and phonemes leave the event loop free;
- a language is loaded once for the phoneme route;
- a voice replaced on disk is loaded again;
- the model does less work per sentence (`model.py`).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import threading
import traceback
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from contextlib import aclosing, nullcontext
from functools import lru_cache, wraps
from time import perf_counter
from typing import Any, Callable, Coroutine, Iterable, Optional

import anyio
import torch
from fastapi import APIRouter
from kokoro import KModel, KPipeline
from kokoro.pipeline import ALIASES

from api.src.core.config import settings
from api.src.inference import kokoro_v1
from api.src.inference.kokoro_v1 import KokoroV1
from api.src.routers import development
from api.src.services.audio import AudioService
from api.src.services.tts_service import TTSService
from api.src.structures.text_schemas import PhonemeRequest, PhonemeResponse
from server_addons import batch, model
from server_addons.limits import ClientLeft, client_left

logger = logging.getLogger(__name__)

# One worker each: the executor is the queue. The espeak library is not safe to
# use from several threads either, so phonemes take turns as well.
inference_executor = ThreadPoolExecutor(1, thread_name_prefix="inference")
text_executor = ThreadPoolExecutor(1, thread_name_prefix="text")  # with a GPU
phoneme_executor = ThreadPoolExecutor(1, thread_name_prefix="phonemes")
# Apart from the shared pool, which file reads need
encoding_executor = ThreadPoolExecutor(4, thread_name_prefix="encoding")

_REPLACED = (
    (TTSService, "_chunk_semaphore"),
    (TTSService, "generate_from_phonemes"),
    (KokoroV1, "_iterate_off_loop"),
    (KokoroV1, "_get_pipeline"),
    (KokoroV1, "_get_voice_tensor"),
    (KokoroV1, "forget_voice"),
    (KokoroV1, "load_model"),
    (KokoroV1, "_check_memory"),
    (kokoro_v1, "_espeak_word_timestamps"),
    (AudioService, "convert_audio"),
    (development, "KPipeline"),
    (development, "phonemize_text"),
)


async def run_in(
    executor: Executor,
    function: Callable,
    *args: Any,
    left: Optional[asyncio.Event] = None,
) -> Any:
    """Run in a thread. When cancelled, skip work not started, wait for work under way.

    Work that has not started when `left` is set is skipped too, with `ClientLeft`.
    """
    work = executor.submit(contextvars.copy_context().run, function, *args)
    return await _result_of(work, left)


async def _result_of(
    work: Future, left: Optional[asyncio.Event], others: Iterable[Future] = ()
) -> Any:
    """`others` is more work of the same client, skipped with this one."""
    leaving = asyncio.create_task(left.wait()) if left else None
    if leaving:
        # does nothing once the work has started
        leaving.add_done_callback(lambda _: [w.cancel() for w in (work, *others)])
    try:
        return await asyncio.wrap_future(work)
    except asyncio.CancelledError:
        for other in others:
            other.cancel()
        if not work.cancel():
            await _wait_for_end(work)
        elif left and left.is_set():
            raise ClientLeft from None
        raise
    finally:
        if leaving:
            leaving.cancel()


async def _wait_for_end(work) -> None:
    # shielded from anyio, which repeats a cancellation until the task ends
    with anyio.CancelScope(shield=True):
        while not work.done():
            try:
                await asyncio.wait([asyncio.wrap_future(work)])
            except asyncio.CancelledError:
                continue


def _finish(coroutine: Coroutine) -> Any:
    """Run an `async` function that never waits, outside the event loop."""
    try:
        coroutine.send(None)
    except StopIteration as end:
        return end.value
    coroutine.close()
    raise RuntimeError(f"{coroutine.__qualname__} now waits and cannot run in a thread")


async def _iterate_off_loop(self: KokoroV1, results):
    """One turn in the queue for the whole chunk, which is nearly always one result.

    Stepping the generator result by result would send the request to the end of
    the queue again only to find out that there is nothing left.
    """
    left = client_left.get()
    if left and left.is_set():
        raise ClientLeft
    if self._device == "cuda":
        async with aclosing(_iterate_in_groups(results, left)) as spoken:
            async for result in spoken:
                yield result
        return

    def speak():
        spoken = []
        with self._inference_lock:
            try:
                for result in results:
                    spoken.append(result)
            except Exception as error:
                return spoken, error
        return spoken, None

    spoken, error = await run_in(inference_executor, speak, left=left)
    for result in spoken:
        yield result
    if error:
        raise error


# --- groups of sentences, on a GPU -------------------------------------------

# Measured on an RTX 4080. Up to this room, in phonemes at speed 1 with the
# padding, a group takes about a quarter of a second and 2 GB of video memory.
# Larger ones gain little per sentence.
# lean: constants -> settings when a card of another size is used
MOST_TOGETHER = 8
ROOM = 1200
SIMILAR = 3  # the longest takes at most this many times as long as the shortest
phoneme_lock = threading.Lock()


# PyTorch keeps one for each size of audio, up to 4096, which take 0.28 GB. A new
# one takes less than a millisecond.
FFT_PLANS = 100


class _Waiting:
    """A sentence in the queue. Its future can be cancelled until it is taken."""

    def __init__(self, kokoro: KModel, sentence: batch.Sentence):
        self.kokoro = kokoro
        self.sentence = sentence
        self.work = Future()
        # Slow speech gives more audio for the same phonemes. Fast speech stops
        # giving less at about twice the speed: a phoneme lasts one step at least.
        self.size = len(sentence.tokens) / min(sentence.speed, 2)


class _GroupQueue:
    """Whoever has waited the longest speaks next, with others of similar size."""

    def __init__(self):
        self._waiting: list[_Waiting] = []
        self._lock = threading.Lock()

    def add(self, kokoro: KModel, sentence: batch.Sentence) -> Future:
        waiting = _Waiting(kokoro, sentence)
        with self._lock:
            self._waiting.append(waiting)
        # One turn for each sentence. Those of a group leave turns with nothing to do.
        inference_executor.submit(self._speak_next)
        return waiting.work

    def _take(self) -> list[_Waiting]:
        with self._lock:
            waiting = [w for w in self._waiting if not w.work.cancelled()]
            if not waiting:
                self._waiting = []
                return []
            oldest, *others = waiting
            group, largest, smallest = [oldest], oldest.size, oldest.size
            for other in sorted(others, key=lambda w: abs(w.size - oldest.size)):
                long, short = max(largest, other.size), min(smallest, other.size)
                if (
                    len(group) < MOST_TOGETHER
                    and (len(group) + 1) * long <= ROOM
                    and long <= SIMILAR * short
                ):
                    group.append(other)
                    largest, smallest = long, short
            self._waiting = [w for w in others if w not in group]
        return [w for w in group if w.work.set_running_or_notify_cancel()]

    def _speak_next(self) -> None:
        group = self._take()
        if len(group) > 1:
            try:
                sentences = [w.sentence for w in group]
                spoken = batch.speak_together(group[0].kokoro, sentences)
            except Exception as error:
                logger.warning(
                    "%d sentences are spoken one by one, together they failed: %s",
                    len(group),
                    repr(error),  # not the error, which whoever logs could keep
                )
            else:
                for waiting, result in zip(group, spoken):
                    waiting.work.set_result(result)
                return
            # after the error is gone, because it holds what was being computed
            self._free_memory()
        for waiting in group:
            try:
                result = batch.speak_one(waiting.kokoro, waiting.sentence)
            except Exception as error:
                # this one stays, in the answer
                traceback.clear_frames(error.__traceback__)
                waiting.work.set_exception(error)
                self._free_memory()
            else:
                waiting.work.set_result(result)

    @staticmethod
    def _free_memory() -> None:
        try:
            torch.cuda.empty_cache()
        except Exception as error:
            # the sentences that wait must still be answered
            logger.warning("the memory of the card was not freed: %r", error)


group_queue = _GroupQueue()


class _Notes:
    """In the place of the model, writes down what it is asked to speak."""

    device = torch.device("cpu")

    def __init__(self, kokoro: KModel):
        self._vocab = kokoro.vocab
        self._longest = kokoro.context_length
        self.sentence: Optional[batch.Sentence] = None

    def __call__(self, phonemes, style, speed=1, return_output=False):
        known = [self._vocab[p] for p in phonemes if p in self._vocab]
        if len(known) + 2 > self._longest:
            raise ValueError(f"{len(known)} phonemes are too many for one sentence")
        self.sentence = batch.Sentence(torch.tensor([0, *known, 0]), style, speed)
        return KModel.Output(audio=None)


class _PhonemesFirst:
    """A pipeline that only turns text into phonemes, when `_iterate_in_groups` asks."""

    def __init__(self, load: Callable[[], KPipeline], kokoro: KModel):
        self._load = load
        self._kokoro = kokoro

    def __call__(self, text, **kwargs):
        return self._later(lambda pipeline: pipeline, text, kwargs)

    def generate_from_tokens(self, tokens, **kwargs):
        return self._later(
            lambda pipeline: pipeline.generate_from_tokens, tokens, kwargs
        )

    def _later(self, method, text, kwargs):
        def write_down():
            speak = method(self._load())
            notes, noted = _Notes(self._kokoro), []
            try:
                with phoneme_lock:
                    for result in speak(text, **{**kwargs, "model": notes}):
                        noted.append((result, notes.sentence))
            except Exception as error:
                return self._kokoro, noted, error
            return self._kokoro, noted, None

        return write_down

    @property
    def g2p(self):
        return self._load().g2p  # upstream reads it after the first result


async def _iterate_in_groups(write_down, left):
    """The phonemes of the whole chunk, and then its sentences through the queue."""
    kokoro, noted, error = await run_in(text_executor, write_down, left=left)
    if left and left.is_set():
        raise ClientLeft
    works = [group_queue.add(kokoro, sentence) for _, sentence in noted]
    spoken = []
    try:
        for i, (result, _) in enumerate(noted):
            try:
                audio, durations = await _result_of(works[i], left, works[i + 1 :])
            except ClientLeft:
                raise
            except Exception as failure:
                error = failure
                break
            result.output = KModel.Output(audio=audio, pred_dur=durations)
            if result.tokens:
                KPipeline.join_timestamps(result.tokens, durations)
            spoken.append(result)
    finally:
        for work in [w for w in works if not w.cancel()]:
            await _wait_for_end(work)
    # Only now, with nothing left in the queue: whoever listens may stop here, and
    # then the model is free to be unloaded
    for result in spoken:
        yield result
    if error:
        raise error


# ------------------------------------------------------------------------------


class _PipelineToLoad:
    """Loads its language when first stepped, which happens in the model thread."""

    def __init__(self, load: Callable[[], KPipeline]):
        self._load = load

    def __call__(self, text, **kwargs):
        yield from self._load()(text, **kwargs)

    def generate_from_tokens(self, tokens, **kwargs):
        yield from self._load().generate_from_tokens(tokens=tokens, **kwargs)

    @property
    def g2p(self):
        return self._load().g2p  # upstream reads it after the first result


async def _generate_from_phonemes(
    self: TTSService, phonemes, voice, speed=1.0, lang_code=None
):
    started = perf_counter()
    async with self.model_manager.hold():
        await self.model_manager.ensure_backend()
        backend = self.model_manager.get_backend()
        named_path = await self.get_voices_path(voice)
        lang_code = lang_code or settings.default_voice_code or voice[:1].lower()
        async with aclosing(
            backend.generate_from_tokens(phonemes, named_path, speed, lang_code)
        ) as chunks:
            async for audio in chunks:
                return audio, perf_counter() - started
    raise ValueError("No audio generated")


@lru_cache(maxsize=None)
def load_language(lang_code: str, repo_id: str) -> KPipeline:
    """The pipeline that turns text into phonemes, without the model."""
    return KPipeline(lang_code=lang_code, repo_id=repo_id, model=False)


def _language_pipeline(lang_code: str, repo_id: str, model: bool = False) -> KPipeline:
    lang_code = lang_code.lower()
    return load_language(ALIASES.get(lang_code, lang_code), repo_id)


router = APIRouter(tags=["text processing"])


@router.post("/dev/phonemize", response_model=PhonemeResponse, include_in_schema=False)
async def phonemize_text(request: PhonemeRequest) -> PhonemeResponse:
    return await run_in(phoneme_executor, _finish, development.phonemize_text(request))


def install() -> None:
    """Replace the upstream functions, or stop the start when one is gone."""
    for owner, name in _REPLACED:
        if not hasattr(owner, name):
            raise RuntimeError(
                f"upstream no longer has {owner.__name__}.{name}: "
                "review server_addons/engine.py"
            )

    model.install()

    convert_audio = AudioService.convert_audio
    load_model = KokoroV1.load_model
    get_pipeline = KokoroV1._get_pipeline
    get_voice_tensor = KokoroV1._get_voice_tensor
    check_memory = KokoroV1._check_memory
    word_timestamps = kokoro_v1._espeak_word_timestamps
    voice_versions: dict[str, tuple[int, int]] = {}

    def get_or_load_later(self, lang_code):
        if self._device == "cuda" and self._model:
            return _PhonemesFirst(lambda: get_pipeline(self, lang_code), self._model)
        if lang_code in self._pipelines:
            return get_pipeline(self, lang_code)
        return _PipelineToLoad(lambda: get_pipeline(self, lang_code))

    async def get_current_voice(self, voice_path):
        # another instance, or a save under the same name, may have replaced it
        try:
            file = os.stat(voice_path)
            version = (file.st_ino, file.st_mtime_ns)
        except OSError:
            version = voice_versions.get(voice_path)  # upstream decides what to do
        if voice_versions.get(voice_path) != version:
            self.forget_voice(voice_path)
            voice_versions[voice_path] = version
        return await get_voice_tensor(self, voice_path)

    async def load_and_prepare(self, path):
        await load_model(self, path)
        if self._device == "cuda":
            torch.backends.cuda.cufft_plan_cache.max_size = FFT_PLANS
        model.prepare(self._model)

    def check_memory_unless_grouped(self):
        # A group uses more than the threshold, and upstream would make the event
        # loop wait for it to end. The queue frees the memory when it is short.
        return self._device != "cuda" and check_memory(self)

    @wraps(word_timestamps)
    def word_timestamps_in_turn(graphemes, phonemes, pred_dur, g2p=None):
        # Called in the event loop. Only a text with numbers asks for phonemes, and
        # then it keeps the turn for all of its words.
        turn = []

        def in_turn(word):
            if not turn:
                turn.append(phoneme_lock.acquire())
            return g2p(word)

        try:
            return word_timestamps(graphemes, phonemes, pred_dur, g2p=g2p and in_turn)
        finally:
            if turn:
                phoneme_lock.release()

    @wraps(convert_audio)
    async def convert_off_loop(*args, **kwargs):
        return await run_in(encoding_executor, _finish, convert_audio(*args, **kwargs))

    TTSService._chunk_semaphore = nullcontext()
    TTSService.generate_from_phonemes = _generate_from_phonemes
    KokoroV1._iterate_off_loop = _iterate_off_loop
    KokoroV1._get_pipeline = get_or_load_later
    KokoroV1._get_voice_tensor = get_current_voice
    KokoroV1.load_model = load_and_prepare
    KokoroV1._check_memory = check_memory_unless_grouped
    kokoro_v1._espeak_word_timestamps = word_timestamps_in_turn
    AudioService.convert_audio = staticmethod(convert_off_loop)
    development.KPipeline = _language_pipeline
