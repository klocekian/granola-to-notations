# Granola → Notations sync

Automatically uploads your [Granola](https://granola.ai) meetings to [Notations.app](https://notations.app). For each new meeting it creates:

- a **primary post** = the verbatim transcript, and
- a **derivative iteration** = Granola's AI-enhanced notes,

routed into folders by attendee/company/title rules you define, tagged, and de-duplicated so nothing is uploaded twice. Runs hourly on your Mac via launchd.

## How it works

- **Granola pull → official REST API with a static key.** `granola_pull.py` reads a non-expiring `grn_` personal API key from the macOS keychain and calls `https://public-api.granola.ai/v1` (`/notes`, `/notes/{id}`, `/notes/{id}/transcript`). No OAuth, no token expiry. It formats each new note into ready-to-upload markdown and writes it to `/tmp/granola-sync/ready/`. Deterministic, no LLM.
- **Notations push → Notations MCP via headless Claude Code.** If (and only if) there are new notes, `run-sync.sh` runs `claude -p` with `sync-prompt.md`, which dedups against Notations and uploads via the `notations` MCP server. Quiet hours cost nothing — no LLM call when nothing is new.

## Requirements

- macOS (keychain + launchd), Python 3.9+
- A Granola plan with **Personal API keys** (Settings → Connectors → Personal API keys — currently Business plan)
- [Claude Code](https://claude.com/claude-code) CLI (`claude`) logged in
- A [Notations.app](https://notations.app) account

## Setup

```sh
git clone https://github.com/klocekian/granola-to-notations.git
cd granola-to-notations

# 1. Your config: name, emails, timezone, folder routing rules
cp config.example.json config.json
$EDITOR config.json

# 2. Granola API key → keychain (service/account must match config.json "keychain")
security add-generic-password -U -s granola-api -a "$USER" -w 'grn_…'

# 3. Notations MCP — must be USER scope (see Gotchas), then authorize it once
claude mcp add --scope user --transport http notations https://notations.app/api/mcp/mcp
claude            # then run /mcp and authenticate "notations"

# 4. Test once by hand, then install the hourly job
./run-sync.sh && cat "logs/$(ls -t logs | head -1)"
./install.sh
```

## Config (`config.json`)

| Key | Meaning |
|---|---|
| `me.name` | Your speaker label in transcripts (Granola's "me" speaker) and fallback attendee. |
| `me.emails` | Your addresses — excluded when picking the other speaker's name in a 1:1. |
| `keychain` | `service` / `account` of the keychain item holding the Granola key. |
| `timezone` | IANA zone used for meeting dates. |
| `window_days` | How far back each run looks (default 8). Dedup makes overlap safe. |
| `default_folder` | Notations folder when no rule matches. |
| `base_tags` | Tags on every post. |
| `routes` | Ordered list of `{folder, match, title_match, tags}`. Keywords match whole words, case-insensitive: `match` is checked against the title + attendee names/emails, `title_match` (optional; use it for first names) against the title only. **First match wins.** |
| `interviews` | Optional: if the title contains one of `title_keywords`, file under `folder_prefix/<Company>` using the `companies` map (keyword → display name), else `folder_prefix/Misc`. |
| `title_tags` | Optional: title keyword → extra tag. |

## Files

| File | Purpose |
|---|---|
| `granola_pull.py` | Pulls new notes from the Granola REST API, formats transcript + enhanced notes, routes, writes ready items. |
| `sync-prompt.md` | Agent spec: dedup + upload the ready items via the notations MCP. |
| `run-sync.sh` | Wrapper launchd runs; logs to `logs/`; writes `SYNC_FAILED` + a macOS notification on any failed run. |
| `install.sh` | Generates the launchd plist for this checkout and loads it (`./install.sh uninstall` removes it). |
| `launchd.plist.template` | Hourly launchd agent template. |
| `config.example.json` | Config template. |
| `synced.json` | Dedup manifest, created on first upload (gitignored). |

## Dedup

1. The manifest (`synced.json`) holds every handled Granola `note_id` → the puller doesn't even fetch those.
2. Otherwise the agent runs `search_posts` by title + date → skips if the meeting is already in Notations, and self-heals a transcript whose enhanced-notes iteration is missing.
3. Otherwise it uploads the transcript (primary) + enhanced notes (`derivative` iteration).

## Operating it

```sh
launchctl kickstart -k gui/$(id -u)/local.granola-notations-sync   # run now
GRANOLA_WINDOW_DAYS=30 ./run-sync.sh                               # one-off backfill
./install.sh uninstall                                              # stop
```

Is it healthy? **Don't trust launchd's `last exit code`** — `run-sync.sh` always exits 0. Look for a `SYNC_FAILED` file and read the newest log in `logs/`.

## Gotchas

- **notations must be user-scope**, not project-scoped. The wrapper `cd`s into this repo, so a project-scoped MCP server from some other project won't load.
- The Granola API only returns notes that have an AI summary; a note still processing is picked up on a later run.
- Each run only looks back `window_days`. Longer outages need a backfill (`GRANOLA_WINDOW_DAYS=30 ./run-sync.sh`).

## Troubleshooting: macOS keychain reset

If macOS replaces your login keychain (e.g. after the account password is reset and you choose "Create New Keychain"), the old one is kept as `~/Library/Keychains/login_renamed_1.keychain-db` and **both credentials disappear**:

- Granola: every run aborts with `security: SecKeychainSearchCopyNext: The specified item could not be found` → `sync aborted — granola_pull failed`. Restore the key from the old keychain (needs the OLD Mac password):
  ```sh
  security unlock-keychain ~/Library/Keychains/login_renamed_1.keychain-db
  security add-generic-password -U -s granola-api -a "$USER" \
    -w "$(security find-generic-password -s granola-api -a "$USER" -w ~/Library/Keychains/login_renamed_1.keychain-db)"
  ```
  Or create a new key in Granola and add it as in Setup step 2.
- Notations: the upload step logs that the notations MCP is not authenticated. Re-authorize via `/mcp` in an interactive `claude` session (`claude mcp list` should show `notations … ✔ Connected`).

Then trigger a run and check the log; notes from the outage are picked up as long as they're inside the window.

## Privacy

Your `config.json` (names, emails, client routing), `synced.json` (meeting titles) and `logs/` (transcript-derived text) are gitignored — keep them out of any fork. The API key lives only in the keychain.

## License

MIT
