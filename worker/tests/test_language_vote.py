"""Choosing a meeting's transcription language from a vote over sampled clips.

Whisper picks one language for a whole file from its first 30 seconds. These
tests pin the rule that replaces a wrong opening pick with the language most
of the meeting's clips are in, while leaving an English pick alone.
"""

import json
from collections import Counter
from types import SimpleNamespace

import numpy as np

import plaud_worker.pipeline as pipeline
from plaud_worker import multilang
from plaud_worker.multilang import choose_language, plan_languages

SR = multilang.SAMPLE_RATE


# --- the rule ---------------------------------------------------------------

def test_non_english_opening_gives_way_to_an_english_majority():
    # A Hinglish meeting that opens in Hindi but is mostly English: a Hindi
    # pass garbles the English speech.
    assert choose_language("hi", Counter(en=14, hi=6)) == "en"


def test_english_opening_is_kept_even_when_hindi_leads_the_vote():
    # An English pass over Hindi-heavy speech still reads well (Whisper
    # translates); a forced Hindi pass there came out looped and patchy.
    assert choose_language("en", Counter(hi=11, en=5)) == "en"


def test_wrong_script_opening_is_replaced():
    assert choose_language("ur", Counter(hi=11, en=4)) == "hi"
    assert choose_language("ta", Counter(en=10, hi=8)) == "en"


def test_agreeing_opening_is_kept():
    assert choose_language("hi", Counter(hi=10, en=4)) == "hi"
    assert choose_language("es", Counter(es=9, en=2)) == "es"


def test_no_clear_vote_keeps_whispers_pick():
    assert choose_language("ta", Counter(en=2)) == "ta"          # too few votes
    assert choose_language("ta", Counter(en=5, hi=5)) == "ta"    # tie
    assert choose_language("ta", Counter()) == "ta"
    assert choose_language(None, Counter()) is None


# --- the survey -------------------------------------------------------------

