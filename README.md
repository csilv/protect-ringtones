# protect-ringtones

A command-line tool for managing custom ringtones on a UniFi Protect system:

- **Upload** an MP3 as a custom ringtone.
- **Assign** a ringtone to a Smart Chime for a specific doorbell.
- **Set** the tone a doorbell itself plays when its button is pressed.
- **List** chimes, doorbells and ringtones, with the tone each one uses.
- **Delete** custom ringtones you no longer need.

Ringtones it assigns show up by name in the Protect app, just as if you had picked
them there.

> **Unofficial.** This tool uses UniFi Protect's private, undocumented API, the
> same calls the Protect web app makes. Ubiquiti's official Integration API can't
> upload chime ringtones. A Protect update could change the private API and break
> this tool. Not affiliated with or endorsed by Ubiquiti.

## Requirements

- Python 3.11 or later and the `requests` package
- A UniFi console running UniFi Protect, reachable on your network
- A **local** UniFi OS user with admin rights in Protect. A UI.com cloud account
  with two-factor sign-in won't work. Create a local admin under UniFi OS →
  Admins & Users.

Tested with a G4 Doorbell Pro and a PoE Smart Chime.

## Installation

```bash
git clone https://github.com/csilv/protect-ringtones.git
cd protect-ringtones
pip install -r requirements.txt
```

## Configuration

Pass the console address and username as options, or set them as environment
variables:

| Variable         | Option   | Meaning                                       |
|------------------|----------|-----------------------------------------------|
| `UNIFI_HOST`     | `--host` | Console IP or URL, e.g. `192.168.1.1`         |
| `UNIFI_USER`     | `--user` | Local UniFi OS username                       |
| `UNIFI_PASSWORD` | —        | Password; you're prompted if it isn't set     |

Options take priority over the environment. To keep them in a file, copy
`.env.example` to `.env` (git ignores it), fill it in, and load it into your shell:

```bash
cp .env.example .env
set -a; source .env; set +a
```

Consoles use a self-signed certificate, so most setups need `--insecure` to skip
certificate checks.

## Usage

The examples assume the environment variables above are set.

**See what you have.** Start here to find chime, doorbell and ringtone IDs:

```bash
./protect_ringtones.py --insecure --list
```

**Upload a ringtone:**

```bash
./protect_ringtones.py --insecure doorbell.mp3 --name "Front door"
```

**Upload and assign it to a chime in one step.** The chime plays it when the given
doorbell rings:

```bash
./protect_ringtones.py --insecure doorbell.mp3 --name "Front door" \
    --chime <CHIME_ID> --doorbell <CAMERA_ID>
```

**Assign an existing ringtone to a chime.** Works for custom and built-in
ringtones, by ID or name:

```bash
./protect_ringtones.py --insecure --ringtone "Front door" \
    --chime <CHIME_ID> --doorbell <CAMERA_ID>
```

**Set the doorbell's own tone.** Leave out `--chime`:

```bash
./protect_ringtones.py --insecure --ringtone "Front door" --doorbell <CAMERA_ID>
```

**Delete a ringtone:**

```bash
./protect_ringtones.py --insecure --delete "Front door"
```

The script refuses to delete a ringtone that a chime or doorbell is still using.
Pick another tone for them first, or add `--force`. Built-in ringtones can't be
deleted.

Run `./protect_ringtones.py --help` for every option.

## Limitations

- **File size.** Protect rejects ringtones over about 1 MB. Shorten or re-encode
  larger files first.
- **Doorbell tones need a chime.** To set a custom ringtone on a doorbell, the
  script reads the ringtone's file name from a chime (see below). If the ringtone
  isn't on any chime yet, assign it to a chime once first. Built-in ringtones work
  without a chime.
- **Custom ringtone storage is limited.** If an upload fails with an HTTP 400
  error, you may have reached the limit: delete an old custom ringtone and try
  again.

## How it works

The script signs in with `POST /api/auth/login` and sends the returned CSRF token
with each request. Ringtones are managed under `/proxy/protect/api/ringtones`, and
chime and doorbell settings are changed with `PATCH` requests to
`/proxy/protect/api/chimes/{id}` and `/proxy/protect/api/cameras/{id}`.

The tricky part is the ringtone ID. Protect stores each custom ringtone on a chime
as a file named with a UUID. The Protect app refers to a custom ringtone by that
file name, not by the ringtone's ID:

| Where                    | Built-in ringtone | Custom ringtone |
|--------------------------|-------------------|-----------------|
| Chime `ringSettings`     | ringtone ID       | `<uuid>.mp3`    |
| Doorbell `speakerSettings` | ringtone ID     | `<uuid>.ogg`    |

A chime set to the bare ID still plays the tone, but the Protect app shows the
ringtone as blank. The API doesn't say which file belongs to which ringtone, so the
script matches them using two clues:

1. **Size.** A ringtone's `size` is its file's size on the chime, in KB.
2. **Time.** The ringtone ID starts with its creation time, and the UUID file name
   also contains a timestamp. The gap between the two is the same for every
   ringtone, which tells same-size ringtones apart.

If no match can be made, the script falls back to the ringtone ID and says so.

## Reporting problems

Please open an issue with:

- your UniFi Protect version and console model
- your chime and doorbell models
- the command you ran and its output
- the output of `--list`, with IDs blanked out if you prefer

## Development

Tests run offline against a fake console and don't need any hardware:

```bash
pip install pytest ruff
pytest
ruff check .
```

## Acknowledgements

[unifi-announcer](https://github.com/bdini13/unifi-announcer) showed how
Protect's private ringtone upload call works.

## License

[MIT](LICENSE)
