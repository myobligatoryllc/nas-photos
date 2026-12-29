#!/usr/bin/env python3
"""Installs the newest release of the web pages on the server: nasphotos.app and myobligatoryllc.com.

The pages are in a repository of their own, myobligatoryllc/website, which isn't public. Run every
five minutes by nasphotos-site.timer; server/update.sh installs both. The upload relay is another
matter with other releases (server/deploy.sh): neither can change what the other installs.

A release is a tag site-v1.2.3 and is installed only if
  - it is newer than what is online, and newer than any version rolled back from;
  - it is an annotated tag that carries its own name inside and is signed by the release key in
    /etc/nasphotos/allowed-signers, so access to the repository alone cannot put anything online.
    The key signs only what has passed the website's own checks (tools/publish.py there);
  - both sites are in it, whole, as plain files.
Nothing from the website's repository is ever run here: its files are copied and served.
After the change both sites are asked for their pages; if they don't answer with the new ones,
the pages from before are put back.

To read the repository the server makes a key pair of its own. The private half never leaves it.
The public half is shown at https://nasphotos.app/site.json, and is given read access to that one
repository on GitHub (a "deploy key").

  nasphotos-site                          what the timer runs
  nasphotos-site --rollback site-v1.2.3   go back, and hold until something newer is released
  nasphotos-site --retry                  try again the releases given up on after three failures
"""
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

ENV = os.environ.get          # changed only by the tests
STATE = ENV("NASPHOTOS_STATE", "/var/lib/nasphotos")
ETC = ENV("NASPHOTOS_ETC", "/etc/nasphotos")
SRV = ENV("NASPHOTOS_SRV", "/srv")
GIT_URL = ENV("NASPHOTOS_SITE_GIT", "ssh://git@ssh.github.com:443/myobligatoryllc/website.git")
SITES = json.loads(ENV("NASPHOTOS_SITE_ASK", '{"site": "https://nasphotos.app", "site/company": "https://myobligatoryllc.com"}'))

KEY = f"{ETC}/website-key"
SIGNERS = f"{ETC}/allowed-signers"
# GitHub's own key, from https://api.github.com/meta: the server talks to nobody else.
GITHUB = "[ssh.github.com]:443 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl\n"
NEEDED = [f"{d}/{p}" for d in ("site", "site/company/nas-photos") for p in ("index.html", "faq.html", "setup.html", "privacy.html", "style.css")] \
    + ["site/company/index.html", "site/company/style.css", "site/company/right-click-convert/index.html"]
VERSION = re.compile(r"site-v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", re.A)
TRIES = 3
KEPT = 3
WAIT = float(ENV("NASPHOTOS_WAIT", "240"))   # seconds for another update to finish


class Later(Exception):
    """Passes by itself (the network, GitHub, no access yet): try again next time."""


class Bad(Exception):
    """Something is wrong with this release."""


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def version(tag):
    m = VERSION.fullmatch(tag or "")
    return tuple(int(x) for x in m.groups()) if m else (-1,)


def write(path, text):
    new = f"{path}.new.{os.getpid()}"
    with open(new, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(new, 0o644)
    os.replace(new, path)


class State:
    def __init__(self):
        self.path = f"{STATE}/site.json"
        try:
            with open(self.path, encoding="utf-8") as f:
                self.all = json.load(f)
            assert isinstance(self.all, dict)
        except (OSError, ValueError, AssertionError):
            self.all = {}

    def get(self, name, other=None):
        return self.all.get(name) or other

    def save(self, **changes):
        self.all.update(changes)
        write(self.path, json.dumps(self.all, indent=1) + "\n")

    def show(self):
        """What https://nasphotos.app/site.json says."""
        shown = {n: self.get(n, "") for n in ("deployed", "hold", "tag", "result", "message", "at", "waiting", "waiting_since")}
        shown["checked"] = now()
        try:
            with open(KEY + ".pub", encoding="utf-8") as f:
                shown["key"] = " ".join(f.read().split()[:2])
        except OSError:
            shown["key"] = ""
        write(f"{STATE}/public/site.json", json.dumps(shown) + "\n")


def git(*args, cwd=None):
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300, env=GIT_ENV)
    except subprocess.TimeoutExpired:
        raise Later("GitHub took too long") from None


