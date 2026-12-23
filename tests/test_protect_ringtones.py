"""Offline tests for protect_ringtones.py, run against a fake Protect console.

All IDs, file names and MAC addresses here are made up. They follow the patterns
real Protect data uses: 24-hex object IDs that start with their creation time, and
chime track names that are version-1 UUIDs.
"""
import copy
import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("protect_ringtones", ROOT / "protect_ringtones.py")
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)

UUID_EPOCH_OFFSET = 12219292800  # seconds from 1582-10-15 to 1970-01-01
NODE = "0a1b2c3d4e5f"            # made-up MAC address
CLOCK_OFFSET = 149.7             # seconds the track UUID lags the ringtone ID


def oid(unix_seconds, suffix="aaaaaaaaaaaaaaaa"):
    """A Protect-style object ID created at `unix_seconds`."""
    return f"{unix_seconds:08x}{suffix}"


def track_uuid(unix_seconds, clock_seq="1abc"):
    """A version-1 UUID track name whose timestamp is `unix_seconds`."""
    ts = f"{int((unix_seconds + UUID_EPOCH_OFFSET) * 1e7):015x}"
    return f"{ts[7:]}-{ts[3:7]}-1{ts[:3]}-{clock_seq}-{NODE}"


T_BELLS, T_HALLS, T_TEST = 1795000000, 1795000048, 1795800000
BELLS = {"id": oid(T_BELLS), "name": "sleighbells", "size": 87, "isDefault": False}
HALLS = {"id": oid(T_HALLS, "bbbbbbbbbbbbbbbb"), "name": "deckthehalls", "size": 58, "isDefault": False}
TEST = {"id": oid(T_TEST, "cccccccccccccccc"), "name": "TEST", "size": 108, "isDefault": False}
TRAD = {"id": oid(1700000000, "dddddddddddddddd"), "name": "Traditional", "size": 176, "isDefault": True}
TONES = [TRAD, BELLS, HALLS, TEST]

BELLS_TRACK = track_uuid(T_BELLS + CLOCK_OFFSET)
HALLS_TRACK = track_uuid(T_HALLS + CLOCK_OFFSET)
TEST_TRACK = track_uuid(T_TEST + CLOCK_OFFSET)


def track(no, name, size):
    return {"track_no": no, "name": name, "size": size, "volume": 100, "state": "exist"}


TRACKS = [
    track(1, "Default", 209972),
    track(2, "Traditional", 180740),
    track(5, TEST_TRACK, 111054),       # 108 KB
    track(6, track_uuid(1700500000), 38958),
    track(9, BELLS_TRACK, 89116),       # 87 KB
    track(10, HALLS_TRACK, 59649),      # 58 KB
]

CHIME_ID, CAM_ID = "0c0c0c0c0c0c0c0c0c0c0c0c", "0d0d0d0d0d0d0d0d0d0d0d0d"


def make_chime(tracks):
    return {"id": CHIME_ID, "name": "Hall chime", "speakerTrackList": tracks,
            "ringSettings": [{"cameraId": CAM_ID, "volume": 100, "repeatTimes": 1,
                              "ringtoneId": f"{BELLS_TRACK}.mp3"}]}


def make_doorbell(ringtone_id=None, custom=True):
    return {"id": CAM_ID, "name": "Front door", "type": "UVC G4 Doorbell Pro",
            "featureFlags": {"isDoorbell": True, "supportCustomRingtone": custom},
            "speakerSettings": {"isEnabled": True, "repeatTimes": 1, "ringVolume": 100,
                                "ringtoneId": ringtone_id or f"{TEST_TRACK}.ogg"}}


class FakeProtect:
    """Stands in for protect_ringtones.Protect, recording every write."""

    def __init__(self, tones=TONES, tracks=TRACKS, doorbell=None, chimes=True, push=None):
        self.tones, self.tracks = tones, list(tracks)
        self.doorbell = doorbell or make_doorbell()
        self.has_chimes, self.push = chimes, push
        self.writes, self.chime_reads = [], 0

    def req(self, method, path, **kw):
        if method != "GET":
            self.writes.append((method, path, copy.deepcopy(kw.get("json"))))
            if method == "POST":
                return {"id": oid(T_TEST + 999, "eeeeeeeeeeeeeeee"), "name": kw["data"]["name"]}
            return {}
        if path == "/ringtones":
            return copy.deepcopy(self.tones)
        if path == "/chimes":
            return [make_chime(self.tracks)] if self.has_chimes else []
        if path.startswith("/chimes/"):
            self.chime_reads += 1
            if self.push and self.chime_reads == 3:  # file lands on the chime later
                self.tracks.append(self.push)
            return make_chime(self.tracks)
        if path == "/cameras":
            return [self.doorbell, {"id": "0e" * 12, "name": "Driveway", "type": "UVC G4 Bullet"}]
        if path.startswith("/cameras/"):
            return self.doorbell
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture(autouse=True)
def fake_clock(monkeypatch):
    """Make waiting instant: sleep() just moves a fake clock forward."""
    now = [1_000_000.0]

    def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(pr.time, "time", lambda: now[0])
    monkeypatch.setattr(pr.time, "sleep", sleep)


