"""The real fork app and upstream services, with only the model replaced."""

import asyncio
import json
import threading
import time
import weakref
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from api.src.core.config import settings
from api.src.inference import kokoro_v1
from api.src.inference.kokoro_v1 import KokoroV1
from api.src.inference.model_manager import ModelManager
from api.src.routers import development, openai_compatible
from api.src.services.audio import AudioFilterStream, AudioService
from api.src.services.streaming_audio_writer import StreamingAudioWriter
from api.src.services.tts_service import TTSService
from server_addons import batch, engine, main, model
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


class FakeGroupPipeline(FakePipeline):
    """The same for a GPU: the text first, and then `batch` speaks it.

    The text goes where the voice would, to be recognised when it is spoken.
    """

    vocab = {chr(i): 1 for i in range(32, 0x300)}  # it is also the fake model
    context_length = 512

    def __init__(self):
        super().__init__()
        self.groups = []
        self.broken = None  # called with the texts, may raise

    def _speak(self, text, model=None, speed=1.0, **_):
        model(text, text, speed)
        yield SimpleNamespace(
            graphemes=text, phonemes=text, tokens=None, pred_dur=None, output=None
        )

    def __call__(self, text, **kwargs):
        return map(WithAudio, self._speak(text, **kwargs))

    generate_from_tokens = __call__

    def speak_together(self, _, sentences):
        texts = [s.style.strip() for s in sentences]
        self.running += 1
        self.overlapped |= self.running > 1
        self.spoken += texts
        self.groups.append(texts)
        self.gate.wait(10)
        time.sleep(0.005)
        self.running -= 1
        if self.broken:
            self.broken(texts)
        audio = torch.sin(torch.arange(12000) / 20) * 0.5
        return [(audio, torch.ones(len(s.tokens))) for s in sentences]

    def speak_one(self, model, sentence):
        return self.speak_together(model, [sentence])[0]


class WithAudio:
    """`KPipeline.Result`: its audio is the one of its output."""

    def __init__(self, result):
        self.__dict__.update(result.__dict__)

    @property
    def audio(self):
        return self.output.audio


def use_groups(backend, fake, monkeypatch):
    backend._device = "cuda"
    backend._get_pipeline = lambda _: engine._PhonemesFirst(lambda: fake, fake)
    monkeypatch.setattr(batch, "speak_one", fake.speak_one)
    monkeypatch.setattr(batch, "speak_together", fake.speak_together)
    # there may be no GPU where the tests run
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "synchronize", lambda: None)

    async def voice(path, device):
        return torch.zeros(1)

    monkeypatch.setattr(kokoro_v1.paths, "load_voice_tensor", voice)


@pytest.fixture(params=["cpu", "cuda"])
def pipeline(monkeypatch, request):
    backend = KokoroV1()
    backend._model = object()
    if request.param == "cuda":
        fake = FakeGroupPipeline()
        use_groups(backend, fake, monkeypatch)
    else:
        fake = FakePipeline()
        backend._device = "cpu"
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
    turns = threading.Semaphore(0)
    pipeline.gate = SimpleNamespace(
        wait=lambda timeout: turns.acquire(timeout=timeout),
        set=lambda: turns.release(100),
    )
    first = speech("First one.")
    await until(lambda: pipeline.spoken)
    second = speech("Second one.")
    turns.release()  # and the second one stays in the model

    assert (await first.done(2)).status == 200
    assert not second.task.done()
    pipeline.gate.set()
    await second.done()


async def test_audio_made_before_a_failure_is_delivered():
    def results():
        yield "audio"
        raise RuntimeError("CUDA out of memory")

    backend = SimpleNamespace(_inference_lock=threading.Lock(), _device="cpu")
    delivered = []
    with pytest.raises(RuntimeError, match="out of memory"):
        async for result in engine._iterate_off_loop(backend, results()):
            delivered.append(result)
    assert delivered == ["audio"]


on_a_cpu = pytest.mark.parametrize("pipeline", ["cpu"], indirect=True)
on_a_gpu = pytest.mark.parametrize("pipeline", ["cuda"], indirect=True)


@on_a_cpu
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


# --- groups, on a GPU ------------------------------------------------------


def waiting(*sizes, speed=1.0):
    """A queue with sentences of these sizes, which nobody takes yet."""
    queue = engine._GroupQueue()
    for size in sizes:
        tokens = torch.zeros(size, dtype=torch.long)
        sentence = batch.Sentence(tokens, None, speed)
        queue._waiting.append(engine._Waiting(None, sentence))
    return queue


def taken(queue):
    return [len(w.sentence.tokens) for w in queue._take()]


