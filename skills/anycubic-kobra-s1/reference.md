# Anycubic Kobra S1 LAN reference

## Requirements

- Anycubic Kobra S1 or Kobra S1 Combo with **LAN mode enabled** at
  `Settings -> Network -> LAN Mode`.
- Python 3.10 or newer.
- Network access to the printer on TCP ports `18910` and `9883`.
- `cryptography` and `paho-mqtt`.

LAN mode and the Anycubic cloud connection are mutually exclusive on the
tested firmware.

## Setup

```bash
python3 -m venv ~/.local/share/anycubic-kobra/venv
~/.local/share/anycubic-kobra/venv/bin/pip install \
  -r ~/.kimi-code/plugins/managed/skill-anycubic-kobra-s1/skills/anycubic-kobra-s1/requirements.txt
export ANYCUBIC_KOBRA_HOST=192.168.0.10
```

Replace the IP with the address assigned by your router. The environment
variable may be stored in your user shell profile or passed with `--host`.

## Commands

### Status

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" status
```

Shows:

- printer model and firmware;
- `free`, `busy`, or another state;
- current and target nozzle and bed temperatures;
- the active job, if any;
- the last completed job, including filename, layer count, and finish state;
- ACE boxes, drying state, slot numbers, material labels, colors, and loaded
  status.

### Start ACE Pro drying

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" dry --slot 1 --temperature 55 --hours 24
```

The CLI argument is in hours. The Anycubic LAN payload field `duration` is
minutes, so 4 hours is transmitted as 240.

The ACE Pro's documented maximum is 55°C and 24 hours. The CLI validates the
slot but the documented LAN payload selects the ACE box, not an individual
slot. Drying may be started while printing is active on supported devices;
do not assume this dries a specific compartment independently.

If the filament has been exposed to air for a long period, 55°C for the maximum
24 hours is the safest long run supported by this box. PETG-CF recommendations
often specify higher temperatures, so the ACE Pro can only partially dry it.

### Files

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" files
```

Lists stored print files. During the tested firmware state, the paged LAN query
returned storage records even while a job was printing.

### Start a stored file

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" start FILE.gcode \
  --slot 1 --material PETG-CF --timeout 120
```

The CLI:

1. confirms the printer is free;
2. confirms the slot reports loaded status `5`;
3. confirms the filename exists in printer storage;
4. sends exactly one `print/start` command;
5. waits for `preheating` or `printing`.

The slot argument is one-based; `--slot 1` maps to `ams_index = 0`.

### Send a local file and start it

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" send FILE.gcode \
  --slot 1 --timeout 120
```

`send` supports a plain `.gcode` file or a sliced `.gcode.3mf` archive. It
reads `paint_info` when present, otherwise it falls back to `filament_type`;
if neither can be detected, pass `--material`. It then serves the file from
the local machine over HTTP, sends the printer a URL, MD5, and byte count, and
monitors the start.

This route bypasses the problematic OctoPrint upload path. It intentionally
starts immediately; the printer will not show the manual “Open file” menu.

## Printer state values

From the LAN `info` report:

| Field | Meaning |
|---|---|
| `state = free` | ready |
| `state = busy` | occupied or initializing |
| `project.state = checking` | checking a stored file |
| `project.state = preheating` | heating and preparing |
| `project.state = printing` | printing |
| `project.task_id = -1` | normal for a local LAN start |
| `loaded_slot = -1` | may appear even when a slot reports loaded |
| slot `status = 5` | that slot is loaded and is the authoritative match |

## Errors

### 10133: missing required commands

Do not continue the job. The file was likely sliced for a different printer,
with a stale profile, or with required start G-code removed. Re-create it with
Anycubic Slicer Next and the unmodified Kobra S1 profile.

### File-check dialog never finishes

Do not upload again. Check `status`. Once the printer is idle, use `files` and
`start` with the correct ACE mapping. Repeated uploads can leave the dialog
stuck and require a user-initiated power cycle.

### 11536: filament tracker

Stop before sending another file. Check the ACE power and data connections,
filament path, and slot sensor. After reconnecting, confirm that the loaded
slot reports `loaded = true` and matches the material.

## Safety rules

- Carbon-filled or glass-filled filament requires a nozzle rated for abrasive
  materials.
- The ACE label may be wrong; check the physical spool before starting.
- `send` serves one file through a temporary HTTP server on the machine's
  local network interface.
- Do not store LAN tokens, MQTT credentials, or signed upload URLs.
- The CLI has no stop, reboot, delete, or firmware-update command.
