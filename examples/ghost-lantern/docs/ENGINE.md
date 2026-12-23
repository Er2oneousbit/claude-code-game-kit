# Engine: Web (Phaser 4 + TypeScript + Vite)

> Imported into CLAUDE.md. Keep it short. Long-form flow is in `docs/ENGINE_FLOW.md`.

## Version and setup
- **Runtime:** Node.js 22.12 or newer (with npm). **Framework:** Phaser 4.2.1. **Language:** TypeScript 7 (strict).
- **Tooling:** Vite 8 (dev server, build), Vitest 5 (unit tests), Playwright 1.64 (headless Chromium for `smoke`). Versions are pinned exactly in `package.json`; `package-lock.json` is committed after the first install.
- **First run:** `python tools/dev.py setup` (npm install + the headless browser), then `python tools/dev.py doctor`.
- **Phaser API reference:** the installed package ships official agent skills, version-matched: `node_modules/phaser/skills/<topic>/SKILL.md` (scenes, sprites-and-images, physics-arcade, tilemaps, input-keyboard-mouse-touch, audio-and-sound, cameras, animations, loading-assets, ...). **Read the matching one before using an API you have not used in this project.** Most tutorials online are Phaser 3: check `node_modules/phaser/skills/v3-to-v4-migration/SKILL.md` before copying one.

## Layout
```
index.html          page shell, loads src/main.ts
src/main.ts         creates the Phaser.Game (size, scale mode, scene list)
src/core/           engine-free logic: Log, juice (shake, hitstop, ease, follow, buffer, coyote, spring, flash limiter, feel recipes,
                    hold toggle, auto repeat), settings, bindings, saves, i18n, user data, dialogue, audio director, music director,
                    audio access, analog (stick and trigger shaping), display staging (the Display tab's Apply and
                    its keep-or-revert confirm), hud font size (ui_scale and text_scale for text the renderer draws), platform
                    services (achievements, stats, presence, cloud hooks: docs/PLATFORM.md; null backend only, a
                    browser has no Steam).
                    No Phaser import. Unit tested (golden vectors).
src/shell/          the front end: HTML screens over the canvas, input, subtitles, smoke driver (no Phaser import; the
                    same files as the web-3d overlay's, host.ts is all it knows of the renderer)
src/game/           scenes and game objects (Phaser lives here): main (play), juice (demo), backdrop; phaserHost.ts
                    gives the shell Phaser's scene calls; dotwork.ts loads Dotwork art (dotworkPlan.ts, engine-free, plans it)
data/               i18n/<locale>.json strings, dialogue/*.built.json subtitles, golden/ test vectors
tests/              Vitest tests for src/core and pure parts of src/game (*.test.ts)
public/assets/      images, audio, fonts, tilemaps: served as-is at assets/... (see docs/ASSET_LOG.md);
                    Dotwork writes here (art/, dotwork/<pack>.assets.json, ui/glyphs/: art_src/dotwork/dotwork.config.json)
src/shaders/        the kit's shader recipes (kit/ generated from tools/shaders/) and their glue
tools/              dev.py, smoke.mjs and helpers
dist/               production build (git-ignored): what you upload
```

## Conventions
- `PascalCase` classes and scene files (`MainScene.ts`), `camelCase` functions, variables and other files, `UPPER_SNAKE` constants.
- One scene per file. Scene keys are short lowercase strings (`"main"`, `"hud"`).
- **Version:** one source, the `version` field of package.json (SOP-06). Show it in game with
  `import { version } from "../package.json"` (adjust the relative path; `resolveJsonModule` is on, Vite keeps only that field).
- Load assets in `preload()` with paths relative to the page (`this.load.image("player", "assets/art/player.png")`), never `/assets/...` (breaks itch.io and GitHub Pages subfolders).
- Tunables in one module (for example `tuning.ts` in src/game) or JSON in public/assets/data, never literals inside logic.
- Use the `dt` from `update(time, delta)` (milliseconds, convert to seconds and clamp), never assume 60 fps.
- Errors: `Log.error` for anything wrong at runtime. It reaches the console, and `smoke` fails on console errors.
- Input: read it through `shell.input`: `isDown(action)` / `takePress(action)` for the player's bindings, `stick()`
  (the left stick with the player's radial deadzone and invert_y, up is -y), `triggers()` (0 to 1) and `heldActions()`.
  The stick also holds `move_*`, so digital movement works with it out of the box.

- **Shaders:** `addKitFilter(sprite, "flash")` (src/shaders/kitFilter.ts) puts a recipe on a game object or a camera
  (`addKitFilter(this.cameras.main, "vignette", { strength: 0.4 })`) and returns a controller: tween
  `controller.params.amount`. A second picture is a texture key (`addKitFilter(sprite, "dissolve", {}, "noise")`) that
  must line up with the object (same size, `pixelArt: true`). `check` compiles every recipe in headless Chromium and
  `smoke --shaders` renders each and compares it with its golden image.

## Gotchas (Claude: read before editing)
1. **Phaser 4, not 3.** Many APIs moved or changed (pipelines became render nodes, FX and masks became filters, some game objects were removed, the Canvas renderer is deprecated). Verify against `node_modules/phaser/skills/` or `node_modules/phaser/types/phaser.d.ts`, never memory.
2. **Import style:** `import * as Phaser from "phaser"` (the package exports a namespace).
3. **Audio is locked until the first click or key** (browser autoplay policy). Start music after a user gesture; Phaser's sound manager unlocks on the first input.
4. **Never put secrets in client code.** Everything in `src/` and `public/` is downloaded by every player, including API keys and `.env` values prefixed `VITE_`. Anything that needs a key goes behind a server you run.
5. **`public/` vs `src/`:** files in `public/` are copied untouched and referenced by path. Files imported from `src/` are bundled and renamed with a hash.
6. **Arcade physics bodies** need `this.physics.add...` (or `this.physics.add.existing(obj)`); a plain `this.add.sprite` has no body. Enable arcade physics in the game config first.
7. **Headless smoke uses software rendering** (SwiftShader). It proves boot and logic, not frame rate. Measure performance in a real browser (SOP-10).
8. **Do not edit** `node_modules/` or `dist/`. Do not run `npm install <pkg>` without an ADR (`/adr`): every dependency ships to players.
9. **Fullscreen needs a key press or click.** The Display tab's Apply asks "Keep these display settings?" for 15 s
   (#308); when the countdown runs out, the revert comes from no key press or click, so a revert back into
   fullscreen can be refused by the browser (the shell shows its "fullscreen blocked" toast; leaving fullscreen
   always works). Keep, Revert and Back are presses, so they are fine. **(verify)** in each browser you ship to.
10. **Keep the dev server on localhost.** `python tools/dev.py run` serves this machine only. Do not add `--host` or `server.host` (Vite's dev server can be made to run code for anyone who can reach it: GHSA-p4f5-76q4-ffq7, fixed in 8.3.7, #318); to test on a phone, serve a build with `vite preview` on a network you trust. Keep Vite on a patched version (`npm audit`).

## Generated (do not hand-edit)
`node_modules/`, `dist/`, `package-lock.json` (written by npm; commit it, never edit it),
`src/shaders/kit/` (edit `tools/shaders/ksl/`, then `python tools/shaders/shader_gen.py`).
