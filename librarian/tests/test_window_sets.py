"""The Sets page's proposal, its words, changing it and the drafts (S3 to S6, S8), on made-up facts."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from librarian.setplan.spec import GigSpec
from librarian.window import setpool as SP
from librarian.window import sets as S
from librarian.window.jobs import CANCELLED, DONE, JobRunner
from librarian.window.playfacts import HistoryList, PlayEntry, PlayFacts
from librarian.window.rbfacts import Facts, Playlist
from librarian.window.settings import support_dir

LIB = Path("/Volumes/SSD/Music/Library")
KEYS = ["Am", "Em", "Bm", "C", "G", "D", "F#m", "Dm"]


def _facts(n=40, *, extra=()):
    entries = {}
    for i in range(1, n + 1):
        genre = "House" if i % 2 else "Amapiano"
        e = PlayEntry(id=str(i), path=str(LIB / genre / f"t{i}.mp3"), title=f"Track {i}", artist=f"Artist {i}",
                      artist_id=f"a{i}", tempo=110.0 + (i % 15), key=KEYS[i % len(KEYS)], length=200 + i,
                      plays=i % 4)
        entries[e.id] = e
    for e in extra:
        entries[e.id] = e
    pf = PlayFacts(entries=entries)
    pf.lists = [HistoryList(id="h1", name="HISTORY (1)", date="2026-12-03", number=1, items=["1", "3", "5"])]
    facts = Facts()
    for p in (Playlist("500", "DJ Library", "root", True, 1), Playlist("501", "House", "500", False, 1),
              Playlist("502", "Amapiano", "500", False, 2)):
        facts.playlists[p.id] = p
    facts.play = pf
    facts.read_at = time.time()
    return facts


def _ctx(facts, home: Path):
    return SimpleNamespace(
        facts=SimpleNamespace(current=lambda: facts, facts=facts, status=lambda: {"found": True}),
        library=LIB, settings=SimpleNamespace(sources=[], genre_folder="DJ Library"), home=home)


def _pool(facts, must=()):
    genres, _ = SP.his_set_genres(facts, "DJ Library", LIB, [e.path for e in facts.play.entries.values()])
    return SP.build_pool(facts.play, facts, library=LIB, genres=genres, must=must)


# --- the words ---------------------------------------------------------------------------------------
def test_why_it_follows_in_a_djs_words():
    a = SimpleNamespace(camelot=(8, "A"), bpm=122.0, norm_key="a")
    b = SimpleNamespace(camelot=(8, "A"), bpm=124.0, norm_key="b")
    assert S.follow_words(None, b, {}) == "opens the set"
    assert S.follow_words(a, b, {}) == "same key, 2 faster"
    assert S.follow_words(a, b, {"a": {"b": 3}}) == "same key, 2 faster; you played it straight after that one 3 times"
    assert S.key_words((8, "A"), (9, "A")) == "one key up" and S.key_words((8, "A"), (7, "A")) == "one key down"
    assert S.key_words((8, "A"), (10, "A")) == "two keys up, a lift"
    assert S.key_words((8, "A"), (8, "B")) == "to the relative major"
    assert S.key_words((8, "B"), (8, "A")) == "to the relative minor"
    assert S.key_words((8, "A"), (9, "B")) == "a close key" and S.key_words((8, "A"), (2, "B")) == "keys clash: mix it short"
    assert S.key_words(None, (8, "A")) == "no key to compare"
    assert S.tempo_words(122.0, 122.3) == "same tempo" and S.tempo_words(124.0, 121.0) == "3 slower"
    assert S.tempo_words(70.0, 140.0) == "double time" and S.tempo_words(140.0, 70.0) == "half time"


def test_the_crowd_words_pick_the_engines_shapes_without_its_words():
    assert [label for _k, label, _a in S.CROWDS] == ["Warm-up", "Build", "Peak time", "Closing", "Two peaks"]
    assert S.spec_of(S.Draft(id="x", name="x", crowd="twopeaks")).arc == "journey"
    spec = S.spec_of(S.Draft(id="x", name="x", minutes=90, genres=[["Amapiano", 60], ["House", 40]], dial=70))
    assert spec.journey == [("Amapiano", 0.6), ("House", 0.4)] and spec.freshness == 0.7 and spec.n_slots() == 30


def test_the_minutes_of_each_track_give_the_number_of_places():
    """Minutes of each track (after the first run, S9): 1, 1.5, 2 and 3 are 60, 40, 30 and 20 tracks an hour."""
    places = {15: (15, 10, 8, 5), 60: (60, 40, 30, 20), 360: (360, 240, 180, 120)}
    for minutes, asked in places.items():
        specs = [S.spec_of(S.Draft(id="x", name="x", minutes=minutes, minutes_each=each)) for each in (1, 1.5, 2, 3)]
        assert tuple(spec.n_slots() for spec in specs) == asked, minutes
        assert [spec.tracks_per_hour for spec in specs] == [60, 40, 30, 20]
        assert all(type(spec.tracks_per_hour) is int for spec in specs)  # the engine's own field is a whole number
    for minutes in range(S.MIN_MINUTES, S.MAX_MINUTES + 1):  # at 3 every length has the engine's own places, as before
        assert S.spec_of(S.Draft(id="x", name="x", minutes=minutes)).n_slots() == GigSpec(minutes=minutes).n_slots()


# --- the drafts (S6) -----------------------------------------------------------------------------------
def test_drafts_are_kept_under_application_support_and_survive_a_restart(tmp_path):
    home = tmp_path / "home"
    store = S.SetStore(home)
    d = store.new("Friday: warm-up/peak")
    f = support_dir(home) / "sets" / "Friday- warm-up-peak.json"
    assert f.is_file() and json.loads(f.read_text())["name"] == "Friday: warm-up/peak"
    d.name, d.minutes = "Saturday", 120
    store.save(d)
    assert not f.exists() and (support_dir(home) / "sets" / "Saturday.json").is_file()
    again = S.SetStore(home)
    assert [(x.id, x.name, x.minutes) for x in again.all()] == [(d.id, "Saturday", 120)]
    assert store.new("Saturday").name == "Saturday (2)" and store.name_taken("saturday")
    (support_dir(home) / "sets" / "broken.json").write_text("{ no")
    third = S.SetStore(home)
    assert len(third.all()) == 2 and "broken.json" in third.problems[0]


def _saved(home: Path, name: str, **changes) -> dict:
    """The saved set's file as another version of the app left it: a value of ... takes the key out."""
    path = support_dir(home) / "sets" / f"{name}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for k, v in changes.items():
        if v is ...:
            del data[k]
        else:
            data[k] = v
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def test_a_saved_set_without_the_minutes_of_each_track_is_read_as_three(tmp_path):
    """S9: a file saved before the value was there, or holding one that is not in the list, reads as 3."""
    home = tmp_path / "home"
    d = S.SetStore(home).new("Friday")
    assert d.minutes_each == 2 and json.loads(
        (support_dir(home) / "sets" / "Friday.json").read_text(encoding="utf-8"))["minutes_each"] == 2
    for bad in (..., 0, None, 2.5, "2", "", True, [2], -1, 4):
        _saved(home, "Friday", minutes_each=2)
        _saved(home, "Friday", minutes_each=bad)
        store = S.SetStore(home)
        assert store.get(d.id).minutes_each == 3 and store.problems == [], bad
        assert S.spec_of(store.get(d.id)).n_slots() == 20, bad
    for good in (1, 1.5, 2, 3):
        _saved(home, "Friday", minutes_each=good)
        assert S.SetStore(home).get(d.id).minutes_each == good


