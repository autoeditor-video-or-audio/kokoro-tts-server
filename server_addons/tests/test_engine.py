"""The real fork app and upstream services, with only the model replaced."""

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from api.src.core.config import settings
from api.src.inference.kokoro_v1 import KokoroV1
from api.src.inference.model_manager import ModelManager
from api.src.routers import development, openai_compatible
from api.src.services.audio import AudioFilterStream, AudioService
from api.src.services.streaming_audio_writer import StreamingAudioWriter
from api.src.services.tts_service import TTSService
from server_addons import engine, main
from server_addons.limits import SpeechRequestLimit

SPEECH = "/v1/audio/speech"
WORDS = "Red Green Blue Big Small Old New Sweet Sour Good Bad Fresh".split()
SENTENCE = "The project was ready and everyone liked the final result of the week. "


class FakePipeline:
    """Speaks like KPipeline: a generator that spends its time inside next()."""

    def __init__(self):
        self.spoken = []
        self.running = 0
        self.overlapped = False
        self.gate = threading.Event()
        self.gate.set()
        self.started = threading.Event()

    def _speak(self, text):
        self.running += 1
        self.overlapped |= self.running > 1
        self.spoken.append(text)
        self.started.set()
        self.gate.wait(10)
        time.sleep(0.005)
        self.running -= 1
        audio = torch.sin(torch.arange(12000) / 20) * 0.5
        yield SimpleNamespace(
            audio=audio, tokens=None, pred_dur=None, graphemes=text, phonemes=text
        )

    def __call__(self, text, **_):
        return self._speak(text)

    def generate_from_tokens(self, tokens, **_):
        return self._speak(tokens)


@pytest.fixture
def pipeline(monkeypatch):
    fake = FakePipeline()
    backend = KokoroV1()
    backend._device = "cpu"
    backend._model = object()
    backend._get_pipeline = lambda lang_code: fake
    manager = ModelManager()
    manager._backend = backend

    async def get_manager(config=None):
        return manager

    monkeypatch.setattr("api.src.services.tts_service.get_model_manager", get_manager)
    monkeypatch.setattr(openai_compatible, "_tts_service", None)
    monkeypatch.setattr(openai_compatible, "_init_lock", None)
    monkeypatch.setattr(settings, "api_keys", [])
    fake.manager = manager
    yield fake
    fake.gate.set()


class Call:
    """One request straight to the ASGI app, so a test decides how the client reads."""

    def __init__(
        self, path, body, method="POST", headers=(), read=True, prefix="", whole=True
    ):
        self.status = None
        self.headers = {}
        self.data = b""
        self.reading = asyncio.Event()
        if read:
            self.reading.set()
        self.left = asyncio.Event()
        self._body = json.dumps(body).encode()
        self._whole = whole
        self._sent = False
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": prefix + path,
            "raw_path": (prefix + path).encode(),
            "root_path": prefix,
            "query_string": b"",
            "headers": [(b"content-type", b"application/json"), *headers],
            "client": ("test", 1),
            "server": ("test", 80),
        }
        self.task = asyncio.create_task(main.app(scope, self._receive, self._send))

    async def _receive(self):
        if not self._sent:
            self._sent = True
            more = not self._whole
            return {"type": "http.request", "body": self._body, "more_body": more}
        await self.left.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode(): v.decode() for k, v in message["headers"]}
        elif message.get("body"):
            await self.reading.wait()
            self.data += message["body"]

    async def done(self, timeout=5):
        await asyncio.wait_for(asyncio.shield(self.task), timeout)
        return self


def speech(text="Hello there.", **extra):
    call = {k: extra.pop(k) for k in ("read", "headers", "prefix") if k in extra}
    body = {"model": "kokoro", "voice": "pf_dora", "input": text, "lang_code": "a"}
    return Call(
        SPEECH,
        {**body, "response_format": "pcm", **extra},
        **call,
    )


