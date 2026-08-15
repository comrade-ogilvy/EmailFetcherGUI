# emailfetcher

A replacement for Gmail's retired POP3 mail fetcher ("Check mail from other accounts" / PopFetcher).

Fetches new mail from one or more external mailboxes — over **POP3**, **IMAP**, the **mail.tm** API, a **public Mailinator** inbox, or a **yopmail** RSS feed — and appends it into a Gmail account over IMAP, filing each source account's mail into its own nested label.

```
abc@mail.com        ──POP3───────┐
def@yandex.com      ──IMAP───────┤               EMAILFetcher/abc@mail.com
ghi@example.net     ──IMAP───────┼──▶ Gmail ──▶  EMAILFetcher/def@yandex.com
jkl@emalupe.com     ──mail.tm────┤               EMAILFetcher/ghi@example.net
ogilvy@mailinator   ──RSS────────┘               EMAILFetcher/jkl@emalupe.com
                                                 EMAILFetcher/ogilvy@mailinator.com
```

---

## Requirements

- Python 3.6+ — **standard library only**, no `pip install` needed.
- Gmail: IMAP enabled, 2-Step Verification on, and a 16-character **App Password**. Your normal account password will not authenticate.
- Each source account: POP3 or IMAP access enabled, plus its own app password where the provider requires one. mail.tm sources need neither — just the address and its password. Public Mailinator inboxes need nothing at all.

## Quick start

```bash
cp emailfetcher.cfg.sample emailfetcher.cfg
$EDITOR emailfetcher.cfg

# 1. See what it would do, without touching anything
python3 emailfetcher.py -c emailfetcher.cfg --dry-run -v

# 2. (Optional) Skip the entire back-catalogue; import only mail from now on
python3 emailfetcher.py -c emailfetcher.cfg --seed

# 3. Run for real
python3 emailfetcher.py -c emailfetcher.cfg
```

Then schedule it. It is a one-shot program; scheduling is left to cron or systemd.

```cron
*/10 * * * * /usr/bin/python3 /opt/emailfetcher/emailfetcher.py \
    -c /opt/emailfetcher/emailfetcher.cfg \
    -s /opt/emailfetcher/emailfetcher_state.json >> /var/log/emailfetcher.log 2>&1
```

---

## Windows 10/11 GUI

A Tkinter front-end (`emailfetcher_gui.py`) wraps the same engine — no mail logic is duplicated. It edits the config, runs fetches on a background thread with a live log, shows per-account results, and can auto-run on an interval (the Windows stand-in for cron).

**Run from source** (Python 3.8+ from python.org, which bundles Tkinter):

```bat
python emailfetcher_gui.py
```

or double-click `run_gui.bat`.

**Build a standalone `EmailFetcher.exe`** (no Python needed on the target machine):

```bat
build_exe.bat
```

This runs PyInstaller and produces `dist\EmailFetcher.exe` (single file, windowed). Put `emailfetcher.cfg` next to the exe, or point at it with **Browse** in the app.

What the window gives you:

- **Config / State** pickers, plus **New** and **Edit…** — a full editor for the `[gmail]` destination, label `[options]`, and every source account (add/remove IMAP, POP3, mail.tm or Mailinator, including the TLS fields). Saving rewrites the `.cfg` (comments are not preserved — the GUI becomes the source of truth). **Validate** runs the engine's own parser and reports any warnings.
- **Add mail.tm → Create new mailbox…** — mints a disposable address in place: it asks mail.tm which domains are currently live, picks one, generates the address and password, and fills them into the form. Nothing is written until you **Save**, and there is no way to recover the password afterwards, so save before closing.
- **Dry run**, **Seed**, **Verbose**, and **Timeout** toggles mirroring the CLI flags.
- **Run now** / **Stop** — Stop halts gracefully after the current account.
- **Auto-run every N min** — repeats the fetch on a timer while the window is open.
- **Accounts** table with a live per-account result (`+N`, `up to date`, or `ERROR`), and a colour-coded **Log** pane. Disabled accounts are greyed out and marked with a dash instead of a tick.
- **Right-click an account** for: *Fetch this account*, *Fetch this account (dry run)*, *Enable / disable*, *Edit account…*, and *Copy email address*. Fetching one account by name works even if it is disabled — an explicit request wins.
- **Save settings** stores the window options (paths, timeout, interval, toggles); they are also saved on exit and restored on the next launch.

