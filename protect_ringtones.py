#!/usr/bin/env python3
"""
Upload an MP3 as a custom UniFi Protect ringtone, assign a ringtone (new or
existing) to a chime for a specific doorbell or to the doorbell itself, and list or
delete ringtones.

Uses Protect's PRIVATE (undocumented) API - the same calls the Protect web UI
makes. It needs a LOCAL UniFi OS user (not a UI.com SSO account with MFA) with
admin rights in Protect. A Protect update could change these endpoints.

Requirements:  pip install requests

Environment variables (optional):
  UNIFI_HOST      console IP or URL, used when --host isn't given
  UNIFI_USER      local UniFi OS username, used when --user isn't given
  UNIFI_PASSWORD  password for that user; you're prompted if it isn't set

Examples:
  # Upload only
  UNIFI_PASSWORD='...' python3 protect_ringtones.py \
      --host 192.168.1.1 --user localadmin --insecure doorbell.mp3 --name "Front door"

  # List chimes/doorbells and ringtones so you can find IDs
  python3 protect_ringtones.py --host 192.168.1.1 --user localadmin --insecure --list

  # Upload and set it as the tone a chime plays when a given doorbell rings
  python3 protect_ringtones.py --host 192.168.1.1 --user localadmin --insecure \
      doorbell.mp3 --name "Front door" --chime <CHIME_ID> --doorbell <CAMERA_ID>

  # Assign an existing ringtone (custom or built-in, by ID or name) without uploading
  python3 protect_ringtones.py --host 192.168.1.1 --user localadmin --insecure \
      --ringtone "Front door" --chime <CHIME_ID> --doorbell <CAMERA_ID>

  # Set the tone the doorbell itself plays when pressed (leave out --chime). A custom
  # ringtone must already be on a chime, since that's where its file name is read from.
  python3 protect_ringtones.py --host 192.168.1.1 --user localadmin --insecure \
      --ringtone "Front door" --doorbell <CAMERA_ID>

  # Delete a custom ringtone by ID or name (refuses if a chime or doorbell still uses
  # it, unless --force is given; built-in ringtones can't be deleted)
  python3 protect_ringtones.py --host 192.168.1.1 --user localadmin --insecure \
      --delete "Front door"
"""
import argparse
import getpass
import os
import sys
import time

import requests

MAX_BYTES = 1024 * 1024  # Protect rejects ringtones over ~1 MB


