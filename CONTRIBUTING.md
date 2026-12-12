# Contributing to the Anno 1800 Mod Collection

Thanks for your interest in my Anno 1800 mods. This document covers how to set up for modding, what a mod in this repository looks like and how to get a change merged.

## Code of Conduct

Everyone taking part in this project is expected to follow the [Code of Conduct](https://github.com/0skater0/.github/blob/master/CODE_OF_CONDUCT.md).

## Ways to contribute

Open an issue with the matching form:

- **Bug report** if a mod doesn't work as described, conflicts with another mod or causes problems in your save.
- **Mod idea** for a new mod or a change to an existing one.

Always name the mod and its version. You can find the version on mod.io or in the mod's `modinfo.json`. For quick questions and general help, the [Anno Mod Discord](https://discord.gg/SeMwqsu9wK) is the better place.

Fixes and improvements to existing mods are welcome as pull requests. For a larger change or a new mod, open an issue first so we can agree on the approach.

## Development setup

You need Anno 1800 and a text editor. Recommended:

- **[Anno Modding Tools](https://marketplace.visualstudio.com/items?itemName=JakobHarder.anno-modding-tools)** for VS Code: completion and issue analysis for `modinfo.json` and ModOps, GUID hovers, a *Deploy Mods* command that copies the mods into your game's `mods` folder, texture conversion and Blender import.
- The **[Anno mod loader](https://jakobharder.github.io/anno-mod-loader/)**, which loads the mods when the game starts. Its documentation describes the `modinfo.json` format and how to debug mods.
- **[Blender](https://www.blender.org/)** if you change or add 3D models.

Clone the repository and put the mod folder you work on into the `mods` folder of the game, either `<user documents>/Anno 1800/mods/` or `<game install>/Anno 1800/mods/`. The *Deploy Mods* command of the VS Code extension does the copying for you.

### Mod layout

Every mod is a folder named `[Category] Mod Name` in the repository root:

```
[Addon] Additional Oil Tankers/
├── modinfo.json                      name, version, dependencies, description
├── README.md                         description of the mod, in English and German
└── data/
    ├── config/export/main/asset/assets.xml   the ModOps that change the game data
    ├── config/gui/texts_<language>.xml       texts, one file per language
    ├── graphics/                             models, configs and textures
    └── ui/                                   icons
```

Mods that don't add models or icons only have the `config` part. Use the existing mods as a template for a new one.

### Models and textures

Source and converted files sit next to each other:

- `.blend` is the Blender source, `.glb` the export from Blender and `.rdm` the model in the format the game reads. A change to a model means the `.blend`, the `.glb` and the `.rdm` all change.
- `.png` is the editable texture and `.dds` the converted one the game reads. Icons work the same way.
- `.cfg`, `.ifo`, `.cf7` and `.fc` describe the model for the game and belong to the same asset folder.
- Don't commit Blender's `.blend1` backup files.

## Code style

The mods are XML ModOps plus a `modinfo.json`. Match the existing files:

- **XML:** 4-space indentation. Put a short comment above each ModOp saying what it changes.
- **`modinfo.json`:** 2-space indentation, `Version`, `ModID` in the form `0skater0_ModName`, localized `Category` and `ModName`, and the `Description` as `file::README.md` so the mod page shows the README. The [modinfo specification](https://jakobharder.github.io/anno-mod-loader/modinfo) also recommends `"Anno": 7` for Anno 1800.
- **GUIDs:** new assets and texts use GUIDs from my range in [GUIDs.md](GUIDs.md). If your change needs new ones, open an issue before you start and I'll assign them. Never take GUIDs from another author's range. Add every GUID you use to `GUIDs.md`.
- **Texts:** add every visible string to `texts_english.xml`, keyed by its GUID in a `<GUID>` element. Add `texts_german.xml` with the same GUIDs, and other languages if you can. Tell me in the pull request if a translation is machine-made.
- **README:** keep the mod's `README.md` in sync with what the mod does. It has an `### EN` and a `### DE` section.

## Versioning

Each mod has its own `Version` in `modinfo.json`, in the form `MAJOR.Minor.patch`. Raise the patch number for a fix and the minor number for a new feature. Leave the major number to me, it marks changes that need a new game. Every version bump adds a `## <version>` section with the changes to the mod's `CHANGELOG.md`. When I raise the version on `master`, a workflow publishes the mod on GitHub, mod.io and Nexus Mods ([tools/publish](tools/publish/README.md)). If you change what a mod does, say in the pull request which version bump you suggest, I'll adjust it if needed.

## Commit conventions

- Write the subject in the imperative mood and keep it short, and start it with the mod name in square brackets when the change touches one mod, for example `[Cheat] Remove NPCs: add a new pirate`.
- One logical change per commit.
- Reference an issue in the body, for example `Fixes #4`.

## Testing

There is no automated test. Test every change in game:

1. Put the changed mod in the `mods` folder and start the game. The mod loader creates a new log on every start, so restart after each change.
2. Open `<user documents>/Anno 1800/log/mod-loader.log`. Your mod has to appear in the load order, without patch or dependency errors that mention it.
3. Try the changed behaviour in a game. For a mod that adds or changes texts, check them in the game language you edited.

Say in the pull request which game version you tested with and what you tried.

## Pull requests

1. Fork the repo and create a branch from `master`.
2. Limit each pull request to one mod.
3. Make your change and test it in game as described above.
4. Open the pull request and fill in the template. Describe *what* changed and *why*.
5. Keep it small and focused, that is easier to review.

## AI-assisted contributions

AI tools are welcome here. Use whatever helps you write better code, issues or pull requests. Two things matter:

- **You stay responsible.** Only submit what you understand and can explain in your own words. Review and test AI output before you send it.
- **Say when AI did a meaningful part of the work.** A short note in the pull request description is enough, for example which tool you used and for what. It doesn't count against you.

Write issues, pull request descriptions and replies to review comments yourself. Using AI to fix grammar or translate is fine. Pull requests that look like unreviewed AI output will be closed.

## Security

Please don't report security problems in a public issue. Use GitHub's private vulnerability reporting on the repository's **Security** tab. The general policy is in the [security policy](https://github.com/0skater0/.github/blob/master/SECURITY.md).

## License

By contributing you agree that your work is released under the [MIT License](LICENSE).