The GUI needs the `emailfetcher/` package and `emailfetcher_config.py` beside it (the `.exe` bundles them automatically).

### GUI settings file

Window options are kept separate from the mail config, in `gui_settings.json`. It is resolved in this order:

1. `--settings <path>` on the command line
2. the `EMAILFETCHER_GUI_SETTINGS` environment variable
3. **`gui_settings.json` in the current folder** (the default)

If the current folder turns out to be unwritable — e.g. the app was launched from `Program Files` — it falls back to `%APPDATA%\EmailFetcher\gui_settings.json` so settings are never silently lost. The path in use is shown in the status bar after clicking **Save settings**. Delete the file to reset to defaults.

---

## Code layout

The program is five components — one destination, four sources — plus the plumbing they share. Each lives in its own module under `emailfetcher/`:

| File | Component |
|---|---|
| `dest_gmail.py` | **1.** Push a message into a Gmail label — connect, resolve/create the label, `append_message()` |
| `src_pop3.py` | **2.** Pull from a POP3 mailbox |
| `src_imap.py` | **3.** Pull from an IMAP mailbox |
| `src_mailtm.py` | **4.** Pull from a mail.tm disposable mailbox |
| `src_mailinator.py` | **5.** Pull from a public Mailinator inbox |
| `src_yopmail.py` | **6.** Pull from a yopmail mailbox — *links only, no bodies* |

| Shared | Purpose |
|---|---|
| `cfgutil.py` | Tolerant INI value readers (`cfg_bool`, `cfg_int`, …) |
| `config.py` | Parses what every account has in common; each source parses its own keys |
| `state.py` | The deduplication state file |
| `tls.py` | Certificate verification, private CAs, SNI overrides, fingerprint pinning |
| `httpapi.py` | HTTP transport shared by the two API-based sources |
| `registry.py` | The table of source components |
| `runner.py` | One fetch pass over every account |
| `cli.py` | `argparse` entry point |

A source component is self-describing. It declares its config keys, its editor form, what it requires, how to describe itself in the account table, and how to fetch:

```python
PROTOCOL, TITLE                 # identity, and the name shown in the GUI
CONFIG_FIELDS                   # keys the INI writer persists
FORM_ROWS / FORM_CHECKS         # what the account editor shows
FORM_NOTES / FORM_DEFAULTS      # notes and per-field defaults
FORM_ACTIONS                    # optional buttons (e.g. "Create new mailbox…")
REQUIRED, HOST_KEY              # validation
parse_account(s, acct, section) # read its own INI keys
describe(acct)                  # the "host" column
process_account(...)            # fetch, and hand raw bytes to the destination
```

**Adding a protocol is one file plus one line.** Write `src_<name>.py`, add it to `SOURCES` in `registry.py`, and the config parser, the INI writer, the runner's dispatch, the account table and the editor's *Add* button all pick it up. Sources never talk to Gmail directly — they hand RFC822 bytes to `dest_gmail.append_message()`.

**Entry points.** `python -m emailfetcher` and `python emailfetcher.py` both work; the latter is a launcher kept for existing cron lines. `import emailfetcher` gets the package, whose `__init__.py` re-exports the public API, so code written against the old single-file version keeps working unchanged.

---

## Command-line options

| Option | Default | Description |
|---|---|---|
| `-c`, `--config PATH` | `emailfetcher.cfg` | Path to the INI config file. |
| `-s`, `--state PATH` | `emailfetcher_state.json` | Path to the JSON state file used for deduplication. Written atomically after each account. |
| `-n`, `--dry-run` | off | Connect, fetch and log, but **never** append, delete or advance the cursor. Safe to run against production. |
| `--seed` | off | Record each account's current high-water mark **without importing anything** — i.e. "only mail from now on". See [Seeding](#seeding). |
| `-t`, `--timeout SECS` | `60` | Socket timeout, in seconds. |
| `-a`, `--account EMAIL` | all | Process only this source address. Overrides that account's `enabled` flag. |
| `--include-disabled` | off | Also process accounts marked `enabled = false`. |
| `-v`, `--verbose` | off | Debug-level logging (per-message detail, label list, resolved cursors). |
| `-h`, `--help` | — | Show usage and exit. |

