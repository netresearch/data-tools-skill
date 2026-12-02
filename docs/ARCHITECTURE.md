<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Netresearch DTT GmbH -->

# Architecture — data-tools-skill

## Overview

An AI agent skill that teaches agents to use dedicated CLI tools (jq, yq, dasel, qsv, mlr) for structured data manipulation instead of fragile text-processing tools (grep, sed, awk). Most of the repository is documentation for the agent. One executable component ships with it: a Claude Code `PreToolUse` hook that checks each Bash command the agent is about to run and denies or flags text-tool use on structured data.

## Actors

- **AI agent** (Claude Code or another Agent Skills client): reads `SKILL.md` and the references as instructions and proposes Bash commands.
- **Claude Code harness**: loads the plugin, calls the hook before every Bash tool call, and applies the hook's decision.
- **Skill user**: installs the plugin (marketplace, skills directory, npm, Composer, release archive or clone; see README) and runs the agent sessions.
- **Maintainers and contributors**: change the repository through pull requests; CI on GitHub Actions validates each change.

## Components

### Skill Definition (`skills/data-tools/SKILL.md`)

The main entry point loaded by agent frameworks. Contains:
- Tool selection decision tree (format → tool mapping)
- Quick-reference examples for each tool
- Anti-patterns and common mistakes

### Reference Cookbooks (`skills/data-tools/references/`)

Detailed pattern libraries for each tool:
- **jq-cookbook.md** — JSON querying, filtering, transformation, in-place editing
- **yq-cookbook.md** — YAML manipulation (CI configs, docker-compose, K8s manifests)
- **dasel-cookbook.md** — Universal selector for TOML, XML, and cross-format conversion
- **csv-processing.md** — qsv-based CSV/TSV exploration, filtering, and analysis
- **mlr-cookbook.md** — Miller for JSONL, DSL transforms, statistics, joins
- **enforcement-hook.md** — what the PreToolUse hook denies, warns about and lets through, and how to verify it

### PreToolUse hook (`hooks/hooks.json`, `scripts/pre_bash_structured_warn.py`)

`hooks/hooks.json` registers the hook for the `Bash` tool: Claude Code runs `uv run --offline "${CLAUDE_PLUGIN_ROOT}/scripts/pre_bash_structured_warn.py" || true` before each Bash call, with a timeout of 3 seconds. uv reads the script's PEP 723 block and starts it on Python 3.11 or later. --offline makes uv use only interpreters and packages already on the machine: the hook launcher opens no network connection, and on a machine without Python 3.11 or later uv exits 2 instead of downloading one inside the hook's timeout. Any other `uv run` of a skill script installs that interpreter, and the hook works from then on. When uv cannot provide an interpreter it exits 2, which Claude Code would treat as a block; `|| true` turns that into exit 0, so the hook stays fail-open. The script itself never exits 2: it denies through its JSON output. The script uses only the Python standard library.

**Input.** The harness writes a JSON payload to the script's stdin. The script reads `tool_name`, `tool_input.command`, and `session_id` (or, when that is absent, the file name of `transcript_path`). Anything other than a Bash call with a non-empty command, or a payload that is not valid JSON, ends the script with exit 0 and no output. Any other error while handling the payload or the state file (valid JSON of an unexpected shape, a state file with unexpected content) is caught at the top level and also ends the script with exit 0 and no output.

**Processing.** The command is only analysed with regular expressions; the script never executes it.