def newest(state, floor):
    r = git("ls-remote", "--tags", GIT_URL, "refs/tags/site-v*")
    if r.returncode:
        raise Later("the website's repository can't be read: " + (r.stderr.strip().splitlines() or ["no answer"])[-1][:200])
    tags = {line.split("\t")[1].removeprefix("refs/tags/").removesuffix("^{}") for line in r.stdout.splitlines() if "\t" in line}
    tags = [t for t in tags if VERSION.fullmatch(t) and version(t) > floor and t not in state.get("given_up", [])]
    return max(tags, key=version, default=None)


def fetch(tag, work):
    """The files of a signed release, and its commit."""
    src = f"{work}/src"
    git("init", "-q", src)
    if git("fetch", "-q", "--depth", "1", GIT_URL, f"+refs/tags/{tag}:refs/tags/{tag}", cwd=src).returncode:
        raise Later(f"{tag} could not be fetched")
    if git("cat-file", "-t", f"refs/tags/{tag}", cwd=src).stdout.strip() != "tag":
        raise Bad("it is not a signed tag")
    inside = [line[4:] for line in git("cat-file", "tag", f"refs/tags/{tag}", cwd=src).stdout.split("\n\n")[0].splitlines() if line.startswith("tag ")]
    if inside != [tag]:
        raise Bad("the tag carries another name inside")
    if git("-c", "gpg.format=ssh", "-c", "gpg.ssh.program=ssh-keygen", "-c", f"gpg.ssh.allowedSignersFile={SIGNERS}", "verify-tag", tag, cwd=src).returncode:
        raise Bad("it is not signed by the release key")
    commit = git("rev-parse", f"refs/tags/{tag}^{{commit}}", cwd=src).stdout.strip()
    if git("-c", "advice.detachedHead=false", "checkout", "-q", commit, cwd=src).returncode:
        raise Bad("its files could not be read")
    for root, dirs, files in os.walk(f"{src}/site"):
        for name in dirs + files:
            path = os.path.join(root, name)
            if os.path.islink(path) or not (os.path.isdir(path) or os.path.isfile(path)):
                raise Bad(f"{os.path.relpath(path, src)} is not a plain file")
    for name in NEEDED:
        if not os.path.isfile(f"{src}/{name}") or not os.path.getsize(f"{src}/{name}"):
            raise Bad(f"{name} is missing or empty")
    return src, commit


def point(target):
    """/srv/site leads to `target` from one moment to the next."""
    link = f"{SRV}/site"
    if os.path.isdir(link) and not os.path.islink(link):
        os.rename(link, f"{SRV}/site.before.{os.getpid()}")
    new = f"{link}.new.{os.getpid()}"
    os.symlink(target, new)
    os.replace(new, link)


def trouble_online(folder):
    """What is wrong with the sites as this server answers for them, or None."""
    for part, address in SITES.items():
        root = os.path.join(folder, os.path.relpath(part, "site"))
        for page, file in (("/", "index.html"), ("/style.css", "style.css")):
            host = re.sub(r"^https?://", "", address).split(":")[0]
            r = subprocess.run(["curl", "-fsS", "--max-time", "20", "--resolve", f"{host}:443:127.0.0.1", address + page], capture_output=True)
            with open(os.path.join(root, file), "rb") as f:
                if r.returncode or r.stdout != f.read():
                    return f"{address}{page} doesn't answer with the new page"
    return None