### Exit codes

| Code | Meaning |
|---|---|
| `0` | Run completed. Individual account failures are logged and skipped — they do not fail the run. |
| `1` | Could not connect to or log in to the destination Gmail IMAP server. |
| `2` | Config file missing, unreadable, or has no usable `[gmail]` / account sections. |

---

## Configuration

INI format, parsed with `configparser`. Interpolation is disabled, so a literal `%` in a password is safe.

Comments start with `#` at the beginning of a line, or with `;` inline after a value:

```ini
delete_imap_messages = true      ; this is a comment, not part of the value
```

> **Caveat:** because `;` is treated as an inline comment marker, a value cannot contain a *space followed by a semicolon*. If an app password contains ` ; `, quote-free INI has no way to express it — change the password. (`#` is **not** an inline comment marker, precisely because it is common inside passwords.)

### `[gmail]` — destination (required)

| Key | Required | Default | Description |
|---|---|---|---|
| `email` | yes | — | Destination Gmail address. |
| `login` | no | value of `email` | IMAP login. Kept separate from `email` so a non-Gmail destination can be used later. |
| `app_password` | yes | — | Google App Password (16 chars, spaces optional). |
| `imap_url` | no | `imap.gmail.com` | Destination IMAP host. |
| `imap_port` | no | `993` | Destination IMAP port. SSL/TLS is always used. |

### `[options]` — label placement (optional)

| Key | Default | Description |
|---|---|---|
| `label_parent` | `EMAILFetcher` | Parent label. Mail is filed into `<label_parent>/<email>`. Set to an **explicitly blank** value for flat labels named after the source address. |
| `create_missing_labels` | `true` | Create the nested label if it does not exist. When `false`, mail for a missing label falls back to `INBOX`. |

### `[pop3:<name>]` — POP3 source account

The section suffix after `pop3:` is a free-form identifier; it is **not** used for anything. The label comes from `email`.

| Key | Required | Default | Description |
|---|---|---|---|
| `username` | yes | — | POP3 login. May differ from the email address. |
| `email` | yes | — | Source address. **Determines the Gmail label.** |
| `app_password` | yes | — | Password for the source account. |
| `pop3_url` | yes | — | POP3 host. |
| `pop3_port` | no | `995` | POP3 port. SSL/TLS is always used. |
| `delete_after_fetch` | no | `false` | Delete each message from the POP3 server once it has been imported. |
| `mark_as_read` | no | `false` | Import as already-read instead of unread. |
| `enabled` | no | `true` | Set to `false` to skip this account entirely. Absent or malformed means **enabled**, so a typo can never silently stop mail. |

### `[imap:<name>]` — IMAP source account (preferred)

