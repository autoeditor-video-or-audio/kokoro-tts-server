"""Keeps the upstream server answering while it speaks.

Upstream files are never patched, so this module replaces the functions
involved when the fork starts:

- the model runs on a thread of its own, one sentence at a time, in order of
  arrival, and a client that reads slowly holds nobody back;
- encoding and phonemes leave the event loop free;
- a language is loaded once for the phoneme route;
- a voice replaced on disk is loaded again;
- the model does less work per sentence (`model.py`).
"""

from __future__ import annotations

import asyncio
import contextvars
import os
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import aclosing, nullcontext
from functools import lru_cache, wraps
from time import perf_counter
from typing import Any, Callable, Coroutine, Optional

import anyio
from fastapi import APIRouter
from kokoro import KPipeline
from kokoro.pipeline import ALIASES

from api.src.core.config import settings
from api.src.inference.kokoro_v1 import KokoroV1
from api.src.routers import development
from api.src.services.audio import AudioService
from api.src.services.tts_service import TTSService
from api.src.structures.text_schemas import PhonemeRequest, PhonemeResponse
from server_addons import model
from server_addons.limits import ClientLeft, client_left

# One worker each: the executor is the queue. The espeak library is not safe to
# use from several threads either, so phonemes take turns as well.
inference_executor = ThreadPoolExecutor(1, thread_name_prefix="inference")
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
    leaving = asyncio.create_task(left.wait()) if left else None
    if leaving:
        # does nothing once the work has started
        leaving.add_done_callback(lambda _: work.cancel())
    try:
        return await asyncio.wrap_future(work)
    except asyncio.CancelledError:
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
    voice_versions: dict[str, tuple[int, int]] = {}

    def get_or_load_later(self, lang_code):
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
        model.prepare(self._model)

    @wraps(convert_audio)
    async def convert_off_loop(*args, **kwargs):
        return await run_in(encoding_executor, _finish, convert_audio(*args, **kwargs))

    TTSService._chunk_semaphore = nullcontext()
    TTSService.generate_from_phonemes = _generate_from_phonemes
    KokoroV1._iterate_off_loop = _iterate_off_loop
    KokoroV1._get_pipeline = get_or_load_later
    KokoroV1._get_voice_tensor = get_current_voice
    KokoroV1.load_model = load_and_prepare
    AudioService.convert_audio = staticmethod(convert_off_loop)
    development.KPipeline = _language_pipeline
