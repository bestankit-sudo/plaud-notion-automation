"""The matching rule: max(best prototype, centroid), gated by a runner-up margin.

Prototypes-only matching published a real speaker as "Guest 1" on 2026-10-07 —
her best enrolled sample scored 0.7411 against the 0.75 gate while her centroid
scored 0.7939. Consulting the centroid fixes that, but on its own it also lets a
*different* sample of the same voice win against the wrong person's centroid, so
the winner must lead the runner-up name as well.
"""

import math

import numpy as np

from plaud_worker.voiceprints import VoiceprintStore

DIM = 256
THR = 0.75


def _query() -> np.ndarray:
    """The identity direction every fixture is built around."""
    q = np.zeros(DIM, dtype=np.float32)
    q[0] = 1.0
    return q


def _pair(noise_a: int, noise_b: int, target_centroid: float):
    """Two prototypes of one person whose *centroid* scores `target_centroid`
    against the query while each prototype alone scores strictly less.

    y = e0 + b*n_a and z = e0 + b*n_b with n_a, n_b orthogonal to each other and
    to e0. Averaging halves the noise energy, so
        cos(e0, centroid) = 1/sqrt(1 + b^2/2)  >  1/sqrt(1 + b^2) = cos(e0, y).
    This is the geometry of the real miss: condition-specific noise that is in
    every individual sample but cancels in the average.
    """
    b = math.sqrt(2 * (1 / target_centroid**2 - 1))
    y, z = np.zeros(DIM, dtype=np.float32), np.zeros(DIM, dtype=np.float32)
    y[0] = z[0] = 1.0
    y[noise_a] = b
    z[noise_b] = b
    return y, z


def test_centroid_rescues_a_match_that_every_prototype_misses(tmp_path):
    """The 2026-10-07 regression: best prototype below the gate, centroid above."""
    s = VoiceprintStore(tmp_path / "vp.db")
    q = _query()
    y, z = _pair(1, 2, target_centroid=0.8412)
    s.enroll("Sonia", y)
    s.enroll("Sonia", z)

    # precondition — the old rule's basis really is below the gate
    per_prototype = max(
        float(np.dot(q / np.linalg.norm(q), v / np.linalg.norm(v))) for v in (y, z)
    )
    assert per_prototype < THR, f"fixture is not a near-miss: {per_prototype}"

    name, score = s.match(q, threshold=THR)
    assert name == "Sonia"
    assert score > per_prototype          # the centroid is what cleared the gate
    assert score >= THR
    s.close()


def test_margin_rejects_a_near_tie_between_two_people(tmp_path):
    """Taking the max alone admits a wrong name: on the real library a Sonia
    sample scores 0.7540 against Neha Aggrawal's centroid while Sonia's own
    basis reaches 0.7411. A 0.0129 lead must not be enough to put a name on a
    page — precision first, so this becomes a Guest."""
    s = VoiceprintStore(tmp_path / "vp.db")
    q = _query()
    for v in _pair(1, 2, target_centroid=0.7411):
        s.enroll("Sonia", v)
    for v in _pair(3, 4, target_centroid=0.7540):
        s.enroll("Neha Aggrawal", v)

    name, score = s.match(q, threshold=THR)
    assert score >= THR, "fixture must clear the threshold, so only the margin can reject"
    assert name is None, f"a {score:.4f} near-tie must not be named"
    s.close()


def test_margin_zero_restores_the_pure_threshold_test(tmp_path):
    """The escape hatch, and the reason the default is not 0: without the margin
    this exact fixture names the wrong person."""
    s = VoiceprintStore(tmp_path / "vp.db")
    q = _query()
    for v in _pair(1, 2, target_centroid=0.7411):
        s.enroll("Sonia", v)
    for v in _pair(3, 4, target_centroid=0.7540):
        s.enroll("Neha Aggrawal", v)

    assert s.match(q, threshold=THR, margin=0.0)[0] == "Neha Aggrawal"
    s.close()


def test_a_decisive_winner_still_matches(tmp_path):
    """The margin must not cost ordinary matches — most have a wide lead."""
    s = VoiceprintStore(tmp_path / "vp.db")
    q = _query()
    s.enroll("Ankit Bhangar", q)
    other = np.zeros(DIM, dtype=np.float32)
    other[5] = 1.0
    s.enroll("Someone Else", other)

    name, score = s.match(q, threshold=THR)
    assert name == "Ankit Bhangar" and score > 0.99
    s.close()


def test_single_enrolled_name_has_no_runner_up_to_beat(tmp_path):
    """A library with one name must still match — there is nothing to lead."""
    s = VoiceprintStore(tmp_path / "vp.db")
    s.enroll("Solo", _query())
    assert s.match(_query(), threshold=THR)[0] == "Solo"
    s.close()


def test_legacy_name_with_no_prototypes_matches_on_its_centroid(tmp_path):
    """Pre-prototype enrollments only have a voiceprints row; they must still
    match. Inserted directly because enroll() always writes a prototype."""
    s = VoiceprintStore(tmp_path / "vp.db")
    v = _query()
    s._conn.execute(
        "INSERT INTO voiceprints (name, embedding, n) VALUES (?, ?, 1)",
        ("Legacy Person", v.tobytes()),
    )
    s._conn.commit()

    assert s.match(v, threshold=THR)[0] == "Legacy Person"
    s.close()


def test_score_is_reported_even_when_no_name_qualifies(tmp_path):
    """naming.py builds the labelmap from the returned score, so a rejection
    must still say how close the Guest came."""
    s = VoiceprintStore(tmp_path / "vp.db")
    far = np.zeros(DIM, dtype=np.float32)
    far[7] = 1.0
    s.enroll("Someone", far)

    name, score = s.match(_query(), threshold=THR)
    assert name is None
    assert score == 0.0          # orthogonal, not a sentinel
    s.close()


def test_empty_library_rejects_without_crashing(tmp_path):
    s = VoiceprintStore(tmp_path / "vp.db")
    assert s.match(_query(), threshold=THR) == (None, -1.0)
    s.close()
