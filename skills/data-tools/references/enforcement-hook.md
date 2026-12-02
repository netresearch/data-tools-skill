<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
<!-- SPDX-FileCopyrightText: Netresearch DTT GmbH -->

# Enforcement Hook

This skill's core rule — use `jq`/`yq`/`mlr`/`dasel` instead of `grep`/`sed`/`awk`
on structured formats — is an instruction, and instructions get skipped. The gate
that makes it hold **ships with this plugin**: `hooks/hooks.json` registers
`scripts/pre_bash_structured_warn.py` as a `PreToolUse` hook on `Bash`, so
installing the plugin installs the enforcement. There is no per-machine setup
step, and no copy of the script to keep in sync.

## What it does

Two levels, because the two cases differ in how certain the mistake is.

**Field extraction is denied.** `grep -oE '"x": "[^"]+"' f.json`,
`grep … | awk '{print $2}'`, `awk -F: '{print $2}' f.yaml`, `grep -n … | cut -d: -f2`.
A structured parser is strictly correct here and the text tool is strictly
fragile — key order, escaping and multiline values all break it. An advisory
message for exactly this case ran for a full session on one machine and was
ignored every time, which is why it is a gate rather than a hint.

The source can be a **file or an API response**. `gh api …/git/trees/…`,
`gh pr list --json …` and `glab api …` answer JSON while naming no file, so
extraction from them is denied too. Endpoints like `…/contents/pkg.json` were
already covered, but only by accident — the path in the URL happens to end in
`.json` — while the list endpoints, which is what fleet work uses, were not.

The check reads the **whole statement**, so one structured file anywhere in an
argument list decides it. `grep -oE 'deptrac[a-z]*' Makefile composer.json` and
`grep deptrac Makefile composer.json | cut -d: -f2` are denied, although the
same commands on `Makefile` alone pass silently; the plain file does not rescue
the call. A redirection that feeds the text tool from outside its own words
counts as well: on a group, subshell, loop or `if` around it
(`{ grep -oE …; } < package.json`, `while read l; do …; done < f.json`), or
through a descriptor opened with `exec 3<package.json` and read with `<&3`.
A command substitution inside such a group reads the group's input too
(`{ :; echo "$(grep -o x)"; } < package.json`).
Every statement inside such a group counts, so
`while read -r f; do grep -o x "$f"; done < list.csv` is denied although the
grep reads the files named in the list; give the loop a plain-text list. Split it: the line tool on the plain file, `jq`/`yq` on the
structured one, as two statements or two calls. Two statements in one call pass
the deny check but can still draw the one-time warning, which reads the whole
call. Two kinds of file name do not count: an excluded directory or whole
structured type, and the argument of a script run (see the list below).

**Everything else warns once.** A presence, count or locate grep (`-c`, `-q`,
`-l`, `-n`) is frequently aimed at a **comment**, which no structured parser can
see at all, so the command is often right — as is reading a file too corrupted to
parse, or a pre-parse sanity check. Those get one message per rule per session:
the first firing carries the information, repeats only cost the reader attention
while scrolling (measured: 43 advisory firings from six rules in a single
session).

## Serializer write-back

Writing a structured file back through a serializer is denied: `yq -i`,
`jq`/`yq`/`dasel … > file.json|jsonl|yaml|yml|toml` (a `.tmp` suffix after
the extension counts too) and `… | sponge file.json`. The serializer re-emits
the whole file in its own formatting, so a one-value change becomes a
full-file diff. The deny message says what to do instead: read the value with
the parser, change the line with an editor, check `git diff --numstat`.

Two shapes write a new document and pass: a serializer under null input
(`jq -n '{…}' > body.json`) and one fed straight from an API client
(`gh api … | jq … > prs.json`). A command that contains
`DATA_TOOLS_REWRITE_OK=1` passes too; use it for files with no hand-maintained
formatting, such as a generated lock or cache. `docs/ARCHITECTURE.md` in the
repository lists the exact matching rules.

The hook sees shell commands only. `dasel put -f` writes the file itself, and a
script's `json.dump()` or `yaml.dump()` is invisible to it; the same rule
applies to both.

