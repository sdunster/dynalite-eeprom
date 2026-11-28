# Changelog

## Unreleased

- First version: decodes the shared container format (header, programming
  stamp, section directory, text), Antumbra panel buttons (programs per
  event, channels resolved to areas, labels, indicators, local tasks), relay
  controller outputs, sensor settings and PDEG tasks. JSON output with
  `--json`. Undecoded text sub-sections, which can hold credentials, are
  never shown.
- `encode` writes edited fields back into the image they were decoded from,
  keeping every byte it doesn't understand, and refuses edits it can't write.
  `changes` lists the byte runs that differ. Writable: the programming stamp,
  and sensor settings (motion LED, timeouts, action delay, resend inhibit,
  light detector settings and band limits).
