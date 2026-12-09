<!-- @implements COM-2023 -->
# Commercial plugin licence: buy, install, activate, check

The [commercial plugin](https://spec-editor.com) adds multi-agent code generation, automated
bug detection from production logs, persistent agent workers and architecture
pattern enforcement. The open-source core keeps working without it, in the Free
tier. Product page and purchase: [the commercial plugin on
spec-editor.com](https://spec-editor.com).

The licence key is a personal setting. `license activate` stores it in
`~/.spec-editor/license.json` (on Windows, `%USERPROFILE%\.spec-editor\license.json`),
never in a project's `local.yaml`. After one activation every project on the
machine uses the same key.

## Buying

1. Open the commercial plugin page at [spec-editor.com](https://spec-editor.com)
   and buy a licence.
2. The purchase receipt contains the licence key (`XXXX-XXXX-XXXX-XXXX`). Keep it:
   activation needs it.
3. On-premise: the same key is used; the purchase page also describes the
   offline delivery of the plugin package for hosts without internet access.

## Installing

Requires Python 3.11+. Install into the Python environment used by the server.
With the licence you receive a plugin package file or an index URL; the commands
below use the placeholders `<plugin package file>`, `<plugin index URL>` and
`<plugin package>` (the package name given in your purchase). Replace them, and
the example directory, with your values. `--find-links` points to the directory
with the package file and its dependency wheels; `--no-index` keeps the
installation offline.

### macOS

```bash
python3 -m pip install --upgrade spec-editor
# Online: the plugin package index URL received with the licence
python3 -m pip install --upgrade --index-url "<plugin index URL>" "<plugin package>"
# Local file: the plugin package file received with the licence
python3 -m pip install --no-index --find-links "/path/to/wheels" "/path/to/wheels/<plugin package file>"
spec-editor plugins list
```

### Linux

```bash
python3 -m pip install --upgrade spec-editor
# Online: the plugin package index URL received with the licence
python3 -m pip install --upgrade --index-url "<plugin index URL>" "<plugin package>"
# Local file: the plugin package file received with the licence
python3 -m pip install --no-index --find-links "/path/to/wheels" "/path/to/wheels/<plugin package file>"
spec-editor plugins list
```

### Windows (PowerShell)

```powershell
py -3 -m pip install --upgrade spec-editor
# Online: the plugin package index URL received with the licence
py -3 -m pip install --upgrade --index-url "<plugin index URL>" "<plugin package>"
# Local file: the plugin package file received with the licence
py -3 -m pip install --no-index --find-links "C:\path\to\wheels" "C:\path\to\wheels\\<plugin package file>"
spec-editor plugins list
```

### On-premise

Run the commands as the service account, using the server's Python environment.
On a connected macOS or Linux host, use the macOS/Linux commands above; on a
connected Windows host, the PowerShell ones. For an isolated host, copy the
package file and the dependency wheels onto the server and use the local-file
form. On macOS or Linux:

```bash
python3 -m pip install --no-index --find-links "/path/to/wheels" "/path/to/wheels/<plugin package file>"
spec-editor plugins list
```

On Windows (PowerShell):

```powershell
py -3 -m pip install --no-index --find-links "C:\path\to\wheels" "C:\path\to\wheels\<plugin package file>"
spec-editor plugins list
```

Activation validates the key online; the host running `license activate`
must reach the licence service. Checking a stored licence also validates it
online. Installing from local files does not provide offline activation.

## Activating

### macOS

```bash
spec-editor license activate XXXX-XXXX-XXXX-XXXX
```

### Linux

```bash
spec-editor license activate XXXX-XXXX-XXXX-XXXX
```

### Windows

Run in PowerShell or `cmd`:

```powershell
spec-editor license activate XXXX-XXXX-XXXX-XXXX
```

### On-premise

Run as the service account that runs the server, so the key lands in that
account's home. The command is the same on macOS, Linux and Windows:

```text
spec-editor license activate XXXX-XXXX-XXXX-XXXX
```

An invalid or expired key prints `✗ License invalid: <reason>`, exits with a
non-zero code and stores nothing. A short or malformed key prints
`Invalid license key format.` and also stores nothing. To preview without
validating, add `--dry-run`. To remove the key: `spec-editor license deactivate`.

## Checking

### macOS

```bash
spec-editor license status
```

### Linux

```bash
spec-editor license status
```

### Windows

```powershell
spec-editor license status
```

### On-premise

Run as the server's service account on macOS, Linux or Windows:

```text
spec-editor license status
```

- Without a key: `No license key in ~/.spec-editor — running in Free tier.`
- With a key: the masked key, then a validation table (Status `Valid`/`Invalid`,
  Tier, Product, Purchased, Refunded). A `Valid` status with a paid tier means
  the plugin features are available.

The same command works on macOS, Linux, Windows and on-premise. Run it in a
second project to confirm the key is shared.