def test_a_set_saved_before_the_minutes_of_each_track_proposes_the_set_it_did(tmp_path):
    home = tmp_path / "home"
    facts = _facts(80)
    pool = _pool(facts)
    store = S.SetStore(home)
    d = store.new("Friday")
    d.genres, d.must, d.dial = [["House", 60], ["Amapiano", 40]], ["7", "12"], 55
    d.minutes_each = 3
    store.save(d)
    three = S.SetStore(home).get(d.id)
    assert "minutes_each" not in _saved(home, "Friday", minutes_each=...)
    old = S.SetStore(home).get(d.id)
    for again in (False, True):
        for x in (three, old):
            S.propose(x, pool, again=again, pf=facts.play)
        assert len(old.places) == 20 and old.places == three.places and old.notes == three.notes


def test_where_a_new_set_starts_is_one_value_and_not_what_an_old_set_reads_as(tmp_path, monkeypatch):
    """S9.1: another start can be chosen later in one place; a set saved without the value stays at 3."""
    home = tmp_path / "home"
    old = S.SetStore(home).new("Old")
    _saved(home, "Old", minutes_each=...)
    monkeypatch.setattr(S, "NEW_SET_EACH", 1.5)
    store = S.SetStore(home)
    assert store.new("New").minutes_each == 1.5 and store.get(old.id).minutes_each == 3