class _Engine:
    """Answers each clip by its length in samples; records every map() call."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def map(self, clips, language=None):
        self.calls.append(len(clips))
        return [dict(zip(("language", "text"), self.answers[len(c)])) for c in clips]


def _blocks(lengths_s, gap=1.0):
    out, t = [], 40.0  # start after the 30 s opening so clip lengths stay unique
    for n in lengths_s:
        out.append({"start": t, "end": t + n, "speaker": "A"})
        t += n + gap
    return out


def test_plan_votes_on_clip_languages_and_overrides_a_wrong_opening():
    blocks = _blocks([2, 3, 4, 5, 6, 7])
    audio = np.zeros(SR * 80, dtype=np.float32)
    answers = {SR * 30: ("hi", "शुरुआत में हिंदी में बात हुई")}
    english = "we need the dispatch report by friday please"
    for n in (2, 3, 4, 5):
        answers[SR * n] = ("en", english)
    answers[SR * 6] = ("hi", "यह कीमत हमें मंज़ूर है ठीक है")
    answers[SR * 7] = ("pt", "ok")  # short stray fragment: noise, not a vote
    engine = _Engine(answers)

    p = plan_languages(audio, blocks, engine=engine)

    assert engine.calls == [7]  # opening + 6 clips, one batch
    assert p.opening == "hi"
    assert p.votes == {"en": 4, "hi": 1}
    assert p.language == "en"
    assert p.per_block is False and p.secondary is None


def test_plan_without_usable_blocks_asks_nothing():
    engine = _Engine({})
    p = plan_languages(np.zeros(SR * 5, dtype=np.float32),
                       [{"start": 0.0, "end": 0.5, "speaker": "A"}], engine=engine)
    assert engine.calls == []
    assert (p.per_block, p.language, p.opening) == (False, None, None)


def test_plan_keeps_the_chinese_per_block_decision():
    blocks = _blocks([2, 3, 4, 5])
    audio = np.zeros(SR * 60, dtype=np.float32)
    answers = {SR * 30: ("en", "let us begin the review")}
    for n in (2, 4):
        answers[SR * n] = ("en", "fine, go ahead with the plan")
    for n in (3, 5):
        answers[SR * n] = ("zh", "我们今天讨论这个问题")
    p = plan_languages(audio, blocks, engine=_Engine(answers), min_foreign=2)
    assert (p.per_block, p.secondary) == (True, "zh")


# --- the pipeline -----------------------------------------------------------

def _pipeline_settings(tmp_path):
    return SimpleNamespace(state_dir=tmp_path, transcription_provider="local",
                           whisper_model="", deepinfra_api_key=None)


def test_pipeline_transcribes_in_the_planned_language(tmp_path, monkeypatch):
    seen = {}
    plan = multilang.LanguagePlan(per_block=False, secondary=None, language="en",
                                  opening="hi", votes={"en": 14, "hi": 6})
    monkeypatch.setattr("plaud_worker.wav_io.decode_16k", lambda p: np.zeros(SR))
    monkeypatch.setattr(multilang, "plan_languages", lambda *a, **k: plan)

    def fake_transcribe_cached(path, *, cache_path, engine, language=None):
        seen["language"] = language
        return SimpleNamespace(segments=[])

    monkeypatch.setattr(pipeline, "transcribe_cached", fake_transcribe_cached)
    monkeypatch.setattr(pipeline, "label_segments", lambda segs, turns: [])
    diar = SimpleNamespace(turns=[])

    pipeline._labelled_transcript("/x.mp3", "rec-1", diar, _pipeline_settings(tmp_path))

    assert seen["language"] == "en"
    flag = json.loads((tmp_path / "ml_flag" / "rec-1.json").read_text())
    assert flag == {"multilingual": False, "secondary": None, "language": "en",
                    "opening": "hi", "votes": {"en": 14, "hi": 6}}


def test_pipeline_reuses_a_cached_plan(tmp_path, monkeypatch):
    (tmp_path / "ml_flag").mkdir()
    (tmp_path / "ml_flag" / "rec-1.json").write_text(json.dumps(
        {"multilingual": False, "secondary": None, "language": "hi",
         "opening": "ur", "votes": {"hi": 11}}))
    seen = {}

    def no_plan(*a, **k):
        raise AssertionError("a cached plan must not be recomputed")

    monkeypatch.setattr(multilang, "plan_languages", no_plan)

    def fake_transcribe_cached(path, *, cache_path, engine, language=None):
        seen["language"] = language
        return SimpleNamespace(segments=[])

    monkeypatch.setattr(pipeline, "transcribe_cached", fake_transcribe_cached)
    monkeypatch.setattr(pipeline, "label_segments", lambda segs, turns: [])

    pipeline._labelled_transcript("/x.mp3", "rec-1", SimpleNamespace(turns=[]),
                                  _pipeline_settings(tmp_path))
    assert seen["language"] == "hi"


def test_pipeline_replans_an_old_flag_with_no_language_when_untranscribed(tmp_path, monkeypatch):
    # Flags written before the vote existed carry no language. If the
    # transcript isn't cached yet, plan again rather than fall back to the
    # 30-second guess.
    (tmp_path / "ml_flag").mkdir()
    (tmp_path / "ml_flag" / "rec-1.json").write_text(
        json.dumps({"multilingual": False, "secondary": None}))
    plan = multilang.LanguagePlan(per_block=False, secondary=None, language="en",
                                  opening="ta", votes={"en": 10, "hi": 8})
    monkeypatch.setattr("plaud_worker.wav_io.decode_16k", lambda p: np.zeros(SR))
    monkeypatch.setattr(multilang, "plan_languages", lambda *a, **k: plan)
    seen = {}

    def fake_transcribe_cached(path, *, cache_path, engine, language=None):
        seen["language"] = language
        return SimpleNamespace(segments=[])

    monkeypatch.setattr(pipeline, "transcribe_cached", fake_transcribe_cached)
    monkeypatch.setattr(pipeline, "label_segments", lambda segs, turns: [])

    pipeline._labelled_transcript("/x.mp3", "rec-1", SimpleNamespace(turns=[]),
                                  _pipeline_settings(tmp_path))
    assert seen["language"] == "en"
