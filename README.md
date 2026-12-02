# VoiceDoc

One hotkey. Speak (or sit in a Teams meeting). Press again. A structured, timestamped
document opens in VS Code.

Scripts only: no apps, no admin, no LaunchAgents, no daemon. Python standard library +
`ffmpeg` + one Swift script.

```
hotkey (Shortcuts) -> voicedoc toggle -> ffmpeg mic [+ Swift system audio in Teams]
        stop -> background worker: mix -> split 10 min -> OpenRouter STT (diarize)
             -> OpenRouter chat formatter -> .md + .txt in TRANSCRIPTS_DIR/YYYY/MM -> VS Code
```

## Setup (non-admin, in order)

1. **Get the code**
   ```sh
   git clone git@github.com:SilentMonk1962/voicedoc.git ~/voicedoc
   cd ~/voicedoc && git checkout feature/voicedoc-v1
   ```
2. **Homebrew formula** (no cask): `brew install ffmpeg`
3. **Config**
   ```sh
   cp .env.example .env && chmod 600 .env
   open -e .env        # set OPENROUTER_API_KEY; check STT_MODEL, TRANSCRIPTS_DIR
   ```
4. **Doctor, and build the system-audio tool** (needs Xcode Command Line Tools):
   ```sh
   bin/voicedoc doctor --build
   bin/voicedoc devices          # pick your mic, put the index in MIC_DEVICE
   bin/voicedoc doctor --mic-test
   ```
5. **Verify the STT model really diarizes** (one real, cheap call; uses macOS `say`):
   ```sh
   bin/voicedoc doctor --probe
   ```
   Not every model supports `diarize`. List candidates:
   `curl "https://openrouter.ai/api/v1/models?output_modalities=transcription"`.
   Set `STT_MODEL` and, if the provider needs it, `STT_PROVIDER_OPTIONS`.
6. **Process-file test** with any recording (e.g. a Voice Memo):
   ```sh
   bin/voicedoc process-file ~/Desktop/test.m4a --mode meeting
   ```