class Protect:
    def __init__(self, host, user, password, verify):
        self.base = host if host.startswith("http") else f"https://{host}"
        self.s = requests.Session()
        self.s.verify = verify
        r = self.s.post(f"{self.base}/api/auth/login",
                        json={"username": user, "password": password,
                              "remember": False, "strict": True}, timeout=30)
        if r.status_code != 200:
            sys.exit(f"Login failed: HTTP {r.status_code} {r.text[:200]}")
        # UniFi OS wants the CSRF token echoed back on every write
        self.s.headers["X-CSRF-Token"] = r.headers.get("x-csrf-token", "")

    def req(self, method, path, **kw):
        r = self.s.request(method, f"{self.base}/proxy/protect/api{path}", timeout=60, **kw)
        if r.status_code >= 400:
            sys.exit(f"{method} {path} failed: HTTP {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None


def find_ringtone(api, key):
    """Return the one ringtone matching an ID or exact (case-insensitive) name."""
    tones = api.req("GET", "/ringtones")
    matches = [t for t in tones if t["id"] == key]
    if not matches:
        matches = [t for t in tones if str(t.get("name", "")).lower() == key.lower()]
    if not matches:
        sys.exit(f"No ringtone with ID or name '{key}'. Run --list to see them.")
    if len(matches) > 1:
        ids = ", ".join(t["id"] for t in matches)
        sys.exit(f"Several ringtones are named '{key}' ({ids}). Use the ID instead.")
    return matches[0]


# --- Mapping custom ringtones to the files Protect copies onto each chime -------------
#
# The Protect UI stores a custom ringtone on a chime as "<track name>.mp3", where the
# track is the chime's copy of the file (chime.speakerTrackList, named with a UUID).
# Protect's API doesn't link a ringtone to its track, so we match them:
#   - ringtone "size" is the track's size in KB, and
#   - the UUID's timestamp sits a fixed offset after the time in the ringtone's ID,
#     which breaks ties when several ringtones have the same size.
# If no match can be made, the bare ringtone ID is used: the chime still plays it,
# but the Protect UI shows the ringtone as blank.

def _uuid1_seconds(name):
    """Timestamp (seconds) inside a version-1 UUID track name, or None."""
    parts = str(name).split("-")
    if len(parts) != 5 or len(parts[2]) != 4 or parts[2][0] != "1":
        return None
    try:
        return int(parts[2][1:] + parts[1] + parts[0], 16) / 1e7
    except ValueError:
        return None


def _oid_seconds(tone):
    """Creation time (seconds) in a 24-hex Protect object ID, or None."""
    try:
        return int(tone["id"][:8], 16) if len(tone["id"]) == 24 else None
    except ValueError:
        return None


def _size_candidates(tracks, tone):
    size = tone.get("size")
    return [t for t in tracks
            if _uuid1_seconds(t.get("name")) is not None and t.get("state", "exist") == "exist"
            and isinstance(t.get("size"), int) and isinstance(size, int)
            and size in (t["size"] // 1024, round(t["size"] / 1024))]


def track_for(chime, tone, all_tones):
    """The chime track holding `tone`'s audio, or None if it can't be told apart."""
    if tone.get("isDefault"):
        return None
    tracks = chime.get("speakerTrackList") or []
    cands = _size_candidates(tracks, tone)
    if not cands:
        return None
    custom = [t for t in all_tones if not t.get("isDefault")]
    matched_by = {}  # track name -> how many custom ringtones match it by size
    by_tone = {}
    for t in custom:
        by_tone[t["id"]] = _size_candidates(tracks, t)
        for tr in by_tone[t["id"]]:
            matched_by[tr["name"]] = matched_by.get(tr["name"], 0) + 1

    def clean(t):  # one candidate, and no other ringtone wants that track
        c = by_tone.get(t["id"], [])
        return len(c) == 1 and matched_by[c[0]["name"]] == 1

    # Learn the UUID-vs-ID time offset from the clean pairs.
    offsets = sorted(_uuid1_seconds(by_tone[t["id"]][0]["name"]) - _oid_seconds(t)
                     for t in custom if clean(t) and _oid_seconds(t) is not None)
    if offsets and _oid_seconds(tone) is not None:
        offset = offsets[len(offsets) // 2]
        gap = lambda tr: abs(_uuid1_seconds(tr["name"]) - _oid_seconds(tone) - offset)
        best = min(cands, key=gap)
        return best if gap(best) <= 120 else None
    # No timing reference: only trust a match nothing else competes for.
    return cands[0] if clean(tone) else None


def file_uuid(chimes, tone, all_tones):
    """The UUID file name Protect gave a custom ringtone, read from any chime's copy."""
    for chime in chimes:
        track = track_for(chime, tone, all_tones)
        if track:
            return track["name"]
    return None


def refs_for(chimes, tone, all_tones):
    """Every ringtoneId value (chime or doorbell) that means `tone`.

    Built-in ringtones are stored by ID. Custom ones are stored by their UUID file
    name: "<uuid>.mp3" on chimes and "<uuid>.ogg" on doorbells.
    """
    refs = {tone["id"]}
    uuid = file_uuid(chimes, tone, all_tones)
    if uuid:
        refs |= {f"{uuid}.mp3", f"{uuid}.ogg"}
    return refs


def tone_for_ref(chimes, ref, all_tones):
    """The ringtone a ringtoneId refers to, or None."""
    return next((t for t in all_tones if ref in refs_for(chimes, t, all_tones)), None)


def is_doorbell(cam):
    return bool((cam.get("featureFlags") or {}).get("isDoorbell")) or "Doorbell" in str(cam.get("type"))


def set_doorbell_tone(api, camera_id, tone, wait=30):
    """Set the ring tone the doorbell itself plays when its button is pressed."""
    all_tones = api.req("GET", "/ringtones")
    tone = next((t for t in all_tones if t["id"] == tone["id"]), tone)
    cam = api.req("GET", f"/cameras/{camera_id}")
    if not is_doorbell(cam) or "speakerSettings" not in cam:
        sys.exit(f"'{cam.get('name')}' isn't a doorbell with a speaker.")

    if tone.get("isDefault"):
        ref = tone["id"]
    else:
        if not (cam.get("featureFlags") or {}).get("supportCustomRingtone"):
            sys.exit(f"'{cam.get('name')}' can't play custom ringtones; pick a built-in one.")
        # The doorbell stores custom tones as "<uuid>.ogg", using the file name Protect
        # gave the ringtone. Only chimes expose that name, so look it up there.
        uuid = file_uuid(api.req("GET", "/chimes"), tone, all_tones)
        deadline = time.time() + wait
        while not uuid and time.time() < deadline:
            time.sleep(2)
            uuid = file_uuid(api.req("GET", "/chimes"), tone, all_tones)
        if not uuid:
            sys.exit(f"Couldn't find the file name Protect gave '{tone.get('name')}'. The "
                     "script reads it from a chime, so assign the ringtone to a chime once "
                     "(--ringtone ... --chime ... --doorbell ...) and try again.")
        ref = f"{uuid}.ogg"

    api.req("PATCH", f"/cameras/{camera_id}", json={"speakerSettings": {"ringtoneId": ref}})
    print(f"Doorbell '{cam.get('name')}' now plays '{tone.get('name')}' when pressed.")


def assign_ringtone(api, chime_id, doorbell_id, tone, wait=30):
    """Make a chime play `tone` when the given paired doorbell rings."""
    all_tones = api.req("GET", "/ringtones")
    tone = next((t for t in all_tones if t["id"] == tone["id"]), tone)
    chime = api.req("GET", f"/chimes/{chime_id}")
    settings = chime.get("ringSettings") or []
    match = [rs for rs in settings if rs.get("cameraId") == doorbell_id]
    if not match:
        sys.exit("That doorbell isn't paired to this chime. Pair it in Protect first "
                 "(run --list to see pairings).")

    def save(ref):
        for rs in match:
            rs["ringtoneId"] = ref
        api.req("PATCH", f"/chimes/{chime_id}", json={"ringSettings": settings})

    track = track_for(chime, tone, all_tones)
    if not track and not tone.get("isDefault"):
        # The chime doesn't have its copy of this file yet. Assigning the bare ID makes
        # Protect send it over; then switch to the track name the UI understands.
        save(tone["id"])
        deadline = time.time() + wait
        while not track and time.time() < deadline:
            time.sleep(2)
            track = track_for(api.req("GET", f"/chimes/{chime_id}"), tone, all_tones)
    if track:
        save(f"{track['name']}.mp3")
    elif tone.get("isDefault"):
        save(tone["id"])
    print(f"Chime '{chime['name']}' now plays '{tone.get('name')}' when that doorbell rings.")
    if not track and not tone.get("isDefault"):
        print("Note: couldn't find this ringtone's file on the chime, so it was set by ID. "
              "The chime will play it, but the Protect UI may show the ringtone as blank.")


def delete_ringtone(api, key, force):
    """Delete one custom ringtone, matched by ID or exact (case-insensitive) name."""
    tone = find_ringtone(api, key)
    if tone.get("isDefault"):
        sys.exit(f"'{tone.get('name')}' is a built-in ringtone and can't be deleted.")

    all_tones = api.req("GET", "/ringtones")
    chimes = api.req("GET", "/chimes")
    refs = refs_for(chimes, tone, all_tones)
    in_use = [c["name"] for c in chimes
              for rs in c.get("ringSettings") or [] if rs.get("ringtoneId") in refs]
    in_use += [c["name"] for c in api.req("GET", "/cameras")
               if (c.get("speakerSettings") or {}).get("ringtoneId") in refs]
    if in_use and not force:
        sys.exit(f"'{tone.get('name')}' is in use on: {', '.join(sorted(set(in_use)))}. "
                 "Pick another ringtone for them first, or rerun with --force.")

    api.req("DELETE", f"/ringtones/{tone['id']}")
    print(f"Deleted ringtone '{tone.get('name')}'  id={tone['id']}")
    if in_use:
        print("Check those chimes/doorbells in Protect: they were set to play the deleted ringtone.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", nargs="?", help="MP3 to upload")
    p.add_argument("--name", help="Ringtone name shown in Protect (default: file name)")
    p.add_argument("--host", default=os.environ.get("UNIFI_HOST"),
                   help="Console IP or URL, e.g. 192.168.1.1 (default: $UNIFI_HOST)")
    p.add_argument("--user", default=os.environ.get("UNIFI_USER"),
                   help="Local UniFi OS username (default: $UNIFI_USER)")
    p.add_argument("--insecure", action="store_true",
                   help="Skip TLS verification (consoles use a self-signed cert)")
    p.add_argument("--list", action="store_true",
                   help="List chimes, doorbells and ringtones with the tones they use, then exit")
    p.add_argument("--chime", help="Chime ID to assign the ringtone on (needs --doorbell)")
    p.add_argument("--doorbell",
                   help="Doorbell (camera) ID. With --chime: the doorbell whose ring the chime "
                        "answers with this ringtone. Without --chime: set the tone the "
                        "doorbell itself plays")
    p.add_argument("--ringtone", metavar="ID_OR_NAME",
                   help="Assign an existing ringtone (custom or built-in) instead of "
                        "uploading one; needs --doorbell (and --chime for a chime)")
    p.add_argument("--delete", metavar="ID_OR_NAME",
                   help="Delete a custom ringtone by its ID or exact name, then exit")
    p.add_argument("--force", action="store_true",
                   help="With --delete: delete even if a chime or doorbell is set to play it")
    a = p.parse_args()
    if not a.host:
        p.error("give --host or set the UNIFI_HOST environment variable")
    if not a.user:
        p.error("give --user or set the UNIFI_USER environment variable")
    if a.delete and (a.file or a.list or a.chime or a.doorbell or a.ringtone):
        p.error("--delete can't be combined with an upload, --list, --chime, --doorbell "
                "or --ringtone")
    if a.chime and not a.doorbell:
        p.error("--chime needs --doorbell")
    if a.ringtone and (a.file or a.list):
        p.error("--ringtone assigns an existing ringtone; don't also give a file or --list")
    if a.ringtone and not a.doorbell:
        p.error("--ringtone needs --doorbell (and --chime to set a chime)")
    if a.list and a.doorbell:
        p.error("--list can't be combined with --chime or --doorbell")
    if not (a.file or a.list or a.delete or a.ringtone):
        p.error("give an MP3 file, or use --list, --delete or --ringtone")

    password = os.environ.get("UNIFI_PASSWORD") or getpass.getpass("UniFi password: ")
    if a.insecure:
        requests.packages.urllib3.disable_warnings()
    api = Protect(a.host, a.user, password, verify=not a.insecure)

    if a.list:
        cameras = api.req("GET", "/cameras")
        cams = {c["id"]: c["name"] for c in cameras}
        tones = api.req("GET", "/ringtones")
        chimes = api.req("GET", "/chimes")
        tname = lambda rid: (tone_for_ref(chimes, rid, tones) or {}).get("name", "?")
        print("Chimes:")
        for c in chimes:
            print(f"  {c['id']}  {c['name']}")
            for rs in c.get("ringSettings") or []:
                rid = rs.get("ringtoneId")
                print(f"      doorbell {rs.get('cameraId')} ({cams.get(rs.get('cameraId'), '?')})"
                      f" -> ringtone {rid} ({tname(rid)})")
        print("Doorbells:")
        for c in cameras:
            if is_doorbell(c) and "speakerSettings" in c:
                rid = c["speakerSettings"].get("ringtoneId")
                print(f"  {c['id']}  {c['name']}  -> ringtone {rid} ({tname(rid)})")
        print("Ringtones:")
        for t in tones:
            print(f"  {t['id']}  {t.get('name')}{'  (default)' if t.get('isDefault') else ''}")
        return

    if a.delete:
        delete_ringtone(api, a.delete, a.force)
        return

    if a.ringtone:
        tone = find_ringtone(api, a.ringtone)
        if a.chime:
            assign_ringtone(api, a.chime, a.doorbell, tone)
        else:
            set_doorbell_tone(api, a.doorbell, tone)
        return

    name = a.name or os.path.splitext(os.path.basename(a.file))[0]
    with open(a.file, "rb") as f:
        data = f.read()
    if len(data) > MAX_BYTES:
        sys.exit(f"File is {len(data)} bytes; Protect's limit is about 1 MB.")

    tone = api.req("POST", "/ringtones",
                   files={"file": (f"{name}.mp3", data, "audio/mpeg")},
                   data={"name": name})
    print(f"Uploaded ringtone '{tone.get('name')}'  id={tone['id']}")

    tone.setdefault("name", name)
    if a.chime:
        assign_ringtone(api, a.chime, a.doorbell, tone)
    elif a.doorbell:
        set_doorbell_tone(api, a.doorbell, tone)


if __name__ == "__main__":
    main()