## What it deliberately lets through

Each of these was a false positive first, then a rule:

- `grep -c 'GITLEAKS' x.json` — counting a **comment**; `jq` cannot see comments.
- `grep -n 'name' pkg.json | sed 's/^/  /'` — `grep -n` locates a line, and a
  lone `sed` downstream is cosmetic (indenting for display). Add `cut`/`awk`
  behind it and it is extraction again, which is denied.
- A `.jsonl` read on one line and a `.txt` grep on the next — the check is scoped
  per statement, not per tool call, so two unrelated statements are judged
  separately.
- An extraction pattern inside a **quoted heredoc** — that body is data being
  written, not a command being run. The same holds for an `echo`/`printf`
  argument and a `--body`/`-m` value, except for a command substitution in
  them: `echo "$(jq '.a = 1' c.json > t.json)"` runs the `jq`, so the body of
  each `$(…)`, backtick pair and `<(…)`/`>(…)` is checked like a command of its
  own. Inside single quotes or after a backslash (`\$(…)`) it is literal, and
  so is `<(…)`/`>(…)` inside double quotes.
- `gh api … --jq '.[].title' | grep -oE '^[A-Z]+'` — after `--jq` (or `-q`, or a
  `| jq`) the stream is text, and grepping text is what one does with it. The
  short form is recognised only between `gh api` and the next pipe: a bare `-q`
  anywhere else is `grep -q`, and exempting that would open the hook's main case.
- `jq -r '.message.content' s.jsonl | grep -o 'pr-merge[^;]*'` — a structured
  file read by `jq`, `yq` or `dasel` in its own stage reaches the text tool as
  that tool's output, the same text as after `--jq`. The stage needs a
  single-quoted filter of its own that names no structured file (`yq 'ci.yml'`
  quotes the file, not a filter). Still denied: the identity filter or no filter
  at all, which print the whole document (`jq '.' a.json`, `jq < a.json`,
  `yq ci.yaml`, `yq -o json ci.yaml`, `dasel -f a.json`); an unquoted filter
  (`jq -r .name a.json`), which the hook cannot tell from a file name; `jq -R`
  and `--rawfile`, which feed the file's text to the filter, and a query stage
  holding `$(…)`, backticks or `<(…)` for the same reason; a
  converter (`mlr`/`qsv` emit another structured format); and a statement where
  any other stage names a structured file (`cat a.json | jq … | grep -o …`).
- `glab api "projects/$P/repository/files/Dockerfile/raw?ref=main" | grep -o
  'sha256:[0-9a-f]*'` — a raw-file endpoint (GitLab `repository/files/…/raw`
  and `repository/blobs/…/raw`, GitHub `gh api …/contents/…` with
  `-H 'Accept: application/vnd.github.raw'` or `…v3.raw`) answers the file
  itself, not JSON. A raw file whose own name is structured
  (`…/files/composer.json/raw`) is still denied, and so is any other API call
  in the same statement that answers JSON. `vnd.github.raw+json` is not
  exempt: outside the contents API it answers JSON.
- `glab api projects/1/jobs/2/trace | grep -E 'FAIL' | sed 's/x/y/'` — a CI
  job log is plain text: GitLab `jobs/<id>/trace`, GitHub
  `actions/jobs/<id>/logs`, and a GitLab artifact file through
  `jobs/<id>/artifacts/<path>` or `jobs/artifacts/<ref>/raw/<path>` are
  treated like the raw-file endpoints above. The job object (`jobs/<id>`),
  `artifacts/tree` and `artifacts/keep` answer JSON and stay denied.