7. **Hotkey via the built-in Shortcuts app**
   1. Shortcuts > Settings > Advanced: turn on **Allow Running Scripts**.
   2. New Shortcut "VoiceDoc". Add one action: **Run Shell Script**. Shell `zsh`, Input
      `Nothing`/no stdin, script:
      `/Users/abhishek.b/voicedoc/bin/voicedoc toggle`
      (full path: Shortcuts' PATH is minimal; the launcher sets its own PATH).
   3. Shortcut details (the *i* button) > **Add Keyboard Shortcut** > press e.g.
      `Ctrl+Option+Cmd+R`. Turn off "Show in Menu Bar"/"Pin" if you want it invisible.
8. **Permissions.** They attach to **Shortcuts**, not Terminal. System Settings >
   Privacy & Security:

   | Toggle | Needed for | Notes |
   |---|---|---|
   | Microphone > **Shortcuts** | all recording | prompt appears on first press |
   | Screen & System Audio Recording > **Shortcuts** | Teams system audio | optional; denied = mic only, and the notification says so |
   | Accessibility > **Shortcuts** | `window` Teams signal | optional; else `media` signal is used |
   | Notifications > **Script Editor** | banners | osascript notifications show under it |
   | Shortcuts > Settings > Advanced > **Allow Running Scripts** | the whole hotkey | |

   If IT has locked a pane, admin credentials unlock it there; if they block it outright,
   VoiceDoc still works mic-only. Skip window checks with `DETECT_MODE=media` (or `off`).

## Daily use

Press the hotkey: *Tink* + "Recording: mic only" (or "mic + system audio (window=…)").
Press again: *Pop* + "Processing in background". A *Glass* sound and the file opening in
VS Code means it is done. Closed the lid mid-way? The next press resumes any pending job.

| Command | What it does |
|---|---|
| `voicedoc toggle [--mode meeting\|dictation]` | start/stop (bind to hotkey) |
| `voicedoc retry [--all] [JOB_ID]` | run due retries; `--all` ignores backoff and unblocks failed jobs |
| `voicedoc process-file FILE [--mode …] [--no-open]` | transcribe an existing recording |
| `voicedoc status` | recording state + queue |
| `voicedoc report` | spend, hours, latency, run-rate verdict |
| `voicedoc devices` | list mics |
| `voicedoc doctor [--build] [--probe] [--mic-test]` | checks and hints |

Output: `TRANSCRIPTS_DIR/YYYY/MM/<date>_<title>.md` (front matter + formatted document) and
`.txt` (raw timestamped transcript). Transcripts are kept forever. Audio follows
`AUDIO_RETENTION=delete|keep|days:N`, and is **never** deleted on failure.

Detection (`DETECT_MODE`): `auto` = Teams process **and** (meeting window title **or**
UDP 3478-3481 sockets). `window`, `media`, `process`, `off` use one signal. The fired signal
is in the notification, `app.log`, and the `.md` front matter.

Logs in `data/logs/`: `app.log` (events/errors), `usage.log` (TSV: time, job, stage, model,
audio sec, in/out tokens, latency ms, cost USD, cost INR).

Reliability in one paragraph: each recording is a folder with `job.json`. Every step caches
(`mixed.mp3`, `parts/`, `transcripts/part_NNN.json`, `formatted.json`), so retries never pay
twice. Transient errors (network, 408/429/5xx) back off 2, 4, 8 … min (cap 6 h, `MAX_ATTEMPTS`);
400/401/402 and other 4xx block the job immediately until `voicedoc retry --all`. A stale
state after a crash/reboot is treated as a stop and its audio is queued.

## Swap the formatter to Ollama later (config only)

```
FORMATTER_BASE_URL=http://localhost:11434/v1
FORMATTER_MODEL=llama3.1:8b
FORMATTER_API_KEY=ollama
```
OpenRouter privacy fields (`zdr`, `data_collection`) are only sent to openrouter.ai. A local
STT needs a new `Transcriber` class (interface in `voicedoc/providers/base.py`).

## Verify on your Mac (not runnable in the cloud)

These were written and unit-tested off-Mac, but never executed on macOS. Run each once:

1. **Mic (avfoundation).** `bin/voicedoc doctor --mic-test` should say "1 s recorded".
2. **Swift system audio.** Play any audio, then:
   ```sh
   bin/voicedoc doctor --build
   bin/syscap /tmp/sys.m4a & PID=$!; sleep 8; kill -INT $PID; wait $PID
   ffprobe -v error -show_entries format=duration -of csv=p=0 /tmp/sys.m4a   # about 8
   afplay /tmp/sys.m4a                                                        # audible
   ```
   Expect `READY` on start. Permission denied prints `ERROR: … declined` and exits 3.
   (From Terminal this grants Terminal, not Shortcuts: grant Shortcuts via step 4.)
3. **Teams detection.** During a Teams call, then again outside one:
   ```sh
   bin/voicedoc doctor | grep -i "teams"
   ps -axo comm= | grep -i teams
   lsof +c 0 -nP -iUDP | grep -iE 'teams.*(3478|3479|3480|3481)'
   osascript -e 'tell application "System Events" to get name of every window of (first process whose name is "MSTeams")'
   ```
   In a call `doctor` should show `teams(process=…,window=…)` or `…media=…`. The window-title
   regex is a heuristic: if it misses, copy a real meeting title and adjust
   `TEAMS_MEETING_TITLE_REGEX` / `TEAMS_MAIN_WINDOW_REGEX`.
4. **Shortcuts hotkey and detach.** Press the hotkey, then:
   ```sh
   pgrep -fl "ffmpeg.*avfoundation"      # still running after the shortcut finished
   bin/voicedoc status                   # Recording: ACTIVE
   ```
   Press again, wait, `tail -f data/logs/app.log`.
5. **Notifications and sound.**
   `osascript -e 'display notification "hi" with title "VoiceDoc"'; afplay /System/Library/Sounds/Tink.aiff`
6. **VS Code.** `code --version` (else the `open -a "Visual Studio Code"` fallback is used).
7. **Live OpenRouter call.** `bin/voicedoc doctor --probe`, then step 6 of setup.
   The request shape follows the OpenRouter STT docs; no real call could be made in the cloud.

## Known limits

- Python 3.7+ stdlib only; macOS' `/usr/bin/python3` (3.9) works.
- Mic and system audio are mixed into one mono track, so a remote speaker and you can be
  merged into one label if diarization struggles. Offset between the two streams is about
  1 s at most.
- Speaker labels are generic and reset per ~10-min part. The formatter merges only when
  obvious, so a long meeting may show "Speaker 2 (part 3)".
- OpenRouter's gateway times out near 60 s per request; some providers cap sync audio
  length (e.g. 120 s). If you see 504/400 on long parts, lower `CHUNK_MINUTES`.
- Formatter output is capped by `FORMATTER_MAX_TOKENS`; on truncation the raw transcript is
  appended automatically. Meetings beyond ~2 h may hit this.
- Corporate TLS inspection can break HTTPS. Export the root certs and set `CA_BUNDLE`:
  `security find-certificate -a -p /Library/Keychains/System.keychain /System/Library/Keychains/SystemRootCertificates.keychain > ~/voicedoc-ca.pem`
- The hotkey needs a Mac that is awake; a sleeping Mac pauses the worker (resumed on the next press).
- Window-title detection needs Accessibility for Shortcuts. Without it, `auto` uses the UDP signal.
- To re-run a finished step with another model, delete that job's `transcripts/` or
  `formatted.json`, then `voicedoc retry JOB_ID`. Finished jobs are not re-run by default.
- Notifications come from osascript and appear as "Script Editor".

## Tests

```sh
python3 -W ignore::ResourceWarning -m unittest discover -s tests -t .
```
79 tests, about 25 s, need `ffmpeg` only. They cover parsing, queue/backoff, caching/resume,
HTTP retry rules (local server), report maths, the recorder lifecycle with real ffmpeg, and
the full pipeline with fake providers and real audio.
