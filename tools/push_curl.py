# -*- coding: utf-8 -*-
"""与 push_api.py 等价，但用 curl 直连 api.github.com（绕过 Python urllib 的 TLS 中断）。

背景：2026-12-20 本机 Python urllib 直连 api.github.com 出现
SSL UNEXPECTED_EOF / Errno 10053，而 curl --noproxy '*' 正常，故走 curl 子进程。

用法：
    python tools/push_curl.py --message "..." [--dry-run]
"""
import argparse
import base64
import json
import os
import subprocess
import tempfile
import time

API = "https://api.github.com"


def sh(cmd, **kw):
    return subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", **kw)


def get_token():
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
    r = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    for line in (r.stdout or "").splitlines():
        if line.startswith("password="):
            return line[len("password="):]
    raise SystemExit("未取到 GitHub 凭据")


def req(method, path, token, payload=None):
    url = API + path
    tmp = None
    args = ["curl", "-sS", "--noproxy", "*", "-m", "60", "-X", method, url,
            "-H", "Authorization: Bearer " + token,
            "-H", "Accept: application/vnd.github+json",
            "-H", "X-GitHub-Api-Version: 2022-11-28"]
    if payload is not None:
        fd, tmp = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        args += ["-H", "Content-Type: application/json", "-d", "@" + tmp]
    # 本机 TLS 握手偶发失败（schannel handshake / 10053），多次重试；仍失败则改走本地代理 7897
    last_err = ""
    out = ""
    for i in range(6):
        variant = args if i < 4 else (args[:1] + ["-x", "http://127.0.0.1:7897"] + args[1:])
        r = subprocess.run(variant, capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0 and r.stdout.strip():
            out = r.stdout
            break
        last_err = r.stderr.strip() or ("empty output rc=%s" % r.returncode)
        time.sleep(2)
    if tmp:
        os.remove(tmp)
    if not out:
        raise SystemExit("%s %s curl 失败: %s" % (method, path, last_err[:500]))
    try:
        return json.loads(out)
    except Exception:
        raise SystemExit("%s %s 返回非 JSON: %s" % (method, path, out[:500]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--owner", default="Leiwei286")
    ap.add_argument("--repo", default="ESSPolicy")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--message", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    token = get_token()
    base = "/repos/%s/%s" % (a.owner, a.repo)

    ref = req("GET", base + "/git/ref/heads/" + a.branch, token)
    parent_sha = ref["object"]["sha"]
    parent = req("GET", base + "/git/commits/" + parent_sha, token)
    base_tree = parent["tree"]["sha"]
    print("远端 HEAD: %s" % parent_sha[:10])

    marker = os.path.join(".git", "last_pushed_local_sha")
    diff_base = parent_sha
    if os.path.exists(marker):
        cand = open(marker).read().strip()
        if cand and subprocess.run(["git", "cat-file", "-e", cand + "^{commit}"],
                                   capture_output=True).returncode == 0:
            diff_base = cand
            print("基线（本地上次推送提交）: %s" % cand[:10])

    out = sh(["git", "-c", "core.quotepath=false", "diff", "--name-status", diff_base, "HEAD"]).stdout
    files = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status, path = parts[0], parts[-1]
        if status.startswith("D"):
            print("  跳过删除文件: %s" % path)
            continue
        if os.path.exists(path):
            files.append(path)
    if not files:
        print("无差异，退出")
        return
    print("待推送 %d 个文件:" % len(files))

    tree = []
    for path in files:
        raw = open(path, "rb").read()
        print("  %-42s %8.1f KB" % (path, len(raw) / 1024))
        if a.dry_run:
            continue
        blob = req("POST", base + "/git/blobs", token,
                   {"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"})
        tree.append({"path": path.replace(os.sep, "/"), "mode": "100644", "type": "blob", "sha": blob["sha"]})

    if a.dry_run:
        print("[dry-run] 未写入")
        return

    new_tree = req("POST", base + "/git/trees", token, {"base_tree": base_tree, "tree": tree})
    commit = req("POST", base + "/git/commits", token,
                 {"message": a.message, "tree": new_tree["sha"], "parents": [parent_sha]})
    req("PATCH", base + "/git/refs/heads/" + a.branch, token, {"sha": commit["sha"]})
    print("已推送提交: %s" % commit["sha"][:10])
    sh(["git", "update-ref", "refs/remotes/origin/%s" % a.branch, commit["sha"]])
    head = sh(["git", "rev-parse", "HEAD"]).stdout.strip()
    open(marker, "w").write(head)
    print("远端 %s 已更新（基线记录为本地 %s）" % (a.branch, head[:10]))


if __name__ == "__main__":
    main()
