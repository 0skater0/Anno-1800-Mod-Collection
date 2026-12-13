# Publishing

`.github/workflows/publish.yml` publishes a mod when its `Version` in `modinfo.json` rises on
`master`. It creates a GitHub Release with the mod's ZIP, uploads the ZIP to mod.io and, for mods
with a Nexus Mods target, adds it as a new version there. On the way it brings the text of the
mod.io and Nexus pages in line with the mod's `modinfo.json` and `README.md`, see
[Mod pages](#mod-pages). A push publishes every mod whose `Version` is above its highest release
tag; mods without a tag yet follow the rules below.

## Which mods a push publishes

The release tags `<ModID>-v<Version>` (for example `0skater0_RemoveNPCs-v1.0.1`) are the state:

- A mod with at least one such tag is published when its `Version` is above its highest tag. If
  a later push replaced the waiting run of a bump, the next push that touches any
  `modinfo.json` publishes that bump.
- A mod without such a tag is published when its `Version` rose against the commit before the
  push, or when the push added the mod. The repo-wide tags `1.0.0`, `1.0.2` and `1.0.3` do not
  count, so they never make the workflow publish every mod.

`Version` has to be `MAJOR.MINOR.PATCH` and `ModID` may only hold letters, digits, `_`, `.` and
`-`, the run fails otherwise.

The GitHub Release, and with it the tag, comes last and only after mod.io and Nexus succeeded.
Once a mod has its first tag, a failed upload is caught up by the next push that touches any
`modinfo.json`. Before that, publish by hand (below, `publish` with `mod`). Running `publish`
once for every mod gives each mod its first tag.

## Per mod

- `publish.json` in the mod folder names the targets, all IDs as numbers. A target that is
  missing is skipped:

  ```json
  {
    "modio": { "game_id": 123, "mod_id": 4567 },
    "nexus": { "game_id": 2820, "mod_id": 651, "file_id": 2280 }
  }
  ```

  For mod.io, `game_id` is enough for a new mod: `{ "modio": { "game_id": 123 } }`. The workflow
  then finds or creates the page (below) and writes its `mod_id` into the run's job summary; add
  it to `publish.json` afterwards. The mod.io IDs of existing pages come from the manual run
  `modio_list`.

  Nexus pages and their first file are created by hand. The Nexus `mod_id` is the number in the
  page URL; the workflow derives the site-wide ID the Nexus API needs from it. `file_id` is the
  main file the new version is added to, as shown under Advanced next to the file on the page's
  Files tab.
- `CHANGELOG.md` in the mod folder has one `## <version>` section per version. The section of the
  published version becomes the release notes and the mod.io changelog. Nexus gets it as one
  line, cut to 255 characters. Without a section the text is just `Version <version>`.
- The ZIP holds the files of the mod folder that git tracks, without `publish.json`, banner,
  thumbnail and `images/`. `README.md` stays in it because `modinfo.json` uses it as the
  description, `CHANGELOG.md` stays for the players.

## Mod pages

Every publish sets the page texts from the mod folder:

| Page field | Source |
|---|---|
| Name (mod.io) | English `ModName` in `modinfo.json`, at most 50 characters |
| Summary | English `Description` in `modinfo.json`, cut at a word to 250 characters on mod.io and 350 on Nexus |
| Description | `README.md`, as HTML for mod.io and as BBCode for Nexus |
| Logo (mod.io) | `thumbnail.jpg`; mod.io requires JPEG or PNG, at most 8 MB, at least 512x288 |

If the English `Description` is a file reference such as `file::README.md`, as the mod loader
allows, the summary is the first paragraph of the English part of that file, as plain text. The
English part starts at a heading that begins with `EN`, `English` or `Englisch`; without one the
whole file counts. A file without such a paragraph fails the run.

mod.io, before the ZIP upload:

- With a `mod_id` the page gets the name, summary, description and logo. If one of these
  requests fails, or `thumbnail.jpg` is missing, the run shows a warning and the ZIP upload still
  goes ahead.
- Without a `mod_id` the workflow looks for a mod.io mod in that game that the token owner
  submitted, that is not deleted and whose `name_id` matches the English `ModName` (lowercase,
  digits and dashes, for example `remove-npcs`). If there is none, it creates the page
  with all fields and the logo; then `thumbnail.jpg` is required. A run that created the page but
  failed later finds it again on the next run instead of creating a second one.

Nexus Mods, after the ZIP upload, if any: the summary and description are updated. Nexus marks this
endpoint as experimental, so a failure there only shows a warning and never holds back the
release. The Nexus API cannot create pages or set the title, name and images, these stay manual
on the Nexus page.

The README converter covers headings, paragraphs, line breaks from two trailing spaces, bulleted
and numbered lists, tables, bold, italic, inline code, code blocks, quotes, links, images and
horizontal rules. Anything else stays plain text. Relative links point to the file on GitHub,
relative images to its raw file on `master`. Nexus BBCode has no tables, so each row becomes one
line with ` | ` between the cells.

To check the result without a token, write a mod's page texts to a folder outside the repository:

```
python tools/publish/publish.py page --folder "[Cheat] Remove NPCs" --out ../page-check
```

This writes `description.html` and `description.bbcode` and prints name, `name_id`, both
summaries and the logo.

## Secrets

Both are repository secrets (Settings > Secrets and variables > Actions):

- `MODIO_TOKEN`: mod.io personal access token. It needs the resource Mods with all of the owner's
  mods, read and write access, and no user actions. It expires after one year at most; create a
  new one and overwrite the secret.
- `NEXUSMODS_API_KEY`: personal API key from the Nexus Mods account settings, for the file
  upload and the page text.

## Manual runs

Actions > Publish mods > Run workflow:

- `dry_run` builds the ZIP and changelog and shows what each target would get, without uploading:
  the page fields with their length, the first lines of the HTML and BBCode and the logo file
  with its size. Apart from the checks whether mod.io and Nexus already have the version, it
  sends no requests. The mod.io check needs a `mod_id` and `MODIO_TOKEN`.
- `publish` uploads, also for a version that did not just rise. It only uploads when run on
  `master`; on any other branch it behaves like `dry_run`.
- `modio_list` prints `game_id`, `mod_id`, `name_id` and name of every mod.io mod of the token
  owner, the IDs go into `publish.json`.

`mod` limits a run to one mod folder; an unknown name fails the run. Every target checks first
whether the version is already there and skips it then, so a repeated run uploads nothing twice.
mod.io and Nexus run independently: if one fails, the other still runs, the release is skipped
and the run is marked failed.
