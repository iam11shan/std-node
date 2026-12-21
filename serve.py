# -*- coding: utf-8 -*-
"""本地标准接口。按秘钥同步有权限的库，并在本机端口提供查询。"""
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if not (HERE / "std_api.py").is_file():
    sys.path.insert(0, str(HERE.parent))
import local_app
import std_api


def load_config(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    data_dir = Path(data.get("data_dir") or "data")
    if not data_dir.is_absolute():
        data_dir = Path(path).resolve().parent / data_dir
    return {
        "key": (data.get("key") or "").strip(),
        "host": data.get("host") or "127.0.0.1",
        "port": int(data.get("port") or 8766),
        "data_dir": data_dir,
        "upstream": (data.get("upstream") or "https://www.wangpluson.com/std").rstrip("/"),
        "sync_hours": float(data.get("sync_hours") or 24),
        "web": _flag(data.get("web", True)),
        "admin_user": (data.get("admin_user") or "admin").strip() or "admin",
        "admin_password": data.get("admin_password") or "",
        "keys": _token_list(data.get("keys")),
    }


def _token_list(value):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    found = []
    for item in value:
        token = local_app.valid_subscription_token(item if isinstance(item, str) else "")
        if token and token not in found:
            found.append(token)
    return found


def _flag(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def read_json(path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path):
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def request(url, key, body=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
    req.add_header("X-Std-Key", key)
    req.add_header("User-Agent", "std-node/1")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = resp.read()
        headers = dict(resp.headers)
    return payload, headers


_SQLITE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.sqlite\Z")


def safe_sqlite_name(name):
    if not isinstance(name, str) or not _SQLITE_NAME.fullmatch(name):
        return ""
    if ".." in name:
        return ""
    return name


def subscription_tokens(cfg):
    found = []
    for token in [cfg.get("key") or ""] + list(cfg.get("keys") or []) + local_app.load_extra_keys(cfg["data_dir"]):
        token = local_app.valid_subscription_token(token)
        if token and token not in found:
            found.append(token)
    return found


def _fetch_catalog(cfg, token):
    try:
        raw, _headers = request(cfg["upstream"] + "/api/sync/catalog", token)
        return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeError):
            return {"ok": False, "error": "编目被拒绝"}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return {"ok": False, "error": "编目请求失败：" + str(exc)}


def _fetch_manifest(cfg, token, have):
    try:
        raw, _headers = request(cfg["upstream"] + "/api/sync", token, {
            "key": token,
            "have": have,
            "client": "std-node/1",
        })
        return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeError):
            return {"ok": False, "error": "同步被拒绝"}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        return {"ok": False, "error": "同步请求失败：" + str(exc)}


def _merge_catalog(merged, incoming, expires):
    for item in incoming or []:
        lib = item.get("id")
        if not isinstance(lib, str) or not re.fullmatch(r"[a-z0-9_-]{1,32}", lib):
            continue
        slot = merged.setdefault(lib, {
            "id": lib,
            "name": lib,
            "corpora": [],
            "owned": False,
            "ready": False,
            "expires": "",
        })
        if isinstance(item.get("name"), str) and item["name"].strip():
            slot["name"] = item["name"].strip()[:80]
        corpora = [corpus for corpus in (item.get("corpora") or []) if isinstance(corpus, str) and corpus.strip()]
        if corpora:
            slot["corpora"] = corpora[:8]
        slot["ready"] = bool(item.get("ready"))
        stats = local_app.stats_from_catalog(item)
        if stats:
            slot["stats"] = stats
        published = item.get("published_on") if isinstance(item.get("published_on"), str) else ""
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", published or ""):
            slot["published_on"] = published
        if item.get("owned"):
            slot["owned"] = True
            if expires and (not slot["expires"] or expires > slot["expires"]):
                slot["expires"] = expires


def access_from_grants(grants):
    kept = []
    stopped = []
    for grant in (grants or {}).values():
        if not isinstance(grant, dict) or grant.get("revoked"):
            continue
        libs = [lib for lib in grant.get("libraries") or [] if isinstance(lib, str)]
        if grant.get("expired"):
            for lib in libs:
                if lib not in kept and lib not in stopped:
                    stopped.append(lib)
        else:
            for lib in libs:
                if lib not in kept:
                    kept.append(lib)
                if lib in stopped:
                    stopped.remove(lib)
    return kept, stopped


def sync_libraries(cfg, log=print):
    folder = cfg["data_dir"]
    folder.mkdir(parents=True, exist_ok=True)
    state_path = folder / "state.json"
    state = read_json(state_path, {"libraries": {}, "blocked": ""})
    tokens = subscription_tokens(cfg)
    have = {}
    known = dict(local_app.FILES)
    for lib, slot in (state.get("libraries") or {}).items():
        if isinstance(slot, dict):
            filename = safe_sqlite_name(slot.get("file"))
            if filename:
                known.setdefault(lib, filename)
    for lib, filename in known.items():
        path = (folder / filename).resolve()
        if path.is_file() and path.parent == folder.resolve():
            have[lib] = sha256_file(path)
    if not tokens:
        state["blocked"] = "还没有订购秘钥"
        state["last_error"] = state["blocked"]
        state["key_errors"] = [state["blocked"]]
        write_json(state_path, state)
        log(state["blocked"])
        return state
    merged = {}
    allowed = []
    errors = []
    downloaded = set()
    any_ok = False
    grants = state.get("grants") if isinstance(state.get("grants"), dict) else {}
    for index, token in enumerate(tokens):
        manifest = _fetch_manifest(cfg, token, have)
        if not manifest.get("ok"):
            error = manifest.get("error") or "秘钥不可用"
            grant = grants.get(token) if isinstance(grants.get(token), dict) else None
            if "已过期" in error:
                if grant:
                    grant["expired"] = True
                    grant["revoked"] = False
                fresh = _fetch_catalog(cfg, token)
                if fresh.get("ok"):
                    _merge_catalog(merged, fresh.get("libraries"), (grant or {}).get("expires") or fresh.get("expires") or "")
                log(token[-4:] + " 已到期，停止下载已购库，编目和官方日期仍更新")
            elif "已停用" in error and grant:
                grant["revoked"] = True
                grant["expired"] = False
                log(token[-4:] + " 已停用")
            else:
                errors.append("有一把订购秘钥没有通过：" + error)
                log(errors[-1])
            continue
        any_ok = True
        expires = manifest.get("expires") or ""
        if index == 0:
            state["expires"] = expires
        owned_ids = []
        for item in manifest.get("libraries") or []:
            lib = item.get("id")
            if isinstance(lib, str) and lib not in owned_ids:
                owned_ids.append(lib)
        grants[token] = {
            "expires": expires,
            "libraries": owned_ids,
            "expired": False,
            "revoked": False,
        }
        _merge_catalog(merged, manifest.get("catalog"), expires)
        for item in manifest.get("libraries") or []:
            lib = item.get("id")
            filename = local_app.FILES.get(lib) or safe_sqlite_name(item.get("file"))
            if not isinstance(lib, str) or not filename or lib in downloaded:
                continue
            if lib not in allowed:
                allowed.append(lib)
            slot = state["libraries"].setdefault(lib, {})
            slot["name"] = item.get("name") or lib
            slot["file"] = filename
            if item.get("missing"):
                downloaded.add(lib)
                slot.update({"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "detail": "平台上还没有这个文件"})
                log(lib + " 平台上还没有这个文件")
                continue
            if not item.get("changed"):
                downloaded.add(lib)
                slot.update({"ok": True, "sha256": item.get("sha256") or "", "at": time.strftime("%Y-%m-%d %H:%M:%S"), "detail": "未变化"})
                log(lib + " 未变化")
                continue
            try:
                payload, headers = request(cfg["upstream"] + "/api/sync/file/" + lib, token)
                digest = sha256_file_bytes(payload)
                remote = headers.get("X-Std-Sha256") or headers.get("x-std-sha256") or ""
                if remote and remote != digest:
                    raise RuntimeError("文件校验不一致")
                target = (folder / filename).resolve()
                if target.parent != folder.resolve():
                    raise RuntimeError("文件位置不对")
                tmp = target.with_suffix(".sqlite.part")
                tmp.write_bytes(payload)
                os.replace(tmp, target)
                slot.update({
                    "ok": True,
                    "sha256": digest,
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "detail": "已更新",
                })
                downloaded.add(lib)
                have[lib] = digest
                log(lib + " 已更新")
            except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
                slot.update({"ok": False, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "detail": str(exc)})
                log(lib + " 更新失败：" + str(exc))
    kept, stopped = access_from_grants(grants)
    previous = {}
    for item in state.get("catalog") or []:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            previous[item["id"]] = item
    for lib in kept + stopped:
        if lib not in merged and lib in previous:
            merged[lib] = dict(previous[lib])
        if lib in merged:
            merged[lib]["owned"] = True
            merged[lib]["updates"] = lib in kept
    queryable = []
    for lib in kept + stopped:
        if lib not in queryable:
            queryable.append(lib)
    state["grants"] = grants
    state["key_errors"] = errors
    state["updates"] = ""
    if stopped:
        state["updates"] = "有的库更新已到期。已经同步的标准和解析数据还可以查询，但不会再下载。编目和官方数据日期仍会更新。要继续更新已购库，请在购买时的下单页再购买。"
    if queryable:
        state["blocked"] = ""
        state["last_error"] = state["updates"]
        state["catalog"] = [merged[key] for key in merged]
        state["allowed"] = queryable
        write_json(state_path, state)
        return state
    if any(isinstance(grant, dict) and grant.get("revoked") for grant in grants.values()):
        state["blocked"] = "订购秘钥已停用"
    else:
        state["blocked"] = errors[0] if errors else "秘钥不可用"
    state["last_error"] = state["blocked"]
    if merged:
        state["catalog"] = [merged[key] for key in merged]
    write_json(state_path, state)
    return state


def sha256_file_bytes(payload):
    import hashlib
    return hashlib.sha256(payload).hexdigest()


class Handler(BaseHTTPRequestHandler):
    cfg = None
    folder = None

    def log_message(self, fmt, *args):
        return

    def state(self):
        return read_json(self.folder / "state.json", {"libraries": {}, "blocked": "", "allowed": []})

    def send_json(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def query(self):
        return parse_qs(urlparse(self.path).query)

    def arg(self, name):
        return (self.query().get(name) or [""])[0].strip()

    def send_api_only(self):
        html = (
            "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<title>只提供接口</title></head><body><p>%s</p></body></html>"
            % local_app.esc(API_ONLY_HINT)
        )
        self.send_html(html, 404)

    def send_html(self, html, code=200, cookie="", clear=False):
        data = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", "std_local=%s; Path=/; HttpOnly; SameSite=Lax" % cookie)
        if clear:
            self.send_header("Set-Cookie", "std_local=; Path=/; Max-Age=0")
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def web_user(self):
        return local_app.read_token(self.folder, self.headers.get("Cookie"))

    def form(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        return parse_qs(self.rfile.read(min(length, 20000)).decode("utf-8", "replace"))

    def do_GET(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path.startswith("/api/"):
            self.serve_api(path)
            return
        if not self.cfg.get("web"):
            self.send_api_only()
            return
        if path == "/login":
            self.send_html(local_app.login_page())
            return
        if path == "/logout":
            self.send_html(local_app.login_page(), cookie="", clear=True)
            return
        if self.web_user() != self.cfg["admin_user"]:
            self.redirect("/login")
            return
        state = self.state()
        if path in ("/", "/home"):
            self.send_html(local_app.home_page(self.folder, state))
        elif path == "/standards":
            self.send_html(local_app.standards_page(
                self.folder, state, self.arg("lib"), self.arg("page"), self.arg("notice"), self.arg("q"), self.arg("progress"),
            ))
        elif path == "/search":
            self.send_html(local_app.search_page(self.folder, state, {
                "corpus": self.arg("corpus"), "item": self.arg("item"), "doc": self.arg("doc"),
                "page": self.arg("page"),
            }))
        elif path == "/keys":
            self.send_html(local_app.keys_page(
                self.folder, self.arg("fresh"), self.arg("page"), self.arg("id"), self.arg("call_page"),
                self.arg("q"), self.arg("state"), self.arg("call_q"), self.arg("call_path"), self.arg("call_code"),
            ))
        elif path.startswith("/pdf/"):
            self.send_pdf(path[len("/pdf/"):])
        else:
            self.send_html(local_app.page("没有这一页", "<p>没有这一页。</p>"), 404)

    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/") or "/"
        if not self.cfg.get("web"):
            self.send_api_only()
            return
        if path == "/login":
            form = self.form()
            user = (form.get("user") or [""])[0]
            password = (form.get("password") or [""])[0]
            if user == self.cfg["admin_user"] and local_app.password_ok(password, self.cfg["admin_password"]):
                self.send_response(302)
                self.send_header("Location", "/home")
                self.send_header(
                    "Set-Cookie",
                    "std_local=%s; Path=/; HttpOnly; SameSite=Lax" % local_app.make_token(self.folder, user),
                )
                self.end_headers()
                return
            self.send_html(local_app.login_page("用户名或密码不对"), 401)
            return
        if self.web_user() != self.cfg["admin_user"]:
            self.redirect("/login")
            return
        if path == "/keys":
            form = self.form()
            action = (form.get("action") or [""])[0]
            fresh = ""
            kept = []
            query = ((form.get("q") or [""])[0] or "").strip()[:80]
            picked_state = ((form.get("state") or [""])[0] or "").strip()
            if query:
                kept.append(("q", query))
            if picked_state in ("active", "revoked"):
                kept.append(("state", picked_state))
            if action == "create":
                fresh = local_app.create_api_key(self.folder, (form.get("name") or [""])[0])
                kept.insert(0, ("fresh", fresh))
            elif action == "revoke":
                key_id = (form.get("id") or [""])[0]
                if key_id.isdigit():
                    local_app.revoke_api_key(self.folder, key_id)
            self.redirect("/keys" + ("?" + urlencode(kept) if kept else ""))
            return
        if path == "/standards":
            self.post_standards()
            return
        if path == "/home":
            form = self.form()
            action = (form.get("action") or [""])[0]
            if action == "add":
                message = local_app.add_extra_key(self.folder, (form.get("token") or [""])[0], self.cfg.get("key"))
                if message:
                    state = self.state()
                    state["key_errors"] = [message]
                    write_json(self.folder / "state.json", state)
                    self.redirect("/home")
                    return
            elif action == "remove":
                local_app.remove_extra_key(self.folder, (form.get("tail") or [""])[0])
            sync_libraries(self.cfg)
            self.redirect("/home")
            return
        self.send_json({"error": "没有这一页"}, 404)

    def post_standards(self):
        state = self.state()
        form = self.form()
        lib_id = (form.get("lib") or [""])[0]
        action = (form.get("action") or [""])[0]
        page_no = (form.get("page") or ["1"])[0]
        query = ((form.get("q") or [""])[0] or "").strip()[:80]
        progress = ((form.get("progress") or [""])[0] or "").strip()
        if progress not in local_app.STATUS:
            progress = ""
        allowed = state.get("allowed") or []
        if state.get("blocked") or lib_id not in allowed:
            self.redirect("/standards")
            return
        if action == "pack":
            picked = []
            for name in form.get("pdf") or []:
                safe = local_app.safe_pdf_name(name)
                if safe and safe not in picked:
                    picked.append(safe)
            if not picked:
                self.redirect("/standards?" + urlencode([("lib", lib_id), ("q", query), ("progress", progress), ("page", page_no), ("notice", "pick")]))
                return
            data = local_app.build_zip(self.cfg, lib_id, picked)
            filename = lib_id + "-selected.zip"
        elif action == "pack-all":
            data = local_app.build_zip(self.cfg, lib_id)
            filename = lib_id + ".zip"
        else:
            self.redirect("/standards?" + urlencode([("lib", lib_id), ("q", query), ("progress", progress), ("page", page_no)]))
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Disposition", "attachment; filename=\"%s\"" % filename)
        self.end_headers()
        self.wfile.write(data)

    def send_pdf(self, rest):
        state = self.state()
        if state.get("blocked"):
            self.send_html(local_app.page("原文", "<p class='note'>%s</p>" % local_app.esc(state["blocked"])), 403)
            return
        if rest.endswith(".zip"):
            lib_id = rest[:-4]
            if lib_id not in (state.get("allowed") or []):
                self.send_html(local_app.page("原文", "<p>没有这个库。</p>"), 404)
                return
            data = local_app.build_zip(self.cfg, lib_id)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", "attachment; filename=\"%s.zip\"" % lib_id)
            self.end_headers()
            self.wfile.write(data)
            return
        lib_id, _, name = rest.partition("/")
        if lib_id not in (state.get("allowed") or []):
            self.send_html(local_app.page("原文", "<p>没有这个库。</p>"), 404)
            return
        path, error = local_app.cache_pdf(self.cfg, lib_id, name)
        if path is None:
            self.send_html(local_app.page("原文", "<p>暂时没有这份原文。%s</p>" % local_app.esc(error)), 404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_api(self, path):
        token = (self.headers.get("X-Api-Key") or "").strip()
        key = local_app.check_api_key(self.folder, token)
        if key is None:
            self.send_json({"error": "需要接口秘钥"}, 401)
            local_app.log_call(self.folder, None, path, "未通过", 401)
            return
        state = self.state()
        summary = self.arg("corpus") or self.arg("item") or self.arg("doc") or self.arg("pollutant")
        if path == "/api/health":
            payload = {
                "ok": not state.get("blocked"),
                "blocked": state.get("blocked") or "",
                "expires": state.get("expires") or "",
                "updates": state.get("updates") or "",
                "libraries": state.get("libraries") or {},
                "catalog": "/api/catalog",
            }
            self.send_json(payload)
            local_app.log_call(self.folder, key["id"], path, summary, 200)
            return
        if path == "/api/catalog":
            payload = {
                "ok": True,
                "blocked": state.get("blocked") or "",
                "expires": state.get("expires") or "",
                "purchase": local_app.PURCHASE,
                "libraries": local_app.present_catalog(state, self.folder),
            }
            self.send_json(payload)
            local_app.log_call(self.folder, key["id"], path, summary, 200)
            return
        if state.get("blocked"):
            self.send_json({"error": state["blocked"]}, 403)
            local_app.log_call(self.folder, key["id"], path, summary, 403)
            return
        allowed = set(state.get("allowed") or [])
        if path == "/api/manifest":
            paths = []
            for lib in allowed:
                filename = local_app.FILES.get(lib)
                if filename and (self.folder / filename).is_file():
                    paths.append(self.folder / filename)
            self.send_json(std_api.manifest(*paths) if paths else {"documents": []})
            local_app.log_call(self.folder, key["id"], path, summary, 200)
            return
        corpus = self.arg("corpus")
        listed = local_app.catalog_by_corpus(state).get(corpus) if corpus else None
        if path in ("/api/lookup", "/api/document", "/api/check") and listed is not None and not listed.get("owned"):
            self.send_json({
                "error": "当前秘钥没有开通这一库",
                "owned": False,
                "ready": listed.get("ready"),
                "library_id": listed.get("id"),
                "library": listed.get("name"),
                "purchase": listed.get("purchase") or local_app.PURCHASE,
            }, 403)
            local_app.log_call(self.folder, key["id"], path, summary, 403)
            return
        if path in ("/api/lookup", "/api/document", "/api/check") and listed is not None and listed.get("owned") and not listed.get("queryable"):
            self.send_json({
                "error": "这一库已开通，当前程序还不能查询",
                "owned": True,
                "library_id": listed.get("id"),
                "library": listed.get("name"),
            }, 409)
            local_app.log_call(self.folder, key["id"], path, summary, 409)
            return
        lib = local_app.CORPUS_LIB.get(corpus, "")
        if path in ("/api/lookup", "/api/document", "/api/check") and corpus and lib not in allowed:
            self.send_json({"error": "这把秘钥没有这个库", "missing": ["corpus"]}, 403)
            local_app.log_call(self.folder, key["id"], path, summary, 403)
            return
        conns = local_app.open_libs(self.folder, allowed)
        try:
            water = conns.get("water")
            food = conns.get("food")
            cosmetic = conns.get("cosmetic")
            eee = conns.get("eee")
            fire = conns.get("fire")
            if path == "/api/lookup":
                if lib and lib not in conns:
                    payload, code = {"error": "这份库还没有同步下来", "missing": [lib]}, 409
                else:
                    payload, code = std_api.lookup(water, food, {
                        "corpus": corpus,
                        "item": self.arg("item"),
                        "on": self.arg("on"),
                        "doc": self.arg("doc"),
                        "region": self.arg("region"),
                        "column_label": self.arg("column_label"),
                        "monitor_at": self.arg("monitor_at"),
                        "unit": self.arg("unit"),
                        "food": self.arg("food"),
                        "subject": self.arg("subject"),
                    }, cosmetic, eee, fire)
            elif path == "/api/document":
                payload, code = std_api.documents(water, food, self.arg("doc"), self.arg("on"), cosmetic, eee, fire)
            elif path == "/api/check":
                payload, code = std_api.check(
                    water, food, self.arg("pollutant"), self.arg("doc"), self.arg("value"), cosmetic, eee, fire,
                )
            else:
                payload, code = {"error": "没有这一页"}, 404
        finally:
            local_app.close_libs(conns)
        self.send_json(payload, code)
        local_app.log_call(self.folder, key["id"], path, self.arg("item") or self.arg("doc") or self.arg("pollutant") or summary, code)


CLIENT_CODE = ("serve.py", "local_app.py", "std_api.py", "apply_rule.py", "使用说明.md", "serve.bat", "serve.sh")
API_ONLY_HINT = (
    "当前只提供接口，没有打开管理页面。"
    "需要管理页面时，把本目录 config.json 里的 web 改成 true，填写 admin_password，保存后重新启动。"
)


def update_code(cfg, log=print, dest=None):
    root = Path(dest or HERE).resolve()
    have = {}
    for name in CLIENT_CODE:
        path = root / name
        if path.is_file():
            have[name] = sha256_file(path)
    try:
        raw, _headers = request(cfg["upstream"] + "/api/sync/code", cfg["key"], {
            "key": cfg["key"],
            "have": have,
            "client": "std-node/1",
        })
        manifest = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            manifest = json.loads(exc.read().decode("utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeError):
            manifest = {"ok": False, "error": "程序核对被拒绝"}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        _write_code_status(cfg, "", "暂时没有连上：" + str(exc))
        log("管理页暂时没有连上")
        return False
    if not manifest.get("ok"):
        _write_code_status(cfg, "", manifest.get("error") or "程序核对没有通过")
        log(manifest.get("error") or "程序核对没有通过")
        return False
    changed = False
    for item in manifest.get("files") or []:
        name = item.get("name") or ""
        if name not in CLIENT_CODE or name == "config.json" or not item.get("changed"):
            continue
        try:
            payload, headers = request(cfg["upstream"] + "/api/sync/code/" + quote(name), cfg["key"])
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            log(name + " 没有下载下来：" + str(exc))
            continue
        digest = sha256_file_bytes(payload)
        remote = item.get("sha256") or headers.get("X-Std-Sha256") or ""
        if not remote or remote != digest:
            log(name + " 校验不一致，没有替换")
            continue
        target = (root / name).resolve()
        if target.parent != root or target.name != name:
            continue
        tmp = target.with_suffix(target.suffix + ".new")
        tmp.write_bytes(payload)
        if sha256_file(tmp) != digest:
            tmp.unlink()
            log(name + " 写入后校验不一致，没有替换")
            continue
        os.replace(tmp, target)
        changed = True
        log(name + " 已更新")
    detail = "已更新" if changed else "未变化"
    _write_code_status(cfg, manifest.get("version") or "", detail)
    return changed


def _write_code_status(cfg, version, detail):
    write_json(cfg["data_dir"] / "code.json", {
        "version": version,
        "detail": detail,
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
    })


def restart_process():
    os.execv(sys.executable, [sys.executable] + sys.argv)


def sync_loop(cfg):
    while True:
        time.sleep(max(1, cfg["sync_hours"]) * 3600)
        if update_code(cfg):
            restart_process()
        sync_libraries(cfg)


def fill_admin_password(path, cfg):
    if not cfg["web"] or cfg["admin_password"]:
        return cfg
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        data = {}
    password = secrets.token_hex(4)
    user = str(data.get("admin_user") or cfg["admin_user"] or "admin").strip() or "admin"
    data["admin_password"] = password
    data["admin_user"] = user
    write_json(path, data)
    cfg["admin_password"] = password
    cfg["admin_user"] = user
    return cfg


def ensure_customer_config(path, token):
    path = Path(path)
    fresh = not path.is_file()
    if fresh:
        data = {
            "key": token,
            "keys": [],
            "host": "127.0.0.1",
            "port": 8766,
            "data_dir": "data",
            "upstream": "https://www.wangpluson.com/std",
            "sync_hours": 24,
            "web": True,
            "admin_user": "admin",
            "admin_password": "",
        }
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
        current = local_app.valid_subscription_token(str(data.get("key") or ""))
        extras = []
        for item in data.get("keys") or []:
            got = local_app.valid_subscription_token(item if isinstance(item, str) else "")
            if got and got not in extras:
                extras.append(got)
        if not current:
            data["key"] = token
        elif current != token and token not in extras:
            extras.append(token)
            data["keys"] = extras
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, data)
    return str(path)


def main():
    token = ""
    config_path = ""
    for arg in sys.argv[1:]:
        got = local_app.valid_subscription_token(arg)
        if got:
            token = got
        else:
            config_path = arg
    if not config_path:
        config_path = str(HERE / "config.json")
    if token:
        config_path = ensure_customer_config(config_path, token)
    if not Path(config_path).is_file():
        raise SystemExit("把订购秘钥交给智能体，由它在本目录执行 python serve.py STD-秘钥")
    cfg = load_config(config_path)
    if not cfg["key"]:
        raise SystemExit("config.json 里要填写订购秘钥")
    cfg = fill_admin_password(config_path, cfg)
    local_key = local_app.ensure_api_key(cfg["data_dir"])
    print("本地接口秘钥", local_key, flush=True)
    Handler.cfg = cfg
    Handler.folder = cfg["data_dir"]
    if update_code(cfg):
        print("管理页已更新，正在重新启动")
        restart_process()
    sync_libraries(cfg)
    thread = threading.Thread(target=sync_loop, args=(cfg,), daemon=True)
    thread.start()
    server = ThreadingHTTPServer((cfg["host"], cfg["port"]), Handler)
    print("本地接口 http://%s:%s" % (cfg["host"], cfg["port"]), flush=True)
    if cfg["web"]:
        print("管理页 http://%s:%s" % (cfg["host"], cfg["port"]), flush=True)
        print("管理页账号", cfg["admin_user"], flush=True)
        print("管理页密码", cfg["admin_password"], flush=True)
    else:
        print(API_ONLY_HINT, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