async def until(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def cancel_all(calls):
    for call in calls:
        call.left.set()
        call.reading.set()
    await asyncio.gather(*(c.task for c in calls), return_exceptions=True)


async def longest_stall(work):
    """Longest time the event loop went without a turn while `work` ran."""
    longest, last = 0.0, time.perf_counter()
    task = asyncio.ensure_future(work)
    while not task.done():
        await asyncio.sleep(0.001)
        now = time.perf_counter()
        longest, last = max(longest, now - last), now
    await task
    return longest


# --- queue for the model -------------------------------------------------


async def test_clients_that_stop_reading_do_not_stop_the_others(pipeline):
    stuck = [speech(SENTENCE * 40, read=False) for _ in range(8)]
    try:
        await until(lambda: len(pipeline.spoken) >= 4)
        answer = await speech().done()
        assert answer.status == 200 and answer.data
    finally:
        await cancel_all(stuck)


async def test_short_text_does_not_wait_for_the_end_of_a_long_one(pipeline):
    long = speech(SENTENCE * 100)
    await until(lambda: pipeline.spoken)

    await speech("Short one.").done()

    assert not long.task.done()
    await cancel_all([long])


async def test_finished_sentence_does_not_queue_again(pipeline):
    """Its audio leaves before the next sentence in the queue is spoken."""
    first = speech("First one.")
    second = speech("Second one.")
    await until(lambda: len(pipeline.spoken) == 1)
    pipeline.gate.clear()  # the second one will stay in the model
    await until(lambda: len(pipeline.spoken) == 2)

    assert (await first.done(2)).status == 200
    pipeline.gate.set()
    await second.done()


async def test_audio_made_before_a_failure_is_delivered():
    def results():
        yield "audio"
        raise RuntimeError("CUDA out of memory")

    backend = SimpleNamespace(_inference_lock=threading.Lock())
    delivered = []
    with pytest.raises(RuntimeError, match="out of memory"):
        async for result in engine._iterate_off_loop(backend, results()):
            delivered.append(result)
    assert delivered == ["audio"]


async def test_one_sentence_at_a_time_in_order_of_arrival(pipeline):
    pipeline.gate.clear()
    calls = []
    for word in WORDS:
        calls.append(speech(f"{word} apples."))
        await asyncio.sleep(0.02)
    pipeline.gate.set()
    await asyncio.gather(*(c.done() for c in calls))

    assert not pipeline.overlapped
    assert [t.strip() for t in pipeline.spoken] == [f"{w} apples." for w in WORDS]


@pytest.mark.parametrize("stream", [True, False])
async def test_sentence_of_a_client_that_left_is_not_generated(pipeline, stream):
    pipeline.gate.clear()
    first = speech("First one.", stream=stream)
    await until(lambda: pipeline.spoken)
    waiting = [speech(f"Waiting {i}.", stream=stream) for i in range(5)]
    await asyncio.sleep(0.2)

    for call in waiting:
        call.left.set()
    await asyncio.sleep(0.05)
    pipeline.gate.set()
    await first.done()
    await cancel_all(waiting)

    assert len(pipeline.spoken) == 1
    assert (await speech("Next one.").done()).status == 200


async def test_waiting_requests_leave_the_shared_threads_free(pipeline):
    pipeline.gate.clear()
    calls = [speech(f"Number {i}.") for i in range(40)]
    await until(lambda: pipeline.spoken)
    await asyncio.sleep(0.2)
    try:
        assert await asyncio.wait_for(asyncio.to_thread(lambda: 7), 1) == 7
    finally:
        pipeline.gate.set()
        await asyncio.gather(*(c.done(10) for c in calls))


async def test_model_stays_held_until_an_abandoned_sentence_ends(pipeline, monkeypatch):
    monkeypatch.setattr(settings, "allow_dev_unload", True)
    pipeline.gate.clear()
    call = speech()
    await until(lambda: pipeline.spoken)
    call.left.set()
    await asyncio.sleep(0.05)

    assert (await Call("/dev/unload", {}).done()).status == 409

    pipeline.gate.set()
    await cancel_all([call])
    assert pipeline.manager._active_requests == 0


# --- encoding --------------------------------------------------------------


@pytest.fixture
def slow_encoder(monkeypatch):
    """Encoding that takes a while, and records a close in the middle of it."""
    state = SimpleNamespace(busy=False, closed_while_busy=False, started=0)
    write, close = StreamingAudioWriter.write_chunk, StreamingAudioWriter.close

    def slow_write(self, *args, **kwargs):
        state.busy, state.started = True, state.started + 1
        time.sleep(0.2)
        try:
            return write(self, *args, **kwargs)
        finally:
            state.busy = False

    def watched_close(self):
        state.closed_while_busy |= state.busy
        close(self)

    monkeypatch.setattr(StreamingAudioWriter, "write_chunk", slow_write)
    monkeypatch.setattr(StreamingAudioWriter, "close", watched_close)
    return state


async def test_health_is_answered_during_an_encoding(pipeline, slow_encoder):
    stall = await longest_stall(speech(response_format="mp3").done())

    assert slow_encoder.started
    assert stall < 0.15


@pytest.mark.parametrize("fmt", ["mp3", "opus", "aac", "flac", "wav", "pcm"])
async def test_leaving_during_an_encoding_closes_the_encoder_after_it(
    pipeline, slow_encoder, fmt
):
    call = speech(response_format=fmt)
    await until(lambda: slow_encoder.busy)

    call.left.set()
    await asyncio.wait({call.task}, timeout=5)

    assert call.task.done()
    assert not slow_encoder.busy
    assert not slow_encoder.closed_while_busy


@pytest.mark.parametrize("fmt", ["mp3", "opus", "aac", "flac", "wav"])
@pytest.mark.parametrize(
    "path, extra",
    [
        (SPEECH, {"stream": False}),
        (SPEECH, {"stream": True}),
        (SPEECH, {"stream": True, "return_download_link": True}),
        (SPEECH, {"stream": False, "return_download_link": True}),
        ("/dev/captioned_speech", {"stream": False}),
        ("/dev/captioned_speech", {"stream": True}),
    ],
)
async def test_every_encoder_is_closed_when_the_client_leaves(
    pipeline, monkeypatch, tmp_path, path, extra, fmt
):
    """An encoder left to the garbage collector crashes the process."""
    monkeypatch.setattr(settings, "temp_file_dir", str(tmp_path))
    opened, closed = [], []
    init, close = StreamingAudioWriter.__init__, StreamingAudioWriter.close

    def watched_init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        opened.append(self)

    def watched_close(self):
        closed.append(self)
        close(self)

    monkeypatch.setattr(StreamingAudioWriter, "__init__", watched_init)
    monkeypatch.setattr(StreamingAudioWriter, "close", watched_close)
    body = {"model": "kokoro", "voice": "pf_dora", "input": SENTENCE * 40}
    call = Call(path, {**body, "lang_code": "a", "response_format": fmt, **extra})
    await until(lambda: len(pipeline.spoken) >= 2)
    spoken = len(pipeline.spoken)

    call.left.set()
    await asyncio.wait({call.task}, timeout=5)

    assert call.task.done() and not call.task.exception()
    assert opened and all(writer in closed for writer in opened)
    assert len(pipeline.spoken) <= spoken + 2


@pytest.mark.parametrize("stream", [True, False])
async def test_leaving_during_the_loudness_filter_closes_it_after(
    pipeline, monkeypatch, stream
):
    monkeypatch.setattr(settings, "normalize_audio", True)
    state = SimpleNamespace(busy=False, closed_while_busy=False, closed=False)
    push, close = AudioFilterStream.push, AudioFilterStream.close

    def slow_push(self, audio):
        state.busy = True
        time.sleep(0.2)
        try:
            return push(self, audio)
        finally:
            state.busy = False

    def watched_close(self):
        state.closed = True
        state.closed_while_busy |= state.busy
        close(self)

    monkeypatch.setattr(AudioFilterStream, "push", slow_push)
    monkeypatch.setattr(AudioFilterStream, "close", watched_close)
    call = speech(SENTENCE * 10, stream=stream)
    await until(lambda: state.busy)

    call.left.set()
    await asyncio.wait({call.task}, timeout=5)

    assert call.task.done() and state.closed
    assert not state.closed_while_busy


async def test_cancelling_twice_still_waits_for_the_encoding():
    ended = threading.Event()

    def work():
        time.sleep(0.2)
        ended.set()

    task = asyncio.create_task(engine.run_in(engine.encoding_executor, work))
    await asyncio.sleep(0.05)
    task.cancel()
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert ended.is_set()


async def test_encoding_error_keeps_its_type():
    writer = StreamingAudioWriter("pcm", 24000)
    chunk = SimpleNamespace(audio=np.zeros(10, dtype=np.float32))
    with pytest.raises(ValueError, match="not supported"):
        await AudioService.convert_audio(chunk, "bogus", writer)


# --- phoneme routes --------------------------------------------------------


@pytest.fixture
def quiet_pipelines(monkeypatch):
    """Replaces the class that loads a language; records each load."""
    state = SimpleNamespace(loaded=[], overlapped=False, busy=0)

    class Quiet:
        def __init__(self, lang_code, repo_id, model):
            assert lang_code in "abefhijpz", lang_code
            time.sleep(0.2)
            state.loaded.append(lang_code)
            self.lang = lang_code

        def __call__(self, text):
            state.busy += 1
            state.overlapped |= state.busy > 1
            time.sleep(0.005)
            state.busy -= 1
            yield SimpleNamespace(phonemes=f"{self.lang}:{text}")

    engine.load_language.cache_clear()
    monkeypatch.setattr(engine, "KPipeline", Quiet, raising=False)
    monkeypatch.setattr(settings, "api_keys", [])
    yield state
    engine.load_language.cache_clear()


def phonemize(text, language="a", **kwargs):
    return Call("/dev/phonemize", {"text": text, "language": language}, **kwargs)


async def test_first_calls_together_load_a_language_once(quiet_pipelines):
    calls = [phonemize(f"text {i}", "ap"[i % 2]) for i in range(20)]

    answers = [json.loads((await c.done()).data) for c in calls]

    assert [a["phonemes"] for a in answers] == [
        f"{'ap'[i % 2]}:text {i}" for i in range(20)
    ]
    assert sorted(quiet_pipelines.loaded) == ["a", "p"]
    assert not quiet_pipelines.overlapped


async def test_names_of_the_same_language_share_a_pipeline(quiet_pipelines):
    for name in ("a", "en-us", "EN-US", "A"):
        assert (await phonemize("x", name).done()).status == 200

    assert quiet_pipelines.loaded == ["a"]


async def test_phonemize_does_not_hold_the_event_loop(quiet_pipelines):
    assert await longest_stall(phonemize("hello").done()) < 0.15


async def test_phonemize_errors_keep_their_codes(quiet_pipelines):
    empty = await phonemize("").done()
    unknown = await phonemize("hello", "xx").done()

    assert (empty.status, unknown.status) == (400, 500)
    assert json.loads(empty.data)["detail"]["error"] == "validation_error"


async def test_phonemize_still_needs_the_key(quiet_pipelines, monkeypatch):
    monkeypatch.setattr(settings, "api_keys", ["test-key"])

    assert (await phonemize("hello").done()).status == 401
    key = [(b"authorization", b"Bearer test-key")]
    assert (await phonemize("hello", headers=key).done()).status == 200


def test_phonemize_is_documented_once():
    assert "post" in main.app.openapi()["paths"]["/dev/phonemize"]


async def test_phoneme_audio_takes_turns_with_speech(pipeline):
    def phoneme_audio():
        body = {"phonemes": "həlˈoʊ", "voice": "pf_dora"}
        return Call("/dev/generate_from_phonemes", body)

    work = asyncio.gather(
        *((speech() if i % 2 else phoneme_audio()).done() for i in range(10))
    )
    assert await longest_stall(work) < 0.15

    assert {c.status for c in work.result()} == {200}
    assert all(c.data for c in work.result())
    assert not pipeline.overlapped
    assert len(pipeline.spoken) == 10


async def test_loading_a_language_leaves_the_event_loop_free(monkeypatch):
    backend = KokoroV1()
    backend._model = object()

    def slow_load(lang_code, **_):
        time.sleep(0.3)
        return FakePipeline()

    monkeypatch.setattr("api.src.inference.kokoro_v1.KPipeline", slow_load)

    async def speak():
        pipeline = backend._get_pipeline("a")
        results = pipeline.generate_from_tokens(tokens="həlˈoʊ", voice=None)
        assert [r async for r in backend._iterate_off_loop(results)]

    assert await longest_stall(speak()) < 0.15
    assert isinstance(backend._get_pipeline("a"), FakePipeline)


@pytest.mark.parametrize("default, expected", [("p", "p"), (None, "b")])
async def test_phoneme_audio_uses_the_configured_language(
    pipeline, monkeypatch, default, expected
):
    asked = []
    monkeypatch.setattr(settings, "default_voice_code", default)
    monkeypatch.setattr(
        pipeline.manager._backend,
        "_get_pipeline",
        lambda lang_code: asked.append(lang_code) or pipeline,
    )
    body = {"phonemes": "həlˈoʊ", "voice": "bf_emma"}

    assert (await Call("/dev/generate_from_phonemes", body).done()).status == 200
    assert asked == [expected]


# --- limit -----------------------------------------------------------------


@pytest.fixture
def limit(monkeypatch):
    def set_limit(value):
        layer = main.app.middleware_stack or main.app.build_middleware_stack()
        main.app.middleware_stack = layer
        while not isinstance(layer, SpeechRequestLimit):
            layer = layer.app
        monkeypatch.setattr(layer, "limit", value)
        return layer

    return set_limit


async def test_above_the_limit_is_refused_and_the_place_comes_back(pipeline, limit):
    layer = limit(3)
    pipeline.gate.clear()
    accepted = [speech(f"Number {i}.") for i in range(3)]
    await until(lambda: layer.active == 3)

    refused = await speech("One too many.").done()
    assert refused.status == 503
    assert int(refused.headers["retry-after"]) > 0
    assert json.loads(refused.data)["detail"]["error"] == "overloaded"
    assert (await Call("/health", {}, method="GET").done()).status == 200
    assert (await Call("/v1/audio/voices", {}, method="GET").done()).status == 200

    accepted[2].left.set()
    await until(lambda: layer.active == 2)
    replacement = speech("In its place.")
    pipeline.gate.set()

    assert (await replacement.done()).status == 200
    await cancel_all(accepted)
    assert layer.active == 0


async def test_clients_that_stop_reading_take_no_place(pipeline, limit):
    limit(3)
    stuck = [speech(SENTENCE * 40, read=False) for _ in range(6)]
    await asyncio.sleep(0.3)
    try:
        assert (await speech().done()).status == 200
    finally:
        await cancel_all(stuck)


async def test_callers_without_a_key_take_no_place(pipeline, limit, monkeypatch):
    layer = limit(1)
    monkeypatch.setattr(settings, "api_keys", ["test-key"])
    key = [(b"authorization", b"Bearer test-key")]
    pipeline.gate.clear()
    accepted = speech(headers=key)
    await until(lambda: layer.active == 1)

    assert (await speech().done()).status == 401
    assert (await speech(headers=key).done()).status == 503
    pipeline.gate.set()
    assert (await accepted.done()).status == 200


async def test_unfinished_upload_takes_no_place(pipeline, limit):
    limit(1)
    uploads = [Call(SPEECH, {}, whole=False) for _ in range(3)]
    await asyncio.sleep(0.05)

    assert (await speech().done()).status == 200
    await cancel_all(uploads)
    assert all(u.status is None and not u.task.exception() for u in uploads)


async def test_limit_works_behind_a_prefix(pipeline, limit):
    limit(1)
    pipeline.gate.clear()
    calls = [speech(prefix="/tts") for _ in range(3)]
    await until(lambda: sum(c.task.done() for c in calls) == 2)
    pipeline.gate.set()

    assert sorted([(await c.done()).status for c in calls]) == [200, 503, 503]


async def test_answer_starts_only_with_the_first_audio(pipeline):
    pipeline.gate.clear()
    call = speech()
    await until(lambda: pipeline.spoken)
    await asyncio.sleep(0.05)
    assert call.status is None

    pipeline.gate.set()
    assert (await call.done()).status == 200


async def test_failure_before_any_audio_is_a_500(pipeline, monkeypatch):
    def broken(lang_code):
        raise RuntimeError("no such language")

    monkeypatch.setattr(pipeline.manager._backend, "_get_pipeline", broken)
    call = speech()
    await asyncio.wait({call.task}, timeout=5)

    assert call.task.done()
    assert call.status == 500


async def test_failed_request_gives_its_place_back(pipeline, limit):
    layer = limit(1)
    for _ in range(3):
        assert (await speech(model="no-such-model").done()).status == 400
    assert layer.active == 0


async def test_zero_turns_the_limit_off(pipeline, limit):
    limit(0)
    calls = [speech(f"Number {i}.") for i in range(30)]
    assert {(await c.done()).status for c in calls} == {200}


@pytest.mark.parametrize("value", ["-1", "many"])
def test_wrong_limit_stops_the_start(monkeypatch, value):
    monkeypatch.setenv("MAX_ACTIVE_SPEECH_REQUESTS", value)
    with pytest.raises(ValueError):
        main.speech_request_limit()


@pytest.mark.parametrize("value, expected", [(None, 48), ("", 48), ("0", 0), ("5", 5)])
def test_limit_comes_from_the_environment(monkeypatch, value, expected):
    monkeypatch.delenv("MAX_ACTIVE_SPEECH_REQUESTS", raising=False)
    if value is not None:
        monkeypatch.setenv("MAX_ACTIVE_SPEECH_REQUESTS", value)
    assert main.speech_request_limit() == expected


# --- upstream still has what is replaced -------------------------------------


@pytest.mark.parametrize(
    "owner, name",
    [
        (TTSService, "_chunk_semaphore"),
        (TTSService, "generate_from_phonemes"),
        (KokoroV1, "_iterate_off_loop"),
        (KokoroV1, "_get_pipeline"),
        (AudioService, "convert_audio"),
        (development, "KPipeline"),
    ],
)
def test_start_stops_when_upstream_drops_a_function(monkeypatch, owner, name):
    monkeypatch.delattr(owner, name)
    with pytest.raises(RuntimeError, match=name):
        engine.install()
