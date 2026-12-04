"""A Whisper segment that no diarization turn overlaps would otherwise show up
as an extra 'Guest' attendee who never spoke. Within a second of someone's turn
(Whisper's timestamps drift about that much) it is theirs; further away it is
speech the diarizer missed or a hallucination, so it stays unattributed and is
shown as 'Unclear', which is never an attendee."""

from plaud_worker import naming
from plaud_worker.diarize import DiarTurn, label_segments
from plaud_worker.models import TranscriptTurn
from plaud_worker.transcribe import Segment

TURNS = [DiarTurn(0.0, 3.0, "SPEAKER_00"), DiarTurn(10.0, 12.0, "SPEAKER_01")]


def test_overlap_still_decides_when_there_is_one():
    out = label_segments([Segment(10.5, 11.0, "Hi.")], TURNS)
    assert [(t.speaker, t.text) for t in out] == [("SPEAKER_01", "Hi.")]


def test_fragment_just_after_a_turn_goes_to_that_speaker():
    out = label_segments([Segment(3.5, 4.0, "Oh,")], TURNS)
    assert [t.speaker for t in out] == ["SPEAKER_00"]


def test_fragment_just_before_a_turn_goes_to_that_speaker():
    out = label_segments([Segment(9.0, 9.6, "Okay.")], TURNS)
    assert [t.speaker for t in out] == ["SPEAKER_01"]


def test_fragments_just_outside_the_first_and_last_turns():
    out = label_segments([Segment(-1.0, -0.5, "Hello?"), Segment(12.5, 13.0, "Bye.")], TURNS)
    assert [t.speaker for t in out] == ["SPEAKER_00", "SPEAKER_01"]


def test_speech_far_from_every_turn_stays_unattributed():
    # 3 s from SPEAKER_00, 3.5 s from SPEAKER_01: nobody's.
    out = label_segments([Segment(6.0, 6.5, "they are telling")], TURNS)
    assert [t.speaker for t in out] == [None]


def test_reassigned_fragment_merges_into_its_speakers_turn():
    segs = [Segment(1.0, 2.5, "So the board"), Segment(3.2, 3.6, "is ready."),
            Segment(10.2, 11.0, "Great.")]
    out = label_segments(segs, TURNS)
    assert [(t.speaker, t.text) for t in out] == [
        ("SPEAKER_00", "So the board is ready."), ("SPEAKER_01", "Great.")]


def test_no_turns_at_all_leaves_the_speaker_unknown():
    # Nothing was diarized (a silent recording): there is nobody to attach to.
    out = label_segments([Segment(0.0, 1.0, "Thank you.")], [])
    assert [t.speaker for t in out] == [None]


def test_unattributed_speech_is_shown_as_unclear_not_a_guest():
    turns = [TranscriptTurn("SPEAKER_00", "a"), TranscriptTurn(None, "b"),
             TranscriptTurn("SPEAKER_01", "c")]
    out = naming.display_names(turns, {"SPEAKER_00": "Sam", "SPEAKER_01": None})
    assert out == {"SPEAKER_00": "Sam", None: "Unclear", "SPEAKER_01": "Guest 1"}


def test_unclear_is_not_an_attendee():
    display = {"SPEAKER_00": "Sam", None: "Unclear", "SPEAKER_01": "Guest 1"}
    assert naming.attendee_names(display) == ["Guest 1", "Sam"]