@pytest.mark.parametrize("minutes, places", [(60, 30), (15, 8)])
def test_a_new_set_starts_at_two_minutes_of_each_track(tmp_path, minutes, places):
    """S9.1 amended by his answer of 26 Dec: the first proposal of a new set has a place for every 2 minutes."""
    facts = _facts(80)
    store = S.SetStore(tmp_path / "home")
    d = store.new("New")
    assert d.minutes_each == 2
    d.minutes = minutes
    store.save(d)
    again = S.SetStore(tmp_path / "home").get(d.id)
    assert again.minutes_each == 2 and S.spec_of(again).n_slots() == places
    S.propose(again, _pool(facts), again=False, pf=facts.play)
    assert len(again.places) == places


# --- proposing, locking, swapping, removing (S4, S5) -------------------------------------------------
def test_a_proposal_has_its_places_its_words_and_its_total():
    facts = _facts()
    pool = _pool(facts)
    d = S.Draft(id="d", name="Friday", minutes=30, genres=[["House", 100]])
    S.propose(d, pool, again=False, pf=facts.play)
    v = S.view(d, pool, pf=facts.play)
    assert len(v["rows"]) == 10 and all(r["genre"] == "House" for r in v["rows"])
    assert v["rows"][0]["why"] == "opens the set" and "," in v["rows"][1]["why"]
    assert v["total"]["tracks"] == 10 and "about 3 min of each" in v["total"]["words"]
    first = v["rows"][0]
    assert {"place", "title", "artist", "tempo", "key", "genre", "length", "plays"} <= set(first)
    assert first["key"] in KEYS  # as Rekordbox writes it


def test_locks_are_kept_and_the_rest_changes_when_proposing_again():
    facts = _facts(80)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=30)
    S.propose(d, pool, again=False)
    before = [p["id"] for p in d.places]
    S.lock(d, 4, before[4], True)
    S.propose(d, pool, again=True)
    after = [p["id"] for p in d.places]
    assert after[4] == before[4] and d.places[4]["locked"]
    assert not (set(after) - {before[4]}) & set(before)  # every unlocked track is new
    with pytest.raises(S.SetError):
        S.lock(d, 4, "not-the-one", False)


def test_swap_offers_five_and_changes_one_place_only():
    facts = _facts(60)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=30)
    S.propose(d, pool, again=False)
    before = [p["id"] for p in d.places]
    alts = S.alternates(d, pool, 3, before[3])
    assert len(alts) == 5 and not {a["id"] for a in alts} & set(before) and all(a["why"] for a in alts)
    S.swap(d, pool, 3, before[3], alts[2]["id"])
    after = [p["id"] for p in d.places]
    assert after[:3] == before[:3] and after[4:] == before[4:] and after[3] == alts[2]["id"]
    assert d.places[3]["locked"]  # chosen by him: kept when proposing again
    with pytest.raises(S.SetError):
        S.swap(d, pool, 3, after[3], before[5])  # already in the set


def test_a_second_version_of_a_song_in_the_set_is_never_offered():
    gold = [PlayEntry(id="91", path=str(LIB / "House" / "g1.mp3"), title="Gold (Intro)", artist="Gee",
                      artist_id="g", tempo=120.0, key="Am", length=240, plays=50),
            PlayEntry(id="92", path=str(LIB / "House" / "g2.mp3"), title="Gold (Extended)", artist="Gee",
                      artist_id="g", tempo=120.0, key="Am", length=300, plays=50)]
    facts = _facts(30, extra=gold)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=15, must=["91"])
    S.propose(d, pool, again=False)
    ids = [p["id"] for p in d.places]
    assert "91" in ids and "92" not in ids
    i = ids.index("91") + 1 if ids.index("91") + 1 < len(ids) else ids.index("91") - 1
    assert "92" not in {a["id"] for a in S.alternates(d, pool, i, ids[i], k=100)}


