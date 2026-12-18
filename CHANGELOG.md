# Changelog

## 0.4.0

- Added an ACE preflight check before `start` and `send`: the selected slot must
  report a material type, retried briefly to tolerate transient ACE reports.
- This prevents starting a job into the printer state that previously produced
  error 10409 with an unrecognized ACE unit.

## 0.3.0

- Replaced URL-download transfers with the printer's signed upload endpoint.
- Added an `upload` command that transfers without starting a print.
- Added the exact multipart framing and `X-BBL-*` headers required by the
  printer and verified the transport on a Kobra S1.
- Removed the temporary client-side HTTP server and its subnet dependency.

## 0.2.1

- Changed the drying command to an explicit `--hours` argument.
- Fixed conversion from user hours to the printer protocol's minute-based
  `duration` field.

## 0.2.0

- Added the `dry` command for an ACE Pro drying cycle.
- Enforced the documented 55°C and 24-hour ACE Pro limits.
- Added regression tests for payload construction, limits, and rejection of an
  already active drying program.
- Included ACE drying status in the read-only `status` output.

## 0.1.1

- Added `last_project` to the read-only status output.
- Added a regression test confirming that completed jobs remain visible after the
  printer becomes free.

## 0.1.0

- Added a Kimi Code plugin manifest and a reusable `anycubic-kobra-s1` skill.
- Added English CLI commands for printer status and stored-file listing.
- Added direct LAN start of a stored file with explicit ACE slot mapping.
- Added transfer of a local G-code or sliced G-code.3MF file through a temporary
  one-file HTTP server.
- Added busy-printer, unloaded-slot, and missing-file safety gates.
- Added English help, error messages, documentation, and unit tests.
