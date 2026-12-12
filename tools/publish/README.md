# Publishing

`.github/workflows/publish.yml` publishes a mod when its `Version` in `modinfo.json` rises on
`master`. It creates a GitHub Release with the mod's ZIP, uploads the ZIP to mod.io and adds it
as a new version on Nexus Mods. A push that raises no version publishes nothing.

## Which mods a push publishes

The release tags `<ModID>-v<Version>` (for example `0skater0_RemoveNPCs-v1.0.1`) are the state:

- A mod with at least one such tag is published when its `Version` is above its highest tag. A
  bump whose run never ran, because a later push replaced the waiting run, is published by the
  next push that touches any `modinfo.json`.
- A mod without such a tag is published when its `Version` rose against the commit before the
  push, or when the push added the mod. The repo-wide tags `1.0.0`, `1.0.2` and `1.0.3` do not
  count, so they never make the workflow publish every mod.

`Version` has to be `MAJOR.MINOR.PATCH` and `ModID` may only hold letters, digits, `_`, `.` and
`-`, the run fails otherwise. The GitHub Release, and with it the tag, comes last and only after
mod.io and Nexus succeeded, so a failed upload is caught up by the next push that touches any
`modinfo.json` once the mod has its first tag. Before that, publish by hand (below, `publish` with `mod`). Running `publish` once for
every mod gives each mod its first tag.

## Per mod

- `publish.json` in the mod folder names the targets, all IDs as numbers. A target that is
  missing is skipped:

  ```json
  {
    "modio": { "game_id": 123, "mod_id": 4567 },
    "nexus": { "game_id": 2820, "mod_id": 651, "file_id": 2280 }
  }
  ```

  The workflow uploads to existing pages only. Create the first mod.io page and the first Nexus
  file by hand, then add their IDs here. The mod.io IDs come from the manual run `modio_list`.
  The Nexus `file_id` is the main file the new version is added to.
- `CHANGELOG.md` in the mod folder, one `## <version>` section per version. The section of the
  published version becomes the release notes and the mod.io and Nexus changelog. Without it the
  text is just `Version <version>`.
- The ZIP holds the files of the mod folder that git tracks, without `publish.json`, banner,
  thumbnail and `images/`. `README.md` stays in it because `modinfo.json` uses it as the
  description, `CHANGELOG.md` stays for the players.

## Secrets

Both are repository secrets (Settings, Secrets and variables, Actions):

- `MODIO_TOKEN`: mod.io personal access token, resource Mods with all of the owner's mods, read
  and write, no user actions. It expires after one year at most; create a new one and overwrite
  the secret.
- `NEXUSMODS_API_KEY`: personal API key from the Nexus Mods account settings.

## Manual runs

Actions, Publish mods, Run workflow:

- `dry_run` builds the ZIP and changelog and shows what each target would get, without uploading.
- `publish` uploads, also for a version that did not just rise. It only uploads when run on
  `master`; on any other branch it behaves like `dry_run`.
- `modio_list` prints `game_id`, `mod_id`, `name_id` and name of every mod.io mod of the token
  owner, the IDs go into `publish.json`.

`mod` limits a run to one mod folder; an unknown name fails the run. Every target checks first
whether the version is already there and skips it then, so a repeated run uploads nothing twice.
mod.io and Nexus run independently: if one fails, the other still runs, the release is skipped
and the run is marked failed.