def test_a_second_version_of_a_song_read_widely_is_never_offered():
    """S2a: "Gold" by "Gee & Kay" in the set keeps out "Gold (Extended)" by Kay and an untagged "Gold"."""
    gold = [PlayEntry(id="91", path=str(LIB / "House" / "g1.mp3"), title="Gold (Intro)", artist="Gee & Kay",
                      artist_id="g", tempo=120.0, key="Am", length=240, plays=50),
            PlayEntry(id="92", path=str(LIB / "House" / "g2.mp3"), title="Gold (Extended)", artist="Kay",
                      artist_id="k", tempo=120.0, key="Am", length=300, plays=50),
            PlayEntry(id="93", path=str(LIB / "House" / "g3.mp3"), title="Gold", artist=None,
                      artist_id=None, tempo=120.0, key="Am", length=200, plays=50)]
    facts = _facts(30, extra=gold)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=15, must=["91"])
    S.propose(d, pool, again=False)
    ids = [p["id"] for p in d.places]
    assert "91" in ids and not {"92", "93"} & set(ids)
    i = ids.index("91") + 1 if ids.index("91") + 1 < len(ids) else ids.index("91") - 1
    assert not {"92", "93"} & {a["id"] for a in S.alternates(d, pool, i, ids[i], k=100)}


def test_removed_tracks_stay_out_and_a_removed_must_play_is_no_longer_a_must():
    facts = _facts(50)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=30, must=["7"])
    S.propose(d, pool, again=False)
    ids = [p["id"] for p in d.places]
    assert "7" in ids and d.places[ids.index("7")]["must"]
    S.remove(d, ids.index("7"), "7")
    S.remove(d, 0, d.places[0]["id"])
    assert len(d.places) == 8 and d.must == []
    S.propose(d, pool, again=True)
    assert "7" not in [p["id"] for p in d.places] and ids[0] not in [p["id"] for p in d.places]


def test_what_could_not_be_done_is_said_above_the_set():
    short = PlayEntry(id="81", path=str(LIB / "House" / "intro.mp3"), title="Intro Skit", artist="Zed",
                      artist_id="z", tempo=100.0, key="Am", length=40)
    nokey = PlayEntry(id="82", path=str(LIB / "House" / "nokey.mp3"), title="No key", artist="Zed",
                      artist_id="z", tempo=100.0, key=None, length=240)
    facts = _facts(20, extra=[short, nokey])
    pool = _pool(facts, must=["81", "82"])
    d = S.Draft(id="d", name="F", minutes=90, genres=[["Amapiano", 50], ["House", 50]], must=["81", "82"])
    S.propose(d, pool, again=False, pf=facts.play)
    assert "81" in [p["id"] for p in d.places]  # a must-play is never left out for its length
    text = " ".join(d.notes)
    assert "Must-play Zed – No key cannot be in a set" in text and "analyse it in Rekordbox" in text
    assert "Amapiano: only 10 tracks can be used, for about 15 places." in text
    assert "House: only 11 tracks can be used, for about 15 places." in text
    assert "The set has 21 tracks, not 30: not enough tracks fit what you asked for." in text


def test_more_must_plays_than_places_are_named():
    facts = _facts(30)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=6, must=["1", "2", "3"])
    S.propose(d, pool, again=False)
    assert len(d.places) == 2 and any("did not fit" in n for n in d.notes)


# --- the job (S8) ----------------------------------------------------------------------------------------
def test_proposing_is_a_job_with_progress_and_cancel_changes_nothing(tmp_path):
    facts = _facts(60)
    ctx = _ctx(facts, tmp_path / "home")
    store, cache, jobs = S.SetStore(ctx.home), S.PoolCache(), JobRunner()
    d = store.new("F")
    d.minutes, d.minutes_each = 60, 3
    store.save(d)
    job = jobs.start("propose-set", "Propose a set", S.propose_job(ctx, store, cache, d.id, again=False))
    j = jobs.wait(job.id)
    assert j.state == DONE and j.result["tracks"] == 20 and j.done == j.total == 20
    assert len(S.SetStore(ctx.home).get(d.id).places) == 20  # saved
    before = list(d.places)

    def slow(i, t):
        time.sleep(0.05)
    real = S.build_set
    try:
        S.build_set = lambda *a, step=None, **k: real(*a, step=lambda i, t: (step(i, t), slow(i, t)), **k)
        job = jobs.start("propose-set", "Propose a set", S.propose_job(ctx, store, cache, d.id, again=True))
        time.sleep(0.15)
        jobs.cancel(job.id)
        assert jobs.wait(job.id).state == CANCELLED
    finally:
        S.build_set = real
    assert store.get(d.id).places == before


