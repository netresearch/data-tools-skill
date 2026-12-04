#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Lufox Digital GmbH
"""Cases for scripts/pre_bash_structured_warn.py — run it, read its verdict.

Most cases are command shapes that actually occurred in a session; the
constructed ones say so. The comments name what each one protects against.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid

HOOK = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "pre_bash_structured_warn.py"
)

# The one line the first advisory carries so the dedup is visible exactly once.
SUPPRESSION_NOTICE = "further matches of this rule stay silent this session"

# (name, expected verdict, command)
VERDICT_CASES = [
    # Serializer rewrites — denied.
    ("yq -i auf .gitlab-ci.yml", "DENY", "yq -i '.build.needs = []' .gitlab-ci.yml"),
    ("yq --inplace", "DENY", "yq --inplace '.a = 1' config.yaml"),
    ("jq > dieselbe json", "DENY", "jq '.version = \"2\"' package.json > package.json"),
    ("yq > neue yaml", "DENY", "yq '.x' in.yml > out.yml"),
    ("jq | sponge", "DENY", "jq '.a=1' a.json | sponge a.json"),
    ("yq lesen geht durch", "durch", "yq '.build.script' .gitlab-ci.yml"),
    ("jq nach txt geht durch", "durch", "jq -r '.name' pkg.json > name.txt"),
    # `--jq` / `--yq` are FLAGS of gh and glab, not the serializer. The output
    # is a fresh capture of an API answer; no structured file is written back.
    (
        "gh api --jq nach .json geht durch",
        "durch",
        "gh api repos/o/r/pulls/comments/1 --jq '{path,body}' > /tmp/s/cr.json",
    ),
    (
        "gh api --jq= nach .json geht durch",
        "durch",
        "gh api repos/o/r --jq='.name' > /tmp/s/o.json",
    ),
    (
        "glab api --yq nach .yaml geht durch",
        "durch",
        "glab api projects/1 --yq '.path' > /tmp/s/p.yaml",
    ),
    # …und ein echtes jq mit vorangehendem Pfad bleibt gesperrt.
    ("/usr/bin/jq > neue json", "DENY", "/usr/bin/jq '.a=1' a.json > b.json"),
    # `-i` is the include-headers flag of gh/glab api, not yq's in-place flag,
    # so `--yq … -i` must not reach the rewrite branch either.
    (
        "glab api --yq mit -i geht durch",
        "durch",
        "glab api projects/1 --yq '.path' -i",
    ),
    # A serializer that reads no structured file writes a new document: no
    # hand formatting can be lost. The first case is the request body this
    # gate denied in a session (2026-11-06), copied as it ran.
    (
        "jq -n Request-Body nach .json geht durch",
        "durch",
        (
            """jq -n '{source_branch:"fix/drop-pycache", target_branch:"main", """
            """title:"Draft: fix: drop a committed bytecode file and ignore __pycache__", """
            """remove_source_branch:true, description:"After this merge the repository """
            """no longer contains `evals/__pycache__/answerable_search.cpython-315.pyc`, """
            """which 567e64a committed by accident, and `.gitignore` excludes """
            """`__pycache__/`."}' > /tmp/s/rel/mr-pycache.json"""
        ),
    ),
    (
        "jq -n --rawfile nach .json geht durch",
        "durch",
        "jq -n --rawfile content composer.lock '{branch:\"b\", content:$content}' > /tmp/s/body.json",
    ),
    ("jq --null-input geht durch", "durch", "jq --null-input '{a:1}' > body.json"),
    ("yq -n nach .yaml geht durch", "durch", "yq -n '.a = 1' > fresh.yaml"),
    # An API answer saved through jq is a new document as well (constructed
    # from a review of this rule; before the quote-aware split these passed
    # only because the `|` in the filter cut the stage).
    (
        "gh api | jq nach Scratch-json geht durch",
        "durch",
        "gh api repos/o/r/pulls | jq '[.[] | {number, title}]' > /tmp/prs.json",
    ),
    (
        "curl | jq nach .json geht durch",
        "durch",
        "curl -s https://x/api | jq '.items | map(.id)' > ids.json",
    ),
    # A source the filename scan cannot read is still a file: a variable,
    # `$(…)`, an extensionless JSON config, a relative bare operand, or a
    # file reader in front of the pipe (review of this PR, round 2).
    (
        "jq aus $CFG nach tmp.json bleibt gesperrt",
        "DENY",
        """jq '.a = 1' "$CFG" > tmp.json && mv tmp.json "$CFG\"""",
    ),
    (
        "jq aus $F nach Zuweisung bleibt gesperrt",
        "DENY",
        """F=config.json; jq '.a = 1' "$F" > tmp.json""",
    ),
    (
        "jq aus $(…) bleibt gesperrt",
        "DENY",
        """jq '.a = 1' "$(cat cfgpath)" > tmp.json""",
    ),
    (
        "jq aus .eslintrc ohne Endung bleibt gesperrt",
        "DENY",
        "jq '.a = 1' .eslintrc > /tmp/x.json && mv /tmp/x.json .eslintrc",
    ),
    (
        "jq aus nacktem Operanden bleibt gesperrt",
        "DENY",
        "cd conf && jq '.a = 1' app > out.json",
    ),
    (
        "cat .eslintrc | jq bleibt gesperrt",
        "DENY",
        "cat .eslintrc | jq '.a = 1' > /tmp/x.json",
    ),
    # Round 3: content options fed from an expansion, and pipe sources that
    # are not API clients, can carry a file the scan cannot name.
    (
        "jq -n --argjson aus $(cat $CFG) bleibt gesperrt",
        "DENY",
        """jq -n --argjson c "$(cat "$CFG")" '$c + {a: 1}' > tmp.json""",
    ),
    (
        "jq -n --rawfile aus $CFG bleibt gesperrt",
        "DENY",
        """jq -n --rawfile c "$CFG" '$c | fromjson | .a = 1' > tmp.json""",
    ),
    (
        "jq -n --arg aus $TITLE geht durch",
        "durch",
        """jq -n --arg t "$TITLE" '{title: $t}' > body.json""",
    ),
    (
        "env cat $CFG | jq bleibt gesperrt",
        "DENY",
        """env cat "$CFG" | jq '.a = 1' > tmp.json""",
    ),
    (
        "git show | jq bleibt gesperrt",
        "DENY",
        """git show "HEAD:$CFG" | jq '.a = 1' > tmp.json""",
    ),
    (
        "glab api | jq nach .json geht durch",
        "durch",
        "glab api projects/1/merge_requests | jq 'map(.iid)' > mrs.json",
    ),
    # Review on the PR: yq's load(), a jq program from a file, a stage
    # between the API client and jq, and `&` instead of a pipe.
    (
        "yq -n mit load() bleibt gesperrt",
        "DENY",
        """yq -n 'load("config") | .a = 1' > tmp.yaml""",
    ),
    ("jq -n -f Programmdatei bleibt gesperrt", "DENY", "jq -n -f prog.jq > out.json"),
    (
        "jq -n --from-file bleibt gesperrt",
        "DENY",
        "jq -n --from-file prog.jq > out.json",
    ),
    (
        "curl | cat $CFG | jq bleibt gesperrt",
        "DENY",
        """curl -s https://x/api | cat "$CFG" | jq '.a = 1' > tmp.json""",
    ),
    (
        "curl & jq $CFG bleibt gesperrt",
        "DENY",
        """curl -s https://x/api & jq '.a = 1' "$CFG" > tmp.json""",
    ),
    (
        "jq -n input aus $CFG bleibt gesperrt",
        "DENY",
        """jq -n 'input | .a = 1' "$CFG" > tmp.json""",
    ),
    (
        "Pipe mit < $CFG bleibt gesperrt",
        "DENY",
        """curl -s https://x/api | jq '.a = 1' > tmp.json < "$CFG\"""",
    ),
    (
        "jq -n --slurpfile aus $CFG bleibt gesperrt",
        "DENY",
        """jq -n --slurpfile a "$CFG" '$a[0]' > tmp.json""",
    ),
    # Null input does not help when a structured file still reaches the
    # serializer: as an option value, on stdin through `<`, or through a pipe.
    (
        "jq -n --slurpfile aus .json bleibt gesperrt",
        "DENY",
        "jq -n --slurpfile a in.json '$a[0] | .x = 1' > in.json",
    ),
    (
        "jq -n input mit < aus .json bleibt gesperrt",
        "DENY",
        "jq -n 'input + {a: 1}' > tmp.json < config.json",
    ),
    (
        "cat .json | jq -n input bleibt gesperrt",
        "DENY",
        "cat config.json | jq -n 'input + {a: 1}' > tmp.json",
    ),
    (
        "jq -n inputs mit < aus .json bleibt gesperrt",
        "DENY",
        "jq -n '[inputs]' > all.json < a.json",
    ),
    (
        "cat .json | jq --indent nach .json bleibt gesperrt",
        "DENY",
        "cat in.json | jq --indent 4 '.a' > out.json",
    ),
    (
        "jq -n vor einer zweiten Anweisung mit Rewrite bleibt gesperrt",
        "DENY",
        "jq -n '{a:1}' > fresh.json; jq '.b = 2' fresh.json > fresh.json",
    ),
    # A `|` or `;` inside the quoted filter is part of the filter: split there,
    # serializer and redirect fell into different stages or statements and
    # every one of these rewrites went through.
    (
        "jq mit | im Filter nach dieselbe json bleibt gesperrt",
        "DENY",
        "jq '.a | .b = 1' a.json > a.json",
    ),
    (
        "yq mit |= im Filter und -i dahinter bleibt gesperrt",
        "DENY",
        "yq '.a |= 1' -i config.yaml",
    ),
    (
        "jq setpath mit ; im Filter bleibt gesperrt",
        "DENY",
        """jq 'setpath(["a"]; 1)' a.json > a.json""",
    ),
    (
        "jq sub mit ; im Filter bleibt gesperrt",
        "DENY",
        """jq '.name |= sub("a"; "b")' package.json > package.json""",
    ),
    (
        "yq with mit ; im Filter und -i bleibt gesperrt",
        "DENY",
        "yq 'with(.a; .b = 1)' -i config.yaml",
    ),
    (
        "jq-Filter ueber zwei Zeilen bleibt gesperrt",
        "DENY",
        "jq '.a\n  | .b = 1' a.json > a.json",
    ),
    ("echtes | nach jq nach txt geht durch", "durch", "jq . a.json | wc -l > n.txt"),
    (
        "Rewrite mit Freigabe geht durch",
        "durch",
        "DATA_TOOLS_REWRITE_OK=1 jq . a.json > a.json",
    ),
    # Extraction — denied.
    ("grep -oE aus .json", "DENY", """grep -oE '"name": "[^"]+"' pkg.json"""),
    (
        "grep | awk aus .jsonl",
        "DENY",
        """grep '"shape"' /tmp/x.jsonl | awk '{print $2}'""",
    ),
    ("awk -F print aus .yaml", "DENY", "awk -F: '{print $2}' config.yaml"),
    ("grep | cut aus .csv", "DENY", "grep foo data.csv | cut -d, -f2"),
    # Constructed to pin the scans that replaced the extraction regex: a sed
    # substitution prints a field only through a back-reference, and grep feeds
    # cut only through a pipe, not through `&`.
    (
        "sed -n 's/…/\\1/p' aus .json",
        "DENY",
        """sed -n 's/.*"name": "\\(.*\\)".*/\\1/p' pkg.json""",
    ),
    ("sed -n ohne Rueckverweis geht durch", "durch", "sed -n 's/a/b/p' f.json"),
    # A grep inside an option cluster counts as a grep of its own, as it did
    # for the regex: `-l` after it is a list grep, which only warns.
    (
        "grep in einem Optionsbuendel vor -l",
        "durch",
        "grep -egrep -l x f.json | head -1",
    ),
    (
        "grep & cut ist keine Pipe",
        "durch",
        "grep foo data.json & cut -d, -f2 notes.txt",
    ),
    # Comment/presence greps — a structured parser cannot see comments at all.
    ("grep -c auf .json", "durch", "grep -c 'GITLEAKS' /tmp/x.json"),
    ("grep -q auf .yaml", "durch", "grep -q 'TODO' ci.yaml"),
    ("grep -l ueber .toml", "durch", "grep -l 'edition' Cargo.toml"),
    # grep -n locates a line; piping only to sed is cosmetic, not extraction.
    (
        "grep -n | sed ist kosmetisch",
        "durch",
        "grep -n 'name' pkg.json | sed 's/^/  /'",
    ),
    (
        "grep -n | cut bleibt Extraktion",
        "DENY",
        "grep -n 'name' pkg.json | cut -d: -f2",
    ),
    # Statement scoping: the .jsonl read and the .txt grep are separate statements.
    (
        "zwei Anweisungen, nur .txt extrahiert",
        "durch",
        (
            "python3 detect.py --file /tmp/a.jsonl > /tmp/after.txt\n"
            "grep -oE \"'shape'\" /tmp/after.txt | sed 's/^/  /'"
        ),
    ),
    # A quoted heredoc body is data being written, not a command being run.
    (
        "Extraktionsmuster nur im zitierten Heredoc",
        "durch",
        "cat <<'EOF' > doc.md\ngrep -oE '\"x\"' f.json | awk '{print}'\nEOF",
    ),
    # Prose ABOUT commands is not a command. This blocked the pull request that
    # introduced the hook, whose body explained the patterns it matches.
    (
        "Muster nur im PR-Body",
        "durch",
        """gh pr create --title "gate" --body "denies grep -oE '\\"x\\"' f.json here" """,
    ),
    (
        "Muster nur in der Commit-Nachricht",
        "durch",
        """git commit -m "document that grep -oE on a .json is denied" """,
    ),
    (
        "Muster nur in echo",
        "durch",
        """echo "grep -oE '\\"a\\"' f.json | awk '{print}'" """,
    ),
    # A command substitution runs, also where the word around it is data to
    # the other checks: echo's argument, a commit message (#110).
    (
        "Rewrite in $(…) in echo",
        "DENY",
        """echo "$(true; jq '.a = 1' config.json > tmp.json)\"""",
    ),
    ("Rewrite in Backticks in echo", "DENY", "echo `yq -i '.a = 1' c.yaml`"),
    (
        "Extraktion in $(…) in echo",
        "DENY",
        """echo "$(grep -oE '"x": "[^"]+"' f.json)\"""",
    ),
    (
        "Rewrite in $(…) in -m",
        "DENY",
        """git commit -m "$(jq '.a = 1' config.json > tmp.json)\"""",
    ),
    (
        "Rewrite in verschachteltem $(…) in echo",
        "DENY",
        """echo "$(echo "$(jq '.a = 1' a.json > b.json)")\"""",
    ),
    (
        "Rewrite in >(…) nach echo",
        "DENY",
        "echo x > >(jq '.a = 1' a.json > b.json)",
    ),
    ("$(…) in einfachen Anfuehrungszeichen", "durch", "echo '$(yq -i .a=1 c.yaml)'"),
    (
        "Rewrite in $(…) nach $'…\\'…'",
        "DENY",
        "echo $'it\\'s' \"$(yq -i .a=1 c.yaml)\"",
    ),
    ("$(…) in $'…'", "durch", "echo $'$(yq -i .a=1 c.yaml)'"),
    # The usual way to pass a PR body: the quoted heredoc inside $(…) is data.
    (
        "PR-Body ueber $(cat <<'EOF')",
        "durch",
        "gh pr create --body \"$(cat <<'EOF'\nIt's denied: jq '.a=1' a.json > a.json (really)\nEOF\n)\"",
    ),
    ("maskiertes \\$(…)", "durch", 'echo "\\$(yq -i .a=1 c.yaml)"'),
    (
        "$(…) im zitierten Heredoc",
        "durch",
        "cat <<'EOF'\n$(yq -i .a=1 c.yaml)\nEOF",
    ),
    (
        "<(…) in doppelten Anfuehrungszeichen",
        "durch",
        """echo "a <(jq '.a = 1' a.json > b.json)\"""",
    ),
    # The gh/glab field form: the '=' belongs to the field name, so it needs its
    # own branch in the pattern. Written as one alternative it never matched and
    # every review reply carrying an example was denied.
    (
        "Muster in gh api -f body=",
        "durch",
        """gh api repos/o/r/pulls/1/comments/2/replies -f body='fixed the grep -oE "x" f.json case'""",
    ),
    (
        "Muster in --body= mit Gleichheitszeichen",
        "durch",
        """gh pr comment 1 --body='inline grep -oE "a" f.json'""",
    ),
    (
        "Muster in glab mr note -m",
        "durch",
        """glab mr note 1 -m 'siehe grep -oE "a" f.json'""",
    ),
    # --body-file names a path, not prose: nothing to strip, nothing to flag.
    ("body-file bleibt unberuehrt", "durch", "gh pr create --body-file /tmp/b.md"),
    # A JSON API response carries no filename. The list endpoints are what fleet
    # work uses, and extraction from them was silent while the same extraction
    # against a file was denied.
    (
        "Extraktion aus git/trees",
        "DENY",
        """gh api repos/o/r/git/trees/main?recursive=1 | grep -oE '"path": "[^"]+"'""",
    ),
    (
        "Extraktion aus gh --json",
        "DENY",
        """gh pr list --json number,title | grep '"title"' | cut -d'"' -f4""",
    ),
    (
        "awk -F auf einen API-Koerper",
        "DENY",
        """glab api projects/1/pipelines | awk -F'"' '{print $4}'""",
    ),
    # A raw-file endpoint answers the file itself, not JSON. Observed 2026-10-23:
    # reading a pinned digest out of a Dockerfile was denied as JSON extraction.
    (
        "Dockerfile ueber GitLab files/…/raw",
        "durch",
        'export GITLAB_HOST=git.netresearch.de; P=orocommerce%2Foro-commerce-enterprise-reference; glab api "projects/$P/repository/files/Dockerfile-init-test/raw?ref=main" | grep -n \'ci-env\' ; d=$(glab api "projects/$P/repository/files/Dockerfile-init-test/raw?ref=main" | grep -o \'sha256:[0-9a-f]*\' | head -1); echo "pinned=$d"',
    ),
    # Constructed: the same for GitHub's contents API with the raw media type.
    (
        "gh contents mit raw-Accept",
        "durch",
        """gh api -H 'Accept: application/vnd.github.raw' repos/o/r/contents/Dockerfile | grep -o 'sha256:[0-9a-f]*'""",
    ),
    (
        "gh contents mit v3.raw-Accept",
        "durch",
        """gh api repos/o/r/contents/Dockerfile -H "Accept: application/vnd.github.v3.raw" | grep -o 'FROM .*'""",
    ),
    # Constructed: the exemption covers the raw file, not what it is called. A
    # raw .json is still JSON; a contents call without the raw media type
    # answers JSON; `raw+json` answers JSON outside the contents API; and a
    # raw fetch must not exempt a JSON call in the same statement.
    (
        "raw .json ueber GitLab bleibt DENY",
        "DENY",
        """glab api "projects/1/repository/files/composer.json/raw?ref=main" | grep -o '"name": "[^"]*"'""",
    ),
    (
        "gh contents ohne raw-Accept bleibt DENY",
        "DENY",
        """gh api repos/o/r/contents/Dockerfile | grep -o '"sha": "[^"]*"'""",
    ),
    (
        "gh raw+json-Accept bleibt DENY",
        "DENY",
        """gh api -H 'Accept: application/vnd.github.raw+json' repos/o/r/issues/1 | grep -o '"body": "[^"]*"'""",
    ),
    (
        "raw-Abruf neben JSON-Aufruf bleibt DENY",
        "DENY",
        """glab api projects/1/repository/files/D/raw | cat - <(glab api projects/1) | grep -o '"name": "[^"]*"'""",
    ),
    (
        "zwei API-Aufrufe in einer Stufe bleiben DENY",
        "DENY",
        """cat <(glab api projects/1/repository/files/D/raw) <(glab api projects/1) | grep -o '"name": "[^"]*"'""",
    ),
    (
        "raw-Abruf neben gh --json bleibt DENY",
        "DENY",
        """gh pr list --json title | cat - <(glab api projects/1/repository/files/D/raw) | grep -o '"title": "[^"]*"'""",
    ),
    (
        "Extraktion aus glab api projects/1",
        "DENY",
        """glab api projects/1 | grep -o '"name": "[^"]*"'""",
    ),
    # #83: a job log is plain text. Both commands were denied on 1.9.6.
    (
        "GitLab-Job-Trace mit grep | sed",
        "durch",
        """glab api projects/1/jobs/2/trace | grep -E "scenarios? \\(" | sed 's/\\x1b\\[[0-9;]*m//g'""",
    ),
    (
        "GitHub-Job-Logs mit grep | sed",
        "durch",
        """gh api repos/o/r/actions/jobs/1/logs | grep -E "FAIL" | sed 's/x/y/'""",
    ),
    (
        "Job-Trace mit Variable als ID",
        "durch",
        """glab api "projects/$P/jobs/$JOB/trace" | grep -oE 'took [0-9]+s'""",
    ),
    (
        "GitLab-Artefakt raw als Text",
        "durch",
        """glab api "projects/1/jobs/artifacts/main/raw/build.log?job=test" | grep -o 'FAIL.*'""",
    ),
    # Review of PR 97: a ref can span segments, and one file out of a job's
    # archive is raw too.
    (
        "GitLab-Artefakt raw mit mehrteiliger Ref",
        "durch",
        """glab api "projects/1/jobs/artifacts/refs/merge-requests/12/head/raw/build.log?job=t" | grep -o 'FAIL.*'""",
    ),
    (
        "GitLab-Artefakt per Job-ID",
        "durch",
        """glab api projects/1/jobs/2/artifacts/build.log | grep FAIL | head -1""",
    ),
    (
        "GitLab artifacts/tree bleibt DENY",
        "DENY",
        """glab api projects/1/jobs/2/artifacts/tree | grep -o '"name": "[^"]*"'""",
    ),
    (
        "GitLab artifacts/keep bleibt DENY",
        "DENY",
        """glab api -X POST projects/1/jobs/2/artifacts/keep | grep -o '"status": "[^"]*"'""",
    ),
    (
        "GitLab artifacts ohne Pfad bleibt DENY",
        "DENY",
        """glab api projects/1/jobs/2/artifacts | grep -o '"x": "[^"]*"'""",
    ),
    # Constructed: the job OBJECT answers JSON, a raw artifact with a structured
    # name is still that format, and a log call must not exempt a JSON call.
    (
        "GitHub-Job-Objekt bleibt DENY",
        "DENY",
        """gh api repos/o/r/actions/jobs/1 | grep '"name"' | awk -F'"' '{print $4}'""",
    ),
    (
        "GitLab-Job-Objekt bleibt DENY",
        "DENY",
        """glab api projects/1/jobs/2 | grep -o '"status": "[^"]*"'""",
    ),
    (
        "GitLab-Jobliste bleibt DENY",
        "DENY",
        """glab api projects/1/jobs | grep -o '"name": "[^"]*"'""",
    ),
    (
        "Trace-Suffix mit Wortfortsetzung bleibt DENY",
        "DENY",
        """glab api projects/1/jobs/2/traces | grep -o '"x": "[^"]*"'""",
    ),
    (
        "Artefakt raw .json bleibt DENY",
        "DENY",
        """glab api "projects/1/jobs/artifacts/main/raw/report.json?job=t" | grep -o '"a": "[^"]*"'""",
    ),
    (
        "Trace neben JSON-Aufruf bleibt DENY",
        "DENY",
        """cat <(glab api projects/1/jobs/2/trace) <(glab api projects/1/jobs/2) | grep -o '"name": "[^"]*"'""",
    ),
    (
        "JSON-Aufruf vor Trace bleibt DENY",
        "DENY",
        """cat <(glab api projects/1/jobs/2) <(glab api projects/1/jobs/2/trace) | grep -o '"name": "[^"]*"'""",
    ),
    # #83: a structured name that is only a script's argument says nothing about
    # what the script prints.
    (
        "php-Skript mit .json-Argument vor grep | awk",
        "durch",
        """php probe.php cases.json 2>&1 | grep -v "SomeException" | awk '{print $1}'""",
    ),
    (
        "python3-Skript mit Optionen vor grep -o",
        "durch",
        """FOO=1 python3 -u scripts/run.py --config ci.yaml | grep -o 'took [0-9]*'""",
    ),
    # Review of PR 97: runners with a `run` word, versioned names, quoted paths.
    (
        "uv run Skript mit .json-Argument",
        "durch",
        """uv run probe.py cases.json 2>&1 | grep -v SomeException | awk '{print $1}'""",
    ),
    (
        "deno run Skript mit .json-Argument",
        "durch",
        """deno run probe.ts cases.json | grep -v X | awk '{print $1}'""",
    ),
    (
        "python3.12 Skript mit .json-Argument",
        "durch",
        """python3.12 probe.py cases.json | grep -v X | awk '{print $1}'""",
    ),
    (
        "zitierter Skriptname",
        "durch",
        """php "probe.php" cases.json | grep -o 'took [0-9]*'""",
    ),
    # …but the script must be a script file, and its stdin is still read.
    (
        "Konsole ohne Endung mit .yaml bleibt DENY",
        "DENY",
        """php bin/console debug:config framework config/packages/framework.yaml | grep secret | awk '{print $2}'""",
    ),
    (
        ".json auf stdin des Skripts bleibt DENY",
        "DENY",
        """python3 script.py < data.json | grep -o '"name": "[^"]*"'""",
    ),
    (
        "uv run python -m json.tool bleibt DENY",
        "DENY",
        """uv run python -m json.tool a.json | grep -o '"v": "[^"]*"'""",
    ),
    # Constructed: every way of printing the file itself stays denied.
    (
        "python -m json.tool bleibt DENY",
        "DENY",
        """python3 -m json.tool a.json | grep -o '"v": "[^"]*"'""",
    ),
    (
        "python -c bleibt DENY",
        "DENY",
        """python3 -c "print(open('a.json').read())" | grep -o '"v": "[^"]*"'""",
    ),
    (
        "node -e bleibt DENY",
        "DENY",
        """node -e 'process.stdout.write(require("fs").readFileSync("a.json"))' | grep -o '"v": "[^"]*"'""",
    ),
    (
        "curl auf .json bleibt DENY",
        "DENY",
        """curl -s https://x/a.json | grep -o '"v":"[^"]*"'""",
    ),
    (
        "git show auf package.json bleibt DENY",
        "DENY",
        """git show HEAD:package.json | grep -o '"version": "[^"]*"'""",
    ),
    (
        "unzip -p auf package.json bleibt DENY",
        "DENY",
        """unzip -p a.zip package.json | grep -o '"version": "[^"]*"'""",
    ),
    # #83 asked to ignore --include globs as well. An included glob names the
    # files grep reads, so the extraction through it stays denied; an excluded
    # glob names files grep skips.
    (
        "grep -o ueber --include=composer.json bleibt DENY",
        "DENY",
        """grep -rhoE '"version": *"[^"]+"' --include=composer.json .""",
    ),
    (
        "--exclude=*.json zaehlt nicht als Eingabe",
        "durch",
        """grep -rhoE 'v[0-9.]+' --exclude=*.json --exclude-dir node_modules src""",
    ),
    # Review of PR 97: excluding ONE named file leaves the other .json files in.
    (
        "--exclude=package-lock.json bleibt DENY",
        "DENY",
        """grep -rhoE '"version": *"[^"]+"' --exclude-dir=node_modules --exclude=package-lock.json .""",
    ),
    # Second review of PR 97: a glob that excludes only SOME .json files, too.
    (
        "--exclude='*-lock.json' bleibt DENY",
        "DENY",
        """grep -rhoE '"version": *"[^"]+"' --exclude='*-lock.json' --exclude-dir=node_modules .""",
    ),
    (
        "--exclude=*.min.json bleibt DENY",
        "DENY",
        """grep -rhoE '"version": *"[^"]+"' --exclude=*.min.json .""",
    ),
    (
        "--exclude={*.json,*.yml} zaehlt nicht als Eingabe",
        "durch",
        """grep -rhoE 'v[0-9.]+' --exclude={*.json,*.yml} src""",
    ),
    (
        "zitierte Klammerliste bleibt DENY",
        "DENY",
        """grep -rhoE '"version": *"[^"]+"' --exclude='{*.json,*.yml}' .""",
    ),
    (
        "ruby3.2 Skript mit .yml-Argument",
        "durch",
        """ruby3.2 check.rb data.yml | grep -v X | cut -d' ' -f1""",
    ),
    (
        "php8.3 Skript mit .json-Argument",
        "durch",
        """php8.3 probe.php cases.json 2>&1 | grep -v SomeException | awk '{print $1}'""",
    ),
    # Observed 2026-10-23 next to the Dockerfile case: TSV field extraction.
    (
        "awk -F Tab aus .tsv",
        "DENY",
        """awk -F'\\t' '$3=="exists"{print $1}' state.tsv""",
    ),
    # …but only until a parser has consumed the response. After --jq the stream
    # is text, and grepping text is what one does with it.
    (
        "nach --jq ist es Text",
        "durch",
        """gh api repos/o/r/pulls --jq '.[].title' | grep -oE '^[A-Z]+'""",
    ),
    (
        "nach -q ist es Text",
        "durch",
        """gh api repos/o/r/pulls -q '.[].title' | grep -oE '^[A-Z]+'""",
    ),
    (
        "jq nachgeschaltet",
        "durch",
        """gh api repos/o/r/pulls | jq -r '.[].title'""",
    ),
    # The same holds for a file that jq reads in its own stage: grep sees jq's
    # output. Observed 2026-11-29 in a retro over a session transcript.
    (
        "jq liest .jsonl, grep -o liest jq",
        "durch",
        """jq -r '.message.content' s.jsonl | tr '\\n' ' ' | grep -o -E 'pr-merge[^;]{0,40}'""",
    ),
    (
        "jq-Filter mit | liest .json, grep -o liest jq",
        "durch",
        """jq -r '.items[] | .name' a.json | grep -oE '^[a-z]+'""",
    ),
    (
        "yq liest .yaml, awk liest yq",
        "durch",
        """yq '.jobs' ci.yaml | awk -F: '{print $1}'""",
    ),
    # …but only a query reads the structure. The identity filter reformats the
    # file, a converter emits another structured format, and a file that any
    # other stage reads is still grepped as structure.
    ("jq . reformatiert nur", "DENY", """jq . a.json | grep -oE '"name": "[^"]+"'"""),
    # yq and dasel without a filter print the whole document, also behind yq's
    # eval subcommand or an output-format option (found in review of #133).
    ("yq ohne Filter", "DENY", """yq ci.yaml | grep -oE 'image: [^ ]+'"""),
    ("yq e . reformatiert nur", "DENY", """yq e . ci.yaml | grep -oE 'image: [^ ]+'"""),
    ("yq -P ohne Filter", "DENY", """yq -P ci.yaml | grep -oE 'image: [^ ]+'"""),
    (
        "yq -o json ohne Filter",
        "DENY",
        """yq -o json ci.yaml | grep -oE '"image": "[^"]+"'""",
    ),
    ("dasel ohne Selektor", "DENY", """dasel -f a.json | grep -oE '"v": "[^"]+"'"""),
    ("jq --arg vor ., identisch", "DENY", """jq --arg k v . a.json | grep -o x"""),
    (
        "yq eval mit Filter",
        "durch",
        """yq eval '.jobs' ci.yaml | awk -F: '{print $1}'""",
    ),
    ("yq -o json mit Filter", "durch", """yq -o json '.jobs' ci.yaml | grep -o x"""),
    ("dasel mit Selektor", "durch", """dasel -f a.json '.name' | grep -o x"""),
    ("jq --arg mit Filter", "durch", """jq --arg k v '.[$k]' a.json | grep -o x"""),
    # An unquoted first word is not taken as a filter (third review of #133):
    # it may be a file, a glob or an expansion. These stay denied, as on main.
    ("jq -f Programmdatei", "DENY", """jq -f prog.jq a.json | grep -o x"""),
    (
        "jq-Filter ohne Anfuehrungszeichen",
        "DENY",
        """jq -r .name package.json | grep -o x""",
    ),
    (
        "quotierter Identitaetsfilter",
        "DENY",
        """jq -c '.' a.json | grep -oE '"id":[0-9]+'""",
    ),
    # A single-quoted word can be the file itself; yq then prints it whole
    # (fourth review of #133). A filter naming a structured file stays denied.
    (
        "yq mit quotiertem Pfad",
        "DENY",
        """yq '.github/workflows/ci.yml' | grep -o 'uses: [^ ]*'""",
    ),
    (
        "yq -o json mit quotiertem Pfad",
        "DENY",
        """yq -o json '.github/workflows/ci.yml' | grep -o '"uses": "[^"]*"'""",
    ),
    ("yq e mit quotiertem Pfad", "DENY", """yq e 'ci.yaml' | grep -o 'image: .*'"""),
    ("leerer jq-Filter", "DENY", """jq -r '' a.json | grep -o x"""),
    # jq -R and --rawfile read the file as text: the filter greps its lines
    # (fifth review of #133).
    (
        "jq -R liest .toml als Text",
        "DENY",
        """jq -R -r 'select(test("version"))' Cargo.toml | grep -o '[0-9.]*'""",
    ),
    (
        "jq -Rr liest .yml als Text",
        "DENY",
        """jq -Rr 'select(contains("image:"))' .gitlab-ci.yml | grep -o 'image: .*'""",
    ),
    (
        "jq --raw-input",
        "DENY",
        """jq --raw-input -r 'select(test("v"))' Cargo.toml | grep -o '[0-9.]*'""",
    ),
    (
        "jq --rawfile",
        "DENY",
        """jq -n -r --rawfile c ci.yml '$c' | grep -o 'image: .*'""",
    ),
    (
        "jq -r ohne R bleibt Abfrage",
        "durch",
        """jq -rc '.items[]' a.json | grep -o x""",
    ),
    # A command substitution in the jq stage can hand it the file's text
    # (sixth review of #133); such a stage stays structured.
    (
        "jq --arg mit $(cat …)",
        "DENY",
        """jq -rn --arg c "$(cat package.json)" '$c' | grep -o '"version": "[^"]*"'""",
    ),
    (
        "jq --arg mit Backticks",
        "DENY",
        """jq -rn --arg c "`cat package.json`" '$c' | grep -o '"version": "[^"]*"'""",
    ),
    (
        "Umgebungsvariable aus $(cat …)",
        "DENY",
        """C="$(cat package.json)" jq -rn 'env.C' | grep -o '"version": "[^"]*"'""",
    ),
    (
        "jq --args mit $(cat …)",
        "DENY",
        """jq -rn '$ARGS.positional[]' --args "$(cat a.json)" | grep -o x""",
    ),
    (
        "yq ueber Glob",
        "DENY",
        """yq -o json .github/workflows/*.yml | grep -o '"uses": "[^"]*"'""",
    ),
    (
        "yq ueber $HOME-Pfad",
        "DENY",
        """yq -o json "$HOME/.config/app.yaml" | grep -o '"token": "[^"]*"'""",
    ),
    (
        "dasel select ohne Selektor",
        "DENY",
        """dasel select -f package.json | grep -o '"version": "[^"]*"'""",
    ),
    # Apostrophes in two inline comments must not join the jq line and the
    # grep line into one statement (seventh review of #133).
    (
        "Apostrophe in Kommentaren",
        "DENY",
        "jq -r '.version' package.json  # what's set\ngrep -oE 'version[^,]+' composer.json  # composer's version",
    ),
    # A redirection is not the filter; the file on stdin has none (second
    # review of #133). A filter may mention a structured name, and its `;`
    # stays inside the quotes.
    (
        "jq < Datei ohne Filter",
        "DENY",
        """jq < package.json | grep -oE '"version": "[^"]+"'""",
    ),
    (
        "yq -P < Datei ohne Filter",
        "DENY",
        """yq -P < ci.yaml | grep -oE 'image: [^ ]+'""",
    ),
    ("jq 2>/dev/null < Datei", "DENY", """jq 2>/dev/null < a.json | grep -o x"""),
    ("jq 2> Datei vor .", "DENY", """jq 2> err.txt . a.json | grep -o x"""),
    ("jq Filter < Datei", "durch", """jq -r '.a' < a.json | grep -o x"""),
    (
        "Filter nennt .yaml",
        "DENY",
        """jq -r 'select(.name|endswith(".yaml"))|.path' idx.json | grep -o x""",
    ),
    # A `;` inside the filter still splits the statement, as on main, so this
    # stays denied (a quote-aware split let comments with apostrophes merge
    # two lines; seventh review of #133).
    (
        "Filter mit ; bleibt gesperrt",
        "DENY",
        """jq -r '.a | sub("x";"y")' a.json | grep -oE '^[a-z]+'""",
    ),
    (
        "mlr wandelt nur um",
        "DENY",
        """mlr --icsv --ojson cat a.csv | grep -oE '"id": [0-9]+'""",
    ),
    ("cat vor jq bleibt gesperrt", "DENY", """cat a.json | jq -r '.a' | grep -o x"""),
    (
        "grep vor jq bleibt gesperrt",
        "DENY",
        """grep -oE '"v": "[^"]+"' a.json | jq -R .""",
    ),
    (
        "zweite Datei ohne Parser bleibt gesperrt",
        "DENY",
        """jq -r '.a' a.json | grep -o -f - b.json""",
    ),
    # The short form must not exempt a plain `grep -q` on a file — that is the
    # case this hook exists for, and a bare `-q` appears in it.
    (
        "grep -q auf .json bleibt unberuehrt",
        "durch",
        "grep -q 'name' pkg.json",
    ),
    (
        "grep -oE auf .json neben einem gh-Aufruf bleibt DENY",
        "DENY",
        """gh pr view 1 -q .title && grep -oE '"a": "[^"]+"' f.json""",
    ),
    # grep's pattern is not a file it reads: a structured name in the pattern
    # says nothing about the input. The operands still count.
    (
        "Muster 'hooks.json' in grep -oE auf .md",
        "durch",
        "grep -oE 'hooks.json' notes.md",
    ),
    ("--regexp=x.json auf .md", "durch", "grep --regexp=x.json -o notes.md"),
    ("-f pats.json liefert nur Muster", "durch", "grep -f pats.json -o notes.md"),
    ("grep -o auf package.json bleibt DENY", "DENY", "grep -o version package.json"),
    ("grep -oe: e nimmt das Muster", "DENY", "grep -oe version package.json"),
    ("grep -f: alle Operanden sind Dateien", "DENY", "grep -f pats.txt -o data.json"),
    ("-A 3: das Muster folgt danach", "durch", "grep -A 3 -o 'hooks.json' notes.md"),
    ("stdin-Datei ist kein Muster", "DENY", "grep <package.json -o version"),
    (
        "offenes Anfuehrungszeichen: alles zaehlt",
        "DENY",
        "grep -o 'x.json notes.md",
    ),
    # `-F 'x'` is a message file for git and gh, but grep's fixed-strings flag.
    ("grep -F 'v': pkg.json bleibt Muster", "DENY", "grep -F 'v' -o pkg.json notes.md"),
    ("--regex= ist --regexp=", "DENY", "grep --regex=v -o pkg.json notes.md"),
    # A | inside the quoted pattern does not end the stage.
    ("Alternation 'a.json|b' auf .md", "durch", "grep -oE 'a.json|b' notes.md"),
    ("Alternation auf package.json bleibt DENY", "DENY", "grep -oE 'a|b' package.json"),
    (
        "offenes Anfuehrungszeichen am Ende: alles zaehlt",
        "DENY",
        "grep -o x.json notes.md '",
    ),
    # A redirection glued to the pattern word ends the pattern there.
    (
        "version<package.json bleibt DENY",
        "DENY",
        "grep -o version<package.json /dev/stdin",
    ),
    ("'a<b' in Anfuehrungszeichen ist Muster", "durch", "grep -o 'x.json<b' notes.md"),
    # An attached pattern is blanked, the flags in front of it are not.
    ("-oex.json: -o bleibt, Datei zaehlt", "DENY", "grep -oex.json package.json"),
    (
        "--regexp=x.json -o auf package.json",
        "DENY",
        "grep -o --regexp=x.json package.json",
    ),
    ("-oex.json auf .md", "durch", "grep -oex.json notes.md"),
    # A grep reading stdin searches its input FOR the pattern too; the input
    # comes from another stage or a redirection, which count as they stand
    # (#134, reversing the stdin rule of #104).
    (
        "stdin-grep: Muster nennt .json",
        "durch",
        r"""jq -r '.tree[].path' tree.json | grep -oE '[^/]+\.json$'""",
    ),
    ("Operand - ist stdin, Muster zaehlt nicht", "durch", "grep -o 'x.json' - <in.txt"),
    ("grep ohne Operand: Muster zaehlt nicht", "durch", "ls -1 | grep -o 'a.json'"),
    ("stdin aus .json-Datei bleibt DENY", "DENY", "grep -o 'x' - <a.json"),
    ("cat .json | grep bleibt DENY", "DENY", "cat a.json | grep -o 'b.json'"),
    (
        "Here-String aus .json bleibt DENY",
        "DENY",
        'grep -o version <<< "$(cat package.json)"',
    ),
    ("- neben notes.md: Muster zaehlt nicht", "durch", "grep -o 'x.json' - notes.md"),
    # Nothing structured in sight.
    ("grep auf Textdatei", "durch", "grep -oE 'ERROR' app.log | head -3"),
    ("jq ist korrekt", "durch", "jq -r '.name' pkg.json"),
    # The real thing still gets caught when it sits next to prose.
    (
        "echte Extraktion neben Prosa bleibt DENY",
        "DENY",
        """git commit -m "note" && grep -oE '"a": "[^"]+"' f.json""",
    ),
    # A redirection on a compound command, or a descriptor opened with exec,
    # feeds the commands inside it (#137). STATEMENT_SPLIT cuts the group at
    # its `;`, so the grep and the file sat in different statements. The
    # first two are the commands from the issue, copied as reported.
    (
        "{ grep -oE …; } < package.json",
        "DENY",
        """{ grep -oE '"version": "[^"]+"'; } < package.json""",
    ),
    (
        "exec 3<package.json; grep -oE … <&3",
        "DENY",
        """exec 3<package.json; grep -oE '"version": "[^"]+"' <&3""",
    ),
    (
        "( grep -oE …; ) < package.json",
        "DENY",
        """( grep -oE '"version": "[^"]+"'; ) < package.json""",
    ),
    (
        "while read; do grep -oE <<< …; done < f.json",
        "DENY",
        """while read -r l; do grep -oE '"v": "[^"]+"' <<< "$l"; done < f.json""",
    ),
    ("if …; fi < a.yaml", "DENY", "if true; then grep -oE x; fi < a.yaml"),
    ("( grep -oE x; cd d ) < a.json", "DENY", "( grep -oE x; cd d ) < a.json"),
    ("until …; done < a.json", "DENY", "until false; do grep -oE x; done < a.json"),
    ("for …; done < a.csv", "DENY", "for i in 1; do grep -oE x; done < a.csv"),
    ("select …; done < a.json", "DENY", "select i in 1; do grep -oE x; done < a.json"),
    (
        "case …; esac < a.toml",
        "DENY",
        "case $x in a) grep -oE x;; esac < a.toml",
    ),
    (
        "mehrzeilige Gruppe, } < f.json",
        "DENY",
        '{\n  grep -oE \'"v": "[^"]+"\'\n} < f.json',
    ),
    ('exec {fd}<a.json; <&"$fd"', "DENY", 'exec {fd}<a.json; grep -o x <&"$fd"'),
    ("exec 3<a.json; { grep -o x; } <&3", "DENY", "exec 3<a.json; { grep -o x; } <&3"),
    ("exec < a.json; grep -o x", "DENY", "exec < a.json; grep -o x"),
    ("exec 3<a.json; v=$(grep -o x <&3)", "DENY", "exec 3<a.json; v=$(grep -o x <&3)"),
    # Controls: a plain file, a count, a redirection on its own line, and
    # statements outside the group or not reading the descriptor.
    ("{ grep -oE x; } < notes.txt", "durch", "{ grep -oE x; } < notes.txt"),
    ("exec 3<notes.txt; grep -o x <&3", "durch", "exec 3<notes.txt; grep -o x <&3"),
    ("( grep -oE x; ) < notes.txt", "durch", "( grep -oE x; ) < notes.txt"),
    ("{ grep -c x; } < a.json", "durch", "{ grep -c x; } < a.json"),
    (
        "} und < f.json auf getrennten Zeilen",
        "durch",
        '{\n  grep -oE \'"v": "[^"]+"\'\n}\n< f.json',
    ),
    (
        "grep auf .txt vor der Gruppe",
        "durch",
        "grep -o x notes.txt; { cat; } < a.json",
    ),
    (
        "exec 3<package.json, grep ohne <&3",
        "durch",
        "exec 3<package.json; grep -o x notes.txt",
    ),
    (
        "} < a.json in Anfuehrungszeichen",
        "durch",
        "echo 'x; } < a.json'; grep -o x notes.txt",
    ),
    # The while-read idiom: inside a group that reads a structured file, an
    # echo/printf statement that pipes into a text tool extracts from the
    # file's lines, so the echo exemption does not apply to it (review of #139).
    (
        "while read; echo | grep -oE; done < package.json",
        "DENY",
        'while IFS= read -r l\ndo\n  echo "$l" | grep -oE \'"version": *"[^"]*"\'\ndone < package.json',
    ),
    (
        "{ read; echo | grep -oE; } < package.json",
        "DENY",
        """{ read -r l; echo "$l" | grep -oE '"version": *"[^"]*"'; } < package.json""",
    ),
    (
        "{ read; printf | grep -oE } < data.csv",
        "DENY",
        "{\n  read -r header\n  printf '%s\\n' \"$header\" | grep -oE '^[^,]+'\n} < data.csv",
    ),
    (
        "while read; echo | sed -n s/\\1/p; done < package.json",
        "DENY",
        'while IFS= read -r l\ndo\n  echo "$l" | sed -n \'s/.*"version": *"\\([^"]*\\)".*/\\1/p\'\ndone < package.json',
    ),
    ('{ echo "a | b"; } < a.json', "durch", '{ echo "a | b"; } < a.json'),
    # A stray `(` entry must not keep the group from closing (review of #139):
    # _blank_grep_patterns() blanks a pattern glued to the `)` of a `$(…)`
    # together with that `)`, and the paren count is quote-blind. A closer
    # drops the strays above its own opener.
    (
        "while …; n=$(… | grep -c x); …; done < package.json",
        "DENY",
        """while read -r l; do n=$(echo "$l" | grep -c x); echo "$l" | grep -oE '"name": "[^"]*"'; done < package.json""",
    ),
    (
        "{ n=$(git status | grep -c x); grep -oE …; } < package.json",
        "DENY",
        """{ n=$(git status | grep -c x); grep -oE '"version": "[^"]*"'; } < package.json""",
    ),
    # A `)` inside a `case` ends a pattern, not the subshell (third review
    # of #139).
    (
        "case in Subshell mit < .json",
        "DENY",
        """( case x in x) grep -oE '"version": "[^"]+"';; esac ) < package.json""",
    ),
    (
        "while/case in Subshell mit < .json",
        "DENY",
        """( while read -r l; do case $l in *version*) echo "$l" | grep -oE '"version": "[^"]+"';; esac; done ) < package.json""",
    ),
    # A group or loop that opens after a case pattern on the same line
    # (known limit of #139, closed here).
    (
        "Gruppe hinter case-Muster",
        "DENY",
        """case $1 in v) { grep -oE x; } < a.json;; esac""",
    ),
    (
        "Gruppe hinter (v)-Muster",
        "DENY",
        """case $x in (v) { grep -oE x; } < a.json;; esac""",
    ),
    (
        "while hinter case-Muster",
        "DENY",
        """case $1 in v) while read l; do echo "$l" | grep -o x; done < a.json;; esac""",
    ),
    (
        "Subshell hinter case-Muster",
        "DENY",
        """case x in *) ( grep -oE y; true ) < a.json ;; esac""",
    ),
    # A `(pattern)` that starts a statement (an arm after `;;`, or every arm
    # of a multi-line case) is a pattern, not a subshell (review of #140).
    (
        "(b)-Zweig nach ;;",
        "DENY",
        """case $1 in (a) true;; (b) { grep -oE x; } < a.json;; esac""",
    ),
    (
        "(b)-Zweig ueber mehrere Zeilen",
        "DENY",
        'case $1 in\n  (a) true;;\n  (b) while read l; do echo "$l" | grep -o x; done < a.json;;\nesac',
    ),
    (
        "(v)-Zweig auf eigener Zeile",
        "DENY",
        "case $1 in\n (v) { grep -oE x; } < a.json;;\nesac",
    ),
    # Only a literal `;;`/`;&` ends an arm: a blank line, a `;` at a line end
    # or `&&`/`||` before a newline do not, and a `(` after a background `&`
    # is a subshell (second review of #140).
    (
        "Leerzeile im Zweig: Subshell bleibt Gruppe",
        "DENY",
        "case $1 in\n  a)\n\n    ( grep -oE x; true ) < a.json\n    ;;\nesac",
    ),
    (
        "; am Zeilenende im Zweig: Subshell bleibt Gruppe",
        "DENY",
        "case $1 in\n  a) true;\n    ( grep -oE x; true ) < a.json\n    ;;\nesac",
    ),
    (
        "&& vor Zeilenumbruch: Subshell bleibt Gruppe",
        "DENY",
        "case $1 in a) true &&\n ( grep -oE x; true ) < a.json;; esac",
    ),
    (
        "Subshell nach & im Zweig",
        "DENY",
        """case $1 in a) sleep 1 & ( grep -oE x; true ) < a.json;; esac""",
    ),
    (
        "(c)-Zweig nach ;&",
        "DENY",
        """case $1 in (a) true;& (c) { grep -oE x; } < a.json;; esac""",
    ),
    # A pattern spelled like a keyword ends the pattern too (CodeRabbit on
    # #140).
    (
        "Subshell nach do)-Muster",
        "DENY",
        """case do in a) true;; do) ( grep -oE y; true ) < a.json;; esac""",
    ),
    (
        "Gruppe nach done)-Muster",
        "DENY",
        """case $1 in done) { grep -oE x; } < a.json;; esac""",
    ),
    # After a background `&` the next word is at a command position (#141).
    ("Gruppe nach &", "DENY", """true & { grep -oE x; } < a.json"""),
    (
        "while nach &",
        "DENY",
        """sleep 1 & while read -r l; do echo "$l" | grep -oE x; done < a.json""",
    ),
    ("Gruppe nach & auf .txt", "durch", """true & { grep -oE x; } < notes.txt"""),
    # The `&` also ends the closer's reach: the redirection belongs to cat.
    (
        "Umleitung hinter & gehoert zu cat",
        "durch",
        """{ grep -oE x; } & cat < a.json""",
    ),
    # A quoted or escaped `&` is no break; an echo followed by `&` runs a
    # second command (review of #142).
    (
        "& in Anfuehrungszeichen im Ziel",
        "DENY",
        """{ grep -oE x; } 2>"err&.log" < a.json""",
    ),
    ("maskiertes & im Ziel", "DENY", """{ grep -oE x; } 2>err\\&.log < a.json"""),
    ("echo & Gruppe", "DENY", """echo hi & { grep -oE x; } < a.json"""),
    # `2>&1`, `&>` and `|&` are no background `&`.
    ("2>&1 vor < .json bleibt DENY", "DENY", """{ grep -oE x; } 2>&1 < a.json"""),
    ("&> vor < .json bleibt DENY", "DENY", """{ grep -oE x; } &> log.txt < a.json"""),
    (
        "|& nach < .json bleibt DENY",
        "DENY",
        """{ grep -oE x; } < a.json |& tee log.txt""",
    ),
    (
        "Subshell im Zweig bleibt Gruppe",
        "DENY",
        """case $1 in a) true; ( grep -oE x; true ) < a.json;; esac""",
    ),
    (
        "Gruppe hinter case-Muster auf .txt",
        "durch",
        """case $1 in v) { grep -oE x; } < notes.txt;; esac""",
    ),
    (
        "case mit $(…) im Wort bleibt erlaubt",
        "durch",
        """case $(uname) in Linux) grep -oE x notes.txt;; esac""",
    ),
    (
        "case mit .json-Zweig bleibt erlaubt",
        "durch",
        """case "$f" in *.json) ( jq . ) < "$f";; *) grep -oE 'v' "$f";; esac""",
    ),
    (
        "{ v=$(head -20 | grep -oE …); echo; } < package.json",
        "DENY",
        """{ v=$(head -20 | grep -oE '"version": "[^"]*"'); echo "$v"; } < package.json""",
    ),
    (
        '{ x=$(echo "("); grep -oE …; } < package.json',
        "DENY",
        """{ x=$(echo "("); grep -oE '"version": "[^"]*"'; } < package.json""",
    ),
    (
        "{ n=$(… | grep -c x); grep -oE x; } < notes.txt",
        "durch",
        "{ n=$(git status | grep -c x); grep -oE x; } < notes.txt",
    ),
    # CodeRabbit on #139: exec after a group opener, a reopened descriptor,
    # a group opened after a pipe, and a substitution inside a group, which
    # inherits the group's stdin.
    ("{ exec 3<a.json; grep -o x <&3; }", "DENY", "{ exec 3<a.json; grep -o x <&3; }"),
    (
        "exec 3 erst .json, dann .txt",
        "durch",
        "exec 3<a.json; exec 3<notes.txt; grep -o x <&3",
    ),
    (
        "exec 3 .json, exec 4 .txt, liest 3",
        "DENY",
        "exec 3<a.json; exec 4<notes.txt; grep -o x <&3",
    ),
    ("true | { grep -o x; } <a.json", "DENY", "true | { grep -o x; } <a.json"),
    ("true | { grep -o x; } <notes.txt", "durch", "true | { grep -o x; } <notes.txt"),
    (
        '{ :; echo "$(grep -o x)"; } <a.json',
        "DENY",
        '{ :; echo "$(grep -o x)"; } <a.json',
    ),
    ('{ :; echo "grep -o x"; } <a.json', "durch", '{ :; echo "grep -o x"; } <a.json'),
]