@pytest.fixture
def run(monkeypatch):
    """Run main() with the given arguments against a fake console."""
    monkeypatch.setenv("UNIFI_HOST", "192.0.2.1")
    monkeypatch.setenv("UNIFI_USER", "localadmin")
    monkeypatch.setenv("UNIFI_PASSWORD", "not-a-real-password")

    def _run(*argv, fake=None):
        fake = fake or FakeProtect()
        monkeypatch.setattr(pr, "Protect", lambda *a, **k: fake)
        monkeypatch.setattr(sys, "argv", ["protect_ringtones.py", *argv])
        try:
            pr.main()
        except SystemExit as e:
            fake.exit = e.code
        else:
            fake.exit = None
        return fake

    return _run


def ringtone_ids_written(fake):
    out = []
    for method, path, body in fake.writes:
        if method == "PATCH" and path.startswith("/chimes/"):
            out.append(body["ringSettings"][0]["ringtoneId"])
        elif method == "PATCH" and path.startswith("/cameras/"):
            out.append(body["speakerSettings"]["ringtoneId"])
    return out


# --- Matching ringtones to chime tracks ---------------------------------------------

@pytest.mark.parametrize("tone,expected", [(BELLS, BELLS_TRACK), (HALLS, HALLS_TRACK), (TEST, TEST_TRACK)])
def test_each_custom_ringtone_matches_its_track(tone, expected):
    assert pr.track_for(make_chime(TRACKS), tone, TONES)["name"] == expected


def test_builtin_ringtones_have_no_track():
    assert pr.track_for(make_chime(TRACKS), TRAD, TONES) is None


def test_same_size_ringtones_are_told_apart_by_time():
    t_new = T_TEST + 3600
    new = {"id": oid(t_new, "ffffffffffffffff"), "name": "NEW", "size": 87, "isDefault": False}
    new_track = track_uuid(t_new + CLOCK_OFFSET)
    chime = make_chime(TRACKS + [track(11, new_track, 89500)])
    tones = TONES + [new]
    assert pr.track_for(chime, new, tones)["name"] == new_track
    assert pr.track_for(chime, BELLS, tones)["name"] == BELLS_TRACK


def test_new_ringtone_is_not_matched_to_another_ringtones_track():
    new = {"id": oid(T_TEST + 3600, "ffffffffffffffff"), "name": "NEW", "size": 87, "isDefault": False}
    assert pr.track_for(make_chime(TRACKS), new, TONES + [new]) is None


# --- Assigning to a chime ------------------------------------------------------------

def test_assign_custom_ringtone_to_chime_uses_track_name(run):
    fake = run("--ringtone", "TEST", "--chime", CHIME_ID, "--doorbell", CAM_ID)
    assert fake.exit is None
    assert ringtone_ids_written(fake) == [f"{TEST_TRACK}.mp3"]


def test_assign_builtin_ringtone_to_chime_uses_id(run):
    fake = run("--ringtone", "traditional", "--chime", CHIME_ID, "--doorbell", CAM_ID)
    assert ringtone_ids_written(fake) == [TRAD["id"]]


def test_assign_waits_for_file_to_reach_chime(run):
    t_new = T_TEST + 3600
    new = {"id": oid(t_new, "ffffffffffffffff"), "name": "NEW", "size": 87, "isDefault": False}
    new_track = track_uuid(t_new + CLOCK_OFFSET)
    fake = FakeProtect(tones=TONES + [new], push=track(11, new_track, 89500))
    run("--ringtone", "NEW", "--chime", CHIME_ID, "--doorbell", CAM_ID, fake=fake)
    assert ringtone_ids_written(fake) == [new["id"], f"{new_track}.mp3"]


def test_assign_to_unpaired_doorbell_fails(run):
    fake = run("--ringtone", "TEST", "--chime", CHIME_ID, "--doorbell", "0f" * 12)
    assert "isn't paired" in str(fake.exit)
    assert fake.writes == []


