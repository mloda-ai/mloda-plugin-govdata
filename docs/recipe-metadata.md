# Recipe metadata standard, version 1

Every recipe states where its data comes from, which dates it describes, and under which license it may be
used, always in the same fields. Whoever takes over a recipe can then check or renew each source without
asking its author.

The metadata is the `compliance` block of the [recipe file](recipes.md). `load_recipe` refuses a file that lacks a
required field and names the field.

## Fields

| Field | Required | Content |
| --- | --- | --- |
| `metadata_version` | yes | `1`, the version of this standard |
| `sources` | yes | one entry per data source, at least one |
| `notes` | no | footnotes: census breaks, what an empty cell means, caveats |

Each entry in `sources`:

| Field | Required | Content |
| --- | --- | --- |
| `title` | yes | the dataset's name, in the publisher's words where it has one |
| `reference_dates` | yes | the dates (Stichtage) the values describe, see below |
| `license` | yes | the license identifier, see below |
| `attribution` | yes | the source note to print next to a result |
| `dataset_uri` | yes | the address of the dataset |
| `retrieved_at` | yes | when the recipe's author downloaded it, with a time zone |
| `sha256` | yes | the checksum of that download |
| `modifications` | no | what the reader or recipe changes; DL-DE-BY-2.0 requires marking changes |
| `credential_env` | no | names of the environment variables with the access data, never their values |

`reference_dates`:

| Field | Required | Content |
| --- | --- | --- |
| `first`, `last` | yes | `YYYY-MM-DD`; the same day twice for a single date |
| `pattern` | for a range | which dates the range holds, in words: `every 31 December` |

The reference date is not the download date.

## License identifiers

Use the [SPDX identifier](https://spdx.org/licenses/), or `LicenseRef-<name>` where SPDX has none. This is a
convention; the loader does not check it. The shipped recipes use:

| Identifier | Text |
| --- | --- |
| `DL-DE-BY-2.0` | [Datenlizenz Deutschland, Namensnennung, Version 2.0](https://www.govdata.de/dl-de/by-2-0) |
| `CC-BY-4.0` | [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `LicenseRef-UBA-EGovG-12a` | [UBA data terms](https://luftdaten.umweltbundesamt.de/en/node/3) |

## Example

The block of `recipes/land_population.json`:

```json
{
  "metadata_version": 1,
  "sources": [
    {
      "title": "Fortschreibung des Bevölkerungsstandes: Bundesländer, Stichtag",
      "reference_dates": {
        "first": "2024-12-31",
        "last": "2024-12-31"
      },
      "license": "DL-DE-BY-2.0",
      "attribution": "(c) Statistisches Bundesamt (Destatis), 2026",
      "dataset_uri": "https://genesis.destatis.de/datenbank/online/statistic/12411/table/12411-0010",
      "retrieved_at": "2026-09-08T00:00:00Z",
      "sha256": "aba0f99e3b8eef1f4d975c0e2ed3d7323024dd8a798dbd875e35ae34447f3916",
      "modifications": [
        "ffcsv reply parsed into a typed table; the raw value sign is kept in value_marker",
        "time normalized to the calendar year of the Stichtag"
      ],
      "credential_env": [
        "GENESIS_TOKEN"
      ]
    }
  ],
  "notes": "Fortschreibung des Bevölkerungsstandes, Stichtag 2024-12-31, all 16 Länder (DLAND 01 to 16)."
}
```

## Checklist for a new or renewed recipe

1. Read title, license, and attribution at the publisher, not from another recipe.
2. Take `first` and `last` from the downloaded data, not from the dataset's title.
3. Renew `retrieved_at`, `sha256`, and `reference_dates` together: a new download can hold new dates.
4. List every change the reader or recipe makes in `modifications`.
5. Say in `notes` what an empty cell, a zero, and a sign mean.
