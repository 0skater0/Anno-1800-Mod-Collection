# AGENTS.md

A collection of Anno 1800 mods. Each mod is a folder of XML ModOps plus a `modinfo.json`, some with Blender models and textures, loaded by the Anno mod loader. Instructions for AI coding tools. [CONTRIBUTING.md](CONTRIBUTING.md) is the source of truth for everything not listed here.

## Layout

- One folder per mod in the repo root, named `[Category] Mod Name`.
- Inside: `modinfo.json`, `README.md` (with `### EN` and `### DE` sections) and `data/` with `config/export/main/asset/assets.xml` (the ModOps), `config/gui/texts_<language>.xml`, and for some mods `graphics/` and `ui/`.
- `GUIDs.md` lists every GUID in use. Existing mods are the template for a new one.

## Commands

There is no build, linter or automated test. Changes are tested in game: put the mod folder into `<user documents>/Anno 1800/mods/`, start the game and check `<user documents>/Anno 1800/log/mod-loader.log` for patch or dependency errors that mention the mod. If you cannot run the game, say so in the PR. Never claim a mod was tested in game when it was not.

## Code style

- XML: 4-space indentation, a short comment above each ModOp saying what it changes.
- `modinfo.json`: 2-space indentation, `ModID` as `0skater0_ModName`, localized `Category` and `ModName`, `Description` as `file::README.md`.
- Texts: every visible string goes into `texts_english.xml`, keyed by its GUID in a `<GUID>` element. Add `texts_german.xml` with the same GUIDs. Say in the PR if a translation is machine-made.
- Keep the mod's `README.md` in sync with what the mod does, in both languages.

## Do not

- Use GUIDs outside `2000510000` to `2000519999`, and never take one from another author's range. If a change needs new GUIDs, ask in an issue first. Record every GUID you use in `GUIDs.md`.
- Change the major number of `Version` in `modinfo.json`. Fixes raise the patch number and features the minor number. Suggest the bump in the PR, the maintainer applies it. A version change also adds its `## <version>` section to the mod's `CHANGELOG.md`.
- Edit binary assets (`.rdm`, `.dds`, `.glb`, `.blend`, `.cf7`, `.fc`) by hand or regenerate them. A model change needs `.blend`, `.glb` and `.rdm` to change together, a texture change `.png` and `.dds`. Leave these to a human with the tools unless asked.
- Commit Blender `.blend1` backup files, or touch more than one mod in a PR.

## Before opening a PR

One mod per PR, tested in game, and the PR says which game version you tested with and what you tried. Branch from `master`, keep the PR small, fill in the template. The description names the AI tool and what it did, see [AI-assisted contributions](CONTRIBUTING.md#ai-assisted-contributions). Write the description and review replies yourself.
