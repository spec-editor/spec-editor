# Plugin profiles

A profile answers one question — **which plugins does this process run** —
as data, instead of leaving the answer to whatever plugin discovery happens
to find on the filesystem.

That is what turns the split described in [PLUGINS.md](PLUGINS.md) between
core and anything installed alongside it from a statement into something CI
can execute. "Core works with only its own built-ins" stops being a claim in
a document and becomes a job that either passes or fails.

Profiles are **opt-in**. With `SPEC_EDITOR_PROFILE` unset, discovery behaves
exactly as it always has: every plugin it finds is enabled. An existing
checkout, an existing server on 8088, and an existing `spec-editor`
invocation are unaffected.

## Selecting a profile

```sh
SPEC_EDITOR_PROFILE=oss  pytest tests/          # core alone
SPEC_EDITOR_PROFILE=full  pytest tests/          # core + every plugin present
pytest tests/                                   # same as `full`, implicitly
```

The value is either a profile name, looked up in the order below, or a path
to a YAML file — anything containing a path separator or ending in `.yaml` /
`.yml` is treated as a path, so a CI job can point at a file outside the
tree.

Lookup order for a bare name:

1. `<cwd>/profiles/<name>.yaml` — a project overriding a shipped profile
2. `<package root>/profiles/<name>.yaml`
3. `<package root>/data/profiles/<name>.yaml` — the profiles this repository
   ships, and the ones that travel inside the installed package

A name that resolves to nothing raises `PluginProfileError` listing every
path it tried. It does **not** fall back to "enable everything": a process
that asked for `oss` and silently ran a plugin it meant to exclude is the
exact failure profiles exist to prevent, and it is one nobody would notice
until a release shipped.

## Shipped profiles

| Profile | What it runs |
|---|---|
| [`oss`](../data/profiles/oss.yaml) | core's built-in plugins, and nothing installed alongside |
| [`full`](../data/profiles/full.yaml) | the profile that also loads entry-point and directory plugins |

`oss` draws the line by **where a plugin comes from**, not by its name.
Anything shipping inside `src/` is core — it is in the OSS package and the
OSS suite — so `ChannelPlugin` runs under `oss`; any channel backends
contributed by an installed or directory plugin do not, since they are not
built into `src/`. Anything reached through an entry point or a `plugins/`
directory is installed alongside, and is what `oss` excludes.

Stating it by source is what keeps the file correct without maintenance. A
built-in added to `src/` next month is core and runs under `oss`; a plugin
dropped into `plugins/` is not and does not. Neither case needs anyone to
remember to edit a list.

`full` is identical to selecting no profile. It exists so a CI job, a
benchmark or a bug report can *state* which plugins it loaded rather than
leaving it implied.

## File format

```yaml
name: oss              # optional; defaults to the name it was loaded under
default: off           # fallback for anything no other level covers (default: on)
defaults:              # per discovery source — the level that draws the line
  builtin: on
  entry_point: off
  directory: off
plugins:               # per plugin id; beats both defaults above
  reviews:
    enabled: false
    config:
      max_comments_per_element: 20
```

Three levels decide, most specific first:

1. a per-id entry under `plugins:`
2. a per-source entry under `defaults:`
3. the single `default:`

Prefer level 2 for anything CI depends on. A rule about *where* a plugin
comes from stays true when a plugin nobody has written yet arrives on either
side of the line; a list of names goes stale the first time one lands. Level
1 is for exceptions, and needing one usually means the source rule got
something wrong — worth noticing rather than papering over.

Values at every level are booleans (`on` / `off` / `true` / `false` / `yes` /
`no`, quoted or not); an entry under `plugins:` may instead be a mapping with
`enabled` and/or `config`. Anything else is an error rather than a guess — a
typo that silently enabled a plugin meant to stay off would defeat the point
of the file, as would a misspelled source name, which is also rejected.

`config` is read back by `active_profile().config_for("<plugin id>")`, which
returns a fresh dict on every call, so a plugin that mutates what it gets
cannot corrupt the profile for the next reader.