def test_group_is_the_oldest_and_the_nearest_in_size():
    queue = waiting(20, 90, 21, 80, 19, 22, 18, 23, 17, 24, 100)
    assert taken(queue) == [20, 21, 19, 22, 18, 23, 17, 24]
    assert taken(queue) == [90, 80, 100]
    assert taken(queue) == []


def test_group_stays_in_the_room_there_is(monkeypatch):
    monkeypatch.setattr(engine, "ROOM", 300)
    queue = waiting(100, 160, 90, 80, 10, 500, 20)
    assert taken(queue) == [100, 90, 80]
    assert taken(queue) == [160]  # 10 beside it would take as much as 160
    assert taken(queue) == [10, 20]
    assert taken(queue) == [500]  # too large for any group, spoken alone


def test_slow_speech_takes_more_room(monkeypatch):
    monkeypatch.setattr(engine, "ROOM", 300)
    assert len(taken(waiting(100, 100, 100, speed=1.0))) == 3
    assert len(taken(waiting(100, 100, 100, speed=0.5))) == 1
    assert len(taken(waiting(100, 100, 100, 100, speed=2.0))) == 4


def test_fast_speech_counts_its_real_length():
    """A phoneme lasts one step at least, however fast the speech is."""
    twice, faster = waiting(*[100] * 20, speed=2.0), waiting(*[100] * 20, speed=4.0)
    assert [w.size for w in faster._waiting] == [w.size for w in twice._waiting]


def test_short_sentence_does_not_join_a_much_longer_one():
    queue = waiting(20, 400)
    assert [taken(queue), taken(queue)] == [[20], [400]]
    queue = waiting(150, 12, 140, 160)
    assert [taken(queue), taken(queue)] == [[150, 140, 160], [12]]


@on_a_gpu
async def test_sentences_that_wait_are_spoken_together(pipeline):
    pipeline.gate.clear()
    first = speech("First one.")
    await until(lambda: pipeline.groups)
    calls = []
    for word in WORDS:
        calls.append(speech(f"{word} apples."))
        await asyncio.sleep(0.02)
    pipeline.gate.set()

    answers = await asyncio.gather(*(c.done() for c in [first, *calls]))

    assert all(a.status == 200 and a.data for a in answers)
    assert [len(g) for g in pipeline.groups] == [1, 8, 4]
    # the one that waited the longest is never left for later
    assert pipeline.groups[1][0] == "Red apples."
    assert sorted(pipeline.spoken[1:]) == sorted(f"{w} apples." for w in WORDS)
    assert not pipeline.overlapped


@on_a_gpu
@pytest.mark.parametrize("cancel", [False, True])
async def test_only_who_left_is_out_of_the_group(pipeline, cancel):
    pipeline.gate.clear()
    first = speech("First one.")
    await until(lambda: pipeline.groups)
    calls = [speech(f"{word} apples.") for word in WORDS[:5]]
    await until(lambda: len(engine.group_queue._waiting) == 5)

    for call in calls[1:3]:
        call.task.cancel() if cancel else call.left.set()  # a websocket, a request
    await until(lambda: calls[1].task.done() and calls[2].task.done())
    pipeline.gate.set()

    for call in [first, calls[0], *calls[3:]]:
        assert (await call.done()).status == 200
    assert sorted(pipeline.groups[1]) == ["Big apples.", "Red apples.", "Small apples."]


@on_a_gpu
@pytest.mark.parametrize("message", ["CUDA out of memory", "something else"])
async def test_group_that_fails_is_spoken_one_by_one(pipeline, message):
    def broken(texts):
        if len(texts) > 1:
            raise RuntimeError(message)

    pipeline.broken = broken
    pipeline.gate.clear()
    calls = [speech("First one.")]
    await until(lambda: pipeline.groups)
    calls += [speech(f"Number {i}.") for i in range(5)]
    await until(lambda: len(engine.group_queue._waiting) == 5)
    pipeline.gate.set()

    assert {(await c.done()).status for c in calls} == {200}
    assert [len(g) for g in pipeline.groups] == [1, 5, 1, 1, 1, 1, 1]
    assert (await speech("Next one.").done()).status == 200


@on_a_gpu
@pytest.mark.parametrize(
    "message, tries", [("something else", 1), ("CUDA out of memory", 2)]
)
async def test_failure_of_a_sentence_is_only_its_own(pipeline, message, tries):
    def broken(texts):
        if "Bad one." in texts:
            raise RuntimeError(message)

    pipeline.broken = broken
    pipeline.gate.clear()
    calls = [speech("First one.")]
    await until(lambda: pipeline.groups)
    calls += [speech("Good one."), speech("Fine one.")]
    bad = speech("Bad one.")
    await until(lambda: len(engine.group_queue._waiting) == 3)
    pipeline.gate.set()

    assert {(await c.done()).status for c in calls} == {200}
    await asyncio.wait({bad.task}, timeout=5)
    assert bad.status == 500
    assert pipeline.groups.count(["Bad one."]) == tries  # upstream tries again