def test_proposing_again_with_few_tracks_changes_all_it_can_and_fills_every_place():
    facts = _facts(30)  # 15 House tracks
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=30, genres=[["House", 100]])  # 10 places
    S.propose(d, pool, again=False)
    first = [p["id"] for p in d.places]
    S.propose(d, pool, again=True)
    second = [p["id"] for p in d.places]
    assert len(second) == 10 and len(set(second) - set(first)) == 5  # the 5 House tracks not yet proposed
    S.propose(d, pool, again=True)
    assert len(d.places) == 10  # never short: earlier tracks fill what new ones cannot


# --- after the review ---------------------------------------------------------------------------------
def test_swapping_out_a_must_play_takes_it_off_the_must_plays():
    facts = _facts(60)
    pool = _pool(facts, must=["7"])
    d = S.Draft(id="d", name="F", minutes=30, must=["7"])
    S.propose(d, pool, again=False)
    i = [p["id"] for p in d.places].index("7")
    to = S.alternates(d, pool, i, "7")[0]["id"]
    S.swap(d, pool, i, "7", to)
    assert d.must == [] and d.places[i] == {"id": to, "locked": True, "must": False}
    S.propose(d, pool, again=True)
    assert "7" not in [p["id"] for p in d.places]


def test_a_locked_track_that_cannot_be_used_any_more_is_named_when_proposing_again():
    facts = _facts(60)
    pool = _pool(facts)
    d = S.Draft(id="d", name="F", minutes=30)
    S.propose(d, pool, again=False, pf=facts.play)
    gone = d.places[2]["id"]
    S.lock(d, 2, gone, True)
    facts.play.entries[gone].key = None  # after a Refresh Rekordbox has no key for it
    facts.play._located, facts.play._folded = None, {}
    pool = _pool(facts)
    S.propose(d, pool, again=True, pf=facts.play)
    assert gone not in [p["id"] for p in d.places]
    assert any(n.startswith(f"Locked track Artist {gone} – Track {gone} cannot be used now") for n in d.notes), d.notes


def test_a_saved_set_that_could_not_be_read_is_never_overwritten(tmp_path):
    home = tmp_path / "home"
    folder = support_dir(home) / "sets"
    folder.mkdir(parents=True)
    (folder / "Friday.json").write_text("{ not a set")
    store = S.SetStore(home)
    d = store.new("Friday")
    assert d.name != "Friday" and (folder / "Friday.json").read_text() == "{ not a set"
    other = store.new("Other")
    other.name = "friday"
    with pytest.raises(S.SetError):
        store.save(other)
    assert (folder / "Friday.json").read_text() == "{ not a set"


def test_the_pool_is_built_once_for_routes_with_and_without_must_plays(monkeypatch):
    short = PlayEntry(id="81", path=str(LIB / "House" / "intro.mp3"), title="Intro Skit", artist="Zed",
                      artist_id="z", tempo=100.0, key="Am", length=40)
    facts = _facts(30, extra=[short])
    calls = []
    real = SP.build_pool
    monkeypatch.setattr(SP, "build_pool", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    ctx = _ctx(facts, Path("/nowhere"))
    cache = S.PoolCache()
    plain = cache.get(ctx)
    with_must = cache.get(ctx, must=("81",))
    again = cache.get(ctx)
    assert len(calls) == 1 and again is plain
    assert plain.candidate("81") is None and plain.left_out == {SP.LENGTH: 1}
    assert with_must.candidate("81") is not None and not with_must.left_out
    assert with_must.must_missing == {} and len(with_must.candidates) == len(plain.candidates) + 1
    assert cache.get(ctx, must=["81"]) is with_must