1. Parts that are data rather than commands are removed: bodies of quoted heredocs, and the values of `--body`, `--message`, `--notes`, `--description`, `--title`, `--comment`, `-m`, `-F` and `-f field=` options, read with bash's quoting rules (no escape inside single quotes, backslash escapes inside double quotes). For the two deny checks the remainder is split into statements at `;`, newlines, `&&` and `||`, and `echo` and `printf` statements are skipped, except one with an unquoted `|` inside a compound command or after an `exec` descriptor that feeds it a structured file (step 3): `while read -r l; do echo "$l" | grep -oE …; done < package.json` extracts from the file's lines. A command substitution runs even where the word around it is data, so the body of each `$(…)`, backtick pair and, outside double quotes, `<(…)`/`>(…)` is checked as a command of its own, nested ones included: `echo "$(jq '.a = 1' c.json > t.json)"` and `git commit -m "$(…)"` are judged like their bodies. A substitution inside single quotes, after a backslash or in a quoted heredoc is literal and is not checked.
2. **Serializer rewrite → deny.** A statement that writes a structured file back through a serializer (`yq -i`/`--inplace`, `jq`/`yq`/`dasel … > file.json|jsonl|yaml|yml|toml`, `sponge` into such a file) is denied, unless the command contains `DATA_TOOLS_REWRITE_OK=1`. For this check statements and pipeline stages are split only at `;`, newlines, `&&`, `||`, `|`, `&` and `>` outside quotes, so a filter such as `'.a | .b'` or `'sub("a"; "b")'` keeps the serializer and its redirect together; an unclosed quote falls back to the quote-blind split. Two shapes write a new document and pass: a serializer under null input (`-n`, `--null-input`, a cluster such as `-nc`) whose filter does not call `input`/`inputs` or yq's `load…(`, that has no `--slurpfile`/`--argfile` and no program file (`-f`/`--from-file`), and whose `--argjson`, `--rawfile` or `--jsonargs` carry no `$` or backtick expansion (`jq -n '{…}' > body.json`, `jq -n --rawfile c composer.lock …`, `jq -n --arg t "$T" …`), and a serializer fed directly through a pipe (no stage in between, not `&`) by an API client — `gh`, `glab`, `curl`, `wget`, `http`, `https`, `xh` (`gh api … | jq … > prs.json`). Both are denied anyway when the statement names any other structured file or reads stdin through `<`. Everything else stays denied, including a source the scan cannot name: a variable, `$(…)`, an extensionless config such as `.eslintrc`, a bare relative operand, or any other pipe source (`env cat …`, `git show …`). Known limits: a file read into a string and parsed inside the filter (`--arg c "$(cat "$CFG")" '$c | fromjson …'`, `env.X | fromjson`, `--args`) passes, as it does on the version before this check, and so do an API client pointed at a local file (`curl "file://…"`) and a jq behind an API client that is also given a file operand, which jq reads instead of the pipe (`gh api … | jq . "$CFG" > out.json`). Conservative in the other direction: a literal `input` key (`{input: 1}`) or a `$` anywhere in a stage with `--rawfile` denies.
3. **Field extraction → deny.** A statement that reads structured data (a `.json`, `.jsonl`, `.yaml`, `.yml`, `.toml`, `.xml`, `.csv` or `.tsv` file name, or a `gh`/`glab api` or `gh … --json` response that no parser has consumed yet: a piped `jq`/`yq`/`dasel`/`mlr`/`qsv` counts for both, `--jq`/`-q` only on a `gh`/`glab api` call; a structured file counts as consumed too when every stage naming one runs `jq`, `yq` or `dasel` whose first word after its options (values such as `-o json` and `--arg k v` and yq's `e`/`eval`/`ea`/`eval-all` subcommand skipped) is a single-quoted, non-empty filter other than `'.'` that names no structured file (a quoted word can be the file itself: `yq 'ci.yml'`), and not for `jq -R`/`--raw-input`/`--rawfile` or a stage holding a command substitution (`$(…)`, backticks, `<(…)`), which can hand the file's text to the filter; an unquoted or double-quoted first word (`jq -r .name a.json`, `yq ci.yaml`, a glob, `"$HOME/a.yaml"`) keeps the statement structured, because it may be the file itself; a raw-file endpoint — GitLab `repository/files|blobs/…/raw`, GitHub's `vnd.github.raw`/`vnd.github.v3.raw` media type — answers the file, not JSON, so only the file's own name counts; the same holds for a CI log or artifact file — GitLab `jobs/<id>/trace`, `jobs/<id>/artifacts/<path>` (not `tree` or `keep`) and `jobs/artifacts/<ref>/raw/<path>`, GitHub `actions/jobs/<id>/logs`. A file name does not count in an `--exclude-dir` value or an `--exclude` value that excludes whole structured types (`*.json`, an unquoted `{*.json,*.yml}`; not `*-lock.json` or `package-lock.json`, after which other `.json` files are still read), as grep's pattern or pattern file (the first operand, or the value of `-e`/`--regexp`/`-f`/`--file`, in a stage whose command word is `grep`/`egrep`/`fgrep`; a grep reading stdin gets its input from another stage or a redirection, which count as they stand), or in a pipeline stage that runs a script file through an interpreter (`php`/`php8.3`, `python`/`python3`/`python3.12`, `node`, `ruby`/`ruby3.2`, `perl`, `bash`, `sh`, `deno run`, `bun run`, `uv run`; the script must end in `.php`, `.py`, `.js`, `.mjs`, `.cjs`, `.ts`, `.rb`, `.pl`, `.sh` or `.bash`), because there it is the script's argument, not the stream the text tool reads; a file on that script's stdin (`< data.json`) still counts) and extracts from it with a text tool (`grep -o`, `grep … | awk/cut/sed/head -1/tail -1`, `awk -F … {print`, `sed -n 's/…\1…/p'`) is denied. A statement also reads structured data when it sits inside a compound command (`{ … }`, `( … )`, a `while`/`until`/`for`/`select` loop, `if`, `case`) whose closing word carries a structured stdin redirection (`{ grep -oE …; } < package.json`, `while read l; do …; done < f.json`), or when it reads `<&N` from a descriptor that an earlier `exec N<file.json` (also `exec {fd}<…`, and `exec` after a group opener such as `{ exec 3<a.json; …`) opened; after `exec < file.json` every later statement does. Each `exec` input redirection replaces the descriptor's status, so `exec 3<a.json; exec 3<notes.txt` leaves descriptor 3 plain. An opener also counts at the start of a pipeline stage (`true | { grep -o x; } < a.json`), and the command substitution bodies of a statement that reads structured data this way are judged as reading it too (`{ :; echo "$(grep -o x)"; } < a.json`). The statement split is unchanged: one pass over the statements matches each opening word with its closing word on a stack (a closer closes the innermost opener of its kind and drops unmatched entries above it, such as the `(` of a `$(` whose `)` was blanked with a grep pattern glued to it; a closer with no opener of its kind is ignored), looks up the redirection between the closer and the next `|` in offsets collected once per statement, and marks the statements in between through a difference array, and the descriptors opened by `exec` carry over to the command substitution bodies. A redirection on a line of its own after `}` is a separate command in bash and is not linked. Known limits: every statement inside the group counts, also one whose text tool reads its own file operand (`while read -r f; do grep -o x "$f"; done < list.csv` and `{ jq -r '.a' | grep -o x; } < a.json` are denied); not linked are a redirection on a function definition (`f() { …; } < a.json`), a descriptor read through `read -u N` or `/dev/fd/N` (these two only warn; the function definition passes silently), and `exec N<&-` does not close a descriptor for the check. Because the split is quote-blind, a quoted `; }` followed by a structured redirection (`echo 'a; } < a.json'`) inside a group closes that group for the check and marks the statements before it. Count, presence and list greps (`-c`, `-q`, `-l`, `-L`) and a `grep -n` whose only downstream filter is `sed` pass.
4. **Other text-tool use → warn once.** `grep`, `sed`, `awk`, `cat`, `head` or `tail` at the start of the command or after `|`, `&`, `;` or `xargs`, or `python -c` anywhere, in a command that names a structured file (with the same two exceptions as in step 3), produces an advisory message. This check reads the whole remainder, without splitting it into statements or skipping `echo`, with each command substitution body appended after a `;`; a text tool at the start of a later line (after a newline) is not matched. Each distinct message is shown once per session.

**Output.** A deny is a JSON object on stdout with `hookSpecificOutput.permissionDecision: "deny"` and a reason that names the tool to use instead; Claude Code does not run the command. A warning is a JSON object with `systemMessage` and `suppressOutput: true`; the command runs. Otherwise the script prints nothing. Every path exits 0.

**State.** For the once-per-session warnings the script keeps a JSON list of hashes of the messages already shown in `data-tools-hook-seen-<first 16 hex of SHA-256(session id)>.json` in the system temp directory (`tempfile.gettempdir()`). Hashing the session id keeps the file name inside that directory whatever the payload contains. When there is no session id, or the file cannot be read or written, every warning is shown; a state file whose content makes `set()` or `sorted()` fail (a number, `null`, a list of lists or of numbers) ends the run through the top-level guard, with exit 0 and no warning. An object or a string is read as the set of its keys or characters, and the warning is shown. Denies are never deduplicated.

### Evals (`skills/data-tools/evals/`)

`evals.json` holds evaluation definitions for testing skill effectiveness with AI agents. The Eval Validation workflow validates their structure; it does not run them against an agent.

### Repository tooling

- `scripts/test_pre_bash_structured_warn.py` — behavioural tests for the hook: it feeds each case to the script as a subprocess and compares the verdict. The Skill Tests workflow (`.github/workflows/tests.yml`) runs it.
- `Build/Scripts/check-plugin-version.sh` — fails when the version in `.claude-plugin/plugin.json` differs from `metadata.version` in `SKILL.md`. `Build/hooks/pre-push` runs it; `.envrc` points `core.hooksPath` at `Build/hooks` for direnv users.
- `scripts/verify-harness.sh` — checks AGENTS.md and the docs layout for agent-harness consistency.
- `.github/workflows/` — CI: skill validation, eval validation, the hook tests, security scans, harness verification, template drift, labelling, release and dependency auto-merge. All files except `tests.yml` are managed by the central skill template in `netresearch/.github`.

## Data flow

```
Agent proposes Bash command
        │
        ▼
Claude Code ── JSON payload (stdin) ──▶ pre_bash_structured_warn.py
        ▲                                   │  reads/writes seen-state file
        │                                   │  in the system temp directory
        └──── deny / systemMessage / nothing (stdout), exit 0
```

The skill content flows one way: the agent framework reads `SKILL.md` and the references from the installed plugin. Neither the skill content nor the hook sends data over the network. Of the repository tooling, only `scripts/verify-harness.sh` makes a network call: `gh api` to check whether the organisation's `.github` repository has a pull request template.

## Design Decisions

- **Documentation plus one guard**: the rule is taught by the skill content and enforced by the hook, which ships in the same plugin so installing the skill installs the enforcement (`references/enforcement-hook.md`).
- **Fail open**: the hook exits 0 on malformed input, on any error while handling it, and when its state file is unusable, so a broken hook never blocks the shell. It guards against mistakes; it is not a security boundary.
- **Split licensing**: code under MIT, content under CC-BY-SA-4.0.
- **Composer integration**: published as a PHP package for projects using the composer-agent-skill-plugin.

Update this document in the same pull request when a component, an input or an output of the hook changes.