- `php probe.php cases.json | grep -v X | awk '{print $1}'` — the text tool
  reads the script's output, not `cases.json`. A pipeline stage that runs a
  script file through `php` (also `php8.3`), `python` (also `python3`,
  `python3.12`), `node`, `ruby` (also `ruby3.2`), `perl`, `bash`, `sh`, `deno run`, `bun run` or `uv run` does not
  count its file names. The script must end in `.php`, `.py`, `.js`, `.mjs`,
  `.cjs`, `.ts`, `.rb`, `.pl`, `.sh` or `.bash`: `php bin/console debug:config
  … framework.yaml` prints YAML and stays denied. A file on the script's
  stdin (`< data.json`) still counts. Inline code (`python3 -c`, `node -e`)
  and `python3 -m json.tool` still count, and so do `cat`, `curl`, `git show`
  and `unzip -p`, which pass the file through.
- `grep -rn X --exclude=*.yml src` — an `--exclude-dir` value, and an
  `--exclude` value that excludes a whole structured type (`*.yml`,
  unquoted `{*.json,*.yml}`), name files grep does not read. A narrower exclusion
  (`--exclude=package-lock.json`, `--exclude='*-lock.json'`) still counts,
  because the other `.json` files are read. An `--include` value is still
  counted: `grep -rhoE '"version": *"[^"]+"' --include=composer.json .`
  reads exactly those files and stays denied.
- `grep -oE 'hooks.json' notes.md`, `grep -n -e 'x.json' src/a.py` — grep's
  pattern is what it searches for, not a file it reads. In a stage whose
  command word is `grep`, `egrep` or `fgrep`, the values of `-e`/`--regexp`
  and `-f`/`--file` (a pattern file: grep prints lines of the operands only)
  do not count, and without them neither does the first operand; a `|`
  inside the quoted pattern (`'a.json\|b'`) stays part of it. The other
  operands count: `grep -o version package.json` stays denied. A grep without
  a file operand, or with `-` as its only one, reads stdin: its pattern does
  not count either, because its input comes from another stage or a
  redirection, which count as they stand (`cat a.json | grep -o x`,
  `grep -o x - <a.json` stay denied). `xargs grep` and `git grep` keep their
  pattern counted, and so does a stage whose pattern word runs into an
  unquoted redirection (`version<package.json`).

## Verify

Feed the hook the payload it receives, rather than trusting that it works:

```bash
H="$CLAUDE_PLUGIN_ROOT/scripts/pre_bash_structured_warn.py"   # or the plugin cache path
echo '{"tool_name":"Bash","tool_input":{"command":"grep -oE \"\\\"a\\\": .\" f.json"}}' | uv run "$H"  # deny
echo '{"tool_name":"Bash","tool_input":{"command":"grep -c TODO ci.yaml"}}'             | uv run "$H"  # warn
echo '{"tool_name":"Bash","tool_input":{"command":"jq -r .name package.json"}}'         | uv run "$H"  # silent
```

The full case list runs as `uv run --python 3.11 python scripts/test_pre_bash_structured_warn.py`.

If nothing happens on a real `grep -oE … f.json`, the plugin's hooks have not been
picked up — open `/hooks` once, or restart the session.

**Silence is not proof the rule did not match.** The advisory level deduplicates
per rule per session: the first firing speaks and every later one is suppressed,
whatever it matched. So a command that draws nothing may have matched and been
swallowed as a repeat, and the two are indistinguishable from the operator's
seat. That produced a wrong bug report — a file case warned, the same rule on an
API body stayed quiet, and "it cannot see API bodies" was the natural and wrong
reading (#41).

Feeding the hook its payload, as above, is the instrument that settles it: a
direct invocation carries no session history, so it always answers. A fresh
session id does the same for an end-to-end check.

## If the harness already has its own gate

Some setups wire a combined `PreToolUse` script in `~/.claude/settings.json` that
covers this rule among others. Two hooks enforcing the same rule produce two
messages for one command. Check before adding anything by hand:

```bash
jq -r '.hooks.PreToolUse[]?.hooks[]?.command' ~/.claude/settings.json
```

If a local script already covers structured-data access, remove that part of it
and let the plugin own the rule — one rule, one place.

## Project-level variants

The same rule belongs in a repo's own pre-commit config where committed shell
scripts query structured files. There the check is a lint rule over `*.sh`
rather than a harness hook, and it blocks rather than warns, because a committed
script is reviewed once and then runs unattended.