def install(tag, src, commit):
    base = f"{SRV}/website-releases"
    os.makedirs(base, exist_ok=True)
    folder = f"{base}/{tag}-{commit[:12]}"
    if not os.path.isdir(folder):
        part = f"{base}/.part"
        shutil.rmtree(part, ignore_errors=True)
        shutil.copytree(f"{src}/site", part)
        for root, dirs, files in os.walk(part):
            os.chmod(root, 0o755)
            for name in files:
                os.chmod(os.path.join(root, name), 0o644)
        os.rename(part, folder)
    before = os.path.realpath(f"{SRV}/site") if os.path.exists(f"{SRV}/site") else None
    point(folder)
    wrong = trouble_online(folder)
    if wrong:
        if before and before != folder:
            point(before)
            shutil.rmtree(folder, ignore_errors=True)
        raise Bad(wrong + "; the pages from before are back")
    os.utime(folder)
    old = sorted((os.path.join(base, n) for n in os.listdir(base)), key=os.path.getmtime, reverse=True)
    for path in old[KEPT:]:
        if path not in (folder, before):
            shutil.rmtree(path, ignore_errors=True)
    return folder


def deploy(state, tag, back):
    current, hold = state.get("deployed"), state.get("hold")
    commit = ""
    with tempfile.TemporaryDirectory() as work:
        try:
            src, commit = fetch(tag, work)
            folder = install(tag, src, commit)
        except Bad as e:
            tries = state.get("tries", 0) + 1 if state.get("tried") == tag else 1
            given_up = state.get("given_up", [])
            if tries >= TRIES and tag not in given_up:
                given_up = given_up + [tag]
            state.save(tag=tag, result="failed", message=f"{e} (attempt {tries} of {TRIES})", at=now(), tried=tag, tries=tries, given_up=given_up)
            raise
    if back:
        top = max((t for t in (current, hold) if t), key=version, default=None)
        hold = top if version(top) > version(tag) else hold
    elif version(tag) > version(hold):
        hold = None
    state.save(deployed=tag, commit=commit, folder=folder, hold=hold, tag=tag, result="ok", message="online", at=now(), tried=None, tries=0)
    print(f"{tag} ({commit}) is online")


def run(args):
    back = args[1] if len(args) == 2 and args[0] == "--rollback" else None
    if (args and args != ["--retry"] and not back) or (back and not VERSION.fullmatch(back)):
        print("usage: nasphotos-site [--rollback site-v1.2.3 | --retry]")
        return 2
    os.makedirs(f"{STATE}/public", exist_ok=True)
    # The same lock as server/deploy.sh: never both at once. The two timers often fire at the same
    # moment, so this waits for the other instead of skipping a turn.
    lock = open(f"{STATE}/deploy.lock", "w")
    until = time.monotonic() + WAIT
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.monotonic() > until:
                print("another update is running")
                return 1 if args else 0
            time.sleep(0.5)
    state = State()
    try:
        if not os.path.isfile(KEY):
            os.makedirs(ETC, exist_ok=True)
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "website, read only", "-f", KEY], check=True)
            print("made the key that reads the website's repository")
        # An older relay release, gone back to, may have put its own old pages in place.
        folder = state.get("folder")
        if folder and os.path.isdir(folder) and os.path.realpath(f"{SRV}/site") != os.path.realpath(folder):
            point(folder)
            print("put the website's own pages back in place")
        if args == ["--retry"]:
            state.save(given_up=[], tried=None, tries=0)
        floor = max(version(state.get("deployed")), version(state.get("hold")))
        tag = back or newest(state, floor)
        state.save(waiting=None, waiting_since=None)
        if not tag:
            print("nothing newer")
            return 0
        deploy(state, tag, bool(back))
        return 0
    except Later as e:
        state.save(waiting=str(e), waiting_since=state.get("waiting_since") or now())
        print("not now:", e)
        return 1 if args else 0
    except Bad as e:
        print("PROBLEM:", tag, e)
        return 1
    except Exception as e:
        state.save(waiting=f"unexpected: {type(e).__name__}: {e}"[:300], waiting_since=state.get("waiting_since") or now())
        raise
    finally:
        state.show()


if __name__ == "__main__":
    with tempfile.NamedTemporaryFile("w", prefix="github-key-") as known:
        known.write(GITHUB)
        known.flush()
        GIT_ENV = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
                       GIT_SSH_COMMAND=f"ssh -F /dev/null -i {KEY} -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=15 "
                                       f"-o StrictHostKeyChecking=yes -o UserKnownHostsFile={known.name} -o GlobalKnownHostsFile=/dev/null")
        sys.exit(run(sys.argv[1:]))
