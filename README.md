# BG3 Real Dice Cam

Roll a **real d20 on your table** for Baldur's Gate 3 dialogue checks. Your phone works as a webcam: the companion app sees the throw, waits for the die to stop, reads the number and puts it in an input field. Confirm it with Enter and the game uses your roll. You can still roll the in-game, electronic way whenever you like.

This is a fork of [**BG3 Smart Dice Rolls**](https://github.com/tpetsas/bg3-smart-dice-rolls) by Thanos Petsas (SkyExplosionist), MIT. His mod hooks the dialogue roll and injects a physical roll result; this fork replaces the Bluetooth Pixels dice with any ordinary d20 plus a camera.

Russian guide: [companion/README.md](companion/README.md).

## Features

- Every dialogue / interaction check with the d20 screen: normal, advantage, disadvantage (two throws), "Roll Again"
- Throw detection that ignores camera shake and table bumps, then finds the die after it stops
- Number recognition trained on **your own dice**: every confirmed roll becomes a training sample
- You always confirm the number (Enter), so a recognition mistake can never reach the game
- "Electronic roll" button, or just press the in-game roll button: the app stops waiting by itself
- Bonuses chosen in game (Guidance, Bless, Bardic Inspiration…) are kept
- Mouse & keyboard, DualSense and Xbox controllers (input injection from the original mod)

Combat rolls (attacks, saving throws) are not affected: they are rolled by the game as usual.

## How it works

```
BG3 ── xinput1_4.dll (o-negative mod loader) ── mods\real-dice-cam.dll
                                                    │ \\.\pipe\RealDiceRoll    roll request → number / electronic / cancelled
                                                    │ \\.\pipe\RealDiceEvents  "the game rolled by itself"
                                               mods\RealDiceCam\RealDiceCam.exe   camera + window
```

## Installation

Download the release archive and extract it into the game's `bin` folder
(Steam: right-click BG3 → Manage → Browse local files → `bin`):

```
Baldurs Gate 3\bin\
    xinput1_4.dll
    mods\
        real-dice-cam.dll
        real-dice-cam-mod.ini
        RealDiceCam\RealDiceCam.exe (+ _internal\)
```

Then:

1. **Disable Steam Input** for BG3 (Steam → BG3 → Properties → Controller), otherwise the loader is not picked up.
2. Run BG3 in **borderless window** mode: the app window needs keyboard focus.
3. Uninstall the original Smart Dice Rolls if you have it: both hook the same function.
4. Make your phone a webcam (DroidCam, Iriun, Camo…) and mount it above the spot where you throw.

## First setup

Start `mods\RealDiceCam\RealDiceCam.exe`:

1. **Settings → Camera**: find cameras, pick the phone, connect.
2. **Select throw zone** on the video, then remove the die and **remember the empty table**.
3. **Settings → Test roll**: throw the d20 and check that the die gets a green circle.
4. **Dataset → Data collection mode**: throw and type the number, ~100–150 throws (at least 5 per face).
5. **Retrain model**. From now on the number is filled in for you.

Training needs Python with PyTorch and this repository:

```powershell
cd companion
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

With an NVIDIA GPU, install the CUDA build of torch in that venv and training runs on the GPU automatically (`train.py --device cpu` forces the CPU):

```powershell
.venv\Scripts\pip install --ignore-installed --no-deps torch --index-url https://download.pytorch.org/whl/cu130
```

Then set `[train] python` and `script` in `mods\RealDiceCam\config.ini` to that Python and `companion\train.py`. Without a model the app still works: you type the number yourself.

If the dice button is not clicked with mouse & keyboard, adjust `click_norm_x` / `click_norm_y` in `mods\real-dice-cam-mod.ini` (fractions of the game window where the roll button is; defaults 0.50 / 0.43).

## Building

```powershell
git submodule update --init src/minhook src/o-negative
cmake -S . -B build -G "Visual Studio 17 2022" -A x64
cmake --build build --config Release
companion\build_exe.ps1
install.ps1 -GameBin "<...>\Baldurs Gate 3\bin"
```

Self-tests without the game are in `companion/tools/` (protocol, throw detector, whole window, training).

## Credits

- [Thanos Petsas (SkyExplosionist)](https://github.com/tpetsas): BG3 Smart Dice Rolls (roll hook, input injection), o-negative loader
- [MinHook](https://github.com/TsudaKageyu/minhook)

MIT licence, see [LICENSE](LICENSE).
