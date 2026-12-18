"""Combine coverage.py JSON and c8 LCOV using raw line and branch counts."""
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def changed_lines(diff):
    changed = defaultdict(set)
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            path = line[6:].rstrip("\t")
        elif match := re.match(r"^@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", line):
            start = int(match[1])
            changed[path].update(range(start, start + int(match[2] or 1)))
    return changed


def python_events(files):
    for path, data in files.items():
        for prefix, hit in (("executed", True), ("missing", False)):
            for line in data[prefix + "_lines"]:
                if line not in data["excluded_lines"]:
                    yield path, line, "Lines", hit
            for source, _ in data[prefix + "_branches"]:
                yield path, source, "Branches", hit


def js_events(lcov):
    for record in lcov.splitlines():
        kind, _, value = record.partition(":")
        if kind == "SF":
            path = value
        elif kind == "DA":
            line, hits, *_ = value.split(",")
            yield path, int(line), "Lines", int(hits) > 0
        elif kind == "BRDA":
            line, _, _, hits = value.split(",")
            yield path, int(line), "Branches", hits != "-" and int(hits) > 0


def report(changed, sources):
    counts = defaultdict(list)
    for language, events in sources.items():
        for path, line, metric, hit in events:
            counts[language, metric].append(hit)
            counts["Overall", metric].append(hit)
            if line in changed.get(path, ()):
                counts["PR changes", metric].append(hit)
        if not counts[language, "Lines"]:
            raise ValueError(f"Missing {language} coverage")

    rows = ["## Test coverage", "", "| Scope | Lines | Branches |", "| --- | ---: | ---: |"]
    passed = True
    for scope in ("PR changes", "Overall", *sources):
        cells = [scope]
        for metric in ("Lines", "Branches"):
            hits = counts[scope, metric]
            n, total = sum(hits), len(hits)
            cell = f"{n/total:.2%} ({n}/{total})" if total else "N/A"
            if scope == "PR changes" and total:
                ok = n * 100 >= total * 80
                passed &= ok
                cell = ("✅ " if ok else "❌ ") + cell
            cells.append(cell)
        rows.append("| " + " | ".join(cells) + " |")
    rows.extend(["", "PR changes need ≥80% for each metric. N/A means no measurable changes. "
                 "Full project and language totals are informational."])
    return "\n".join(rows), passed


if __name__ == "__main__":
    base, directory = sys.argv[1:]
    diff = subprocess.check_output(
        ["git", "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff",
         "--unified=0", base, "HEAD", "--", "*.py", "*.js", "*.cjs", "*.mjs"],
        text=True, errors="replace")
    root = Path(directory)
    summary, passed = report(changed_lines(diff), {
        "Python": python_events(json.loads((root / "python.json").read_text())["files"]),
        "JavaScript": js_events((root / "lcov.info").read_text()),
    })
    print(summary)
    sys.exit(0 if passed else 1)
