"""Multilingual transcription — preserve each speaker's spoken language.

Whisper detects ONE language per file (from the opening seconds), so a meeting
that starts in English gets the rest — including Chinese / Hindi speech —
*translated* to English. To keep the transcript in the original language, we
transcribe per diarization speaker-block with per-block language auto-detection,
then clean the result (collapse repetition loops, drop noise-language fragments).

This is ~2x slower than single-pass, so the pipeline only uses it for meetings
that `is_multilingual()` flags; monolingual meetings stay on the fast path.
For those, the same sampled clips vote on the language of the single pass
(see choose_language), so a misleading opening doesn't set it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from .models import TranscriptTurn
from .transcribe import DEFAULT_MODEL, LocalWhisper  # single source of truth for the Whisper model

SAMPLE_RATE = 16000  # Whisper's input rate; `audio` arrays here are 16 kHz mono

# scripts we expect; the output script is the most reliable language signal
_CJK = ("一", "鿿")        # Chinese
_DEVANAGARI = ("ऀ", "ॿ")  # Hindi
_ARABIC = ("؀", "ۿ")      # Urdu/Arabic — almost always a misdetect here

GAP_MERGE = 1.0    # merge same-speaker turns separated by < 1s
MIN_BLOCK = 1.5    # absorb sub-1.5s blocks into the previous one for context
MIN_CLIP_S = 0.4   # skip clips shorter than this


def _count(s: str, lo: str, hi: str) -> int:
    return sum(1 for c in s if lo <= c <= hi)


def _collapse_repeats(s: str) -> str:
    """Collapse a repeated unit (word, phrase, or character run) occurring 3+
    times in a row to a single instance — '他们他们他们...' -> '他们',
    'terminal terminal terminal' -> 'terminal', 'Let us go Let us go' ->
    'Let us go'. Whisper loops on short/noisy clips; this removes the loop while
    keeping the real content. The 40-char window covers multi-word phrase loops."""
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"(.{1,40}?)\1{2,}", r"\1", s)
    return s.strip()


def merge_blocks(turns: list, gap: float = GAP_MERGE, min_block: float = MIN_BLOCK) -> list[dict]:
    """Merge consecutive same-speaker diarization turns into blocks long enough
    for reliable per-block language detection + transcription."""
    ordered = sorted(turns, key=lambda t: t.start)
    blocks: list[dict] = []
    for t in ordered:
        if blocks and t.speaker == blocks[-1]["speaker"] and t.start - blocks[-1]["end"] < gap:
            blocks[-1]["end"] = t.end
        else:
            blocks.append({"start": t.start, "end": t.end, "speaker": t.speaker})
    out: list[dict] = []
    for b in blocks:
        if out and (b["end"] - b["start"]) < min_block and (b["start"] - out[-1]["end"]) < gap:
            out[-1]["end"] = b["end"]
        else:
            out.append(b)
    return out


# Whisper hallucinates short, isolated non-English clips into nonsense. Drop a
# non-English block unless it carries enough script to be real content. Chinese
# is dense (a few characters can be a full clause), Devanagari needs more.
_MIN_CJK = 3
_MIN_DEVA = 10


def _clean(text: str, lang: str) -> tuple[str, str] | None:
    """Clean a block's text and resolve its language from the output script.
    Returns (text, lang) or None to drop the block (noise / misdetect)."""
    txt = _collapse_repeats(text.strip())
    if not txt:
        return None
    cjk = _count(txt, *_CJK)
    deva = _count(txt, *_DEVANAGARI)
    arab = _count(txt, *_ARABIC)
    # script overrides the detected label — it's what was actually written
    if cjk:
        return (txt, "zh") if cjk >= _MIN_CJK else None
    if deva:
        return (txt, "hi") if len(txt) >= _MIN_DEVA else None
    if arab:
        # Arabic script in these meetings is a Hindi/Chinese misdetect — drop it
        return None
    if lang not in ("en", "zh", "hi") and len(txt) < 25:
        return None  # short fragment in an unexpected language => noise
    return txt, ("en" if lang not in ("en", "zh", "hi") else lang)


def _clip(audio, b: dict):
    return audio[int(b["start"] * SAMPLE_RATE):int(b["end"] * SAMPLE_RATE)]


# Languages where per-block transcription is worth its noise: dense non-Latin
# scripts that a single English pass *translates away entirely*. Chinese
# qualifies. Hindi/Hinglish does NOT — single-pass gives a readable English
# transcript, while per-block produces ~44% loop/garble junk on the noisy,
# rapidly code-switched audio (see git history). So Hindi-only meetings stay on
# the fast path.
PER_BLOCK_LANGS = {"zh"}


def _sample(blocks: list[dict], n_sample: int) -> list[dict]:
    """Up to `n_sample` blocks of at least 1 s, spread evenly over the meeting."""
    usable = [b for b in blocks if (b["end"] - b["start"]) >= 1.0]
    step = max(1, len(usable) // n_sample)
    return usable[::step][:n_sample]


def _per_block_decision(results: list[dict], min_foreign_frac: float,
                        min_foreign: int) -> tuple[bool, str | None]:
    foreign: Counter = Counter()
    content = 0  # blocks that yielded real speech (the fraction's denominator)
    for r in results:
        cleaned = _clean(r.get("text", ""), r.get("language", "en"))
        if not cleaned:
            continue
        content += 1
        if cleaned[1] in PER_BLOCK_LANGS:
            foreign[cleaned[1]] += 1
    total = sum(foreign.values())
    if content and total >= min_foreign and total / content >= min_foreign_frac:
        return True, foreign.most_common(1)[0][0]
    return False, None


def detect(audio, blocks: list[dict], *, model: str = DEFAULT_MODEL, engine=None,
           n_sample: int = 20, min_foreign_frac: float = 0.20,
           min_foreign: int = 3) -> tuple[bool, str | None]:
    """Sample a spread of blocks and decide if per-block transcription is worth
    it. Returns (use_per_block, secondary_language). Only a dense non-Latin
    secondary (PER_BLOCK_LANGS, i.e. Chinese) triggers the per-block path.

    Trigger requires the secondary to be a *substantial share* of the meeting,
    not just present: at least `min_foreign` content blocks AND at least
    `min_foreign_frac` of all content blocks. A count-only threshold flags
    English-dominant factory meetings that carry a few stray Chinese technical
    terms (~6-16% Chinese) — single-pass already transcribes those correctly,
    so per-block there only costs 2x time. The fraction gate isolates the
    genuinely bilingual meetings (>=~20% Chinese).

    `engine` is the Whisper engine (transcribe.build_engine); without one,
    `model` runs locally. The pipeline uses plan_languages(), which makes the
    same decision and also picks the single-pass language."""
    engine = engine or LocalWhisper(model)
    sample = _sample(blocks, n_sample)
    if not sample:
        return False, None
    results = engine.map([_clip(audio, b) for b in sample])
    return _per_block_decision(results, min_foreign_frac, min_foreign)


# --- the single-pass language ------------------------------------------------
#
# Whisper picks ONE language for a whole file from its first 30 seconds. When
# the opening isn't representative, the whole transcript suffers: a Hinglish
# meeting that opened in Hindi came out as garbled Devanagari; others came out
# in Urdu or Tamil script. The clips detect() already transcribes are spread
# over the whole meeting, so they vote on its language at no extra cost.

OPENING_S = 30   # the window Whisper detects a file's language from
MIN_VOTES = 3    # a language needs this many clips to win the vote


def choose_language(opening: str | None, votes: Counter, min_votes: int = MIN_VOTES) -> str | None:
    """The language to transcribe the whole file in.

    `opening` is what Whisper picks from the first 30 seconds; `votes` counts
    the languages of the clips sampled across the meeting. Keep the opening
    pick when it is English, when it agrees with the vote, or when the vote is
    unclear (fewer than `min_votes` for the leader, or a tie). Otherwise the
    vote's winner replaces it.

    English is kept even when Hindi leads the vote: an English pass over
    Hindi-heavy speech still gives a readable (translated) transcript, while a
    forced Hindi pass on that meeting came out patchy and looping. A wrong
    non-English pick has no such safety net, so the vote corrects it."""
    top = votes.most_common(2)
    if not top or top[0][1] < min_votes or (len(top) > 1 and top[0][1] == top[1][1]):
        return opening
    winner = top[0][0]
    if opening == "en" or opening == winner:
        return opening
    return winner


def _votes(results: list[dict]) -> Counter:
    """Whisper's language label for each clip that holds real speech. Noise
    the cleanup drops (short stray fragments, Urdu-script misreads of Hindi)
    doesn't vote. The label is Whisper's own, not the script's, so a Spanish
    meeting votes Spanish rather than being counted as Latin-script English."""
    votes: Counter = Counter()
    for r in results:
        lang = r.get("language") or "?"
        if _clean(r.get("text", ""), lang):
            votes[lang] += 1
    return votes


@dataclass(frozen=True)
class LanguagePlan:
    per_block: bool              # transcribe per speaker block (Chinese-heavy meetings)
    secondary: str | None        # the per-block path's second language
    language: str | None         # single pass: transcribe in this (None = Whisper decides)
    opening: str | None          # Whisper's own pick, from the first 30 seconds
    votes: dict[str, int]        # clip languages across the meeting


def plan_languages(audio, blocks: list[dict], *, model: str = DEFAULT_MODEL, engine=None,
                   n_sample: int = 20, min_foreign_frac: float = 0.20,
                   min_foreign: int = 3, min_votes: int = MIN_VOTES) -> LanguagePlan:
    """detect()'s per-block decision plus the single-pass language, from one
    batch: the opening 30 seconds and the sampled clips go to the engine
    together, so a cloud engine runs them in parallel."""
    engine = engine or LocalWhisper(model)
    sample = _sample(blocks, n_sample)
    if not sample:
        return LanguagePlan(False, None, None, None, {})
    opening, *results = engine.map(
        [audio[:SAMPLE_RATE * OPENING_S]] + [_clip(audio, b) for b in sample]
    )
    per_block, secondary = _per_block_decision(results, min_foreign_frac, min_foreign)
    votes = _votes(results)
    opening_lang = opening.get("language")
    return LanguagePlan(
        per_block=per_block,
        secondary=secondary,
        language=choose_language(opening_lang, votes, min_votes),
        opening=opening_lang,
        votes=dict(votes.most_common()),
    )


def is_multilingual(audio, blocks: list[dict], **kw) -> bool:
    return detect(audio, blocks, **kw)[0]


def transcribe_blocks(audio, blocks: list[dict], *, model: str = DEFAULT_MODEL,
                      secondary: str | None = None, engine=None) -> list[TranscriptTurn]:
    """Per-block transcription with per-block language detection + cleanup.

    A block whose auto-detected language falls outside {English, secondary} is
    re-transcribed forcing the meeting's `secondary` language — Whisper's stray
    third-language mis-detections (Spanish/Korean/Urdu on accented Hindi/Chinese)
    are the main source of garbage, and forcing the real language fixes them.
    Returns speaker-labelled turns, coalescing consecutive same-speaker blocks.

    `engine` is the Whisper engine (transcribe.build_engine); without one,
    `model` runs locally. A cloud engine transcribes several blocks at once."""
    engine = engine or LocalWhisper(model)
    # Languages we actually support — keep these as detected. Anything else is a
    # mis-detect (stray Spanish/Korean on accented speech) and gets re-transcribed
    # in the meeting's real secondary language. A genuine Hindi block in a Chinese
    # meeting stays Hindi (never force-translated to Chinese).
    real = {"en", "zh", "hi"}
    kept = [(b, _clip(audio, b)) for b in blocks]
    kept = [(b, c) for b, c in kept if len(c) >= SAMPLE_RATE * MIN_CLIP_S]
    results = engine.map([c for _, c in kept])
    if secondary:
        # re-transcribe mis-detected blocks in the meeting's real secondary language
        redo = [i for i, r in enumerate(results) if r.get("language", "en") not in real]
        again = engine.map([kept[i][1] for i in redo], language=secondary)
        for i, r in zip(redo, again):
            results[i] = {**r, "language": secondary}
    turns: list[TranscriptTurn] = []
    for (b, _), r in zip(kept, results):
        lang = r.get("language", "en")
        cleaned = _clean(r.get("text", ""), lang)
        if not cleaned:
            continue
        txt, _lang = cleaned
        if turns and turns[-1].speaker == b["speaker"]:
            turns[-1].text = f"{turns[-1].text} {txt}".strip()
        else:
            turns.append(TranscriptTurn(speaker=b["speaker"], text=txt))
    return turns


def lang_mix(turns: list[TranscriptTurn]) -> dict[str, int]:
    """Rough per-language turn count (by dominant script) — for logging."""
    mix: Counter = Counter()
    for t in turns:
        if _count(t.text, *_CJK):
            mix["zh"] += 1
        elif _count(t.text, *_DEVANAGARI):
            mix["hi"] += 1
        else:
            mix["en"] += 1
    return dict(mix)