# (name, expected advisory?, command)
ADVISORY_CASES = [
    ("cat auf .json warnt", True, "cat package.json"),
    ("grep -c auf .yaml warnt", True, "grep -c TODO ci.yaml"),
    (
        "python -c auf .json warnt",
        True,
        "python3 -c \"import json;print(json.load(open('a.json')))\"",
    ),
    # A substitution body is a command of its own (#110).
    ("cat in $(…) warnt", True, 'x="$(cat a.json)"'),
    ("Textdatei warnt nicht", False, "cat README.md"),
    ("jq warnt nicht", False, "jq . pkg.json"),
    # #83: the script's output is grepped, not cases.json.
    (
        "Skript-Argument .json warnt nicht",
        False,
        'php probe.php cases.json 2>&1 | grep -v "SomeException"',
    ),
    ("--exclude=*.yml warnt nicht", False, 'grep -rn "X" --exclude=*.yml src'),
    # #83 also listed this one. grep does read the .yml files, so it still warns.
    (
        "--include=*.yml warnt weiter",
        True,
        'grep -rn "SomeClass" --include=*.php --include=*.yml src',
    ),
    ("Kontrolle ohne Glob", False, 'grep -rn "SomeClass" src'),
    # A structured name as grep's pattern: the files read are .py and .md.
    (
        "-e 'hooks.json' auf .py warnt nicht",
        False,
        "grep -n -e 'hooks.json' -e 'CLAUDE_PLUGIN_ROOT' a/scripts/test_x.py b/tests/validate_rst_hook.py",
    ),
    ("Muster 'hooks.json' auf .md warnt nicht", False, "grep -c 'hooks.json' notes.md"),
    (
        "Muster 'x.json' mit --include=*.py warnt nicht",
        False,
        "grep -rn 'x.json' --include=*.py src",
    ),
    (
        "Alternation mit \\| auf .py warnt nicht",
        False,
        "grep -n 'hooks.json\\|CLAUDE_PLUGIN_ROOT' a.py b.py",
    ),
    ("grep -F -n auf ci.yaml warnt weiter", True, "grep -F 'TODO' -n ci.yaml notes.md"),
    ("grep -n auf package.json warnt weiter", True, "grep -n version package.json"),
    ("grep -e auf package.json warnt weiter", True, "grep -e version package.json"),
]


