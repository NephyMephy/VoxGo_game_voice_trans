# VoxGo client/server mode

VoxGo now supports three operating modes while keeping the original subtitle
overlay:

- `standalone` (default) captures audio and runs recognition and translation
  locally.
- `server` runs the existing capture, Whisper, and translation pipelines and
  serves authenticated subtitle events to desktop clients.
- `client` keeps the overlay and its subtitle history, connects to a server,
  and does not initialize a local recognizer or translation runtime. Optional
  client audio forwarding uses the existing capture/VAD path and sends bounded
  raw PCM speech segments; it does not send audio unless enabled.

## Setup

1. Copy `config.server.example.json` to `config.server.json`, set a random
   shared token (at least 32 characters is recommended), and set the server's
   recognition, audio, and translation options using the existing
   configuration fields.
2. Set `bind_host` to `0.0.0.0` only when accepting connections from the LAN is
   intended. The default `127.0.0.1` is local-machine only.
3. Allow inbound TCP port `8766` in Windows Defender Firewall for the VoxGo
   server, and restrict the rule to the trusted Private network profile and
   the gaming PC's local subnet. Do not forward the port from a router or
   expose it to the public internet.
4. On the gaming PC, copy `config.client.example.json` to `config.client.json`,
   set `server_host` to the AI laptop's LAN address and use the matching port
   and token. Run `start-client.bat --config config.client.json`.
   Enable audio forwarding only when the gaming PC should capture and send
   game/Discord audio. Otherwise, select and capture audio on the server.
5. Use Settings → Network → Test server connection to verify authentication.
   The test does not send audio.

For server-side Discord capture, open server Settings → Speech and select the
Discord process/application audio source when available. System loopback and
virtual audio cable devices continue to use VoxGo's existing audio selector.
For client-side forwarding, select the gaming PC's game/application loopback
source in its audio settings; VoxGo captures loopback without replacing the
normal output device, so playback continues through the selected headphones or
speakers.

The setup wizard and Settings → Network allow selecting a mode and entering
the connection parameters. Existing JSON `app` settings can also be edited,
and command-line overrides are available:

```text
VoxGo.exe --mode client --server-host 192.168.1.20 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
VoxGo.exe --mode server --bind-host 0.0.0.0 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
VoxGo.exe --mode standalone
```

Equivalent source launches are `python main.py --mode client`,
`python main.py --mode server`, and `python main.py --mode standalone`.
`start-client.bat`, `start-server.bat`, and `start-standalone.bat` launch the
corresponding mode and accept additional command-line arguments such as
`--config config.server.json`.

## Architecture and boundaries

The distributed service uses a persistent WebSocket on port 8766, separate
from the existing mobile subtitle service. Clients authenticate before
registration. Subtitle drafts and finals carry session IDs, sequence numbers,
and stable segment IDs; they update the original overlay entry instead of
creating a second history item. Client reconnects use bounded exponential
backoff, and audio is sent as binary PCM frames with a size cap and a
four-frame drop-oldest queue.

Server mode delegates incoming client audio to the existing speech pipeline.
Server-side capture continues to work using VoxGo's existing audio source
settings. The client preserves local overlay appearance, history, window
interaction, and hotkeys. Pause/resume and language-direction controls are
authenticated; other model/provider controls remain server-side in its normal
Settings UI.

The Network settings section reports the current connection state and includes
an authenticated connection test. The overlay's network status also reports
round-trip time and, on final subtitle events, server-side end-to-end latency
when that measurement is available.

The server currently uses unencrypted `ws://` transport. Use only a trusted
LAN; do not send credentials or audio over an untrusted network. Authentication tokens saved from Settings are encrypted using the current
Windows user's DPAPI key in `user_settings.json`. Tokens manually placed in
normal config files or passed on the command line remain plaintext; protect
those files and avoid command-line tokens on shared machines. TLS termination
and encrypted WebSocket transport are not included yet.

The server process currently uses the desktop application and overlay; a
headless/tray-only server distribution, separate lightweight/full dependency
installers, automatic Windows startup, and managed model selection from the
client are not implemented in this initial network mode. Use the existing
server Settings UI for model, device, language, and provider choices.

## Tests

Run the focused automated tests with:

```text
python -m unittest tests.test_distributed_network tests.test_cli_args tests.test_config_loader
```