## Sources and ids

Both things a profile matches on — a plugin's source and its id — are known
**before** the plugin is imported. That is what lets the check run ahead of
every import rather than filtering a list afterwards:

| Source | Meaning | Id |
|---|---|---|
| `builtin` | ships inside `src/`, listed in `BUILTIN_PLUGINS` (`src/hooks.py`) | declared in that table |
| `entry_point` | installed as a distribution declaring `spec_editor.plugins` | the entry point's name |
| `directory` | dropped into a `plugins/<dir>/` | the directory name |

So `plugins/reviews/` is the `reviews` plugin, from source `directory`,
whether or not its module ever loads.

## Why the check runs before the import

A disabled plugin is not filtered out of a list after the fact. It is never
imported: `importlib.import_module` is not called, `EntryPoint.load()` is not
called, and its `src/` is not put on `sys.path`. Two consequences.

**The boundary is real.** Under `oss`, an excluded plugin's package never
reaches `sys.modules`, so no excluded module body runs, registers anything,
or leaves a side effect behind. A test can assert this directly — see the
import-guard test class in `tests/test_plugin_profiles.py`, which checks it
in a clean subprocess, because asserting it inside a pytest process that has
already collected a plugin's own tests would prove nothing.

**It is measurably cheaper.** Plugin discovery on this repository, measured
with `python -c "from src.hooks import get_plugins; get_plugins()"`:

| Profile | Discovery |
|---|---|
| default / `full` | ~257 ms |
| `oss` | ~119 ms |

The default path is unchanged; the saving is the excluded plugin's import
graph not being walked at all. `oss` is not free because it still loads
core's built-ins — which is the point.

## Reading discovery back

`get_plugins()` returns plugin instances, as it always has, honouring the
active profile. `get_plugin_origins()` returns a parallel list saying where
each one came from — id, source (`builtin` / `entry_point` / `directory` /
`test`) and location. The two lists are the same length and the same order.

Origins are kept beside the instances rather than attached to them so
`get_plugins()` stays a plain list of plugins for its callers across core.

## What the journal records

Projections are deterministic reducers over the journal, and some of them
come from plugins (`register_projections`), as do some event kinds
(`register_event_kinds`). That makes "replay this journal" underspecified:
the result depends on which plugins are installed at replay time, and nothing
in the journal said which ones wrote it.

So core writes one `plugins/loaded` event per process per project, the first
time a journal writer is created for it (`src/journal/fingerprint.py`):

```json
{
  "profile": "oss",
  "core_version": "1.4.0",
  "plugins": [
    {"id": "reviews", "source": "directory", "name": "reviews", "version": "1.0.0",
     "features": ["reviews"]}
  ]
}
```

A reader resolving any event looks back for the most recent `plugins/loaded`
at or before it. Under `oss` the list is core's built-ins and nothing else,
which is itself the useful statement — the event is core's, not a plugin's,
precisely so that it is there whatever the plugin set turns out to be.

It is written immediately before a journal's first real event, and not at
all if a process writes none. Obtaining a writer has no side effect, so a
server serving a project read-only resolves one, never uses it, and leaves
the journal untouched.

Plugin locations on disk are deliberately **not** in the payload. It is the
field most tempting to add and the one that would age worst: an absolute path
from whichever machine wrote the event, in a file that gets copied between
machines and attached to bug reports. An id and a version identify a plugin;
a path identifies a laptop.

This only works going forward. An existing journal has no way to say what
wrote it, which is why the event is worth its one line now rather than when
something first depends on it.

## Adding a profile

Drop a YAML file in `data/profiles/` (to ship it inside the package) or in a
project's own `profiles/` directory (to keep it local). Nothing registers it;
the filename is the name.

If the profile is one CI depends on, write it as an allow-list and add a test
next to the ones in `tests/test_plugin_profiles.py::TestShippedProfiles`, so
that a future plugin cannot quietly join it.
