# Anycubic Kobra S1 Kimi Skill

A Kimi Code plugin containing a printer control workflow and a bundled Python
CLI for an Anycubic Kobra S1 on the local network.

The plugin uses the printer's local LAN mode. It does not require Anycubic cloud
access and it does not store short-lived printer credentials.

## Features

- read-only printer status, last finished job, and ACE filament inspection;
- list stored print files;
- start a stored file with an explicit ACE slot mapping;
- transfer a local G-code file through the printer's signed upload endpoint;
- start a freshly transferred file without the manual “Open file” workflow;
- start ACE Pro drying within its documented 55°C and 24-hour limits;
- safety gates that refuse to start while the printer is busy;
- English help text, errors, examples, and tests.

## Install in Kimi Code

In the Kimi Code TUI:

```text
/plugins install https://github.com/mark-sch/skill-anycubic-kobra-s1
/reload
```

Then create a Python environment for the bundled CLI:

```bash
python3 -m venv ~/.local/share/anycubic-kobra/venv
~/.local/share/anycubic-kobra/venv/bin/pip install \
  -r ~/.kimi-code/plugins/managed/skill-anycubic-kobra-s1/skills/anycubic-kobra-s1/requirements.txt
```

Set the printer address in your shell:

```bash
export ANYCUBIC_KOBRA_HOST=192.168.0.10
```

Now ask Kimi to check the Kobra S1, or invoke:

```text
/skill:skill-anycubic-kobra-s1:anycubic-kobra-s1
```

The repository can also be cloned directly into `~/.kimi-code/skills`, but using
the plugin installer gives you a normal installation record and update path.

## Manual CLI

```bash
CLI="$HOME/.kimi-code/plugins/managed/skill-anycubic-kobra-s1/skills/anycubic-kobra-s1/bin/anycubic-kobra"
export ANYCUBIC_KOBRA_HOST=192.168.0.10

"$CLI" status
"$CLI" files
"$CLI" start model.gcode --slot 1 --material PETG-CF
"$CLI" upload model.gcode
"$CLI" send model.gcode --slot 1
"$CLI" dry --slot 1 --temperature 55 --hours 24
```

## Requirements

- Python 3.10 or newer.
- Anycubic LAN mode enabled on the printer.
- TCP reachability to printer ports `18910` and `9883`.
- `cryptography>=45,<51`
- `paho-mqtt>=2.2,<3`

## Verify a checkout

```bash
python3 -m venv .venv
.venv/bin/pip install -r skills/anycubic-kobra-s1/requirements.txt
.venv/bin/python -m unittest discover -s skills/anycubic-kobra-s1/tests
```

## Safety

- Do not print carbon-filled or glass-filled filament through a brass nozzle.
- Confirm the physical spool and ACE slot before `start` or `send`.
- The upload endpoint sends directly to the printer; no PC web server or reverse
  proxy is required.
- If the file-check dialog hangs, do not upload again; check status and start
  the already stored file.
- A 10133 error means the file profile is wrong or incomplete: re-slice using
  the official Anycubic Kobra S1 profile.
- This project has no delete, stop, reboot, reset, or firmware update commands.

See `SECURITY.md` and `skills/anycubic-kobra-s1/reference.md` for details.
