# VoxGo client/server mode

VoxGo supports standalone, client, and server operating modes:

- `standalone`: the original behavior. Capture, Whisper recognition, and
  translation run on the same PC.
- `client`: the original subtitle overlay runs locally, connects to a remote
  server, and does not initialize Whisper or local translation inference.
- `server`: performs capture, recognition, and translation and sends subtitle
  events to authenticated desktop clients.

Client mode can use local game/Discord audio forwarding, or the server can
capture Discord/system audio itself. Client-side forwarding sends bounded raw
PCM speech segments and is disabled by default.

## 1. Prepare the computers

### Requirements

- Windows 10 or Windows 11, 64-bit.
- Python 3.11 for source builds and local compilation. The pinned
  `numpy==1.24.3` dependency does not have a compatible fresh-install wheel for
  Python 3.12.
- Both PCs on the same trusted private network.
- Server with sufficient CPU/GPU memory for Whisper and the selected translation
  provider.
- A random shared authentication token of at least 32 characters.

Do not expose TCP port `8766` to the public internet or forward it through the
router.

### Create the source environment

Run these commands from the repository root on both PCs:

```powershell
py -3.11 -m venv .venv-win
.\.venv-win\Scripts\python.exe -m pip install --upgrade pip
.\.venv-win\Scripts\python.exe -m pip install -r requirements.txt
```

`install.bat` performs the same setup and creates `.venv-win` if needed.

## 2. Configure the server laptop

Copy `config.server.example.json` to `config.server.json`, then replace the
placeholder token:

```json
{
  "app": {
    "mode": "server",
    "setup_completed": true,
    "bind_host": "0.0.0.0",
    "server_port": 8766,
    "auth_token": "REPLACE_WITH_A_RANDOM_SHARED_TOKEN",
    "max_clients": 4
  }
}
```

`bind_host: "0.0.0.0"` listens on LAN interfaces. Use `127.0.0.1` for a
single-PC test or when the server should not accept remote clients.

Configure the normal VoxGo server settings for:

- Audio input device or application audio source.
- Whisper model and compute device.
- CPU thread count and GPU precision.
- Source and target languages.
- Translation provider, local model, or OpenAI-compatible endpoint.
- Voice activity, silence, latency, and accuracy presets.

Start the server:

```powershell
.\.venv-win\Scripts\python.exe main.py --mode server --config config.server.json
```

Or use:

```text
start-server.bat --config config.server.json
```

## 3. Configure the gaming PC

Copy `config.client.example.json` to `config.client.json`, set the server laptop
LAN address, and use the same token:

```json
{
  "app": {
    "mode": "client",
    "setup_completed": true,
    "server_host": "192.168.1.20",
    "server_port": 8766,
    "auth_token": "REPLACE_WITH_A_RANDOM_SHARED_TOKEN",
    "forward_audio": false
  }
}
```

Set `forward_audio` to `true` only if the gaming PC should capture and forward
audio. If false, audio is captured only on the server.

Start the client:

```powershell
.\.venv-win\Scripts\python.exe main.py --mode client --config config.client.json
```

Or use:

```text
start-client.bat --config config.client.json
```

Open **Settings → Network** on the client and use **Test server connection** to
verify authentication. This test does not send audio.

For standalone operation:

```text
start-standalone.bat
```

## 4. Windows Firewall

On the server laptop, allow only inbound TCP 8766 on the trusted Private network
profile:

```powershell
New-NetFirewallRule `
  -DisplayName "VoxGo Distributed Server" `
  -Direction Inbound `
  -Protocol TCP `
  -LocalPort 8766 `
  -Profile Private `
  -Action Allow
```

Prefer a rule restricted to the gaming PC's subnet or IP address. Do not create
a public-profile rule or router port-forwarding rule.

Remove the rule later if it is no longer needed:

```powershell
Remove-NetFirewallRule -DisplayName "VoxGo Distributed Server"
```

## 5. Audio routing

### Server-side capture

Open the server's **Settings → Speech** page and select its playback loopback,
Discord/application source, or virtual audio cable.

### Client-side forwarding

Set `forward_audio: true` and select the gaming PC's game/application loopback
source in its audio settings. VoxGo forwards speech segments to the server
without changing the normal headphones/speaker output.

Client forwarding uses bounded raw PCM queues. Frames are dropped oldest when
the queue is full. It does not send audio when forwarding is disabled or while
translation is paused.

## 6. Command-line overrides

```text
VoxGo.exe --mode client --server-host 192.168.1.20 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
VoxGo.exe --mode server --bind-host 0.0.0.0 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
VoxGo.exe --mode standalone
```

From source:

```text
python main.py --mode client --server-host 192.168.1.20 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
python main.py --mode server --bind-host 0.0.0.0 --server-port 8766 --auth-token YOUR_SHARED_TOKEN
python main.py --mode standalone
```

Full options are listed with:

```text
python main.py --help
```

## 7. Build a Windows package

Create and populate `.venv-win`, then install PyInstaller:

```powershell
py -3.11 -m venv .venv-win
.\.venv-win\Scripts\python.exe -m pip install --upgrade pip
.\.venv-win\Scripts\python.exe -m pip install -r requirements.txt
.\.venv-win\Scripts\python.exe -m pip install pyinstaller==6.11.1
```

Build the default Lite, Full, Full-CUDA, and CUDA runtime artifacts:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_portable.ps1
```

Useful switches:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/build_portable.ps1 -SkipLite
powershell -ExecutionPolicy Bypass -File scripts/build_portable.ps1 -SkipLite -SkipFull
powershell -ExecutionPolicy Bypass -File scripts/build_portable.ps1 -SkipFullCuda -SkipCudaRuntimeZip
```

The result is written under `release\`; an intermediate frozen package is
written under `dist\VoxGo`. The current build is one VoxGo application, not
separate lightweight and full inference installers.

After building, copy `config.client.example.json` and
`config.server.example.json` as local configuration files on the appropriate
PC, or pass `--config` to the matching start script.

## 8. Architecture and security

The distributed service uses an authenticated persistent WebSocket on port
`8766`, separate from the existing mobile subtitle service. Subtitle drafts and
finals carry session IDs, sequence numbers, and stable segment IDs so partial
results update the existing overlay entry instead of creating duplicates.
Clients reconnect with bounded exponential backoff.

The client retains its original overlay appearance, history, window behavior,
hotkeys, and appearance settings. Model, recognition, audio-source, and
translation-provider settings are server-owned. Client pause/resume and
language-direction controls are sent as authenticated remote requests.

Transport is currently unencrypted `ws://`. Use it only on a trusted LAN and
do not forward the server port to the public internet. Tokens saved through
**Settings** are protected with the current Windows user's DPAPI key in
`user_settings.json`. Tokens in config files or command-line arguments remain
plaintext; protect those files and avoid shared-machine command histories.

The server currently uses the desktop application and does not include
headless/tray-only packaging, separate client/server distributions, TLS/WSS,
automatic Windows startup, or client-managed model selection.

## 9. Tests

Run focused network/configuration tests:

```text
.\.venv-win\Scripts\python.exe -m unittest tests.test_distributed_network tests.test_cli_args tests.test_config_loader
```

Run mobile and startup regressions:

```text
.\.venv-win\Scripts\python.exe -m unittest tests.test_mobile_server tests.test_mobile_runtime tests.test_backend_startup
```

Run localization and setup UI coverage:

```text
.\.venv-win\Scripts\python.exe -m unittest tests.test_ui_five_languages tests.test_i18n tests.test_wizard_api_setup tests.test_wizard_local_model
```
