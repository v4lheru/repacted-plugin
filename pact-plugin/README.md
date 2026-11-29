# rePACTed plugin

This folder is the plugin that `/plugin install repacted@repacted` installs (version 2.3.1). Setup and a first run are in the repository [README](https://github.com/v4lheru/repacted-plugin#readme) and the [quickstart](https://github.com/v4lheru/repacted-plugin/blob/main/docs/quickstart.md).

## What is here

| Folder | What it holds |
|---|---|
| `hooks/` | The guards and the other hooks. `hooks/hooks.json` registers them. |
| `agents/` | The lead and the specialist agents. |
| `commands/` | The `/repacted:...` commands, such as `init`, `comPACT` and `orchestrate`. |
| `skills/` | Skills that agents load for a kind of work. |
| `bin/` | Command-line tools such as `repact` (with `repact inspect` and `repact decide`), `repact-doctor` and `env-get`. |
| `protocols/`, `reference/`, `templates/` | Shared rules and reference files that agents read. |
| `telegram/` | The optional Telegram bridge. It is off until you run `/repacted:init telegram`. |

## Check your install

Ask Claude to run `repact-doctor`. It prints one line per check, including `execution: subagents (default)`, or `execution: teams` when you turned Agent Teams on. If teammates will not spawn, see [If specialist agents will not spawn](https://github.com/v4lheru/repacted-plugin#if-specialist-agents-will-not-spawn).

## Settings worth knowing

Options go in the `env` block of `~/.claude/settings.json`, not in a shell rc file: teammate panes may start without reading `.zshrc`.

```json
{
  "env": {
    "REPACT_BYPASS_AUTO_ALLOW": "1"
  }
}
```

- `REPACT_BYPASS_AUTO_ALLOW=1` (off by default): since Claude Code 2.1.326, bypass-permissions mode asks again about some commands and paths. With this on, rePACT answers those prompts for a short list of known-safe calls, and every other prompt still reaches you: deletes, git history changes, credential reads, writes to `.git`, `.claude` or shell config files, and installs from a URL. Each prompt it leaves to you is logged, so the list can grow from real use. Leave it off if you keep your own `permissions.ask` rules. The full list is in `reference/config.md`.
- After an update, run `repact-doctor` once. It now warns when a `permissions.additionalDirectories` entry does not exist or goes through a symlink (an old home folder name, for example), and when `python3` is missing from PATH. Since the guards fail closed, a missing `python3` blocks every guarded tool call.

What changed in each release, and anything a fork must do, is in [CHANGELOG.md](CHANGELOG.md). Changes not yet in a release are under `## Unreleased`.

## License

MIT. rePACTed is an independent fork of PACT-Plugin v4.8.1 by Synaptic Labs, not affiliated with Synaptic Labs. See [LICENSE](LICENSE) and [NOTICE](NOTICE.md).
