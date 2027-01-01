# Emu Radar Store

An App Store source for Kefir Hub. It lists Switch ports, recompilations and decompilations from the
community list [ChanseyIsTheBest/SwitchPorts](https://github.com/ChanseyIsTheBest/SwitchPorts).
Every entry has the category `port`.

The store ships only the `.nro` file of each port. Game files, ROMs and assets stay the user's job.

## Files

| File | Written by | Purpose |
|---|---|---|
| `catalog.py` | script | Reads the SwitchPorts README and the side lists (RecompNX, Switch Ports Daily, Port Tracker) and writes `catalog.json`. |
| `build_store.py` | script | Reads `catalog.json`, finds the Switch build of each entry, writes `repo.json` and `skipped.json`. |
| `manual.json` | you | Optional. Adds entries or overrides fields of parsed entries. |
| `catalog.json` | workflow | One entry per port repo. Read by the digest bot and the radar. |
| `repo.json` | workflow | The store. Kefir Hub on Switch 1 reads this file. |
| `switch2.json` | workflow | Switch 2 builds. Kefir Hub on Switch 2 reads this file. |
| `skipped.json` | workflow | Entries with no usable Switch `.nro`, with the reason. |
| `build_translations.py` | script | Writes `translations/index.json`. See [Translations](#translations). |
| `translations/manual.json` | you | Translations that live in GitHub repositories, and fixed facts about the others. |
| `translations/index.json` | workflow | Ukrainian translations of Switch games. |
| `.github/workflows/translations.yml` | you | Runs `build_translations.py` every hour. |
| `.github/workflows/store.yml` | you | Runs both scripts daily and commits the three JSON files. |
| `tests/` | you | Offline unit tests. `tests/fixtures/switchports_readme.md` is a saved copy of the README. |

Zips are not in git. They are assets of the GitHub release `store` in this repository.

## Flow

```mermaid
flowchart LR
    R[SwitchPorts README] --> C[catalog.py]
    M[manual.json] --> C
    C --> J[catalog.json]
    J --> B[build_store.py]
    G[GitHub releases of each port] --> B
    B --> Z[zips on release store]
    B --> P[repo.json]
    B --> S[skipped.json]
    P --> H[Kefir Hub]
    Z --> H
```

## Use in Kefir Hub

The default source is:

```
https://raw.githubusercontent.com/<owner>/emuradar-store/main
```

Kefir Hub reads `repo.json` from that address. Each package has a `download` field with the
full URL of its zip on release `store`, so the zips do not need a `zips/` folder in git.

## Build by hand

```
python catalog.py
python build_store.py --repo <owner>/emuradar-store
python build_store.py --no-upload --out out/      # zips only, for local tests
python build_store.py --no-upload --limit 12 --out out/
```

`build_store.py` uses `GITHUB_TOKEN` when it is set. The anonymous API limit is 60 calls per hour.

Tests run offline:

```
python -m unittest discover -s tests
```

## How a package is built

1. Read the latest release. If the repo has no stable release, use the newest release, pre-releases
   included. Drafts are skipped.
2. Pick the `.nro`. A bare `.nro` asset wins. Otherwise the `.zip` assets are opened over HTTP Range
   requests, so only the central directory and the chosen `.nro` are downloaded. Prefer a release
   build over a debug build when both are available; debug-only releases remain usable.
3. Write a mini zip: `switch/<name>/<file>.nro`, `manifest.install` and `info.json`. Nothing else.
4. Skip and log the reason when there is no `.nro`, only `.7z`, `.rar` or `.tar` archives, or a rate limit.

A package whose tag did not change and whose zip is still on release `store` is not rebuilt.

## Add a manual entry

`manual.json` is a list. Every item needs `repo` (`owner/name`). Other keys are optional:
`title`, `section`, `version_hint`, `description`, `details`, `icon`, `license`, `url`, `binary`, `author`,
and `disabled`.

```json
[
  {"repo": "someone/some-port", "title": "Some Port", "section": "PC", "description": "Port of Some Game."},
  {"repo": "someone/unwanted-row", "disabled": true}
]
```

A manual entry replaces the parsed fields of the same repo. A repo that is not in SwitchPorts is added.
`name` cannot be set by hand. It comes from the repo name.

`"disabled": true` drops the repo from `catalog.json`, so it leaves `repo.json` on the next run. The
zip of a dropped package stays on release `store`; it is not deleted. `"disabled": false` has no effect.
The rutracker bot adds rows with only `repo` (see the bot's `add_release.py`). A row it adds never
changes `section` or `title` of a repo that SwitchPorts already lists.

## catalog.json

```json
{
  "source": "https://raw.githubusercontent.com/ChanseyIsTheBest/SwitchPorts/main/README.md",
  "rows_without_github_link": 1,
  "duplicate_rows": 1,
  "entries": [
    {
      "name": "dolphin-nx",
      "title": "Dolphin",
      "repo": "NaGaa95/dolphin-nx",
      "section": "Emulators",
      "version_hint": "1.0.0"
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `name` | Unique slug `[a-z0-9_-]`. From the repo name. On a clash, the owner is added to both names. |
| `title` | From the README. Derived from the repo name when the README cell is empty. |
| `repo` | GitHub `owner/name`, as first written. Deduplicated case-insensitively. |
| `section` | README section, for example `Android` or `PC`. |
| `version_hint` | Version text from the README. It is not used for the store. |

Entries are sorted by `name`. The file has no timestamp, so a diff shows only real changes.

## Side lists

A side list only adds repos that the SwitchPorts README does not have. It never renames a package.

| List | What is taken |
|------|---------------|
| [RecompNX](https://github.com/CodyG0228/RecompNX) | Every repo. |
| [Switch Ports Daily](https://starkillervv.github.io/switch-ports-daily/catalogue.html) | Every repo of a game card with a released or early build. Mods and tools are left out. |
| [Port Tracker](https://vi.hails.app/catalog/) | Repos with 2 stars or more and a Switch build in the latest release. No ROM repos, no archived repos. |

A repo from a side list stays in the catalog until GitHub no longer has it. To remove one, add it to
`manual.json` with `"disabled": true`.

## Switch 2

A file with `nx2`, `ns2`, `switch2` or `ounce` in its name is a Switch 2 build. `repo.json` never gets it.
`switch2.json` lists such `.nro` files in the brewstore catalog format, with a direct link to the port's own
release and its SHA-256. If there is no such `.nro`,
a Switch 2 `.zip` is listed: Kefir Hub unpacks the folder that holds the `.nro` (`stripPrefix`) to `target`. A `.zip`
with files in several places, and any other archive type, is not listed.

## Single writer

The workflow `store.yml` is the only writer of `catalog.json`, `repo.json`, `switch2.json` and `skipped.json`.
Other tools (the rutracker bot, Emu Radar) only read these files. Do not edit them by hand.
Changes to the scripts or `manual.json` go through a commit. The next run then updates the files.

## Workflow setup

1. Create the repository `<owner>/emuradar-store` on GitHub and push `main`.
2. Run the workflow once with **Run workflow**. It creates release `store` and uploads the zips.
3. Check `repo.json`: each `download` URL must open.

## Translations

`translations/index.json` lists Ukrainian translations of Switch and Switch 2 games for Kefir Hub:

```
https://raw.githubusercontent.com/<owner>/emuradar-store/main/translations/index.json
```

```mermaid
flowchart LR
    G[GameShelf API] --> B[build_translations.py]
    M[translations/manual.json] --> B
    R[GitHub repositories of translations] --> B
    B --> I[translations/index.json]
    B --> Z[archives on release translations]
    I --> H[Kefir Hub]
```

Rules:

- GameShelf comes first. Every translation there that has a zip is listed by itself, with a link to its page and to its file.
  This repository does not copy files of other people.
- A row of `manual.json` adds a translation from a GitHub repository. If GameShelf has the same translation, GameShelf stays
  the page, and the newer of the two files is used. The version is read from the file `translation.json` or
  `kefir_translation.json` in the archive, because a page can say "5" while its file is still version 4.
- The id of a translation never changes. Kefir Hub finds updates by it.
- A site that does not answer removes nothing: the last good entry stays.
- The file changes only when a translation changes.

Fields of a row in `manual.json`:

| Field | Meaning |
|---|---|
| `id` | The id in the index. `gs_<number>` for GameShelf, any fixed name for the others. |
| `gameshelf` | Number of the translation on GameShelf, if it is there. |
| `title_id`, `name`, `platform`, `author`, `status`, `has_voice`, `translation_type` | Facts for a translation that GameShelf does not have. |
| `game_language` | The language of the game that the translation replaces: `en-US`, `ru`. |
| `repo` | The GitHub repository. The zip of its latest release is used. |
| `asset` | A part of the zip's name, when a release has more than one. |
| `build` | `{"from": "files", "to": "kaihen/contents/<title id>"}`: the release has no archive for the console, so the workflow makes one from this folder. |
| `index` | The repository has an index of its own in this format; its record is used as it is. |
| `same_as` | Ids of the same translation in the catalog of SWUK. |
| `versions` | `{"v131072": "1.1.2"}`: the version of the game for an update number. |

The format is that of `https://files.swuk.com.ua/catalog/index.json` with three more fields:
`source` (`id`, `name`, `url`), `same_as` and `status` (`wip`, `beta`, `done`).

```
python build_translations.py --no-upload --out out/            # index and archives in out/, nothing is uploaded
python build_translations.py --check translations/index.json --urls
```