| Key | Required | Default | Description |
|---|---|---|---|
| `username` | yes | — | IMAP login. May differ from the email address. |
| `email` | yes | — | Source address. **Determines the Gmail label.** |
| `app_password` | yes | — | Password for the source account. |
| `imap_url` | yes | — | Source IMAP host. |
| `imap_port` | no | `993` | Source IMAP port. SSL/TLS is always used. |
| `delete_imap_messages` | no | `false` | Delete **read** messages from the source inbox after import. See [Deleting read mail](#deleting-read-mail-at-the-source). |
| `mark_as_read` | no | `false` | Import into Gmail as already-read instead of unread. |
| `enabled` | no | `true` | Set to `false` to skip this account entirely. Absent or malformed means **enabled**, so a typo can never silently stop mail. |

### `[mailtm:<name>]` — mail.tm disposable mailbox

[mail.tm](https://mail.tm) gives out throwaway addresses and exposes them **only** through its REST API at `https://api.mail.tm` — there is no POP3 or IMAP to point an `[imap:...]` section at. These sections pull over HTTPS and append to Gmail exactly like any other source, so a disposable inbox ends up in the same place as the rest of your mail.

| Key | Required | Default | Description |
|---|---|---|---|
| `email` | yes | — | The mail.tm address. **Determines the Gmail label.** |
| `app_password` | yes | — | The mail.tm account password. The name is shared with the other protocols; mail.tm has no separate app passwords. |
| `username` | no | value of `email` | Login address, for the rare case where the label should differ from the address actually logged into. |
| `api_url` | no | `https://api.mail.tm` | API endpoint. A bare host is assumed to be `https`. |
| `auto_create` | no | `false` | On a `401`, create the mailbox and retry. See the caveat below. |
| `mark_source_seen` | no | `false` | Mark the message read in the mail.tm mailbox after a successful import. Ignored when `delete_after_fetch` is on. |
| `delete_after_fetch` | no | `false` | Delete the message from mail.tm once it is safely in Gmail. |
| `rate_delay` | no | `0.2` | Seconds between API calls. `429` responses are retried honouring `Retry-After` regardless of this setting. |
| `mark_as_read` | no | `false` | Import into Gmail as already-read instead of unread. |
| `enabled` | no | `true` | Set to `false` to skip this account entirely. |

**Two things behave differently from a real mailbox, and both can lose mail:**

- **There is no password recovery.** The password in the config *is* the only way in. If the config is lost, so is the mailbox — mail.tm has no reset flow, no security questions, and no support channel.
- **Mailboxes and domains are disposable by design.** mail.tm purges idle accounts and retires whole domains; an address that worked last month may simply cease to exist, and logins then fail with `401`. `auto_create = true` papers over this by recreating the address so new mail keeps flowing — but the recreated mailbox is **empty**, and anything not yet imported is gone. Leave it `false` if you would rather see the failure than silently continue with a fresh box.

Because the mailbox is disposable, `delete_after_fetch = true` is a reasonable default here in a way it is not for POP3: Gmail becomes the archive, and the throwaway inbox stays small and fast to poll.

### `[mailinator:<name>]` — public Mailinator inbox

Mailinator's public inboxes take mail for any `<name>@mailinator.com` with no setup: the inbox exists as soon as something arrives. This section finds messages through the per-inbox **RSS feed**, so no account and no API token are involved.

> ### ⚠ A public inbox is public
>
> There is no password on it and no way to add one. **Anyone who guesses or knows the name reads the same mail**, and Mailinator lists public inboxes openly. Treat anything sent there as published: never point a password reset, a login link, an invoice or anything personal at one. Importing it into Gmail does not make it private — it only gives *you* a copy.

| Key | Required | Default | Description |
|---|---|---|---|
| `email` | yes | — | **Determines the Gmail label**, and supplies the default inbox. For `ogilvy@mailinator.com` the label is `EMAILFetcher/ogilvy@mailinator.com`. |
| `inbox` | no | local part of `email` | The public inbox name to read. Set it only when it should differ from the address. |
| `rss_url` | no | `https://www.mailinator.com/v4/public/rss.jsp` | The feed endpoint. `?to=<inbox>` is appended. |
| `mark_as_read` | no | `false` | Import into Gmail as already-read instead of unread. |
| `rate_delay` | no | `0.5` | Seconds between requests. |
| `enabled` | no | `true` | Set to `false` to skip this account entirely. |

There is **no `delete_after_fetch`**: a public inbox cannot be modified, because there is nothing to authenticate with. Mailinator also expires public mail after a few hours on its own, which keeps the state file small — but it means a run that is too infrequent will miss messages entirely.

#### Bodies, and what happens when they cannot be fetched

The RSS feed carries only a subject, a sender name, a date and a link — **no message body**. So each new entry's body is fetched separately from `fetch_public`, the same unauthenticated endpoint the Mailinator website itself uses, and the message is reassembled from the headers and MIME parts it returns.

That reassembly keeps the original `From`, `To`, `Subject`, `Date` and `Message-ID`, but the body is re-encoded rather than copied byte for byte, so **a DKIM signature on an imported message no longer verifies**. Every imported message carries an `X-EmailFetcher-Rebuilt` header saying so.

If the body cannot be fetched at all — the endpoint fails, or the RSS entry carries no message id — the **RSS entry alone is imported**: subject, sender, date, and a link to open it on Mailinator. That is logged as a warning and marked `X-EmailFetcher-Rebuilt: RSS entry only (…)`, so a stub is never mistaken for the real thing. Nothing is silently dropped.

### `[yopmail:<name>]` — yopmail mailbox (links only)

yopmail publishes a per-mailbox RSS feed, and that feed is the only programmatic interface the service offers.

> ### ⚠ This source imports links, not messages
>
> The feed carries the subject, the sender's name and address, and the arrival time — but **no message body**, and no feed parameter adds one. What lands in Gmail is a **stub** per message: real `From`/`Subject`/`Date` headers so it sorts and threads correctly, and a body containing the link to read it on yopmail. Every one is marked `X-Yopmail-Body: absent`.
>
> The webmail UI that does show bodies is protected by a `yp` token that changes on every request and a `yj` token regenerated inside a session-bound copy of `webmail.js`; those endpoints return `400` when replayed from a script. That is an anti-automation measure, and this fetcher does not attempt to defeat it. If you need message text, follow the link — or use a source that publishes bodies, such as mail.tm or public Mailinator.

| Key | Required | Default | Description |
|---|---|---|---|
| `email` | yes | — | **Determines the Gmail label**, and supplies the default login. |
| `feed_token` | yes | — | The `h=` value from that mailbox's RSS URL. **Per mailbox** — another mailbox's token returns `400`. |
| `login` | no | local part of `email` | The yopmail mailbox name. |
| `rss_url` | no | `https://yopmail.com/rss` | The feed endpoint. |
| `mark_as_read` | no | `false` | Import into Gmail as already-read instead of unread. |
| `rate_delay` | no | `1.0` | Seconds between requests. |
| `enabled` | no | `true` | Set to `false` to skip this account entirely. |

Get the token from the RSS link on the mailbox's yopmail page:

```
https://yopmail.com/rss?login=ogilvy&h=70313b1fdd734a3d989c862acecee137
                              ^^^^^^   ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
                              login    feed_token
```

There is no `delete_after_fetch`: the feed is read-only.

### TLS keys (all source sections)

Defaults are strict: full certificate verification against the system trust store, validating the exact host being dialled. These keys exist for self-hosted servers. See [TLS troubleshooting](#tls-certificate-errors).

| Key | Default | Description |
|---|---|---|
| `tls_ca_file` | — | Path to a PEM bundle for a private/self-signed CA. **Verification stays on** — this adds trust, it does not remove checks. |
| `tls_server_name` | value of the `*_url` | Verify the certificate against **this** name instead of the host being dialled. Correct when you must connect via an IP or an alias, but the cert is issued for the canonical name. A wrong name here is still rejected. Does **not** help with an expired cert. |
| `tls_fingerprint` | — | Pin the server's exact certificate, e.g. `sha256:AB:CD:…` (colons optional). Chain, expiry and hostname checks are replaced by an exact match against this fingerprint. Still **MITM-resistant** — an impostor certificate is rejected. The right choice when a server's cert is expired or issued for someone else's hostname and you can't fix it. **Must be updated whenever the server's cert is renewed.** |
| `tls_verify` | `true` | Set to `false` to disable certificate **and** hostname checking. **Insecure** — the connection becomes trivially interceptable, exposing the password and all mail. Last resort only; logs a warning on every run. |

Booleans accept `true/false`, `yes/no`, `on/off`, `1/0`, `y/n`, `t/f`, `enabled/disabled` — case-insensitive. A key that is **absent, blank, or unparseable** falls back to its default and logs a warning; it never aborts the run.

---

## Sample configs

### Minimal — one POP3 account

```ini
[gmail]
email        = youraccount@gmail.com
app_password = abcd efgh ijkl mnop

[pop3:work]
username     = abc@mail.com
email        = abc@mail.com
app_password = source-app-password
pop3_url     = pop.mail.com
```

Result: mail lands in the Gmail label `EMAILFetcher/abc@mail.com`.

### Typical — mixed IMAP + POP3 + mail.tm + Mailinator, several accounts

```ini
[gmail]
email        = youraccount@gmail.com
login        = youraccount@gmail.com
app_password = abcd efgh ijkl mnop
imap_url     = imap.gmail.com
imap_port    = 993

[options]
label_parent          = EMAILFetcher
create_missing_labels = true

# --- IMAP source: UID-cursor sync, constant-size state. Preferred. ---
[imap:yandex]
username             = xxxxxx@yandex.com
email                = xxxxxx@yandex.com
app_password         = yandex-app-password
imap_url             = imap.yandex.com
imap_port            = 993
delete_imap_messages = false
mark_as_read         = false

# --- IMAP source where the login differs from the address ---
[imap:corp]
username     = xxxxxx
email        = yyyyyy@example.net
app_password = corp-app-password
imap_url     = mail.example.net
imap_port    = 993

# --- mail.tm disposable mailbox: REST API, no POP3/IMAP offered ---
# Gmail becomes the archive, so the throwaway inbox is emptied as it is mirrored.
[mailtm:throwaway]
email              = jkl@emalupe.com
app_password       = the-mailtm-account-password
delete_after_fetch = true

# --- Public Mailinator inbox, via its RSS feed. No credentials exist. ---
# Anyone who knows the name reads this inbox too -- see the warning above.
[mailinator:ogilvy]
email = ogilvy@mailinator.com

# --- POP3 source: only where the provider offers no IMAP ---
[pop3:legacy]
username           = legacy-user
email              = legacy@mail.com
app_password       = legacy-app-password
pop3_url           = pop.mail.com
pop3_port          = 995
delete_after_fetch = false
mark_as_read       = false
```

### Drain mode — mirror to Gmail, then clean the source inbox

```ini
[gmail]
email        = youraccount@gmail.com
app_password = abcd efgh ijkl mnop

[imap:yandex]
username             = xxxxxx@yandex.com
email                = xxxxxx@yandex.com
app_password         = yandex-app-password
imap_url             = imap.yandex.com
delete_imap_messages = true       ; delete READ mail from the source, post-import

[pop3:legacy]
username           = legacy@mail.com
email              = legacy@mail.com
app_password       = legacy-app-password
pop3_url           = pop.mail.com
delete_after_fetch = true         ; POP3 equivalent: delete once imported
```

### Flat labels — no `EMAILFetcher/` parent

```ini
[gmail]
email        = youraccount@gmail.com
app_password = abcd efgh ijkl mnop

[options]
label_parent =              ; explicitly blank -> label is just "abc@mail.com"

[imap:acct1]
username     = abc@mail.com
email        = abc@mail.com
app_password = source-app-password
imap_url     = imap.mail.com
```

---

## How it works

### Labels

Mail from `abc@mail.com` is filed into `EMAILFetcher/abc@mail.com`, which Gmail displays nested under an **EMAILFetcher** parent. The label is created automatically if missing (parent included). If creation is disabled or fails, mail falls back to `INBOX` rather than being lost. The hierarchy separator is read from the server's `LIST` response, not hardcoded.

Messages are appended raw, so headers, MIME structure and threading survive intact. `INTERNALDATE` is taken from each message's `Date:` header so imported mail sorts by its true date rather than by import time.

### Deduplication

Re-running never produces duplicates. The mechanism differs by protocol:

**POP3** — tracks `UIDL` values per account. State is a list of UIDLs, pruned each run to those still on the server, so it stays proportional to the *current* mailbox size, not to total history.

**IMAP** — tracks a UID cursor: `{"uidvalidity": 1699887, "last_uid": 48213}`. Each run fetches `UID <last_uid+1>:*`. **Two integers per account, constant size forever**, regardless of how much mail flows through. No gaps, no duplicates. If the server's `UIDVALIDITY` changes (rare — the mailbox was recreated), a full resync is triggered automatically.

This is the main reason to prefer IMAP sources where the provider offers them.

**Mailinator (public)** — tracks the message id from each RSS link (falling back to the link itself when an entry has none), pruned to what the feed still lists. An entry is recorded only once it is in Gmail, so a body that failed to fetch is retried next run.

**yopmail** — tracks the message id from each RSS link, pruned to what the feed still lists. Message-IDs are derived from yopmail's own ids, so re-importing cannot create a message Gmail sees as new.

**mail.tm** — tracks message ids, the same shape as the POP3 state and pruned the same way. The ids are opaque, so there is no cursor to advance: an id is either already imported or it is new. With `delete_after_fetch = true` the state naturally stays near-empty.

Sources are read with `EXAMINE` + `BODY.PEEK[]`, so importing never alters the source mailbox's read/unread state.

### Time windows

There is deliberately **no** "fetch the last N hours" option. IMAP `SEARCH` only supports whole-day granularity, and a rolling time window is lossy: a missed cron run silently drops mail, while an overlapping window creates duplicates. The UID cursor gives you *exactly* "everything since I last checked", which is what a time window is usually an approximation of.

### Seeding

On first setup against a mailbox with years of history, a normal run imports **everything the server will hand over**. To skip that:

```bash
python3 emailfetcher.py -c emailfetcher.cfg --seed
```

This records the current high-water mark (IMAP: `last_uid` → current max; POP3: all present UIDLs marked seen) and imports nothing. Every run afterwards picks up only newly arrived mail. `--seed` never deletes anything, even with `delete_imap_messages = true`.

### Deleting read mail at the source

With `delete_imap_messages = true`, read (`\Seen`) messages are deleted from the **source** inbox after import — the IMAP counterpart of POP3's `delete_after_fetch`.

Because emailfetcher imports with `BODY.PEEK[]` and never marks anything read itself, a "read" message is one **you** read in the source webmail or client. So the option means: *once I've read it at the source and it's been mirrored to Gmail, drop it from the source inbox.*

**Safety invariant:** only messages **at or below the sync cursor** are eligible, and the purge runs only *after* the import pass. A message you read at the source minutes before the cron run sits above the cursor, so it is **held** (and logged), not deleted, until a later run has safely mirrored it. The same rule protects against a failed `APPEND` — the cursor never advances past an unwritten message, so that message cannot be deleted.

Deletion is `STORE +FLAGS (\Deleted)` followed by `EXPUNGE`. Where the mail actually ends up is provider-dependent — many providers route it to Trash, some purge outright. **Test with `--dry-run` first**, which reports how many messages it *would* delete without touching them.

On a `[pop3:...]` section this key is ignored with a warning: POP3 has no read/unread concept. Use `delete_after_fetch` there.

---

## TLS certificate errors

```
ERROR [symbigram@w10.site] account failed: [SSL: CERTIFICATE_VERIFY_FAILED]
certificate verify failed: Hostname mismatch, certificate is not valid for 'w10.host'.
```

This means the server at `w10.host` presented a certificate that does **not** list `w10.host` among its names. Verification is working correctly — the config and the certificate disagree.

**First, find out what the server actually presents** — check the names **and the dates**:

```bash
openssl s_client -connect imap.example.com:993 -servername imap.example.com </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -dates -ext subjectAltName -fingerprint -sha256
```

Read the output carefully. There are three distinct failures, and they need different fixes:

- **Name mismatch** — `subject` / `subjectAltName` don't include the host you configured.
- **Expired** — `notAfter` is in the past. *No config change can make an expired certificate verify.*
- **Untrusted issuer** — self-signed, or signed by a CA the system doesn't know.

Then take the **first** option below that applies. They are ordered most-secure to least — don't skip to the bottom.

**1. Fix or renew the certificate on the server.** The only real fix if it's expired. If you control the host:

```bash
certbot certonly -d imap.example.com     # then point dovecot/stunnel at the new cert
```

If it's shared/managed hosting and the cert has lapsed, that's a provider bug — open a ticket.

**2. Point the config at a name the certificate covers.** If the cert is valid but issued for a different name you also control:

```ini
imap_url = mail.example.com
```

**3. Trust a private / self-signed CA** — `tls_ca_file`. For when the cert is right but signed by a CA the system doesn't know. Verification, hostname check included, stays fully on:

```ini
tls_ca_file = /etc/ssl/certs/my-private-ca.pem
```

**4. Validate a different name than the one you dial** — `tls_server_name`. For when you connect via an IP or an internal alias but the cert is issued for the canonical name. The cert is still fully verified, just against the name you specify — a wrong name is still rejected:

```ini
imap_url        = 192.0.2.10     ; what we connect to
tls_server_name = mail.example.com   ; what the cert must be valid for
```

**5. Pin the certificate** — `tls_fingerprint`. **This is the right answer when the server's cert is expired, or issued for the hosting provider's hostname rather than yours, and you cannot get it fixed.** Chain, expiry and hostname checks are replaced by an exact match against the certificate you captured — so an impostor is still rejected and the connection stays MITM-resistant.

Grab the fingerprint **from your own server** (this prints the real value; do not copy the example below):

```bash
openssl s_client -connect imap.example.com:993 </dev/null 2>/dev/null \
  | openssl x509 -noout -fingerprint -sha256
```

It prints `sha256 Fingerprint=3A:7B:...`. Copy everything after the `=` — all 32 colon-separated byte pairs — into the config. The `sha256:` prefix, the colons and the letter case are all optional, but every one of the 64 hex characters must be present:

```ini
tls_fingerprint = 3A7BC19E4D2F8B6015A9C3E7D48F26B1905CEA34D7B82F6109C4E5A3D8B72F614
```

> The pin must be **updated whenever the server's certificate is renewed** — a legitimate renewal will look exactly like an attack, and the account will fail loudly until you refresh it. That is the intended behaviour.

**6. Disable verification** — `tls_verify = false`. **Insecure.** Anyone on the network path can impersonate the server, capture the app password and read every message. Prefer `tls_fingerprint` — it solves the same problems while keeping MITM protection. Logs a warning on every run:

```ini
tls_verify = false
```

---

## Operational notes

- **Failure isolation.** One bad account (auth failure, timeout, unreachable host) is logged and skipped; other accounts in the same run still complete.
- **Crash safety.** State is written atomically (temp file + `os.replace`) after every account, and the IMAP cursor advances per-message, so an interrupted run resumes cleanly without re-importing or losing mail.
- **Stop-on-error, not skip-on-error.** If an `APPEND` fails mid-account (e.g. Gmail quota), that account stops rather than advancing past the unwritten message. This can stall an account on a persistently rejected message — it will be visible in the log — but it never silently loses mail.
- **Secrets.** The config holds plaintext app passwords. `chmod 600 emailfetcher.cfg`.
- **Long lines.** `poplib`'s 2048-byte line cap is raised to 1 MiB, which some providers' long base64 or header lines exceed.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `IMAP connection/login failed` (exit 1) | Gmail needs an **App Password**, not your account password, and IMAP must be enabled in Gmail settings. |
| Mail lands in `INBOX` instead of the label | Label creation failed, or `create_missing_labels = false` and the label doesn't exist. Run with `-v` to see the resolved label and any `CREATE` error. |
| Everything re-imported as duplicates | The state file was deleted, moved, or isn't writable — check the `-s` path. Cron runs from a different working directory, so use **absolute paths**. |
| First run imported years of mail | Expected. Use `--seed` next time (see [Seeding](#seeding)); the fix now is to delete the imported label in Gmail and re-seed. |
| `UIDVALIDITY changed ... resyncing from 0` | The source mailbox was recreated server-side. Handled automatically, but that account will re-import once. |
| Warning: `unrecognised value ... using default` | A boolean or port in the config is blank or malformed. The run continues with the default; fix the value to silence it. |
| `login rejected for <addr>@…` on a mail.tm account | Either the password is wrong, or mail.tm purged the mailbox / retired the domain — it does both routinely. Check the address still exists; `auto_create = true` recreates it (empty) instead of failing. |
| `rate-limited by api.mail.tm (429)` | Normal under a large backlog; the request is retried honouring `Retry-After`. Raise `rate_delay` if it repeats on every run. |
| Mailinator: `could not fetch the body of …; importing the RSS entry alone` | The public body endpoint refused or the entry had no message id. The subject, sender, date and a link were imported instead. Usually transient — the next message is unaffected. |
| Mailinator imports nothing though the web inbox shows mail | Public mail expires after a few hours; check the RSS feed directly (`.../rss.jsp?to=<inbox>`). If the feed is empty, so is the source as far as this tool is concerned. |
| mail.tm account imports nothing but the web UI shows mail | The state file already lists those message ids. Delete that account's entry in the state JSON to re-import, or check you are logged into the same address in both places. |