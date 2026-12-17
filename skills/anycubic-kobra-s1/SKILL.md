---
name: anycubic-kobra-s1
description: Control and diagnose an Anycubic Kobra S1 printer through its local LAN mode
type: prompt
whenToUse: When the user asks to check, prepare, send, start, monitor, or troubleshoot the Anycubic Kobra S1 3D printer
---

Use the bundled CLI instead of reimplementing the Anycubic LAN protocol.

Before any operation:

1. Set the printer address in `ANYCUBIC_KOBRA_HOST`, or pass `--host`.
2. Read the bundled `reference.md` when a command, material, nozzle, error, or
   file-transfer question is involved.
3. Run a read-only status check first:
   ```bash
   "${KIMI_SKILL_DIR}/bin/anycubic-kobra" status
   ```

Do not start a print unless the user explicitly asked to start that file and
slot. Before `start` or `send`:

- require `state = "free"`;
- require the target ACE slot to report `loaded = true`;
- confirm the material in the file matches the physical filament;
- use one command only;
- wait until the printer reports `preheating` or `printing`.

Commands:

```bash
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" --host "$ANYCUBIC_KOBRA_HOST" status
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" --host "$ANYCUBIC_KOBRA_HOST" files
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" --host "$ANYCUBIC_KOBRA_HOST" start FILE.gcode --slot 1 --material PETG-CF
"${KIMI_SKILL_DIR}/bin/anycubic-kobra" --host "$ANYCUBIC_KOBRA_HOST" send FILE.gcode --slot 1
```

For a file already stored on the printer, prefer `start`. For a local file, use
`send`; it starts a temporary local HTTP transfer and does not use the OctoPrint
upload dialog.

If a file-check dialog freezes, do not send the file again. Check the stored
filename with `files` and use `start` only after the printer is idle and the
slot is confirmed. If the printer reports error 10133, stop and re-slice with
the official Anycubic Slicer Next Kobra S1 profile. If it reports error 11536,
stop and inspect the ACE wiring or filament sensor; do not keep sending jobs.

Never save or echo LAN tokens, MQTT passwords, or signed upload URLs. Do not use
this Skill for firmware updates, factory resets, file deletion, printer
reboots, or power-cycle requests unless the user explicitly authorizes that
specific destructive action.