@on_a_gpu
async def test_everyone_is_answered_when_the_card_cannot_be_cleaned(
    pipeline, monkeypatch
):
    def broken(*_):
        raise RuntimeError("the card is gone")

    pipeline.broken = broken
    pipeline.gate.clear()
    monkeypatch.setattr(torch.cuda, "empty_cache", broken)
    calls = [speech("First one.")]
    await until(lambda: pipeline.groups)
    calls += [speech(f"{word} apples.") for word in WORDS[:3]]
    await until(lambda: len(engine.group_queue._waiting) == 3)
    pipeline.gate.set()

    await asyncio.wait({c.task for c in calls}, timeout=5)
    assert [c.status for c in calls] == [500] * 4


def test_failed_sentence_keeps_no_memory_for_the_next(monkeypatch):
    held, alive = [], []

    def out_of_memory(*_):
        alive.append(sum(ref() is not None for ref in held))
        computed = torch.zeros(10)
        held.append(weakref.ref(computed))
        raise RuntimeError("CUDA out of memory")

    monkeypatch.setattr(batch, "speak_one", out_of_memory)
    monkeypatch.setattr(batch, "speak_together", out_of_memory)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    queue = waiting(20, 20, 20, 20)
    works = [w.work for w in queue._waiting]
    queue._speak_next()

    assert alive == [0, 0, 0, 0, 0]
    assert all("out of memory" in str(work.exception()) for work in works)


@pytest.mark.parametrize("cancel", [False, True])
async def test_rest_of_the_chunk_is_not_spoken_after_leaving(monkeypatch, cancel):
    fake = FakeGroupPipeline()
    backend = SimpleNamespace()
    use_groups(backend, fake, monkeypatch)
    monkeypatch.setattr(engine, "MOST_TOGETHER", 1)
    left = asyncio.Event()
    monkeypatch.setattr(engine, "client_left", SimpleNamespace(get=lambda: left))

    def several(text, **kwargs):
        for part in text.split():
            yield from FakeGroupPipeline.__call__(fake, part, **kwargs)

    fake.gate.clear()
    chunk = engine._PhonemesFirst(lambda: several, fake)("one two three four")
    task = asyncio.create_task(groups_of(backend, chunk))
    await until(lambda: fake.groups)
    task.cancel() if cancel else left.set()
    await asyncio.sleep(0.05)
    fake.gate.set()
    with pytest.raises((asyncio.CancelledError, engine.ClientLeft)):
        await task

    assert fake.spoken == ["one"]


async def test_nothing_is_left_to_speak_after_the_first_result(monkeypatch):
    """The model may be unloaded as soon as whoever listens stops."""
    fake = FakeGroupPipeline()
    backend = SimpleNamespace()
    use_groups(backend, fake, monkeypatch)
    monkeypatch.setattr(engine, "MOST_TOGETHER", 1)

    def several(text, **kwargs):
        for part in text.split():
            yield from FakeGroupPipeline.__call__(fake, part, **kwargs)

    chunk = engine._PhonemesFirst(lambda: several, fake)("one two three")
    results = KokoroV1._iterate_off_loop(backend, chunk)
    assert (await anext(results)).graphemes == "one"
    assert fake.running == 0 and not engine.group_queue._waiting
    assert fake.spoken == ["one", "two", "three"]
    await results.aclose()


async def groups_of(backend, write_down):
    return [r async for r in KokoroV1._iterate_off_loop(backend, write_down)]


async def test_what_was_spoken_before_a_failure_is_delivered_in_order(monkeypatch):
    fake = FakeGroupPipeline()
    backend = SimpleNamespace()
    use_groups(backend, fake, monkeypatch)

    def broken(texts):
        if "third" in texts:
            raise RuntimeError("no third")

    def several(text, **kwargs):
        for part in text.split():
            yield from FakeGroupPipeline.__call__(fake, part, **kwargs)

    fake.broken = broken
    chunk = engine._PhonemesFirst(lambda: several, fake)("one second third fourth")
    delivered = []
    with pytest.raises(RuntimeError, match="no third"):
        async for result in KokoroV1._iterate_off_loop(backend, chunk):
            delivered.append(result.graphemes)
            assert len(result.audio)
    assert delivered == ["one", "second"]


