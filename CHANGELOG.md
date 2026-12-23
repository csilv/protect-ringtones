# Changelog

## 1.0.0 - 2026-12-22

First public release.

- Upload an MP3 as a custom Protect ringtone.
- Assign a ringtone (new or existing, custom or built-in) to a chime for a
  specific paired doorbell, in the form the Protect UI uses so the ringtone
  name shows in the app.
- Set the tone a doorbell itself plays when pressed.
- List chimes, doorbells and ringtones, with the ringtone each one uses.
- Delete custom ringtones, refusing if a chime or doorbell still uses one
  unless `--force` is given.
- Read the console address, username and password from `UNIFI_HOST`,
  `UNIFI_USER` and `UNIFI_PASSWORD`.