def run(cmd: str, session_id: str | None = None) -> tuple[str, bool, str]:
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    if session_id is not None:
        payload["session_id"] = session_id
    p = subprocess.run(
        [sys.executable, HOOK],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    verdict = "DENY" if '"deny"' in p.stdout else "durch"
    return verdict, "systemMessage" in p.stdout, p.stdout


def run_raw(payload_text: str) -> tuple[int, str]:
    """Run the hook on a literal stdin text; return exit code and stdout."""
    p = subprocess.run(
        [sys.executable, HOOK],
        input=payload_text,
        capture_output=True,
        text=True,
        check=False,
    )
    return p.returncode, p.stdout


HOOK_TIMEOUT = 3  # seconds, hooks/hooks.json
# (name, expected verdict, command): long backslash runs inside and after a
# quoted option value. The hook must answer within its timeout, and the answer
# must still be the right one.
TIMED_CASES: list[tuple[str, str, str]] = [
    (
        "Extraktion, dann offener --body mit 5000 Backslashes",
        "DENY",
        'grep -oE \'"a": "[^"]+"\' f.json; gh pr create --body "' + "\\" * 5000,
    ),
    (
        "-m '… ohne schliessendes Anfuehrungszeichen",
        "durch",
        "git commit -m '" + "\\" * 5000,
    ),
    (
        "-f body='… ohne schliessendes Anfuehrungszeichen",
        "durch",
        "gh api repos/o/r/issues -f body='" + "\\" * 5000,
    ),
]

# Repeated words in one long command. Each pattern that put `[^|;&]*` between
# two words, and the quoted-heredoc pattern, rescanned the rest of the command
# from every occurrence of its first word: 11 KB of `sed -n` after a .json
# name took 8-11 s. At 100 KB that is minutes, so these cases fail by TIMEOUT
# if any of those scans turns quadratic again.
LONG = 100_000


def repeated(word: str, size: int = LONG) -> str:
    return (word * (size // len(word) + 1))[:size]


TIMED_CASES += [
    ("100 KB sed -n nach .json", "durch", "cat a.json " + repeated("sed -n ")),
    ("100 KB awk -F nach .json", "durch", "cat a.json " + repeated("awk -F ")),
    ("100 KB grep -a nach .json", "durch", "cat a.json " + repeated("grep -a ")),
    # The -n (locate) and -c/-q/-l (count/test) exemptions are judged only for
    # a statement that extracts, so these end in `| cut`, and they name a
    # pattern (`x`) so that a.json is a file grep reads, not its pattern.
    (
        "100 KB -nnn…5 vor | cut",
        "DENY",
        "grep -" + repeated("n") + "5 x a.json | cut -f1",
    ),
    (
        "100 KB -ccc…5 vor | cut",
        "DENY",
        "grep -" + repeated("c") + "5 x a.json | cut -f1",
    ),
    (
        "100 KB Optionsbuchstaben ohne Wortgrenze",
        "durch",
        "cat a.json grep -" + repeated("o") + "1",
    ),
    ("100 KB gh x", "durch", repeated("gh x ")),
    ("100 KB gh api", "durch", repeated("gh api ")),
    ("100 KB gh api x", "durch", repeated("gh api x ")),
    (
        "100 KB glab api files/ ohne raw vor grep -o",
        "DENY",
        "glab api /repository/files/x " * (LONG // 29) + "| grep -o y",
    ),
    (
        "100 KB glab api files/…/raw vor grep -o",
        "durch",
        # Whole calls: repeated() cuts the last one mid-word, which is no
        # longer a raw fetch.
        "glab api /repository/files/x/raw " * (LONG // 33) + "| grep -o y",
    ),
    (
        "100 KB glab api jobs/…/trace vor grep -o",
        "durch",
        "glab api /jobs/1/trace " * (LONG // 23) + "| grep -o y",
    ),
    (
        "100 KB /jobs/ ohne Schraegstrich vor grep -o",
        "DENY",
        "glab api /jobs/" + repeated("x") + " | grep -o y",
    ),
    (
        "100 KB Skriptlaeufe mit .json",
        "durch",
        repeated("php a.php b.json | ") + "grep -o y",
    ),
    (
        "100 KB --exclude vor .json",
        "DENY",
        "grep -o y " + "--exclude=a " * (LONG // 12) + " b.json",
    ),
    (
        "100 KB --exclude= ohne Leerzeichen vor .json",
        "DENY",
        "grep -o y " + repeated("--exclude=") + " b.json",
    ),
    (
        "100 KB -e vor .json",
        "DENY",
        "grep -o " + repeated("-e x.json ") + " b.json",
    ),
    (
        "100 KB offene Anfuehrungszeichen vor .json",
        "DENY",
        "grep -o " + repeated('"\\') + " b.json",
    ),
    (
        "100 KB Anfuehrungszeichen mit | vor .json",
        "DENY",
        "grep -o " + repeated("'|\"|") + " b.json",
    ),
    (
        "100 KB < im Skriptlauf",
        "durch",
        "php a.php " + repeated("< ") + "| grep -o y",
    ),
    (
        "100 KB jobs/artifacts/ ohne /raw/",
        "DENY",
        "glab api " + repeated("/jobs/artifacts/") + " | grep -o y",
    ),
    ("100 KB yq", "durch", repeated("yq ")),
    ("100 KB $(", "durch", repeated("$(")),
    ("100 KB Backticks", "durch", repeated("`echo ")),
    (
        "100 KB verschiedene $(…)-Koerper",
        "durch",
        "".join(f"$(a{i} " for i in range(LONG // 9)),
    ),
    (
        "100 KB $(echo, dann Rewrite",
        "DENY",
        # Whole words: repeated() would cut the last `echo` into the command.
        "$(echo " * (LONG // 7) + "jq '.a = 1' a.json > b.json",
    ),
    ("100 KB jq >", "durch", repeated("jq > ")),
    ("100 KB offene Heredocs", "durch", repeated("cat <<'A' ")),
    (
        "100 KB Heredocs mit verschiedenen Begrenzern",
        "durch",
        "".join(f"cat <<'D{i}' " for i in range(LONG // 12)),
    ),
    (
        "2 x 100 KB sed -n s/ in vielen Stufen",
        "durch",
        "cat f.json " + repeated("|sed -n s/") + repeated("\\x"),
    ),
    (
        "100 KB grep in Optionsbuendeln vor | cut",
        "DENY",
        "grep " + repeated("-xgrep ") + " x a.json | cut -f1",
    ),
    # …and the verdict at the end of such a command is still the right one.
    (
        "100 KB sed -n, dann echte Extraktion",
        "DENY",
        "cat a.json " + repeated("sed -n ") + '\ngrep -oE \'"a": "[^"]+"\' f.json',
    ),
    (
        "100 KB jq >, dann yq -i",
        "DENY",
        repeated("jq > ") + "\nyq -i '.a = 1' c.yaml",
    ),
    # Compound commands and exec descriptors (#137): one pass over the
    # statements, however many groups there are and however deep they nest.
    (
        "100 KB { cat; } < a.json, dann Extraktion",
        "DENY",
        repeated("{ cat; } < a.json; ") + "\n{ grep -oE x; } < b.json",
    ),
    (
        "100 KB verschachtelte Gruppen mit < a.json",
        "durch",
        "{ " * (LONG // 20) + "cat" + "; } < a.json" * (LONG // 20),
    ),
    (
        "100 KB verschachtelte Subshells mit < a.json",
        "durch",
        "( " * (LONG // 20) + "cat" + " ) < a.json" * (LONG // 20),
    ),
    ("100 KB exec 3<a.json", "durch", repeated("exec 3<a.json; ")),
    # Many closers in one statement: each looks for its redirection only up
    # to the next `|`, through positions collected once per statement.
    (
        "100 KB verschachtelte Subshells mit < a.txt",
        "durch",
        "( " * (LONG // 20) + "cat" + " ) < a.txt" * (LONG // 20),
    ),
    ("100 KB (((cat)))", "durch", "(" * (LONG // 2) + "cat" + ")" * (LONG // 2)),
    (
        "100 KB Streueintraege vor } < a.json",
        "durch",
        "{ " + "(" * (LONG // 2) + "; } < a.json",
    ),
    # Every case-pattern `)` re-reads the arm's command position once.
    (
        "100 KB case-Muster in Folge",
        "durch",
        "case x in " + repeated("v) { ") + " grep -oE x notes.txt",
    ),
    (
        "100 KB } ohne { ueber Streueintraegen",
        "durch",
        "(" * (LONG // 4) + "; } < a.json" * (LONG // 16),
    ),
    ("100 KB exec printf mit Ziffern", "durch", "exec printf '%s' " + repeated("1")),
    ("100 KB | { in einer Anweisung", "durch", "true" + repeated(" | { ")),
    (
        "100 KB $(cat) in einer Gruppe < a.json",
        "durch",
        "{ :; " + repeated('echo "$(cat)"; ') + "} < a.json",
    ),
    (
        "100 KB { { cat; } } in einer Anweisung",
        "durch",
        "{ " * (LONG // 4) + "cat; " + "} " * (LONG // 4),
    ),
]


def run_timed(cmd: str) -> tuple[str, float]:
    """Verdict and wall time; TIMEOUT when the hook outlives its timeout."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})
    start = time.monotonic()
    try:
        p = subprocess.run(
            [sys.executable, HOOK],
            input=payload,
            capture_output=True,
            text=True,
            check=False,
            timeout=HOOK_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return "TIMEOUT", time.monotonic() - start
    verdict = "DENY" if '"deny"' in p.stdout else "durch"
    return verdict, time.monotonic() - start


def main() -> int:
    fails = 0
    sid = f"test-{uuid.uuid4()}"
    try:
        # The hook runs on every Bash call; past its timeout the call goes
        # through unchecked. One second leaves room for interpreter start.
        for name, want, cmd in TIMED_CASES:
            got, took = run_timed(cmd)
            ok = got == want and took < 1.0
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {name:44} erwartet={want:5} "
                f"erhalten={got} in {took:.2f}s"
            )

        for name, want, cmd in VERDICT_CASES:
            got, _, _ = run(cmd)
            ok = got == want
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {name:44} erwartet={want:5} erhalten={got}"
            )

        for name, want, cmd in ADVISORY_CASES:
            # Fresh session per case so the dedup does not hide a real firing.
            _, got, _ = run(cmd, f"{sid}-{uuid.uuid4()}")
            ok = got == want
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {name:44} erwartet={want!s:5} erhalten={got}"
            )

        # Dedup: same rule twice in one session warns once; a new session warns again.
        _, first, first_out = run("cat a.json", sid)
        second = run("cat b.json", sid)[1]
        third = run("cat c.json", f"{sid}-other")[1]
        for name, want, got in (
            ("erste Warnung feuert", True, first),
            ("zweite Warnung schweigt", False, second),
            ("neue Session warnt wieder", True, third),
        ):
            ok = got == want
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {name:44} erwartet={want!s:5} erhalten={got}"
            )

        # The first firing says that the rule now goes quiet (#41): silence
        # after it must not read as "the rule did not match".
        got = SUPPRESSION_NOTICE in first_out
        ok = got
        fails += 0 if ok else 1
        print(
            f"  {'OK  ' if ok else 'FEHL'} "
            f"{'erste Warnung nennt die Unterdrueckung':44} erwartet=True  erhalten={got}"
        )

        # A deny is never deduped — the command must be blocked every time.
        d1 = run("""grep -oE '"a": "[^"]+"' f.json""", sid)[0]
        d2 = run("""grep -oE '"a": "[^"]+"' f.json""", sid)[0]
        for i, got in ((1, d1), (2, d2)):
            ok = got == "DENY"
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {'Deny bleibt pro Aufruf, Lauf ' + str(i):44} "
                f"erwartet=DENY  erhalten={got}"
            )
        # A session id carrying path separators must not steer the state file
        # out of the temp directory (SonarCloud: path injection).
        evil_sid = "../../../../tmp/evil"
        run("cat a.json", evil_sid)
        escaped = os.path.exists("/tmp/evil") or os.path.exists(
            os.path.join(tempfile.gettempdir(), "..", "evil")
        )
        # The state file must be named after the digest and sit in the temp
        # directory itself; an unhashed id fails this even where the escaped
        # write itself went nowhere.
        digest = hashlib.sha256(evil_sid.encode("utf-8")).hexdigest()[:16]
        in_tmp = os.path.isfile(
            os.path.join(tempfile.gettempdir(), f"data-tools-hook-seen-{digest}.json")
        )
        escaped = escaped or not in_tmp
        ok = not escaped
        fails += 0 if ok else 1
        print(
            f"  {'OK  ' if ok else 'FEHL'} {'Pfad-Traversal in der Session-ID':44} "
            f"erwartet=False erhalten={escaped}"
        )

        # Fail open: payloads of an unexpected shape and a state file with
        # unexpected content end with exit 0 and no output, never a traceback.
        bad_sid = f"{sid}-badstate"
        bad_key = hashlib.sha256(bad_sid.encode("utf-8")).hexdigest()[:16]
        with open(
            os.path.join(tempfile.gettempdir(), f"data-tools-hook-seen-{bad_key}.json"),
            "w",
            encoding="utf-8",
        ) as fh:
            fh.write("[1]")
        bad_state = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "cat a.json"},
                "session_id": bad_sid,
            }
        )
        for name, text in (
            ("Payload ist eine Liste", "[]"),
            (
                "command ist keine Zeichenkette",
                '{"tool_name": "Bash", "tool_input": {"command": 5}}',
            ),
            ("Zustandsdatei mit Zahlen", bad_state),
        ):
            got = run_raw(text)
            ok = got == (0, "")
            fails += 0 if ok else 1
            print(
                f"  {'OK  ' if ok else 'FEHL'} {'exit 0 ohne Ausgabe: ' + name:44} "
                f"erwartet=(0, '') erhalten=({got[0]}, {len(got[1])} Zeichen)"
            )
    finally:
        for stale in os.listdir(tempfile.gettempdir()):
            if stale.startswith("data-tools-hook-seen-"):
                os.unlink(os.path.join(tempfile.gettempdir(), stale))

    print("  ---- Fehlschlaege:", fails)
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
