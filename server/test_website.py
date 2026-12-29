#!/usr/bin/env python3
"""Tests server/website.py against a local git repository: only the newest signed release of the web
pages goes online, whole, and a bad one leaves the pages from before in place.
Run: python3 server/test_website.py"""
import json, os, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed += bool(ok); failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else str(detail)[-1500:])


def run(*a, cwd=None, env=None, may_fail=False):
    r = subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode and not may_fail:
        raise SystemExit(f"{a}: {r.stdout}{r.stderr}")
    return r


# Stands in for the web server: answers with what /srv/site holds, or not, as the test wants.
CURL = """#!/usr/bin/env python3
import os, sys
how = open(os.environ["T"] + "/answers").read()
if how == "down": sys.exit(22)
url = sys.argv[-1]
host, _, page = url.split("://")[1].partition("/")
root = os.environ["NASPHOTOS_SRV"] + "/site" + ("/company" if host == "company.test" else "")
if how == "old": sys.stdout.write("an old page"); sys.exit(0)
sys.stdout.write(open(root + "/" + (page or "index.html")).read())
"""

t = tempfile.mkdtemp()
try:
    for k in ("key", "bad"):
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "x", "-f", f"{t}/{k}")
    etc, state, srv, bin_, repo = (f"{t}/{n}" for n in ("etc", "state", "srv", "bin", "repo"))
    for d in (etc, state, srv, bin_, repo): os.makedirs(d)
    open(f"{etc}/allowed-signers", "w").write('release@nasphotos.app namespaces="git" ' + " ".join(open(f"{t}/key.pub").read().split()[:2]) + "\n")
    open(f"{bin_}/curl", "w").write(CURL); os.chmod(f"{bin_}/curl", 0o755)
    answers = lambda how: open(f"{t}/answers", "w").write(how)
    answers("new")
    env = dict(os.environ, PATH=bin_ + os.pathsep + os.environ["PATH"], T=t, NASPHOTOS_STATE=state, NASPHOTOS_ETC=etc, NASPHOTOS_SRV=srv,
               NASPHOTOS_SITE_GIT="file://" + repo, NASPHOTOS_SITE_ASK='{"site": "https://photos.test", "site/company": "https://company.test"}',
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    # A folder an old release of the relay's put there.
    os.makedirs(f"{srv}/site-releases/old"); open(f"{srv}/site-releases/old/index.html", "w").write("from before")
    os.symlink(f"{srv}/site-releases/old", f"{srv}/site")

    sys.path.insert(0, HERE); sys.dont_write_bytecode = True
    from website import NEEDED
    g = ["git", "-c", "gpg.ssh.program=ssh-keygen", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    run("git", "init", "-q", "-b", "main", cwd=repo)
    def commit(text, without=None, link=None):
        shutil.rmtree(f"{repo}/site", ignore_errors=True)
        for name in NEEDED:
            if name == without: continue
            os.makedirs(os.path.dirname(f"{repo}/{name}"), exist_ok=True); open(f"{repo}/{name}", "w").write(f"{text} {name}\n")
        if link: os.symlink(link, f"{repo}/site/link.html")
        open(f"{repo}/evil.sh", "w").write(f"touch {t}/ran\n")
        run(*g, "add", "-A", cwd=repo); run(*g, "commit", "-q", "--allow-empty", "-m", text, cwd=repo)
    def tag(name, key="key", signed=True):
        run(*g, *(("-c", "gpg.format=ssh", "-c", f"user.signingkey={t}/{key}", "tag", "-s") if signed else ("tag", "-a")), name, "-m", name, cwd=repo)
    def deploy(*a): r = run(sys.executable, f"{HERE}/website.py", *a, env=env, may_fail=True); r.out = r.stdout + r.stderr; return r
    online = lambda: open(f"{srv}/site/index.html").read().split()[0]
    said = lambda: json.load(open(f"{state}/public/site.json"))

    r = deploy()
    check("no release yet: the pages from before stay", r.returncode == 0 and online() == "from", r.out)
    check("a key was made, only its public half is shown", said()["key"].startswith("ssh-ed25519 AAAA") and os.stat(f"{etc}/website-key").st_mode & 0o77 == 0 and "PRIVATE" not in json.dumps(said()))
    first_key = said()["key"]

    commit("one"); tag("site-v1.0.0")
    r = deploy()
    check("a signed release goes online", r.returncode == 0 and online() == "one" and said()["deployed"] == "site-v1.0.0" and said()["result"] == "ok", r.out)
    check("the company's pages too", open(f"{srv}/site/company/index.html").read().startswith("one"))
    check("only site/ is served, and nothing was run", not os.path.exists(f"{srv}/site/evil.sh") and not os.path.exists(f"{t}/ran"))
    check("everyone may read the pages", all(os.stat(p).st_mode & 0o5 for p in (f"{srv}/site/", f"{srv}/site/company", f"{srv}/site/index.html")))
    r = deploy(); check("nothing newer: nothing happens", r.returncode == 0 and "nothing newer" in r.out and said()["key"] == first_key, r.out)

    commit("two"); tag("v9.0.0"); tag("site-v1.1.0x"); tag("site-v01.1.0")
    r = deploy(); check("the relay's tags and odd names are no releases of the pages", online() == "one" and "nothing newer" in r.out, r.out)
    # A signed tag of the relay's pushed here under a name for the pages.
    obj = run("git", "rev-parse", "refs/tags/v9.0.0", cwd=repo).stdout.strip()
    run("git", "update-ref", "refs/tags/site-v9.0.0", obj, cwd=repo)
    r = deploy(); check("a signed tag under another name is refused", r.returncode == 1 and online() == "one" and said()["result"] == "failed", r.out)
    run("git", "update-ref", "-d", "refs/tags/site-v9.0.0", cwd=repo)
    tag("site-v1.1.0", signed=False)
    r = deploy(); check("an unsigned release is refused", r.returncode == 1 and online() == "one", r.out)
    run("git", "tag", "-d", "site-v1.1.0", cwd=repo); tag("site-v1.1.0", key="bad")
    r = deploy(); check("one signed with another key is refused", online() == "one" and "not signed" in said()["message"], r.out)
    run("git", "tag", "site-v1.1.1", cwd=repo)
    r = deploy(); check("a plain tag is refused", online() == "one" and "not a signed tag" in said()["message"], r.out)
    run("git", "tag", "-d", "site-v1.1.1", "site-v1.1.0", cwd=repo)

    commit("half", without="site/company/index.html"); tag("site-v1.2.0")
    for i in range(3): r = deploy()
    check("a release with a page missing is refused", online() == "one" and "company/index.html is missing" in said()["message"], r.out)
    r = deploy(); check("and given up on after three tries", r.returncode == 0 and "nothing newer" in r.out, r.out)
    commit("link", link="/etc/passwd"); tag("site-v1.2.1")
    r = deploy(); check("a link to another file is refused", online() == "one" and "not a plain file" in said()["message"], r.out)
    commit("three"); tag("site-v1.3.0")
    r = deploy(); check("a good one after bad ones goes online", online() == "three" and said()["deployed"] == "site-v1.3.0", r.out)

    commit("four"); tag("site-v1.10.0"); answers("old")
    r = deploy(); check("the web server doesn't show the new page: put back", r.returncode == 1 and online() == "three" and said()["deployed"] == "site-v1.3.0", r.out)
    answers("down")
    r = deploy(); check("the web server is down: put back", online() == "three" and said()["result"] == "failed", r.out)
    answers("new")
    r = deploy(); check("1.10 is newer than 1.3", online() == "four", r.out)

    r = deploy("--rollback", "site-v1.3.0")
    check("going back", r.returncode == 0 and online() == "three" and said()["hold"] == "site-v1.10.0", r.out)
    r = deploy(); check("and it holds", online() == "three" and "nothing newer" in r.out, r.out)
    r = deploy("--rollback", "site-v1.0.0"); check("going back twice keeps the highest hold", online() == "one" and said()["hold"] == "site-v1.10.0", r.out)
    commit("five"); tag("site-v1.10.1")
    r = deploy(); check("something newer ends the hold", online() == "five" and said()["hold"] == "", r.out)
    r = deploy("--rollback", "site-v1;id"); check("an odd name to go back to is refused", r.returncode == 2 and online() == "five", r.out)

    # An old release of the relay's, gone back to, puts its own pages in place.
    os.remove(f"{srv}/site"); os.symlink(f"{srv}/site-releases/old", f"{srv}/site")
    r = deploy(); check("the pages come back by themselves", online() == "five", r.out)

    # The relay's updater holds the lock both share, and lets go of it a moment later.
    before = said()["checked"]
    holder = subprocess.Popen(["flock", f"{state}/deploy.lock", "sleep", "2"]); time.sleep(0.5)
    r = deploy(); holder.wait()
    check("another update is under way: waits its turn", r.returncode == 0 and "nothing newer" in r.out and said()["checked"] > before, r.out)
    holder = subprocess.Popen(["flock", f"{state}/deploy.lock", "sleep", "3"]); time.sleep(0.5)
    r = run(sys.executable, f"{HERE}/website.py", env=dict(env, NASPHOTOS_WAIT="1"), may_fail=True); holder.wait()
    check("one that takes too long: gives up for now", r.returncode == 0 and "another update is running" in r.stdout, r.stdout + r.stderr)

    gone = dict(env, NASPHOTOS_SITE_GIT="file://" + repo + "-gone")
    r = run(sys.executable, f"{HERE}/website.py", env=gone, may_fail=True)
    check("no access: the pages stay and it says since when", r.returncode == 0 and online() == "five" and "can't be read" in said()["waiting"] and said()["waiting_since"], r.stdout + r.stderr)
    r = deploy(); check("access again: no longer waiting", said()["waiting"] == "" and said()["result"] == "ok", r.out)
    for i in range(4):
        commit(f"more{i}"); tag(f"site-v2.0.{i}"); r = deploy()
    check("only a few old releases are kept", online() == "more3" and len(os.listdir(f"{srv}/website-releases")) <= 4, os.listdir(f"{srv}/website-releases"))
    r = deploy("--rollback", "site-v1.0.0"); check("one no longer kept can still be gone back to", online() == "one", r.out)
    os.remove(f"{state}/site.json"); open(f"{state}/site.json", "w").write("{broken")
    r = deploy(); check("a broken record: the newest release is installed anew", online() == "more3" and r.returncode == 0, r.out)
finally:
    shutil.rmtree(t, ignore_errors=True)
print(f"{passed} of {passed + failed} passed")
sys.exit(1 if failed else 0)
