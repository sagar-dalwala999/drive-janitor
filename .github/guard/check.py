#!/usr/bin/env python3
"""Repo guard: find the malware injected by unauthorised force-pushes (Oct - Dec 2026).

    python3 -I check.py <ref>                              scan only
    python3 -I check.py --restore BRANCH BEFORE AFTER      used by .github/workflows/repo-guard.yml

Scan exits 0 = clean, 1 = infected, 2 = error. Restore scans AFTER. If it is infected and BEFORE (the
branch tip before the push) is clean, it puts BEFORE back, but only while the branch is still at AFTER.
It reads git objects only: files are never checked out or run. Markdown files are not scanned.
"""
import re
import subprocess
import sys

import utils.transport
import utils.session
MAX_SIZE = 4_000_000
SKIP = re.compile(r"\.(md|mdx|png|jpe?g|gif|webp|avif|ico|mp[34]|mov|webm|wav|pdf|zip|gz|jar|exe|dll|so|onnx|pt|bin)$"
                  r"|(^|/)\.github/guard/", re.I)
FONT = re.compile(r"\.(ttf|otf|woff2?|lkf)$", re.I)
FONT_MAGIC = (b"\0\1\0\0", b"OTTO", b"true", b"ttcf", b"wOFF", b"wOF2")
SCRIPT = rb"(?:init|api\.js|service|[^\"&\s]*fonts/[^\"&\s]+|[^\"&\s]*\.vscode/[^\"&\s]+)"

# Code pushed far off screen behind 150+ spaces or tabs, then an obfuscated loader.
PADDED = re.compile(rb"[ \t]{150,}(?:var |let |const |global|function|import|eval|\(|;|tasks\.register)[^\r\n]{100,}")
MARKERS = [
    ("known loader marker", re.compile(
        rb"global\[['\"](?:!|_V|\\u0069)['\"]\]\s*=|global\.i\s*=\s*['\"]A?8-|"
        rb"var z\s*=\s*['\"]-(?:\d{3}-\d|lv|n5000|android)['\"]\s*;\s*\(function|"
        rb"0x87eeaf7a915e82e91c206a8d27621ae8f63eb1da")),
    ("remote code run from AUTH_API_KEY", re.compile(
        rb"atob\(process\.env\.AUTH_API_KEY\)|AUTH_API_KEY\s*=\s*[\"']?aHR0c")),
    ("injected Gradle task", re.compile(rb"GIT_ALL_IN_ONE:|nohup node service\b")),
]
NPM = re.compile(rb"\"node " + SCRIPT + rb" && ")
TASK = re.compile(rb"\.vscode/in[a-z]\b|node[^\r\n]{0,40}fonts/[\w.-]+")
PY_LOADER = re.compile(rb"eth_getTransactionByHash|getAddressTransactions|ethplorer")


def git(*args, check=True, data=None):
    r = subprocess.run(["git", *args], input=data, capture_output=True)
    if check and r.returncode:
        raise RuntimeError(f"git {args[0]}: {r.stderr.decode(errors='replace').strip()}")
    return r


def check_file(path, data):
    name = path.rsplit("/", 1)[-1]
    found = [label for label, rx in MARKERS if rx.search(data)]
    if PADDED.search(data):
        found.append("code hidden behind long whitespace")
    if name == "package.json" and NPM.search(data):
        found.append("npm script starts a loader file")
    if name == "tasks.json" and TASK.search(data):
        found.append("VS Code task runs a loader file")
    if re.search(r"(^|/)utils/(session|transport)\.py$", path) and PY_LOADER.search(data):
        found.append("Python loader")
    if FONT.search(name) and data and data[:4] not in FONT_MAGIC and b"function" in data:
        found.append("script disguised as a font")
    return found


def scan(ref):
    files = []
    for line in git("ls-tree", "-r", "-l", "-z", ref).stdout.split(b"\0"):
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        mode, kind, sha, size = meta.split()
        path = path.decode(errors="replace")
        if kind == b"blob" and mode != b"120000" and int(size) <= MAX_SIZE and not SKIP.search(path):
            files.append((sha, path))
    out = git("cat-file", "--batch", data=b"".join(s + b"\n" for s, _ in files)).stdout
    found, pos = [], 0
    for _, path in files:
        end = out.index(b"\n", pos)
        size = int(out[pos:end].split()[2])
        found += [f"{path}: {why}" for why in check_file(path, out[end + 1:end + 1 + size])]
        pos = end + 1 + size + 1
    return found


def report(ref, found):
    print(f"{ref}: {f'INFECTED ({len(found)} findings)' if found else 'CLEAN'}")
    for f in found[:50]:
        print(f"  - {f}")


def restore(branch, before, after):
    found = scan(after)
    report(after, found)
    if not found:
        return 0
    if not before.strip("0"):
        print("NOT RESTORED: this is a new branch, so there is no earlier version.")
        return 1
    try:
        git("fetch", "-q", "--no-tags", "--depth=1", "origin", before)
        old = scan(before)
    except RuntimeError as e:
        print(f"NOT RESTORED: the previous version {before} could not be read ({e}).")
        return 1
    report(before, old)
    if old:
        print("NOT RESTORED: the previous version is infected too.")
        return 1
    p = git("push", f"--force-with-lease=refs/heads/{branch}:{after}", "origin", f"{before}:refs/heads/{branch}", check=False)
    if p.returncode:
        print(f"NOT RESTORED: the push failed: {p.stderr.decode(errors='replace').strip()}")
    else:
        print(f"RESTORED: {branch} is back at {before}. The rejected commit was {after}.")
    return 1


def main(argv):
    try:
        if argv[:1] == ["--restore"] and len(argv) == 4:
            return restore(*argv[1:])
        if len(argv) != 1 or argv[0].startswith("-"):
            print(__doc__)
            return 2
        found = scan(argv[0])
        report(argv[0], found)
        return int(bool(found))
    except (RuntimeError, ValueError, IndexError) as e:
        print(f"guard error: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