async def test_words_with_times_get_them_from_the_durations(monkeypatch):
    fake = FakeGroupPipeline()
    backend = SimpleNamespace()
    use_groups(backend, fake, monkeypatch)
    word = SimpleNamespace(phonemes="ab", whitespace="", start_ts=None, end_ts=None)

    def one_word(text, **kwargs):
        for result in FakeGroupPipeline.__call__(fake, text, **kwargs):
            result.tokens = [word]
            yield result

    chunk = engine._PhonemesFirst(lambda: one_word, fake)("ab")
    (result,) = await groups_of(backend, chunk)
    assert word.end_ts > word.start_ts >= 0


async def test_too_many_phonemes_are_refused_before_the_queue(monkeypatch):
    fake = FakeGroupPipeline()
    backend = SimpleNamespace()
    use_groups(backend, fake, monkeypatch)
    pipeline = backend._get_pipeline("a")

    assert await groups_of(backend, pipeline("a" * 510))
    with pytest.raises(ValueError, match="511"):
        await groups_of(backend, pipeline("a" * 511))


def test_word_times_ask_for_phonemes_in_turn():
    """With a number, more words are heard than written, and it asks again."""
    busy = []

    def g2p(word):
        busy.append(engine.phoneme_lock.locked())
        return "a b" if word == "21" else "c", None

    times = kokoro_v1._espeak_word_timestamps(
        "21 casas", "a b c", torch.ones(7), g2p=g2p
    )
    assert [t.word for t in times] == ["21", "casas"]
    assert busy == [True, True]
    assert not engine.phoneme_lock.locked()


def test_word_times_wait_for_one_text_at_most():
    """The turn is kept for all the words, and not asked again for each."""
    order = []

    def text():
        with engine.phoneme_lock:
            order.append("text")
            time.sleep(0.005)

    def g2p(word):
        order.append("word")
        time.sleep(0.001)  # a text that waits would come in here
        return "a a" if word == "21" else "a", None

    texts = [engine.text_executor.submit(text) for _ in range(40)]
    written = " ".join(["21"] + ["casa"] * 19)
    times = kokoro_v1._espeak_word_timestamps(
        written, " ".join("a" * 21), torch.ones(43), g2p=g2p
    )
    for waiting_text in texts:
        waiting_text.cancel()

    assert len(times) == 20
    first = order.index("word")
    assert order[first : first + 20] == ["word"] * 20


@pytest.mark.parametrize("device, kept", [("cuda", engine.FFT_PLANS), ("cpu", 4096)])
async def test_loading_limits_the_plans_that_are_kept(monkeypatch, device, kept):
    plans = SimpleNamespace(max_size=4096)
    monkeypatch.setattr(torch.backends.cuda, "cufft_plan_cache", plans)
    monkeypatch.setattr(model, "prepare", lambda loaded: None)

    async def found(path):
        return path

    monkeypatch.setattr(kokoro_v1.paths, "get_model_path", found)
    monkeypatch.setattr(kokoro_v1.aiofiles.os.path, "exists", found)
    loaded = SimpleNamespace(cuda=lambda: loaded, cpu=lambda: loaded)
    loaded.eval = lambda: loaded
    monkeypatch.setattr(kokoro_v1, "KModel", lambda **_: loaded)
    backend = KokoroV1()
    backend._device = device

    await backend.load_model("somewhere/model.pth")

    assert plans.max_size == kept


def test_memory_in_use_by_a_group_does_not_stop_the_event_loop(monkeypatch):
    backend = KokoroV1()
    backend._device = "cuda"
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda: 5e9)
    assert not backend._check_memory()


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
    backend._device = "cpu"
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
    asked, get_pipeline = [], pipeline.manager._backend._get_pipeline
    monkeypatch.setattr(settings, "default_voice_code", default)
    monkeypatch.setattr(
        pipeline.manager._backend,
        "_get_pipeline",
        lambda lang_code: asked.append(lang_code) or get_pipeline(lang_code),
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
    accepted = [speech("Number 0.")]
    await until(lambda: pipeline.spoken)  # the others wait for it
    accepted += [speech(f"Number {i}.") for i in range(1, 3)]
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
        (KokoroV1, "_check_memory"),
        (kokoro_v1, "_espeak_word_timestamps"),
        (AudioService, "convert_audio"),
        (development, "KPipeline"),
    ],
)
def test_start_stops_when_upstream_drops_a_function(monkeypatch, owner, name):
    monkeypatch.delattr(owner, name)
    with pytest.raises(RuntimeError, match=name):
        engine.install()