# --- Setting the doorbell's own tone -------------------------------------------------

def test_doorbell_custom_ringtone_uses_ogg_track_name(run):
    fake = run("--ringtone", "TEST", "--doorbell", CAM_ID)
    assert fake.exit is None
    assert fake.writes == [("PATCH", f"/cameras/{CAM_ID}",
                            {"speakerSettings": {"ringtoneId": f"{TEST_TRACK}.ogg"}})]


def test_doorbell_builtin_ringtone_uses_id(run):
    fake = run("--ringtone", "Traditional", "--doorbell", CAM_ID)
    assert ringtone_ids_written(fake) == [TRAD["id"]]


def test_doorbell_custom_ringtone_needs_a_chime(run):
    fake = run("--ringtone", "TEST", "--doorbell", CAM_ID, fake=FakeProtect(chimes=False))
    assert "assign the ringtone to a chime" in str(fake.exit)
    assert fake.writes == []


def test_doorbell_without_custom_support_rejects_custom_ringtone(run):
    fake = run("--ringtone", "TEST", "--doorbell", CAM_ID,
               fake=FakeProtect(doorbell=make_doorbell(custom=False)))
    assert "can't play custom ringtones" in str(fake.exit)


def test_non_doorbell_camera_is_rejected(run):
    cam = {"id": "0e" * 12, "name": "Driveway", "type": "UVC G4 Bullet"}
    fake = run("--ringtone", "TEST", "--doorbell", cam["id"], fake=FakeProtect(doorbell=cam))
    assert "isn't a doorbell" in str(fake.exit)


# --- Uploading -----------------------------------------------------------------------

def test_upload_sends_file_and_name(run, tmp_path):
    mp3 = tmp_path / "chime.mp3"
    mp3.write_bytes(b"ID3" + b"\0" * 100)
    fake = run(str(mp3), "--name", "Gate")
    assert fake.exit is None
    assert [w[:2] for w in fake.writes] == [("POST", "/ringtones")]


def test_upload_rejects_files_over_1mb(run, tmp_path):
    mp3 = tmp_path / "big.mp3"
    mp3.write_bytes(b"\0" * (pr.MAX_BYTES + 1))
    fake = run(str(mp3))
    assert "1 MB" in str(fake.exit)
    assert fake.writes == []


# --- Listing and deleting ------------------------------------------------------------

def test_list_shows_ringtone_names(run, capsys):
    run("--list")
    out = capsys.readouterr().out
    assert f"{BELLS_TRACK}.mp3 (sleighbells)" in out
    assert f"{TEST_TRACK}.ogg (TEST)" in out


def test_delete_refuses_ringtone_in_use(run):
    fake = run("--delete", "TEST")  # the doorbell uses it
    assert "in use on: Front door" in str(fake.exit)
    assert fake.writes == []


def test_delete_with_force(run):
    fake = run("--delete", "TEST", "--force")
    assert fake.writes == [("DELETE", f"/ringtones/{TEST['id']}", None)]


def test_delete_unused_ringtone(run):
    fake = run("--delete", "deckthehalls")
    assert fake.writes == [("DELETE", f"/ringtones/{HALLS['id']}", None)]


def test_delete_refuses_builtin(run):
    fake = run("--delete", "Traditional")
    assert "built-in" in str(fake.exit)


# --- Arguments -----------------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    ["--chime", CHIME_ID, "--ringtone", "TEST"],
    ["--ringtone", "TEST"],
    ["--list", "--doorbell", CAM_ID],
    ["--delete", "TEST", "--list"],
    [],
])
def test_invalid_argument_combinations(run, argv):
    assert run(*argv).exit == 2


def test_host_and_user_fall_back_to_environment(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake_protect(host, user, password, verify):
        seen.update(host=host, user=user)
        raise Stop

    monkeypatch.setenv("UNIFI_HOST", "192.0.2.9")
    monkeypatch.setenv("UNIFI_USER", "envuser")
    monkeypatch.setenv("UNIFI_PASSWORD", "x")
    monkeypatch.setattr(pr, "Protect", fake_protect)
    monkeypatch.setattr(sys, "argv", ["p", "--list"])
    with pytest.raises(Stop):
        pr.main()
    assert seen == {"host": "192.0.2.9", "user": "envuser"}

    monkeypatch.setattr(sys, "argv", ["p", "--list", "--host", "192.0.2.10", "--user", "cli"])
    with pytest.raises(Stop):
        pr.main()
    assert seen == {"host": "192.0.2.10", "user": "cli"}
