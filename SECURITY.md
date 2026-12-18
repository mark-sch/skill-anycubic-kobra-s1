# Security policy

This tool operates a printer on the local network.

## Secrets

The printer returns a short-lived LAN token and MQTT credentials during each
handshake. They are kept only in process memory. Do not put them in:

- repository files;
- shell history;
- logs;
- issue reports;
- Kimi plugin configuration.

If a credential is accidentally published, power-cycle or reconnect the printer
so it obtains fresh LAN credentials.

## Transport

- The LAN handshake uses plain HTTP on printer port `18910`. Treat it as a
  local-network-only service.
- MQTT uses TLS on printer port `9883`.
- The printer certificate is self-signed, so certificate verification and
  hostname verification are disabled for local operation.
- `upload` and `send` connect to the printer's short-lived signed upload URL.
  No HTTP server is exposed on the client machine.

## Access control

Keep the printer on a trusted local network or VLAN. Do not expose ports
`18910` or `9883` to the internet. The protocol is designed for LAN use and
does not provide remote authentication beyond the short-lived local token.

## Printer operation

The CLI starts a job only after it verifies:

- the printer reports `free`;
- the selected ACE slot is loaded;
- the requested filename exists when using `start`.

It contains no stop, delete, reset, reboot, or firmware update command. A
physical check of the first layer is still recommended before leaving a print
unattended.
