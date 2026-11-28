<p align="center">
  <img src="docs/assets/banner.png" alt="IrisEcho. Pictures and sound, made on your own GPU. Images, video, voice, music, sound effects." width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0-or-later" src="https://img.shields.io/badge/license-AGPL--3.0--or--later-6B5BD6?style=flat-square"></a>
  <img alt="Windows 11: supported" src="https://img.shields.io/badge/Windows%2011-supported-2FB8A6?style=flat-square">
  <img alt="Debian 13: supported" src="https://img.shields.io/badge/Debian%2013-supported-2FB8A6?style=flat-square">
  <img alt="macOS: coming soon" src="https://img.shields.io/badge/macOS-coming%20soon-F2A541?style=flat-square">
  <img alt="Version 0.2" src="https://img.shields.io/badge/version-0.2-2A2140?style=flat-square">
</p>

IrisEcho is one desktop app for making images, edits, video, voices, music,
sound effects and 3D models with open models on your own graphics card. It installs its own
engines, downloads each model the first time you choose it, and keeps a single
model on the GPU at a time, so one consumer card runs all of it. Nothing leaves
your computer except the downloads you ask for.

Use it at your desk, [from your phone](#from-your-phone), or hand it to your
coding agent: [give your agents generation capabilities](#give-your-agents-generation-capabilities).
It stays simple by default; switch on [advanced controls](#advanced-controls) for steps,
guidance, your own LoRAs, presets and side-by-side comparisons.

<p align="center">
  <img src="docs/assets/screens/create-image.jpg" alt="The Image studio: the prompt and settings on the left, four finished pictures on the right: a neon street market, a watch movement, a portrait of a sea captain and a bowl of green apples." width="100%">
</p>

## What it makes

| Studio | What you do | Models |
|---|---|---|
| **Image** | Describe a picture; get photos, illustration, lettering that reads; or follow the outlines, depth or pose of a guide picture | Qwen-Image 2.1\* (careful and fast, up to 4 MP), Qwen-Image (careful and fast), MOSS-Image (careful and fast), Z-Image Turbo (also with a guide picture\*), Krea 2\*, FLUX.1 dev\*, schnell and Krea\* |
| **Edit** | Say what should change in a picture, or only in the areas you mark; combine up to ten pictures | Qwen-Image 2.1\* (careful and fast, up to 4 MP), Qwen Edit (careful and fast), MOSS-Image\* (careful and fast), FLUX.1 Kontext\* |
| **Upscale** | Enlarge 2-4× and restore detail, no prompt needed | SeedVR2 3B and 7B |
| **Video** | 2-5 s clips from text, a first frame, a last frame, or both; camera moves on presets; continue a clip from its last frame; LTX-2.5 makes the sound too | LTX-2.5\*, Wan 2.2 (and Fun Camera), HunyuanVideo 1.5\* |
| **3D** | A picture or a description becomes a model to view, print or export (GLB, STL, 3MF, OBJ, PLY) | Pixal3D\* (one picture or front and back), TRELLIS.2\* |
| **Voice** | Narration in 28 preset voices or a blend of them, a whole script at once | Kokoro |
| **Clone** | A voice you have the right to use, from a 10-15 s sample you record in the app or bring as a file, with performed laughs and sighs | Chatterbox, Chatterbox Turbo |
| **Music** | Beds, jingles and full songs from a few tags; seamless loops on the bar; with ACE-Step, cover, repaint or extend a recording | ACE-Step 1.5 (also XL and XL SFT), YuE2\*, MiniMax Music 3\*, Stable Audio 3 Medium\* |
| **Sound** | One-shot effects: foley, UI sounds, impacts, ambience; variations of a sound you have | Stable Audio 3 SFX\* |

<sub>\* Opt-in: non-commercial (FLUX.1 dev family; YuE2), under a research license for the model files while the pictures are yours to use (Qwen-Image 2.1), free for commercial use only under $1M a year (Krea 2, Stable Audio 3), $10M a year (LTX-2.5) or $20M a year (MiniMax Music 3, which also asks commercial products to name it), not licensed in the EU, UK or South Korea (HunyuanVideo 1.5), gated (Stable Audio 3 SFX and LTX-2.5: accept the publisher's terms on Hugging Face and add a read token), under Meta's DINOv3 License, accepted in the app (Pixal3D, not offered in the EU, and TRELLIS.2), with a pose reader built on Stable Diffusion 2 and its use restrictions, accepted in the app (Z-Image with a guide picture), or with an edit add-on from a GPLv3 project whose weights state no license, accepted in the app (MOSS-Image editing). IrisEcho shows each license and walks you through it.</sub>

**Improve** sits under every picture and video prompt: a small local model
(Qwen3-VL) rewrites a rough idea the way the chosen model likes it, or describes
a picture as a prompt, and you accept or undo the result; a layout written as
JSON goes to the model as written. The **Library** is
searchable by the words in your prompts, with filters for studio, model, date
and favourites; a search is a link (`#/library?q=fox`). Select several to
delete them together, with an Undo for a few seconds after.

Voice lines come out trimmed and loudness-matched, music loops are cut on whole
bars, cloned takes are ranked liveliest first, and pictures are saved with no
embedded prompts or settings unless you ask for them.

<table>
  <tr>
    <td width="50%"><img src="docs/assets/screens/create-edit.jpg" alt="The Edit studio: a picture of green apples on the left, and four edits of it on the right with pink apples, red apples, evening light, and the mug replaced by a plant"></td>
    <td width="50%"><img src="docs/assets/screens/create-voice.jpg" alt="The Voice studio: a four-line script on the left, and each line as its own recording with a waveform on the right"></td>
  </tr>
  <tr>
    <td><sub><b>Edit</b> · say what should change; the rest of the picture is kept</sub></td>
    <td><sub><b>Voice</b> · a whole script at once, one file per line, levels matched</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/screens/create-video.jpg" alt="The Video studio: Wan 2.2 with the night market picture as its first frame and a description of the motion on the left, and three finished clips on the right: a lighthouse at blue hour, the night market and the sea captain"></td>
    <td width="50%"><img src="docs/assets/screens/create-music.jpg" alt="The Music studio: style tags with genre, mood and sound suggestions on the left, and three 30-second pieces on the right: synthwave, lo-fi hip hop and cinematic orchestral, each with its tempo and a waveform"></td>
  </tr>
  <tr>
    <td><sub><b>Video</b> · bring a still to life, or start from a description</sub></td>
    <td><sub><b>Music</b> · a few style tags; the song planner picks tempo, key and form</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/screens/lightbox.jpg" alt="A finished portrait opened full size, with its prompt, size, seed and time beside it and a button to use the same settings again." width="100%">
</p>
<p align="center"><sub>Every result keeps its prompt, seed and settings, one click from making another. Everything shown here was made in IrisEcho.</sub></p>

## Advanced controls

Every model starts on the settings it was tuned for, so nobody has to know what a
sampler is. Turn on **Settings › Show advanced controls** and each studio gains a
**More controls** section with what that model can actually use:

<p align="center">
  <img src="docs/assets/screens/advanced.jpg" alt="The Image studio with More controls open: a preset menu, size and steps with their recommended values, a note on where add-ons go, and an Expert section with shift, sampler and scheduler" width="100%">
</p>

- **Steps, guidance, size, sampler and shift** where they make a difference. A
  distilled model gets no guidance or negative prompt, because it would ignore them.
- **Your own LoRAs** for FLUX.1, Z-Image, Qwen-Image 2.1, MOSS-Image and Wan 2.2: put `.safetensors` files in the
  `loras` folder (or a ComfyUI folder you linked) and pick them with a strength.
  IrisEcho reads each file to tell which model it fits and shows its trigger words.
- **Model-specific controls**, for example:
  - video motion versus closeness to the start frame;
  - a voice blend, or the sampling settings of a cloned voice;
  - key, time signature and language for music;
  - texture size and triangle count for 3D;
  - FLAC or 24-bit output for audio.
- **Recommended values stay visible.** Each control shows its recommended value
  with a reset next to it. You can save named presets per model.
- **Every result's settings.** Each result lists everything it was made with,
  copies it as API JSON or a command, and can run again with one setting varied
  (same seed) to compare.
- **Settings in your pictures.** Optionally, pictures carry their prompt and
  settings in the layout Civitai and Forge read, and IrisEcho can read them back
  from any picture.

The same controls work from the command line (`--set steps=30`) and the API.

## From your phone

**Your GPU is in the other room. Your phone is in your hand.** Turn on phone
access in Settings, point the phone's camera at the QR code, and IrisEcho opens
in its browser with a layout made for one hand. The computer does the work; the
phone asks and watches it arrive.

<p align="center">
  <img src="docs/assets/screens/phone.jpg" alt="Three phone screens: writing a prompt in the Image studio, finished pictures arriving in the feed, and a list of narration recordings with play buttons." width="100%">
</p>

- **Everything you make, from anywhere on your Wi-Fi.** Every studio works on
  the phone with the models you have set up on the computer: pictures, edits,
  video, voices, music, sound. Add a photo from the camera roll to edit or
  animate it.
- **Your library in your pocket.** Browse, search, play, favourite and download
  what you have made.
- **Nothing to install on the phone, no account, no cloud.** It is a page
  served by your own computer; add it to your Home Screen for a one-tap
  IrisEcho icon.
- **Yours to control.** Off until you switch it on. Each phone pairs once with a
  short-lived code, is listed in Settings, and can be revoked there. Models,
  settings and folders stay on the computer. The connection is plain HTTP, so
  use it on a network you trust ([details](SECURITY.md)).

## Give your agents generation capabilities

**Your coding agent can already write the game, the site, the video script.
With IrisEcho it can also make the art, the voice-over, the music and the sound
effects for it**, on your own GPU: no API keys, no per-image bill, nothing
uploaded.

https://github.com/user-attachments/assets/bb63625f-fc7a-4c5d-8a83-ac39d2a30891

<sub>One brief to Claude Code, no models named. The agent read the guide,
chose Qwen-Image for four keyframes and LTX-2.5 to animate them with their own
sound, redid a still and a clip it judged weak, added an ACE-Step score and a
Stable Audio boom, and cut a 17-second teaser with ffmpeg. The waits are sped
up; the teaser plays at the end, with sound.</sub>

To try it yourself: Claude Code with Sonnet 5.5, IrisEcho 0.1.9 with the models
already downloaded, on Windows 11 with an RTX 4070 SUPER (12 GB), a Ryzen 7
7800X3D and 32 GB of RAM. Paste the note from Settings, then send this, word for
word:

> I'm pitching an indie game called Lanternfall: a small, battered brass robot
> carrying a lantern through a drowned, moonlit city. I want a short teaser
> trailer with sound that I can show people.
>
> Before generating anything, read the IrisEcho guide and check which models are
> installed here. Work out what each one is good at, then choose the best route
> to a polished teaser and tell me in a few lines why you picked it. Then make
> it: generate, look at your results, redo anything weak, and finish with one
> MP4 in this folder.

From that message to the finished MP4 took 13 minutes 37 seconds of wall-clock
time. Your agent will choose its own route, so your teaser will differ.

IrisEcho ships with its own instructions for agents. Open Settings → Scripts
and coding agents, press **Copy a note for your assistant**, and paste it to
Claude Code, Codex or whatever works on your computer. The note tells the agent
where the guide is; the guide tells it everything else. Then just ask:

> *"Make four icon options for the inventory screen, record the narrator's
> lines from `script.txt`, and give me a 20-second loop for the menu."*

and the agent runs things like:

```sh
irisecho image "a brass compass, game inventory icon, centered, flat background" --count 4 --json --out assets/icons
irisecho say --file script.txt --voice bm_george --json --out assets/vo
irisecho music "chiptune, upbeat, bright lead" --bpm 140 --seconds 20 --loop --json --out assets/music
```

- **One queue with you.** If the app is open, the agent's jobs join its queue
  and show up in the window and your library as they finish. If it is closed,
  the commands run the engines themselves.
- **Made to be read by a program.** `--json` prints one object per job with the
  finished files; exit codes say whether it worked.
- **The whole app, not a subset.** Edits, upscaling and video
  are reached through `irisecho api`, which finds the running app and signs the
  request.
- **You stay in charge of licenses.** An agent never accepts a model license or
  adds a token on its own; the guide tells it to stop and show you.

The guide is [AGENTS.md](core/src/irisecho_core/AGENTS.md); `irisecho agents`
prints it with your install's own paths filled in.

## Install

**Windows 11 with an NVIDIA RTX card (20-series or newer):** download
`IrisEcho_x.y.z_x64-setup.exe` from Releases and run it (each release lists its
SHA-256 in `SHA256SUMS`). The first launch sets up a private Python environment
with the exact package versions the release was tested with (about a minute);
after that it opens straight to
the app. Pick a studio, choose a model, and IrisEcho downloads what that model
needs.

The installer is not code-signed yet, so Windows SmartScreen may warn about an
unrecognized app: choose **More info → Run anyway**.

**Debian 13 with an NVIDIA RTX card:** install NVIDIA's driver first (`nvidia-smi`
must work; driver 580 or newer gets the CUDA 13 builds, older ones CUDA 12.8).
Download `irisecho_x.y.z_amd64.deb` from Releases, check it against
`SHA256SUMS`, and install it with apt, which brings what it needs (WebKitGTK and
the GStreamer plugins for video):

```sh
sudo apt install ./irisecho_x.y.z_amd64.deb
```

Start **IrisEcho** from the application menu. The package also puts the
[command line](#from-the-command-line) on your `PATH` as `irisecho`; it works
before the app has ever been opened (over SSH, say), setting up the same private
environment on first use. Two things the window does not do on Linux, because
WebKitGTK cannot yet: record from the microphone, and take files dragged onto
it. Choose the file instead; or open the app's address in Firefox or Chrome,
where recording works.

**Already have models?** On the Models page, point IrisEcho at a folder you
already use (a ComfyUI `models` folder, for example). It finds matching files,
checks each against its recorded hash, and uses them in place without copying
or changing anything there. Models appear as their files are confirmed; one
button then installs the engines they run on.

**Where things are kept.** Everything IrisEcho installs or makes lives in one
folder, `%LOCALAPPDATA%\IrisEcho` on Windows and `~/.local/share/irisecho` on
Linux (Settings shows it, and lets you keep models and creations somewhere else).
It brings its own Python and never touches one you already have. Uninstalling
(on Debian `sudo apt remove irisecho`, or `purge`) removes the app and leaves that
folder alone, your creations and downloaded models included; delete the folder
yourself if you want everything gone.

<details>
<summary><b>Run from source</b></summary>

Needs [uv](https://docs.astral.sh/uv/), Node.js 20+, and for the desktop app a
Rust toolchain.

```sh
git clone https://github.com/ribbiteer/irisecho
cd irisecho
python scripts/dev_setup.py        # git hooks for contributors
(cd ui && npm ci && npm run build) # the web UI
uv sync
uv run irisecho                    # opens the app in a browser window
```

Build the installer for your platform with `uv run python scripts/build_desktop.py`
(on Linux, a `.deb`). On Debian 13 the desktop app also needs
`sudo apt install --no-install-recommends build-essential pkgconf libwebkit2gtk-4.1-dev dpkg-dev`
and a Rust toolchain newer than Debian's own (`rustup`); `lintian` checks the package.
</details>

## From the command line

Everything the app does is scriptable, including whole cue sheets:

```sh
irisecho setup kokoro                                        # install and download
irisecho say --file lines.txt --voice bm_george --out vo/    # id|text per line
irisecho clone "Correct! [chuckle] Ten points." --ref host.wav --takes 3
irisecho music "synthwave, driving, analog synth" --bpm 110 --seconds 30 --loop
irisecho music "heartland rock, raspy vocal" --model ace-step-xl --seconds 180 --lyrics-file song.txt
irisecho image "a lighthouse at blue hour" --aspect 16:9 --count 4
irisecho image "a fox" --model flux-dev --set steps=30 --set guidance=2.5   # advanced controls
irisecho 3d figurine.png --format stl --height 80             # a printable model
irisecho link D:\ComfyUI\models                              # reuse weights you have
irisecho models                                              # what is ready, and licenses
```

If the app is open, these commands hand their work to it, so there is still one
queue and one model on the GPU; if it is not, they run the engines themselves.

For programs rather than people, add `--json`, and reach the rest of the app
with `irisecho api`:

```sh
irisecho image "a lighthouse at blue hour" --json            # one JSON object per job on stdout
irisecho api POST jobs '{"model": "sa3-sfx", "params": {"prompt": "a door closing"}}' --wait
irisecho agents                                              # the full guide for agents and scripts
```

## How it works

- **One engine on the GPU at a time.** Every engine (a private ComfyUI for
  pictures, video and 3D, and separate workers for Kokoro, Chatterbox, ACE-Step and
  Stable Audio) lives in its own Python environment. IrisEcho frees the GPU from
  one before starting the next, so versions never clash and a 12 GB card is
  enough.
- **Recovers by itself.** When the picture and video engine runs out of graphics
  memory or stops in the middle of a job, IrisEcho starts it afresh and runs the
  job once more, so a long queue keeps going.
- **Pinned and verified.** Every model file is pinned to a repository commit and
  checked against a recorded hash; every engine is installed from a pinned
  source. Engines run offline, so nothing is fetched behind your back.
- **Private by default.** The app listens on this computer only, with a
  per-session token. No accounts, no analytics, no telemetry. Closing the app
  stops every engine it started.

## Platforms

| | Status | Notes |
|---|---|---|
| Windows 11 + NVIDIA RTX 20-series or newer | Supported | 8 GB VRAM minimum, 12 GB recommended; RTX 50 cards use their own builds, not yet tested |
| macOS on Apple Silicon | Coming soon | In progress: voice, music and Z-Image first. Not tested yet |
| Debian 13 + NVIDIA RTX 20-series or newer | Supported | `.deb` package, tested on Plasma (Wayland) with an RTX 4070 SUPER; the window cannot record or take dropped files (choose files instead) |
| Other Linux + NVIDIA | Works, unsupported | From source, or the `.deb` on Debian-based systems; not tested |

## Models and licenses

IrisEcho never ships model weights. Each comes from its publisher, under the
publisher's license, when you choose it. Most are Apache-2.0 or MIT; the few
that are non-commercial or gated are off until you turn them on, and are
labelled wherever they appear. [MODELS.md](MODELS.md) lists every model, its
license, commercial terms, size and source.

## Roadmap

- [x] Foundations: license, identity-safe tooling, brand
- [x] Job queue, GPU handover, verified downloads, voices
- [x] Pictures: private ComfyUI, open models, then gated ones
- [x] Sound: voice cloning, music, sound effects, clean-up
- [x] Editing, upscaling and video
- [x] Windows installer
- [x] Prompt writer and library search
- [x] Phone and LAN access
- [x] 3D models for printing and 3D programs
- [x] Advanced controls, LoRAs and presets
- [x] Linux: a Debian 13 package
- [ ] macOS
- [ ] Signed releases

## Contributing

Issues and pull requests are welcome. Please read
[CONTRIBUTING.md](CONTRIBUTING.md) first: commits need a DCO sign-off, and the
repository's hooks keep personal details out of history.

## License

IrisEcho is free software under the
[GNU Affero General Public License v3.0 or later](LICENSE). The engines and
libraries it installs keep their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). The brand assets in
[docs/assets](docs/assets) are covered by the same license; the interface uses
[Bricolage Grotesque](https://github.com/ateliertriay/bricolage) and
[JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) under the SIL Open
Font License 1.1.
