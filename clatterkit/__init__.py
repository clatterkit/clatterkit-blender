"""Clatterkit sound browser for Blender's Video Sequencer and 3D view."""

# The same file runs in a child interpreter for HTTP transfers. Blender
# imports must follow the worker entry point and the bl_info literal.
# ruff: noqa: E402
bl_info = {
    "name": "Clatterkit",
    "author": "Clatterkit",
    "version": (1, 5, 1),
    "blender": (3, 6, 0),
    "location": "Video Sequencer or 3D View > Sidebar (N) > Clatterkit",
    "description": "Audition sound effects and place them at the playhead",
    "doc_url": "https://clatterkit.com/blender",
    "category": "Sequencer",
}

from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

SITE = "https://clatterkit.com"
# Blender removes bl_info from installed extensions, so keep the version.
VERSION = bl_info["version"]
USER_AGENT = "Clatterkit-Blender/" + ".".join(map(str, VERSION))
PAGE = 20


def _fetch(url, dest):
    # Run only in a child interpreter. No Blender objects or persistent threads.
    if url == SITE + "/account/me.php":
        with urllib.request.urlopen(url, timeout=15) as response:
            slug = json.load(response)["dl"]["daily"]["slug"]
        url = SITE + "/api/sounds/" + urllib.parse.quote(slug, safe="")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as response:
        with open(dest, "wb") as out:
            shutil.copyfileobj(response, out)


# The worker keeps OAuth credentials out of operator properties, command
# arguments, .blend files, and the saved/recent sound metadata.
def _private_json(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8") as f:
            json.dump(data, f)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _api(path, form=None, token=None):
    headers = {"User-Agent": USER_AGENT}
    body = None
    if form is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(form).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(SITE + path, data=body, headers=headers)
    with urllib.request.build_opener(_NoRedirect).open(req, timeout=18) as response:
        return json.loads(response.read() or b"{}")


def _authorize(signal):
    import base64
    import hashlib
    import secrets
    from http.server import BaseHTTPRequestHandler, HTTPServer

    # A unique public client per connection. Only listen on an ephemeral
    # loopback port and ignore requests unrelated to this browser session.
    client = _api(
        "/account/register",
        dict(client_name="Clatterkit for Blender", redirect_uris=["http://127.0.0.1/callback"]),
    )["client_id"]
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            args = dict(urllib.parse.parse_qsl(parsed.query))
            if (
                parsed.path != "/callback"
                or self.headers.get("Host") != host
                or not secrets.compare_digest(args.get("state", "").encode(), state.encode())
            ):
                self.send_error(404)
                return
            result.update(args)
            message = (
                "Return to Blender to finish signing in." if args.get("code") else "Sign-in cancelled."
            )
            page = (
                "<!doctype html><meta charset=utf-8><title>Clatterkit</title>"
                "<body style='background:#17191f;color:#fff;text-align:center;padding-top:25vh;font:18px system-ui'>"
                "<h2 style='color:#ff526e'>Clatterkit</h2>" + message
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.timeout = 0.5
        host = f"127.0.0.1:{server.server_port}"
        redirect = "http://" + host + "/callback"
        query = urllib.parse.urlencode(
            dict(
                client_id=client,
                redirect_uri=redirect,
                response_type="code",
                code_challenge_method="S256",
                code_challenge=challenge,
                state=state,
                scope="sounds favorites",
            )
        )
        _private_json(signal, SITE + "/account/authorize?" + query)
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline and signal.exists():
            server.handle_request()
    if not result.get("code"):
        raise SystemExit(4)
    return dict(
        grant_type="authorization_code",
        code=result["code"],
        code_verifier=verifier,
        client_id=client,
        redirect_uri=redirect,
    )


def _token_file(path, form, previous):
    try:
        pair = _api("/account/token", form)
    except urllib.error.HTTPError as error:
        if error.code == 400 and json.load(error).get("error") == "invalid_grant":
            if previous and path.exists() and json.loads(path.read_bytes()) == previous:
                path.unlink()
            raise SystemExit(5)
        raise
    if not pair["access_token"].startswith("ckp_at_") or not pair["refresh_token"].startswith("ckp_rt_"):
        raise ValueError("Invalid connection")
    new = dict(
        previous,
        client=form["client_id"],
        access=pair["access_token"],
        favorites="favorites" in pair.get("scope", "").split(),
        refresh=pair["refresh_token"],
        expires=time.time() + int(pair["expires_in"]) - 60,
    )
    _private_json(path, new)
    return new


def _account_worker(kind, path, signal, slug):
    if kind == "login":
        session = _token_file(path, _authorize(signal), {})
    elif path.exists():
        session = json.loads(path.read_bytes())
    else:
        raise SystemExit(5)
    if kind == "logout":
        path.unlink(missing_ok=True)
        for key in ("refresh", "access"):
            try:
                _api("/account/token?revoke=1", {"token": session[key]})
            except OSError:
                continue
        return

    def refresh():
        return _token_file(
            path,
            dict(grant_type="refresh_token", client_id=session["client"], refresh_token=session["refresh"]),
            session,
        )

    if session["expires"] <= time.time():
        session = refresh()
    endpoint = "/api/me"
    form = None
    if kind == "favorites":
        if not session.get("favorites"):
            raise SystemExit(7)
        endpoint = "/account/favs.php?app=1"
        form = json.loads(slug) or None
    if kind == "add":
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", slug):
            raise ValueError("Invalid sound")
        endpoint = f"/api/sounds/{slug}/download"
    try:
        response = _api(endpoint, form=form, token=session["access"])
    except urllib.error.HTTPError as error:
        if error.code != 401:
            raise
        session = refresh()
        response = _api(endpoint, form=form, token=session["access"])
    if kind == "favorites":
        _private_json(signal, response["results"])
    elif kind == "add":
        # The existing API describes costs in cost_note. Only follow known
        # no-charge responses. Any purchase must be made on the website.
        note = response.get("cost_note", "")
        if not note.startswith(
            ("Free with the account", "Free for this account.", "Free: it's the sound of the day.")
        ):
            raise SystemExit(6)
        link = response["download_url"]
        if not link.startswith(SITE + "/dl/"):
            raise ValueError("Unexpected download location")
        _fetch(link, signal)
    else:
        if not response.get("signed_in"):
            path.unlink(missing_ok=True)
            raise SystemExit(5)
        session.update(name=response.get("name") or "Account", pro=bool(response.get("pro")))
        _private_json(path, session)


if __name__ == "__main__" and "bpy" not in sys.modules:
    try:
        if len(sys.argv) == 3:
            _fetch(*sys.argv[1:])
        else:
            _, kind, path, signal, slug = sys.argv
            _account_worker(kind, Path(path), Path(signal), slug)
    except urllib.error.HTTPError as error:
        sys.exit({401: 3, 402: 6, 403: 3, 429: 2}.get(error.code, 1))
    except Exception:
        sys.exit(1)
    sys.exit(0)

import aud
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy.app.handlers import persistent

_job = _handle = _device = None
_rows = []
_library = {"saved": [], "recent": []}


# Keep slow catalog and scrolling requests independent of preview playback.
_aux = {}
_mini = {}
_attempted = set()
_remote = []
_more = None
_previous = None
_trim = {}
_popouts = set()
# Pop-outs opened from a 3D view, and the sound last attached to an object there.
_popouts_3d = set()
_attached = ""
_active_view = None
_play_origin = 0.0
_playing = ""
# Similar sounds offered by "Try another", and the ones this strip already had.
_alts = {}
# A newer version on the site, like "1.6.0". Looked up once, after the panel was opened.
_newer = ""
_seen = _asked = False


def _saved_rows():
    return _remote if _account.get("favorites") else _library["saved"]


def _sync_favorites(p, item=None):
    if not _account.get("favorites"):
        p.status = "Local favorites · sync needs website support"
        return
    change = {}
    if item:
        change = dict(id=item["id"], saved=not _saved(item))
    _start(p, SITE + "/account/favs.php?app=1", "favorites", change=change)


def _cancel_aux(*kinds):
    for kind in kinds or list(_aux):
        if kind in _aux:
            proc, tmp, pending_item = _aux.pop(kind)
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            tmp.unlink(missing_ok=True)
            if kind == "mini":
                _attempted.discard(pending_item["id"])
            elif kind == "version":
                _attempted.discard("version")


def _background(kind, url, item=None):
    if not _online() or kind in _aux or not url.startswith(SITE + "/"):
        return
    fd, filename = tempfile.mkstemp(dir=_folder(), suffix=".part")
    os.close(fd)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", __file__, url, filename],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
        _aux[kind] = (proc, Path(filename), item)
    except OSError:
        Path(filename).unlink(missing_ok=True)


def _read_shapes(path):
    data = json.loads(path.read_bytes())
    for item in data.get("freeSounds", []) + [s for pack in data.get("packs", []) for s in pack["sounds"]]:
        pk = item.get("pk", "")
        if item.get("slug") and isinstance(pk, str) and re.fullmatch("[a-z0-9]{80}", pk):
            _mini[item["slug"]] = [int(c, 36) / 35 for c in pk]


def _catalog():
    if "catalog" in _attempted:
        return
    _attempted.add("catalog")
    path = _folder() / "shapes.json"
    try:
        _read_shapes(path)
        if time.time() - path.stat().st_mtime < 86400:
            return
    except (OSError, ValueError, KeyError):
        pass
    _background("catalog", SITE + "/store.php")


def _finish_background(p):
    global _more, _newer
    if not _online():
        _cancel_aux()
        return
    for kind, (proc, tmp, item) in list(_aux.items()):
        if proc.poll() is None:
            continue
        del _aux[kind]
        try:
            if proc.returncode:
                raise ValueError("Request failed")
            if kind == "catalog":
                _read_shapes(tmp)
                tmp.replace(_folder() / "shapes.json")
            elif kind == "version":
                _newer = _newer_version(json.loads(tmp.read_bytes()))
                if _asked:
                    p.status = "" if _newer else "You have the newest version"
            elif kind == "more":
                data = json.loads(tmp.read_bytes())
                if data["offset"] == len(_rows):
                    _rows.extend(data["results"])
                    _more = data.get("next_offset")
            elif kind == "mini":
                values = _amplitudes(aud.Sound(str(tmp)))
                _mini[item["id"]] = values
                if item["length_seconds"] <= 22 and not _path(item, True).exists():
                    tmp.replace(_path(item, True))
        except Exception as exc:
            if kind == "more":
                p.status = "Scroll to retry loading more"
            elif kind == "version" and _asked:
                p.status = "Could not check for updates"
            print("Clatterkit", kind, exc)
        finally:
            tmp.unlink(missing_ok=True)
        _redraw()
    if not _rows or "catalog" in _aux or "mini" in _aux or not _views:
        return
    for item in _rows[p.first : p.first + max(v.get("count", 8) for v in _views.values())]:
        sid = item["id"]
        if sid in _mini or sid in _attempted or (_job and _job.get("item") == item):
            continue
        _attempted.add(sid)
        try:
            path = _path(item, True)
            if path.exists():
                _mini[sid] = _amplitudes(aud.Sound(str(path)))
                _redraw()
            else:
                _background("mini", item.get("preview_url") or "", item)
        except Exception:
            pass
        break


def _visible():
    return max(1, _views.get(_active_view, {}).get("count", 8))


def _scroll(p, step, count):
    p.first = max(0, min(p.first + step, len(_rows) - count))
    if _more is not None and not _previous and p.first + count + 5 >= len(_rows):
        _background("more", _search_url(p, _more))
    _redraw()


def _search_url(p, offset):
    args = dict(q=p.query.strip(), limit=PAGE, offset=offset, used_for="Blender video")
    if p.free_only:
        args["free"] = 1
    return SITE + "/api/search?" + urllib.parse.urlencode(args)


def _related(p):
    global _previous
    if _previous:
        rows, idx, first, total, more = _previous
        _previous = None
        _stop()
        _cancel()
        _show(p, rows, total, 0, more, idx)
        p.first = first
        return
    if not _rows or not _online():
        p.status = "Online access is off"
        return
    item = _rows[p.index]
    _previous = (_rows, p.index, p.first, p.total, _more)
    _stop()
    _cancel_aux("more")
    _start(
        p, SITE + "/api/sounds/" + urllib.parse.quote(item["id"], safe="") + "/similar?limit=25", "similar"
    )


def _cuts(item):
    return _trim.get(item["id"], (0.0, 1.0))


def _span(item, seconds, scene):
    start, end = _cuts(item)
    frames = max(1, round(seconds * scene.render.fps / scene.render.fps_base))
    lo = min(frames - 1, round(start * frames))
    hi = max(lo + 1, round(end * frames))
    return lo, hi - lo


def _amplitudes(sound):
    import numpy as np

    # Analyze the entire stream at low resolution, without storing full-rate samples.
    samples = sound.rechannel(1).resample(2000, False).data()
    values = [float(np.max(np.abs(chunk), initial=0)) for chunk in np.array_split(samples, 104)]
    maximum = max(max(values), 0.001)
    return [v / maximum for v in values]


def _peak(path, lo=0.0, hi=1.0):
    """Seconds from the start of the file to its loudest moment, inside the trimmed part."""
    import numpy as np

    rate = 2000
    samples = np.abs(aud.Sound(str(path)).rechannel(1).resample(rate, False).data()).ravel()
    start = int(lo * len(samples))
    part = samples[start : max(start + 1, int(hi * len(samples)))]
    top = float(part.max(initial=0))
    if top <= 0:
        return start / rate
    # Of several equally loud hits, the first one is the one to line up.
    return (start + int(np.argmax(part >= 0.95 * top))) / rate


def _is_playing(item):
    return bool(_handle) and _playing == item["id"]


def _in_3d(ctx):
    """Is this panel the one in a 3D view? There, sounds can go on objects."""
    if ctx.area and ctx.area.type == "VIEW_3D":
        return True
    return bool(ctx.window) and ctx.window.as_pointer() in _popouts_3d


def _floating(ctx):
    return (
        ctx.window
        and ctx.window.as_pointer() in _popouts
        and ctx.region
        and ctx.region.type == "WINDOW"
        and ctx.area.type == "INFO"
    )


def _expand(context):
    old = {w.as_pointer() for w in context.window_manager.windows}
    in_3d = _in_3d(context)
    bpy.ops.screen.area_dupli("INVOKE_DEFAULT")
    for win in context.window_manager.windows:
        if win.as_pointer() in old:
            continue
        area = win.screen.areas[0]
        _popouts.add(win.as_pointer())
        if in_3d:
            _popouts_3d.add(win.as_pointer())
        area.type = "INFO"
        space = area.spaces.active
        space.show_region_header = False
        area.tag_redraw()
        return


def _folder():
    return Path(bpy.utils.user_resource("DATAFILES", path="clatterkit", create=True))


def _read_library():
    global _library
    try:
        data = json.loads((_folder() / "library.json").read_text(encoding="utf8"))
        _library = {
            key: [item for item in data[key] if isinstance(item, dict) and item.get("id")]
            for key in ("saved", "recent")
        }
    except (OSError, ValueError, KeyError, TypeError):
        _library = {"saved": [], "recent": []}


def _remember(p, key, item):
    old = _library[key]
    updated = [r for r in old if r["id"] != item["id"]]
    if key == "recent" or len(old) == len(updated):
        updated.insert(0, item)
    _library[key] = updated[:50] if key == "recent" else updated
    path = _folder() / "library.json"
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(_library), encoding="utf8")
        tmp.replace(path)
    except OSError:
        p.status = "Could not save library to disk"


def _saved(item):
    return any(r["id"] == item["id"] for r in _saved_rows())


def _path(item, preview):
    sid = item["id"]
    fmt = item.get("format") or "mp3"
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", sid) or fmt not in ("mp3", "wav", "ogg", "flac"):
        raise ValueError("Invalid sound filename")
    return _folder() / (("preview-" if preview else "clatterkit-") + sid + "." + fmt)


_AREAS = {"SEQUENCE_EDITOR", "VIEW_3D"}
_account = {}
_ACCOUNT_TASKS = {"login", "logout", "refresh"}
_BUSY = _ACCOUNT_TASKS | {"add", "swap", "favorites"}


def _session_file():
    return _folder() / "session.json"


def _sync_account():
    global _account
    if not _session_file().exists():
        _remote.clear()
    try:
        data = json.loads(_session_file().read_bytes())
        _account = (
            dict(
                name=data.get("name", "Account"),
                pro=bool(data.get("pro")),
                favorites=data.get("favorites", False),
            )
            if data.get("refresh")
            else {}
        )
    except (OSError, ValueError, TypeError, AttributeError):
        _account = {}


def _can_add(item):
    return item["access"] == "free" or _account.get("pro", False)


def _premium(item):
    # Like the website: the crown marks a sound that really needs Pro right now.
    return item.get("access") == "all-access"


def _numbers(version):
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def _check_version():
    _attempted.add("version")
    _background("version", SITE + "/blender/index.json")


def _newer_version(listing):
    """The version on the site, if it is newer than this one and works in this Blender."""
    for entry in listing["data"]:
        # Blender 3.6 to 4.1 use the single file, which is always the same version.
        fits = bpy.app.version < (4, 2, 0) or _numbers(entry["blender_version_min"]) <= bpy.app.version
        if entry["id"] == "clatterkit" and fits and _numbers(entry["version"]) > VERSION:
            return ".".join(map(str, _numbers(entry["version"])))
    return ""


def _fetch_file(url, path):
    subprocess.run(
        [sys.executable, "-I", __file__, url, str(path)], stdin=subprocess.DEVNULL, timeout=40, check=True
    )


def _install_newer(version):
    """Put the new version where this one came from. False if that place does not have it yet."""
    import addon_utils

    if bpy.app.version < (4, 2, 0):
        with tempfile.TemporaryDirectory() as folder:
            new = Path(folder) / "clatterkit.py"
            _fetch_file(SITE + "/blender/clatterkit.py", new)
            code = new.read_text(encoding="utf8")
            compile(code, "clatterkit.py", "exec")
            if '"version": (%s)' % ", ".join(version.split(".")) not in code:
                return False
            old = Path(__file__).with_suffix(".part")
            shutil.copyfile(new, old)
            os.replace(old, __file__)
        addon_utils.disable(__name__)
        return bool(addon_utils.enable(__name__))

    repos = bpy.context.preferences.extensions.repos
    parts = __name__.split(".")
    home = SITE + "/blender/index.json"
    if parts[0] == "bl_ext":
        repo = next(r for r in repos if r.module == parts[1])
    else:
        # The old single file: move to the extension. It switches this one off when it starts.
        repo = next((r for r in repos if r.use_remote_url and r.remote_url == home), None)
        if not repo:
            repo = repos.new(name="Clatterkit", module="clatterkit", remote_url=home)
        repo.enabled = True
    module = repo.module
    manifest = Path(repo.directory) / "clatterkit" / "blender_manifest.toml"
    if repo.use_remote_url:
        index = list(repos).index(repo)
        bpy.ops.extensions.repo_sync(repo_index=index)
        bpy.ops.extensions.package_install(repo_index=index, pkg_id="clatterkit", enable_on_install=True)
    else:
        with tempfile.TemporaryDirectory() as folder:
            new = Path(folder) / "clatterkit.zip"
            _fetch_file(f"{SITE}/blender/clatterkit-{version}.zip", new)
            bpy.ops.extensions.package_install_files(
                filepath=str(new), repo=module, enable_on_install=True
            )
    found = re.search(r'^version = "(.+?)"', manifest.read_text(encoding="utf8"), re.M)
    return _numbers(found[1]) >= _numbers(version) and f"bl_ext.{module}.clatterkit" in (
        bpy.context.preferences.addons
    )


def _update():
    """Runs from its own timer: this add-on is switched off and replaced while it works."""
    version = _newer
    try:
        done = _install_newer(version)
        text = "Updated to " + version if done else "Get the new version on the site"
    except Exception as exc:
        print("Clatterkit update:", exc)
        done, text = False, "Could not update · get it on the site"
    p = getattr(bpy.context.window_manager, "clatterkit", None)
    if p:
        p.status = text
    if not done:
        bpy.ops.wm.url_open(url=SITE + "/blender/")


def _account_action(p, action):
    _stop()
    p.wall = False
    if action == "logout" and not _online():
        _session_file().unlink(missing_ok=True)
        _sync_account()
        p.status = "Signed out locally"
        return
    _start(p, SITE + "/account/", action)


def _menu(context):
    """Everything that isn't needed for every sound lives behind the three dots."""

    def menu(menu, ctx):
        layout = menu.layout
        if _account:
            layout.label(text=_account["name"], icon="USER")
            if _account.get("favorites"):
                _button(layout, "sync", "FILE_REFRESH", "Sync favorites")
            _button(layout, "refresh", "FILE_REFRESH", "Refresh account")
            layout.operator("wm.url_open", text="Manage account", icon="URL").url = SITE + "/account/"
            _button(layout, "logout", "X", "Sign out")
        else:
            _button(layout, "login", "USER", "Sign in")
        layout.separator()
        p = ctx.window_manager.clatterkit
        layout.prop(p, "free_only")
        layout.prop(p, "native", text="Standard Blender controls")
        _button(layout, "expand", "WINDOW", "Open in a new window")
        layout.operator("wm.url_open", text="Open clatterkit.com", icon="URL").url = SITE
        layout.separator()
        if _newer:
            _button(layout, "update", "IMPORT", "Update to " + _newer)
        else:
            mine = ".".join(map(str, VERSION))
            _button(layout, "check", "FILE_REFRESH", f"Check for updates (now {mine})")

    context.window_manager.popup_menu(menu, title="Clatterkit")


def _online():
    return getattr(bpy.app, "online_access", True)


def _stop():
    global _handle
    if _handle:
        _handle.stop()
    _handle = None


def _cancel():
    global _job
    if _job:
        proc, tmp = _job["proc"], _job["tmp"]
        _job = None
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        tmp.unlink(missing_ok=True)


@persistent
def _reset(*args):
    global _rows, _device, _focus, _drop
    global _previous, _more
    _previous = _more = None
    _trim.clear()
    _alts.clear()
    _popouts.clear()
    _popouts_3d.clear()
    _cancel_aux()
    _drop = None
    _focus = None
    _cancel()
    _stop()
    _device = None
    _rows = []
    _views.clear()


def _redraw():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type in _AREAS or window.as_pointer() in _popouts:
                area.tag_redraw()


def _start(p, url, kind, **metadata):
    global _job
    if not _online():
        p.status = "Online access is off"
        return
    if not url.startswith(SITE + "/"):
        p.status = "Sound unavailable"
        return
    _cancel()
    fd, filename = tempfile.mkstemp(dir=_folder(), suffix=".part")
    os.close(fd)
    try:
        args = [url, filename]
        if kind == "favorites":
            args = [kind, str(_session_file()), filename, json.dumps(metadata["change"])]
        elif kind in _ACCOUNT_TASKS or (kind in ("add", "swap") and _account):
            sid = metadata.get("item", {}).get("id", "")
            args = ["add" if kind == "swap" else kind, str(_session_file()), filename, sid]
        proc = subprocess.Popen(
            [sys.executable, "-I", __file__, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )
    except OSError:
        Path(filename).unlink(missing_ok=True)
        p.status = "Could not start transfer"
        return
    _job = dict(proc=proc, tmp=Path(filename), kind=kind, start=time.monotonic(), **metadata)
    p.status = {
        "favorites": "Syncing favorites…",
        "similar": "Finding similar sounds…",
        "alts": "Finding another sound…",
        "swap": "Downloading…",
        "login": "Preparing sign-in…",
        "refresh": "Refreshing account…",
        "logout": "Signing out…",
        "overview": "",
        "daily": "Finding today’s sound…",
        "search": "Searching…",
        "preview": "Loading preview…",
        "add": "Downloading…",
    }[kind]


def _tick():
    global _job, _handle
    if _popouts:
        _popouts.intersection_update(w.as_pointer() for w in bpy.context.window_manager.windows)
        _popouts_3d.intersection_update(_popouts)
    p = bpy.context.window_manager.clatterkit
    if _seen and "version" not in _attempted and _online():
        _check_version()
    _finish_background(p)
    if _handle:
        if _handle.status != aud.STATUS_PLAYING:
            _handle = None
        _redraw()
    if not _job:
        return 0.06 if _handle or _aux else 0.2
    job = _job
    code = job["proc"].poll()
    login = job["kind"] == "login"
    if login and not job.get("opened") and code is None and _online():
        try:
            url = json.loads(job["tmp"].read_bytes())
        except (OSError, ValueError):
            url = ""
        if url.startswith(SITE + "/account/authorize?"):
            job["opened"] = True
            job["auth_url"] = url
            try:
                bpy.ops.wm.url_open(url=url)
                p.status = "Finish sign-in in browser"
            except (RuntimeError, OSError):
                p.status = "Copy link to sign in"
            _redraw()
    if not _online() or time.monotonic() - job["start"] > (340 if login else 60):
        _cancel()
        p.status = "Transfer stopped" if not _online() else "Timed out · retry"
    elif code is None:
        return 0.06
    else:
        _job = None
        tmp = job["tmp"]
        try:
            if job["kind"] in _BUSY:
                _sync_account()
            if code:
                p.status = {
                    2: "Rate limit reached · try later",
                    3: "Account limit · check on site" if _account else "Sign in for more downloads",
                    4: "Sign-in cancelled or timed out",
                    5: "Session expired · sign in again",
                    6: "Purchase required · check on site",
                    7: "Reconnect to sync favorites",
                }.get(code, "Connection failed · retry")
                p.wall = code in (3, 6) and bool(_rows) and job["kind"] == "add"
            elif job["kind"] == "similar":
                items = json.loads(tmp.read_bytes())["results"]
                if p.free_only and p.tab == "search":
                    items = [r for r in items if r["access"] == "free"]
                _show(p, items, len(items), 0)
            elif job["kind"] == "alts":
                _alts.clear()
                _alts.update(origin=job["origin"], rows=json.loads(tmp.read_bytes())["results"], seen=set())
                _try_another(bpy.context, p, job["in_3d"])
            elif job["kind"] == "favorites":
                _remote[:] = json.loads(tmp.read_bytes())
                p.status = ""
                if p.tab == "saved":
                    _show(p, list(_remote), len(_remote), 0)
            elif job["kind"] in _ACCOUNT_TASKS:
                if job["kind"] == "logout":
                    _remote.clear()
                    if p.tab == "saved":
                        _browse(p)
                    p.status = "Signed out"
                else:
                    if _account.get("pro") and p.free_only:
                        p.free_only = False
                    if _account.get("favorites") and not _job:
                        _sync_favorites(p)
                    if not _job:
                        p.status = "Connected · " + _account["name"]
            elif job["kind"] == "daily":
                _show(p, [json.loads(tmp.read_bytes())["sound"]], 1, 0)
            elif job["kind"] == "search":
                data = json.loads(tmp.read_bytes())
                _show(p, data["results"], data["total"], job["offset"], data.get("next_offset"))
            else:
                if tmp.stat().st_size < 64 or aud.Sound(str(tmp)).length <= 0:
                    raise ValueError("Invalid audio")
                tmp.replace(job["path"])
                _use(p, job)
        except Exception as exc:
            print("Clatterkit:", exc)
            p.status = "Could not load sound or results"
        finally:
            tmp.unlink(missing_ok=True)
    _redraw()
    return 0.1


def _overview(p, item):
    """Use cached audio or preload a single short preview on explicit searches."""
    if p.wave_id == item["id"] or p.native or not _handler:
        return
    path = _path(item, True)
    if path.exists():
        p.waveform, p.wave_id = _wave(aud.Sound(str(path))), item["id"]
    elif (
        p.tab == "search"
        and _online()
        and 0 < (item.get("length_seconds") or 0) <= 22
        and item.get("preview_url")
    ):
        _start(p, item["preview_url"], "overview", item=item, path=path)


def _show(p, rows, total, offset, more=None, idx=0):
    global _rows, _more
    _cancel_aux("more", "mini")
    _more = more
    if rows and _online() and _handler:
        _catalog()
    p.wall = False
    p.first = 0
    _rows = rows
    p.offset, p.total, p.index = offset, total, idx
    p.status = (
        ""
        if rows
        else {"saved": "Star a sound to save it here", "recent": "Added sounds appear here"}.get(
            p.tab, "No matches · try another word"
        )
    )

    if rows:
        _overview(p, rows[idx])


def _browse(p, offset=0):
    global _previous
    _previous = None
    _stop()
    _cancel()
    _show(p, [], 0, 0)
    if p.tab != "search":
        rows = list(_saved_rows() if p.tab == "saved" else _library[p.tab])
        _show(p, rows if not p.native else rows[offset : offset + PAGE], len(rows), offset)
        if p.tab == "saved" and _account.get("favorites") and _online():
            _sync_favorites(p)
        return
    if not p.query.strip():
        p.status = ""
        return
    _start(p, _search_url(p, offset), "search", offset=offset)


def _changed(p, context):
    _browse(p)


def _volume(p, context):
    if _handle:
        _handle.volume = p.volume


class CK_Props(bpy.types.PropertyGroup):
    query: StringProperty(name="Search", description="Type keywords and press Enter", update=_changed)
    free_only: BoolProperty(name="Free only", default=True, update=_changed)
    tab: EnumProperty(
        items=[
            ("search", "Explore", "Search the catalog"),
            ("saved", "Saved", "Your starred sounds"),
            ("recent", "Recent", "Last 50 sounds added"),
        ],
        update=_changed,
    )
    volume: FloatProperty(name="Preview", subtype="FACTOR", default=0.7, min=0, max=1, update=_volume)
    first: IntProperty()
    native: BoolProperty(name="Standard controls")
    index: IntProperty()
    offset: IntProperty()
    total: IntProperty()
    wall: BoolProperty()
    status: StringProperty()
    waveform: StringProperty()
    wave_id: StringProperty()
    attach: BoolProperty(
        name="On the selected object",
        description="The sound comes from the object, and gets quieter as it moves away from the camera",
        default=True,
    )


def _seconds(sound):
    # Audaspace exposes sample frames, while Handle.position is in seconds.
    return sound.length / sound.specs[0]


def _wave(sound):
    global _peaks, _preview_seconds
    _preview_seconds = _seconds(sound)
    _peaks = _amplitudes(sound)
    return "".join("▁▂▃▄▅▆▇█"[round(7 * max(_peaks[i : i + 4]))] for i in range(0, 104, 4))


def _scene(context, in_3d=None):
    if _in_3d(context) if in_3d is None else in_3d:
        return context.scene
    # Blender 5.2 can show a sequencer scene independent of the 3D scene.
    return getattr(context.workspace, "sequencer_scene", None) or context.scene


def _strips(se):
    """The strips on screen: those of the open meta strip, or of the whole edit."""
    owner = se.meta_stack[-1] if se.meta_stack else se
    return owner.strips if hasattr(owner, "strips") else owner.sequences


def _active(context):
    """The selected object, also while posing or editing it."""
    layer = context.view_layer
    obj = layer.objects.active if layer else None
    return obj if obj and (obj.mode != "OBJECT" or obj.select_get()) else None


def _target(context, p):
    """Where a sound goes from the 3D view: (object, bone name), or nothing for the timeline."""
    obj = _active(context) if p.attach else None
    if not obj:
        return None, ""
    if obj.type == "SPEAKER" and "clatterkit_id" in obj:
        return (obj.parent, obj.parent_bone) if obj.parent else (None, "")
    bone = context.view_layer.objects.active.data.bones.active if obj.mode == "POSE" else None
    return obj, bone.name if bone else ""


def _linked(context, in_3d=None):
    """The selected strip or speaker and its sound id, when the sound came from Clatterkit."""
    if _in_3d(context) if in_3d is None else in_3d:
        obj = _active(context)
        if obj and not (obj.type == "SPEAKER" and "clatterkit_id" in obj):
            # The sound just attached to this object, so it can be changed without selecting it.
            last = context.view_layer.objects.get(_attached)
            obj = last if last and last.parent == obj and "clatterkit_id" in last else None
        return (obj, obj["clatterkit_id"]) if obj else (None, "")
    se = _scene(context, False).sequence_editor
    strip = se.active_strip if se else None
    if not strip or strip.type != "SOUND" or not strip.select or not strip.sound:
        return None, ""
    name = re.split(r"[\\/]", strip.sound.filepath)[-1]
    found = re.fullmatch(r"clatterkit-([a-zA-Z0-9_-]+)\.(?:mp3|wav|ogg|flac)", name)
    return (strip, found[1]) if found else (None, "")


def _project_file(p, path):
    """Saved projects get their own copy in a sounds folder beside the .blend."""
    if not bpy.data.filepath:
        return str(path)
    dest = Path(bpy.data.filepath).parent / "sounds" / path.name
    dest.parent.mkdir(exist_ok=True)
    if dest.exists() and dest.read_bytes() != path.read_bytes():
        p.status = "Conflicting file in sounds folder"
        return ""
    if not dest.exists():
        shutil.copyfile(path, dest)
    return bpy.path.relpath(str(dest))


def _load(filepath, mono):
    """Sounds on objects must be mono to have a place. Strips keep their own stereo copy."""
    for sound in bpy.data.sounds:
        if sound.filepath == filepath and sound.use_mono == mono and not sound.library:
            return sound
    sound = bpy.data.sounds.load(filepath, check_existing=False)
    sound.use_mono = mono
    return sound


_NOTHING = {True: "Select the object with the sound first", False: "Select a Clatterkit strip first"}


def _try_another(context, p, in_3d=None):
    """Replace the selected strip's or object's sound with the next similar one."""
    in_3d = _in_3d(context) if in_3d is None else in_3d
    strip, sid = _linked(context, in_3d)
    if not strip:
        p.status = _NOTHING[in_3d]
        return
    origin = strip.get("clatterkit_from") or sid
    if _alts.get("origin") != origin:
        url = SITE + "/api/sounds/" + urllib.parse.quote(origin, safe="") + "/similar?limit=25"
        _start(p, url, "alts", origin=origin, in_3d=in_3d)
        return
    seen = _alts["seen"]
    seen.add(sid)
    options = [item for item in _alts["rows"] if _can_add(item) and item["id"] != sid]
    fresh = [item for item in options if item["id"] not in seen]
    if options and not fresh:
        seen.clear()
        fresh = options
    if not fresh:
        p.status = "No similar sound found"
        return
    _request_swap(context, p, fresh[0], origin, in_3d)


def _request_swap(context, p, item, origin="", in_3d=None):
    in_3d = _in_3d(context) if in_3d is None else in_3d
    strip, sid = _linked(context, in_3d)
    if not strip or not _can_add(item):
        p.status = _NOTHING[in_3d]
        return
    p.wall = False
    _cancel()
    _stop()
    path = _path(item, False)
    job = dict(
        kind="swap",
        path=path,
        item=item,
        in_3d=in_3d,
        scene=_scene(context, in_3d).as_pointer(),
        blend=bpy.data.filepath,
        strip=strip.name,
        old=sid,
        origin=origin,
    )
    if path.exists() and path.stat().st_size >= 64:
        _use(p, job)
    else:
        _start(p, SITE + "/api/" if _account else item.get("download_url") or "", **job)


def _place(kind, scene=None):
    for window in bpy.context.window_manager.windows:
        if scene and window.scene != scene:
            continue
        for area in window.screen.areas:
            if area.type == kind and getattr(area.spaces.active, "view_type", "") != "PREVIEW":
                region = next((r for r in area.regions if r.type == "WINDOW"), None)
                if region:
                    return dict(window=window, area=area, region=region)
    return None


def _speaker_clip(speaker):
    """Blender plays a speaker through a sound clip in the Nonlinear Animation editor."""
    data = speaker.animation_data
    for track in data.nla_tracks if data else ():
        for clip in track.strips:
            if clip.type == "SOUND":
                return clip
    return None


def _give_sound(speaker, item, filepath, start, seconds, scene):
    speaker.name = speaker.data.name = item["name"][:60]
    speaker.data.sound = _load(filepath, True)
    speaker["clatterkit_id"] = item["id"]
    clip = _speaker_clip(speaker)
    clip.name = item["name"][:60]
    length = max(1, round(seconds * scene.render.fps / scene.render.fps_base))
    for _ in range(2):
        # Each end stops at the other one, so the second round settles both.
        clip.frame_start = start
        clip.frame_end = start + length


def _wake(speaker):
    """Without this Blender stays silent about the new sound until the file is reopened."""
    speaker.update_tag()
    speaker.data.update_tag()
    # Setting the parent again makes Blender rebuild what depends on what.
    inverse = speaker.matrix_parent_inverse.copy()
    speaker.parent = speaker.parent
    speaker.matrix_parent_inverse = inverse


def _undo_step(message):
    with bpy.context.temp_override(window=bpy.context.window_manager.windows[0]):
        bpy.ops.ed.undo_push(message=message)


def _cut_file(item, path):
    """A trimmed sound as its own file: sounds on objects always play whole."""
    lo, hi = _cuts(item)
    if (lo, hi) == (0, 1):
        return path
    dest = path.with_name("%s-cut-%d-%d.wav" % (path.stem, round(lo * 1000), round(hi * 1000)))
    if not dest.exists():
        sound = aud.Sound(str(path))
        seconds = _seconds(sound)
        rate, channels = (int(n) for n in sound.specs)
        tmp = dest.with_suffix(".part.wav")
        sound.limit(lo * seconds, hi * seconds).write(
            str(tmp), rate, channels, aud.FORMAT_S16, aud.CONTAINER_WAV, aud.CODEC_PCM
        )
        tmp.replace(dest)
    return dest


def _attach(p, job):
    """Put the sound on an object or bone, as a speaker that moves with it."""
    global _attached
    from mathutils import Matrix, Vector

    item = job["item"]
    scene = bpy.context.scene
    place = _place("VIEW_3D", scene)
    if not place:
        p.status = "Open a 3D view first"
        return
    layer = place["window"].view_layer
    target = layer.objects.get(job["object"])
    if not target or (job["bone"] and job["bone"] not in target.data.bones):
        p.status = "The object is gone · try again"
        return
    path = _cut_file(item, job["path"])
    filepath = _project_file(p, path)
    if not filepath:
        return
    seconds = _seconds(aud.Sound(str(path)))
    peak = round(_peak(path) * scene.render.fps / scene.render.fps_base) if job["hit"] else 0
    active = layer.objects.active
    mode = active.mode if active else "OBJECT"
    selected = [o for o in layer.objects if o.select_get()]
    before = set(scene.objects)
    speaker = None
    with bpy.context.temp_override(**place):
        # Only this operator makes the clip that plays the sound, and it needs Object mode.
        if mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        try:
            bpy.ops.object.speaker_add()
            speaker = next((o for o in scene.objects if o not in before), None)
            if speaker:
                _give_sound(speaker, item, filepath, job["frame"] - peak, seconds, scene)
                speaker["clatterkit_from"] = item["id"]
                if job["hit"]:
                    speaker["clatterkit_hit"] = peak
                speaker.parent = target
                speaker.rotation_euler = (0, 0, 0)
                speaker.matrix_parent_inverse = Matrix()
                if job["bone"]:
                    speaker.parent_type = "BONE"
                    speaker.parent_bone = job["bone"]
                    # Children of a bone sit at its tip: move back to where it starts.
                    speaker.location = (0, -target.data.bones[job["bone"]].length, 0)
                else:
                    corners = [Vector(c) for c in target.bound_box]
                    speaker.location = sum(corners, Vector()) / 8
                layer.update()
                if scene.camera:
                    # Full volume from where the camera is now, quieter when it gets farther away.
                    away = speaker.matrix_world.translation - scene.camera.matrix_world.translation
                    speaker.data.distance_reference = max(1, away.length)
        finally:
            for obj in layer.objects:
                if obj.select_get():
                    obj.select_set(False)
            for obj in selected:
                obj.select_set(True)
            layer.objects.active = active
            if mode != "OBJECT":
                bpy.ops.object.mode_set(mode=mode)
    if not speaker:
        p.status = "Could not add a sound here"
        return
    _wake(speaker)
    _attached = speaker.name
    _undo_step("Attach Clatterkit sound")
    _remember(p, "recent", item)
    if p.tab == "recent":
        _browse(p)
    p.status = ("Hit on frame %d · %s" if job["hit"] else "Plays from frame %d · %s") % (
        job["frame"],
        job["bone"] or target.name,
    )


def _swap_speaker(p, job):
    """Another sound from the same object, at the same moment."""
    global _attached
    item, path = job["item"], job["path"]
    scene = bpy.context.scene
    speaker, sid = _linked(bpy.context, True)
    clip = _speaker_clip(speaker) if speaker else None
    if (
        not clip
        or (speaker.name, sid) != (job["strip"], job["old"])
        or scene.as_pointer() != job["scene"]
        or bpy.data.filepath != job["blend"]
    ):
        p.status = "Selection changed · try again"
        return
    filepath = _project_file(p, path)
    if not filepath:
        return
    start, hit = round(clip.frame_start), speaker.get("clatterkit_hit")
    if hit is not None:
        peak = round(_peak(path) * scene.render.fps / scene.render.fps_base)
        start += hit - peak
        speaker["clatterkit_hit"] = peak
    sound = aud.Sound(str(path))
    _give_sound(speaker, item, filepath, start, _seconds(sound), scene)
    speaker["clatterkit_from"] = job["origin"] or item["id"]
    _wake(speaker)
    if speaker.parent:
        _attached = speaker.name
    _undo_step("Swap Clatterkit sound")
    _remember(p, "recent", item)
    if p.tab == "recent":
        _browse(p)
    _listen(p, item, sound)
    p.status = "Now: " + item["name"]


def _swap(p, job):
    """Change the sound inside the strip, so its volume, fades and effects stay."""
    item, path = job["item"], job["path"]
    place = _place("SEQUENCE_EDITOR")
    strip, sid = _linked(bpy.context, False)
    scene = _scene(bpy.context, False)
    if (
        not place
        or not strip
        or (strip.name, sid) != (job["strip"], job["old"])
        or scene.as_pointer() != job["scene"]
        or bpy.data.filepath != job["blend"]
    ):
        p.status = "Selection changed · try again"
        return
    se = scene.sequence_editor
    others = [s for s in _strips(se) if s != strip]
    channels = se.meta_stack[-1].channels if se.meta_stack else se.channels
    if strip.lock or channels[strip.channel].lock:
        p.status = "This strip is locked"
        return
    if len(getattr(strip, "retiming_keys", ())):
        p.status = "Reset the strip's speed first"
        return
    fps = scene.render.fps / scene.render.fps_base
    length = max(1, round(_seconds(aud.Sound(str(path))) * fps))
    old_start, old_end, channel = strip.frame_final_start, strip.frame_final_end, strip.channel
    hit = strip.get("clatterkit_hit")
    if hit is None:
        start, end = old_start, old_start + length
        # A strip that was cut short keeps its end, so it still fits the edit.
        if strip.frame_offset_end > 0:
            end = min(end, old_end)
    else:
        peak = round(_peak(path) * fps)
        start = round(strip.frame_start) + hit - peak
        end = start + length
    filepath = _project_file(p, path)
    if not filepath:
        return
    lo, hi = min(start, old_start), max(start + length, old_end)

    def free(a, b, ch):
        return not channels[ch].lock and not any(
            s.channel == ch and s.frame_final_start < b and s.frame_final_end > a for s in others
        )

    # Work on an empty channel: Blender pushes strips around when they overlap.
    spare = next((ch for ch in range(1, 129) if free(lo, hi, ch)), None)
    if spare is None:
        p.status = "No free channel here"
        return
    final = next((ch for ch in [channel, *range(channel + 1, 129)] if free(start, end, ch)), spare)
    strip.channel = spare
    strip.frame_offset_start = strip.frame_offset_end = 0
    strip.sound = _load(filepath, False)
    selected = [s for s in others if s.select]
    for other in selected:
        other.select = False
    with bpy.context.temp_override(**place):
        # Only a reload makes the strip take the new file's length.
        bpy.ops.sequencer.reload(adjust_length=True)
    for other in selected:
        other.select = True
    strip.frame_start = start
    if end < start + length:
        strip.frame_final_end = end
    strip.channel = final
    strip.name = item["name"][:60]
    strip["clatterkit_from"] = job["origin"] or item["id"]
    if hit is not None:
        strip["clatterkit_hit"] = peak
    with bpy.context.temp_override(**place):
        bpy.ops.ed.undo_push(message="Swap Clatterkit sound")
    _remember(p, "recent", item)
    if p.tab == "recent":
        _browse(p)
    _listen(p, item, aud.Sound(str(path)))
    p.status = "Now: " + item["name"] + ("" if final == channel else " · Ch %d" % final)


def _listen(p, item, sound):
    global _device, _handle, _playing, _play_origin
    _stop()
    try:
        if not _device:
            _device = aud.Device()
        _play_origin = 0.0
        _handle = _device.play(sound)
        _handle.volume = p.volume
        _playing = item["id"]
    except Exception as exc:
        # The strip is already changed: no sound output must not look like a failed swap.
        print("Clatterkit:", exc)
        _handle = None


def _use(p, job):
    global _device, _handle, _play_origin, _playing
    item, path = job["item"], job["path"]
    p.status = ""
    if job["kind"] == "swap":
        (_swap_speaker if job["in_3d"] else _swap)(p, job)
        return
    if job["kind"] == "overview":
        p.waveform, p.wave_id = _wave(aud.Sound(str(path))), item["id"]
        return
    if job["kind"] == "preview":
        _stop()
        sound = aud.Sound(str(path))
        if not _device:
            _device = aud.Device()
        lo, hi = _cuts(item)
        _play_origin = lo * _seconds(sound)
        _handle = _device.play(
            sound.limit(_play_origin, hi * _seconds(sound)) if (lo, hi) != (0, 1) else sound
        )
        _handle.volume = p.volume
        _playing = item["id"]
        if p.wave_id != item["id"]:
            p.waveform, p.wave_id = _wave(sound), item["id"]
        return
    scene = _scene(bpy.context, job["in_3d"])
    if scene.as_pointer() != job["scene"] or bpy.data.filepath != job["blend"]:
        p.status = "Project changed · click Add again"
        return
    if not 0 <= p.index < len(_rows) or _rows[p.index]["id"] != item["id"]:
        p.status = "Selection changed · click Add again"
        return
    if job["object"]:
        _attach(p, job)
        return
    done = bpy.ops.clatterkit.insert(
        index=p.index, frame=job["frame"], channel=job["channel"], hit=job["hit"], in_3d=job["in_3d"]
    )
    if done == {"FINISHED"}:
        # Added from a timer or another button, Blender makes no undo step by itself.
        _undo_step("Add Clatterkit sound")


def _request(context, p, item, preview, frame=None, channel=0, hit=False):
    p.wall = False
    if "mini" in _aux and _aux["mini"][2]["id"] == item["id"]:
        _cancel_aux("mini")
    if preview and _job and _job["kind"] == "overview" and _job["item"]["id"] == item["id"]:
        _job["kind"] = "preview"
        p.status = "Loading preview…"
        return
    _cancel()
    _stop()
    path = _path(item, preview)
    in_3d = _in_3d(context)
    # A sound dragged to a channel belongs on the timeline, wherever the panel is.
    target, bone = _target(context, p) if in_3d and not preview and not channel else (None, "")
    job = dict(
        path=path,
        item=item,
        in_3d=in_3d and not channel,
        object=target.name if target else "",
        bone=bone,
        scene=_scene(context, in_3d and not channel).as_pointer(),
        blend=bpy.data.filepath,
        frame=_scene(context).frame_current if frame is None else frame,
        channel=channel,
        hit=hit,
    )
    kind = "preview" if preview else "add"
    if path.exists() and path.stat().st_size >= 64:
        _use(p, dict(kind=kind, **job))
    else:
        url = (
            SITE + "/api/"
            if not preview and _account
            else item.get("preview_url" if preview else "download_url")
        )
        _start(p, url or "", kind, **job)


class CLATTERKIT_OT_insert(bpy.types.Operator):
    bl_idname = "clatterkit.insert"
    bl_label = "Insert Clatterkit sound"
    bl_options = {"INTERNAL"}
    index: IntProperty()
    frame: IntProperty()
    channel: IntProperty(default=0, min=0, max=128)
    hit: BoolProperty()
    in_3d: BoolProperty()

    def execute(self, context):
        p = context.window_manager.clatterkit
        if not 0 <= self.index < len(_rows):
            return {"CANCELLED"}
        item = _rows[self.index]
        if not _can_add(item):
            return {"CANCELLED"}
        scene = _scene(context, self.in_3d)
        if not self.in_3d and hasattr(context.workspace, "sequencer_scene") and not context.workspace.sequencer_scene:
            context.workspace.sequencer_scene = scene
        se = scene.sequence_editor or scene.sequence_editor_create()
        if se.meta_stack:
            p.status = "Exit the meta strip first"
            return {"CANCELLED"}
        strips = se.strips if hasattr(se, "strips") else se.sequences
        path = _path(item, False)
        start = self.frame
        skip, length = _span(item, _seconds(aud.Sound(str(path))), scene)
        if self.hit:
            # Start early, so the loudest moment is what lands on the playhead.
            peak = round(_peak(path, *_cuts(item)) * scene.render.fps / scene.render.fps_base)
            start -= max(0, peak - skip)
        end = start + length
        busy = {s.channel for s in strips if s.frame_final_start < end and s.frame_final_end > start}
        if self.channel and (self.channel in busy or se.channels[self.channel].lock):
            p.status = "Channel locked or occupied"
            return {"CANCELLED"}
        ch = self.channel or next(
            (i for i in range(1, 129) if i not in busy and not se.channels[i].lock), None
        )
        if ch is None:
            p.status = "No free channel at playhead"
            return {"CANCELLED"}
        filepath = _project_file(p, path)
        if not filepath:
            return {"CANCELLED"}
        strip = strips.new_sound(name=item["name"][:60], filepath=filepath, channel=ch, frame_start=start)
        if strip.sound.use_mono:
            # Blender reused the mono copy of a sound that is also on an object.
            strip.sound = _load(filepath, False)
        if _cuts(item) != (0, 1):
            strip.frame_start = start - skip
            strip.frame_final_start = start
            strip.frame_final_end = end
            strip.channel = ch
        for other in strips:
            other.select = other == strip
        strip.show_waveform = True
        if self.hit:
            strip["clatterkit_hit"] = peak
        se.active_strip = strip
        _remember(p, "recent", item)
        if p.tab == "recent":
            _browse(p)
        p.status = (
            "Hit lands on frame %d · Ch %d" % (self.frame, ch)
            if self.hit
            else "Added at frame %d · Ch %d" % (start, ch)
        )
        return {"FINISHED"}


class CLATTERKIT_OT_action(bpy.types.Operator):
    bl_idname = "clatterkit.action"
    bl_label = "Clatterkit"
    action: StringProperty()
    value: StringProperty()
    index: IntProperty(default=-1)

    @classmethod
    def description(cls, context, props):
        return {
            "login": "Connect your account in the browser",
            "logout": "Disconnect this Blender installation",
            "account": "Manage your account",
            "refresh": "Refresh your plan",
            "daily": "Try today’s free download without an account",
            "search": "Search the catalog",
            "save": "Toggle favorite",
            "stop": "Stop preview",
            "cancel": "Cancel transfer",
            "preview": "Play this preview",
            "select": "Show sound details",
            "add": "Add at the playhead on a free channel",
            "hit": "Line up the loudest moment with the playhead",
            "try": "Replace this sound with a similar one",
            "use": "Put the sound below in its place",
            "goes": "Choose where added sounds go",
            "update": "Install the new version now. Your project stays open",
            "later": "Hide this until Blender starts again",
            "check": "Look for a new version",
            "next": "Next page",
            "prev": "Previous page",
            "tag": "Search for " + props.value,
        }.get(props.action, "")

    def execute(self, context):
        global _newer, _asked
        p = context.window_manager.clatterkit
        a = self.action
        if _job and _job["kind"] in _BUSY and a != "cancel":
            return {"CANCELLED"}
        if a == "sync":
            _sync_favorites(p)
        elif a in _ACCOUNT_TASKS:
            _account_action(p, a)
        elif a == "account":
            _menu(context)
        elif a == "expand":
            _expand(context)
        elif a == "update":
            if not _online():
                p.status = "Online access is off"
            elif _newer:
                _stop()
                _cancel()
                p.status = "Updating…"
                # A moment later, so the message is on screen first.
                bpy.app.timers.register(_update, first_interval=0.2)
        elif a == "later":
            _newer = ""
        elif a == "check":
            _asked = True
            p.status = "Checking…" if _online() else "Online access is off"
            _check_version()
        elif a == "cancel":
            _cancel()
            _sync_account()
            p.status = ""
        elif a == "stop":
            _stop()
        elif a == "try":
            _try_another(context, p)
        elif a == "goes":
            p.attach = self.value == "object"
        elif a == "daily":
            p.query = ""
            _stop()
            _show(p, [], 0, 0)
            _start(p, SITE + "/account/me.php", "daily")
        elif a == "tag":
            if p.tab != "search":
                p.tab = "search"
            p.query = self.value
        elif a in ("search", "prev", "next"):
            _browse(p, max(0, p.offset + {"search": 0, "prev": -PAGE, "next": PAGE}[a]))
        elif 0 <= self.index < len(_rows):
            if p.index != self.index:
                _stop()
                _cancel()
                p.status = ""
            p.index = self.index
            item = _rows[p.index]
            if a == "select":
                _overview(p, item)
            elif a == "save":
                if _account.get("favorites"):
                    _sync_favorites(p, item)
                else:
                    _remember(p, "saved", item)
                if p.tab == "saved" and not _account.get("favorites"):
                    _browse(p, p.offset)
            elif a == "use":
                _request_swap(context, p, item)
            elif a == "preview" or (a in ("add", "hit") and _can_add(item)):
                try:
                    _request(context, p, item, a == "preview", hit=a == "hit")
                except Exception as exc:
                    print("Clatterkit:", exc)
                    p.status = "Could not open sound"
        _redraw()
        return {"FINISHED"}


def _button(layout, action, icon="NONE", text="", index=-1, value="", **opts):
    op = layout.operator("clatterkit.action", text=text, icon=icon, **opts)
    op.action, op.index, op.value = action, index, value


def _play(row, p, i):
    playing = i == p.index and _is_playing(_rows[i])
    _button(
        row, "stop" if playing else "preview", "CANCEL" if playing else "PLAY", index=i, depress=playing
    )


# Custom Sequencer sidebar. All geometry is in logical pixels from the top left.
# One triangle batch per redraw, with Blender's font renderer for the labels.

_ACCENT = "ff526e"
_TEXT = "e6e6e6"
_MUTED = "989898"
_BG = "232323"
_TILE = "303030"
_LINE = "404040"
_HOVER = "4a4a4a"
# Website crown path in its 24 × 24 view box, triangulated from the base.
_GOLD = "e0a526"
_CROWN = ((5, 19), (3, 7), (7.5, 11), (12, 4), (16.5, 11), (21, 7), (19, 19))
_crown_icon = 0


def _new_crown_icon():
    # Leave padding inside Blender's icon slot and flip to bottom-up coordinates.
    coords = bytearray()
    for a, b in zip(_CROWN, _CROWN[1:]):
        for x, y in ((12, 19), b, a):
            coords.extend((48 + round(x * 6), 48 + round((24 - y) * 6)))
    return bpy.app.icons.new_triangles(
        (240, 240), bytes(coords), bytes.fromhex(_GOLD + "ff") * (len(coords) // 2)
    )


_handler = _handler_3d = None
_keys = []
_views = {}
_focus = None
_failed = False
_peaks = []
_preview_seconds = 0


@lru_cache(maxsize=256)
def _rgb(value):
    return tuple(c / 255 for c in bytes.fromhex(value)) + (1.0,)


@lru_cache(maxsize=128)
def _corners(radius):
    n = min(12, max(3, int(radius)))
    return [
        (math.cos(i * math.pi / (2 * n)) * radius, math.sin(i * math.pi / (2 * n)) * radius)
        for i in range(n + 1)
    ]


class _Canvas:
    def __init__(self, region, scale):
        self.region = region
        self.ox = 0
        self.count = 8
        self.wide = False
        self.s = scale
        self.h = region.height / scale
        self.w = region.width / scale - 26
        self.verts, self.colors, self.labels, self.targets = [], [], [], []
        self.hover = _views.get(region.as_pointer(), {}).get("hover")
        self.mx = _views.get(region.as_pointer(), {}).get("mx", 0)

    def target(self, key, x, y, w, h):
        self.targets.append((key, x + self.ox, y, w, h))
        return self.hover == key

    def mesh(self, points, colors):
        self.verts.extend(((x + self.ox) * self.s, self.region.height - y * self.s) for x, y in points)
        self.colors.extend(colors)

    def polygon(self, pts, color):
        c = _rgb(color)
        triangles = []
        for i in range(1, len(pts) - 1):
            triangles.extend((pts[0], pts[i], pts[i + 1]))
        self.mesh(triangles, [c] * len(triangles))

    def rect(self, x, y, w, h, color, r=0):
        if w <= 0 or h <= 0:
            return
        if not r:
            self.polygon([(x, y), (x + w, y), (x + w, y + h), (x, y + h)], color)
            return
        r = min(r, w / 2, h / 2)
        pts = []
        arc = _corners(r)
        for cx, cy, dx, dy in [
            (x + w - r, y + h - r, 1, 1),
            (x + r, y + h - r, -1, 1),
            (x + r, y + r, -1, -1),
            (x + w - r, y + r, 1, -1),
        ]:
            for a, b in arc if dx == dy else reversed(arc):
                pts.append((cx + dx * a, cy + dy * b))
        # Feather one pixel at the perimeter to keep rounded controls smooth.
        self.polygon(pts, color)
        solid = _rgb(color)
        fade = solid[:3] + (0.0,)
        edges = []
        for a, b in pts:
            cx, cy = min(max(a, x + r), x + w - r), min(max(b, y + r), y + h - r)
            edges.append((a + (a - cx) * 0.66 / r, b + (b - cy) * 0.66 / r))
        for i in range(len(pts)):
            self.mesh(
                (pts[i - 1], pts[i], edges[i], pts[i - 1], edges[i], edges[i - 1]),
                (solid, solid, fade, solid, fade, fade),
            )

    def path(self, pts, color, width=1.6):
        c = _rgb(color)
        fade = c[:3] + (0.0,)
        for (x, y), (u, v) in zip(pts, pts[1:]):
            d = math.hypot(u - x, v - y)
            if not d:
                continue
            nx, ny = (v - y) / d, (x - u) / d
            half = max(0.1, width / 2 - 0.4)
            last = None
            for k, col in [(-half - 0.8, fade), (-half, c), (half, c), (half + 0.8, fade)]:
                a, b = (x + k * nx, y + k * ny), (u + k * nx, v + k * ny)
                if last:
                    e, f, old = last
                    self.mesh((e, f, a, f, b, a), (old, old, col, old, col, col))
                last = a, b, col

    def arc(self, x, y, r, color, width=1.6, start=0, end=360):
        n = max(8, int(r * abs(end - start) / 100))
        angles = [math.radians(start + (end - start) * i / n) for i in range(n + 1)]
        self.path([(x + r * math.cos(t), y + r * math.sin(t)) for t in angles], color, width)

    def label(self, x, y, text, size=13, color=_TEXT, bold=False, align="left", limit=None):
        import blf

        size = round(size * self.s)
        blf.size(0, size)
        text = str(text)
        if limit and blf.dimensions(0, text)[0] > limit * self.s:
            while text and blf.dimensions(0, text + "…")[0] > limit * self.s:
                text = text[:-1]
            text += "…"
        width = blf.dimensions(0, text)[0]
        left = (x + self.ox) * self.s - width * {"left": 0, "center": 0.5, "right": 1}[align]
        self.labels.append(
            (round(left), round(self.region.height - y * self.s - size * 0.35), text, size, color, bold)
        )
        return width / self.s

    def sound_name(self, x, y, item, size, color=_TEXT, bold=False, *, limit):
        if _premium(item):
            scale = size / 18
            crown = [(x + (a - 3) * scale, y + (b - 12) * scale) for a, b in _CROWN]
            self.polygon([(x + size / 2, y + 7 * scale), *crown], _GOLD)
            x += size + 5
            limit -= size + 5
        self.label(x, y, item["name"], size, color, bold, limit=limit)

    def flush(self):
        import gpu
        import blf
        from gpu_extras.batch import batch_for_shader

        shader = gpu.shader.from_builtin("SMOOTH_COLOR")
        batch = batch_for_shader(shader, "TRIS", {"pos": self.verts, "color": self.colors})
        prev = gpu.state.blend_get()
        try:
            gpu.state.blend_set("ALPHA")
            shader.bind()
            batch.draw(shader)
            for x, y, text, size, color, bold in self.labels:
                blf.size(0, size)
                blf.color(0, *_rgb(color))
                blf.position(0, x, y, 0)
                blf.draw(0, text)
                if bold:
                    blf.position(0, x + 1, y, 0)
                    blf.color(0, *_rgb(color)[:3], 0.65)
                    blf.draw(0, text)
        finally:
            gpu.state.blend_set(prev)

    def icon(self, name, x, y, color=_TEXT, scale=1):
        def path(*pts, width=1.65):
            self.path([(x + a * scale, y + b * scale) for a, b in pts], color, width * scale)

        def arc(a, b, r, start=0, end=360, width=1.6):
            self.arc(x + a * scale, y + b * scale, r * scale, color, width * scale, start, end)

        def dot(a, b, r):
            self.rect(
                x + (a - r) * scale, y + (b - r) * scale, 2 * r * scale, 2 * r * scale, color, r * scale
            )

        if name == "logo":
            arc(0, 0, 10, 42, 318, 3.8)
            for a, h in [(0, 8), (5, 5), (10, 3)]:
                self.rect(
                    x + (a - 1.5) * scale, y - h * scale / 2, 3 * scale, h * scale, color, 1.5 * scale
                )
        elif name == "search":
            arc(-1.5, -1.5, 5.6)
            path((2.5, 2.5), (7, 7), width=2)
        elif name == "star":
            pts = [
                (math.sin(i * math.pi / 5) * r, -math.cos(i * math.pi / 5) * r)
                for i, r in enumerate([8.6, 4.4] * 5 + [8.6])
            ]
            path(*pts)
        elif name == "time":
            arc(0, 0, 7)
            path((0, -4), (0, 0), (3, 2))
        elif name == "plus":
            path((-5, 0), (5, 0), width=2)
            path((0, -5), (0, 5), width=2)
        elif name == "close":
            path((-4, -4), (4, 4))
            path((4, -4), (-4, 4))
        elif name in {"left", "right"}:
            sign = 1 if name == "right" else -1
            path((-2 * sign, -5), (3 * sign, 0), (-2 * sign, 5))
        elif name == "play":
            self.polygon(
                [(x - 4 * scale, y - 6 * scale), (x + 6 * scale, y), (x - 4 * scale, y + 6 * scale)], color
            )
        elif name == "stop":
            self.rect(x - 5 * scale, y - 5 * scale, 10 * scale, 10 * scale, color, 1)
        elif name == "speaker":
            path((-7, -2), (-4, -2), (0, -5), (0, 5), (-4, 2), (-7, 2), (-7, -2))
            arc(0, 0, 4, -42, 42)
            arc(0, 0, 7, -42, 42)
        elif name == "Footsteps":
            for a, b, s in [(-4, -2, -1), (4, 2, 1)]:
                path(
                    (a - 2, b + 1),
                    (a - 2 + s, b - 3),
                    (a - 1 + s, b - 6),
                    (a + 1 + s, b - 6),
                    (a + 2 + s, b - 4),
                    (a + 2, b + 1),
                    (a - 2, b + 1),
                )
                path((a - 2, b + 4), (a + 2, b + 4), width=3)
        elif name == "Impact":
            path(
                (-5, 1),
                (-9, -4),
                (-3, -3),
                (-1, -10),
                (2, -3),
                (8, -6),
                (5, 0),
                (10, 3),
                (3, 4),
                (2, 9),
                (-2, 5),
                (-8, 7),
                (-5, 1),
            )
        elif name == "Whoosh":
            path((-9, -3), (2, -3))
            arc(2, -5.5, 2.5, -180, 90)
            path((-6, 1), (7, 1))
            arc(7, -1, 2, -160, 90)
            path((-9, 5), (1, 5))
            arc(1, 7, 2, -90, 165)
        elif name == "Rain":
            arc(-5, -1, 3.7, 90, 260)
            arc(-0.5, -3, 5.1, 197, 347)
            arc(5, -1, 3.7, -110, 90)
            path((-5, 2.7), (5, 2.7))
            for a in [-4, 0, 4]:
                path((a, 5), (a - 1, 8))
        elif name == "Animals":
            for a, b in [(-7, -2), (-3, -6), (3, -6), (7, -2)]:
                dot(a, b, 1.9)
            path((-6, 5), (-2, 0), (2, 0), (6, 5), (5, 8), (0, 7), (-5, 8), (-6, 5))
        elif name == "Ambience":
            arc(4, -5, 3)
            path((-10, 6), (-3, -5), (4, 6), (-10, 6))
            path((1, 1), (5, -1), (10, 6), (4, 6))
        elif name == "Interface":
            path((-7, -8), (8, -2), (2, 0), (7, 6), (4, 8), (-1, 2), (-3, 7), (-7, -8))
        elif name == "Music":
            path((-5, 5), (-5, -5), (7, -8), (7, 3))
            path((-5, -2), (7, -5))
            dot(-7, 6, 2.8)
            dot(5, 4, 2.8)
        elif name == "dots":
            for a in [-5, 0, 5]:
                dot(a, 0, 1.4)


_CATEGORIES = [
    ("Footsteps", "ffac80"),
    ("Impact", "ff7388"),
    ("Whoosh", "72cbff"),
    ("Rain", "9d9aff"),
    ("Animals", "f0c470"),
    ("Ambience", "70debb"),
    ("Interface", "89aeff"),
    ("Music", "e193f7"),
]


_HINTS = {
    "hit": "Puts the loudest moment on the playhead",
    "similar": "Find sounds like this one",
    "try": "Swap it for a similar sound",
    "use": "Put the sound below in its place",
    "save": "Keep it in Saved",
    "in": "Drag to trim the start",
    "out": "Drag to trim the end",
    "volume": "Preview volume",
    "native": "Account and settings",
    "select": "Click to listen",
    "update": "Installs it now, your project stays open",
    "later": "Hide until Blender starts again",
    "goes:object": "The sound comes from this object",
    "goes:timeline": "The sound is a strip in the sequencer",
}
# The last message and what the mouse was on then: it stays until the mouse moves to something else.
_note = ["", None]
_ROW = 24
_PLAYER = 94
_FOOT = 23


def _text_button(ui, key, x, y, w, text, accent=False):
    hot = ui.target(key, x, y, w, 22)
    color = ("ff7088" if hot else _ACCENT) if accent else (_HOVER if hot else _LINE)
    ui.rect(x, y, w, 22, color, 4)
    ui.label(x + w / 2, y + 11, text, 12, "1a0d11" if accent else _TEXT, align="center", limit=w - 6)


def _top(ui, p):
    """Search, tabs, and one slim line for whatever needs attention."""
    w = ui.w
    ui.rect(1, 0, w - 1, ui.h, _BG)
    editing = _focus and _focus["region"] == ui.region.as_pointer()
    hover = ui.target("input", 8, 8, w - 40, 26)
    ui.rect(8, 8, w - 40, 26, _ACCENT if editing else (_HOVER if hover else _LINE), 5)
    ui.rect(9, 9, w - 42, 24, "1b1b1b", 4)
    ui.icon("search", 21, 21, _MUTED, 0.72)
    value = _focus["text"] if editing else p.query
    if editing:
        pos = _focus["cursor"]
        value = value[:pos] + "│" + value[pos:]
        if _focus["all"] and _focus["text"]:
            ui.rect(30, 13, w - 84, 16, "6b3843", 2)
    ui.label(32, 21, value or "Search sounds", 12, _TEXT if value else _MUTED, limit=w - 88)
    if value or _rows:
        hot = ui.target("clear", w - 54, 8, 22, 26)
        ui.icon("close", w - 43, 21, _TEXT if hot else _MUTED, 0.75)
    hot = ui.target("native", w - 30, 8, 24, 26)
    ui.icon("dots", w - 18, 21, _TEXT if hot else _MUTED, 0.85)
    x = 9
    for name, tab in [("Explore", "search"), ("Saved", "saved"), ("Recent", "recent")]:
        hot = ui.hover == "tab:" + tab
        size = ui.label(x, 49, name, 12, _TEXT if p.tab == tab or hot else _MUTED)
        ui.target("tab:" + tab, x - 5, 38, size + 10, 22)
        if p.tab == tab:
            ui.rect(x, 59, size, 1.5, _ACCENT)
        x += size + 14
    if _rows:
        ui.label(w - 10, 49, f"{p.total:,}", 11, _MUTED, align="right")
    y = 66
    if _previous:
        hot = ui.target("back", 8, y, w - 16, 22)
        ui.label(9, y + 11, "‹  Back to results", 12, _TEXT if hot else _MUTED)
        y += 24
    if not _online():
        ui.label(9, y + 11, "Turn on Preferences › System › Online Access", 11, "f4bb7d", limit=w - 18)
        y += 24
    if _newer and _online():
        _text_button(ui, "update", w - 92, y, 60, "Update", True)
        hot = ui.target("later", w - 28, y, 20, 22)
        ui.icon("close", w - 18, y + 11, _TEXT if hot else _MUTED, 0.7)
        ui.label(9, y + 11, f"Version {_newer} is out", 12, limit=w - 106)
        y += 28
    if _job and _job["kind"] == "login":
        if _job.get("auth_url"):
            _text_button(ui, "copy_link", w - 140, y, 70, "Copy link")
        _text_button(ui, "cancel", w - 66, y, 58, "Cancel")
        ui.label(9, y + 11, "Signing in…", 12, limit=w - 155)
        y += 28
    if p.wall and _rows:
        half = (w - 20) / 2
        if not _account:
            _text_button(ui, "login", 8, y, half, "Sign in", True)
        _text_button(ui, "web", 8 if _account else 12 + half, y, w - 16 if _account else half, "Get it on the site")
        y += 28
    in_3d = _in_3d(bpy.context)
    if in_3d:
        target, bone = _target(bpy.context, p)
        name = (bone or target.name) if target else ("No object selected" if p.attach else "Object")
        half = (w - 16) / 2
        ui.rect(8, y, w - 16, 22, "1b1b1b", 4)
        for key, text, left, on in [
            ("goes:object", name, 8, bool(target)),
            ("goes:timeline", "Timeline", 8 + half, not target),
        ]:
            hot = ui.target(key, left, y, half, 22)
            if on:
                ui.rect(left + 1, y + 1, half - 2, 20, _LINE, 3)
            ui.label(left + half / 2, y + 11, text, 12, _TEXT if on or hot else _MUTED, False, "center", half - 12)
        y += 28
    strip, sid = _linked(bpy.context)
    if strip:
        left = w - 88
        _text_button(ui, "try", left, y, 80, "Try another")
        if _rows and _rows[min(p.index, len(_rows) - 1)]["id"] != sid:
            left -= 60
            _text_button(ui, "use:" + str(min(p.index, len(_rows) - 1)), left, y, 56, "Use this")
        ui.rect(8, y + 3, 2, 16, _ACCENT)
        ui.label(15, y + 11, strip.name, 12, limit=left - 22)
        y += 28
    return y


def _foot(ui, p):
    """One line: what just happened, or what the thing under the mouse does. Volume on the right."""
    y = ui.h - _FOOT / 2
    hover = ui.hover or ""
    if p.status != _note[0]:
        _note[:] = [p.status, hover]
    key = hover.partition(":")[0]
    in_3d = _in_3d(bpy.context)
    hint = _HINTS.get(hover) or _HINTS.get(key, "")
    if key == "add":
        target = _target(bpy.context, p)[0] if in_3d else None
        hint = f"Starts at the playhead, on {target.name}" if target else "Adds it at the playhead"
    elif key == "wave":
        hint = "Click to listen" if in_3d else "Click to listen, drag to a channel"
    text = p.status if p.status and (not hint or hover == _note[1]) else hint
    if not text:
        text = "Loading…" if "more" in _aux else ("Space to play  ·  ↑ ↓ to browse" if _rows else "")
    if not _rows and (p.tab != "search" or p.query.strip()):
        text = ""  # already said in the middle of the empty list
    busy = _job and _job["kind"] not in ("preview", "overview", "login")
    if busy:
        hot = ui.target("cancel", ui.w - 28, y - 10, 22, 20)
        ui.icon("close", ui.w - 17, y, _TEXT if hot else _MUTED, 0.75)
    elif _rows:
        left = ui.w - 50
        hot = ui.target("volume", left, y - 10, 42, 20)
        ui.icon("speaker", left - 10, y, _MUTED, 0.6)
        ui.rect(left, y - 1, 42, 2, _HOVER, 1)
        ui.rect(left, y - 1, 42 * p.volume, 2, _TEXT if hot else _MUTED, 1)
        ui.rect(left - 3 + 42 * p.volume, y - 3, 6, 6, _TEXT if hot else _MUTED, 3)
    ui.label(9, y, text, 11, "ffb0bd" if p.wall else _MUTED, limit=ui.w - (40 if busy else 84 if _rows else 18))


def _home(ui, p, y):
    w = ui.w
    if ui.target("daily", 8, y, w - 16, _ROW):
        ui.rect(8, y, w - 16, _ROW, _TILE, 4)
    ui.icon("star", 20, y + 12, _ACCENT, 0.7)
    ui.label(34, y + 12, "Sound of the day", 12)
    y += _ROW + 4
    half = (w - 16) / 2
    for idx, (title, color) in enumerate(_CATEGORIES):
        x = 8 + (idx % 2) * half
        top = y + (idx // 2) * _ROW
        if ui.target("tag:" + title.lower(), x, top, half, _ROW):
            ui.rect(x, top, half, _ROW, _TILE, 4)
        ui.icon(title, x + 12, top + 12, _MUTED, 0.68)
        ui.label(x + 26, top + 12, title, 12, limit=half - 30)
    y += (len(_CATEGORIES) + 1) // 2 * _ROW + 14
    for idx, item in enumerate(_library["recent"][:10]):
        if not idx:
            if y + 2 * _ROW > ui.h - _FOOT:
                break
            ui.label(9, y, "Recent", 11, _MUTED)
            y += 10
        if y + _ROW > ui.h - _FOOT:
            break
        hot = ui.target("recent:" + str(idx), 8, y, w - 16, _ROW)
        if hot:
            ui.rect(8, y, w - 16, _ROW, _TILE, 4)
        ui.icon("play", 19, y + 12, _TEXT if hot else _MUTED, 0.75)
        ui.sound_name(32, y + 12, item, 12, limit=w - 82)
        ui.label(w - 14, y + 12, f"{item['length_seconds']:.1f}", 11, _MUTED, align="right")
        y += _ROW


def _player(ui, p, y, i):
    """The chosen sound in three lines: name, waveform, buttons."""
    w = ui.w
    item = _rows[i]
    playing = _is_playing(item)
    loaded = p.wave_id == item["id"] and _peaks
    duration = _preview_seconds if loaded else item["length_seconds"]
    pos = _handle.position + _play_origin if playing else 0
    lo, hi = _cuts(item)
    ui.rect(0, y, w, 1, "171717")
    saved = _saved(item)
    hot = ui.target("save:" + str(i), w - 28, y + 3, 22, 20)
    ui.icon("star", w - 17, y + 13, "ffc466" if saved else (_TEXT if hot else _MUTED), 0.78)
    if saved:
        ui.rect(w - 20, y + 10.5, 6, 6, "ffc466", 3)
    right = w - 32
    if (lo, hi) != (0, 1):
        hot = ui.target("reset", right - 34, y + 3, 36, 20)
        right -= ui.label(right, y + 13, "Reset", 11, _TEXT if hot else "ff8fa1", align="right") + 8
        info = f"{lo * duration:.1f}–{hi * duration:.1f} s"
    elif playing:
        info = f"{pos:.1f} / {duration:.1f} s"
    else:
        free = item["access"] == "free"
        cc0 = item.get("license", {}).get("id") == "CC0-1.0"
        info = f"{'CC0' if cc0 else ('Beta' if free else 'Pro')}  ·  {duration:.1f} s"
    right -= ui.label(right, y + 13, info, 11, _MUTED, align="right") + 8
    ui.sound_name(9, y + 13, item, 12, limit=right - 9)
    x, width, top, tall = 9, w - 18, y + 25, 34
    middle = top + tall / 2
    hot = ui.target("wave", x, top, width, tall)
    if loaded:
        count = min(len(_peaks), int(width // 3))
        step = width / count
        for n in range(count):
            amplitude = max(_peaks[n * len(_peaks) // count : (n + 1) * len(_peaks) // count])
            bar = max(1.5, (tall - 4) * amplitude**0.7)
            color = _ACCENT if playing and n / count <= pos / max(0.01, duration) else "9c9c9c"
            if hot and n / count <= (ui.mx - x) / width:
                color = "ffa0b2" if playing else "d0d0d0"
            if n / count < lo or n / count > hi:
                color = _LINE
            ui.rect(x + n * step, middle - bar / 2, step - 1, bar, color)
        if playing:
            ui.rect(x + width * pos / max(0.01, duration), top, 1.5, tall, _ACCENT)
    else:
        ui.rect(x, middle - 0.5, width, 1, _LINE)
        if _job and _job["kind"] in {"preview", "overview"}:
            ui.label(w / 2, middle - 9, "Loading…", 11, _MUTED, align="center")
    if loaded and not item.get("preview_is_excerpt"):
        near = hot or ui.hover in ("in", "out")
        for key, frac in [("in", lo), ("out", hi)]:
            edge = x + frac * width
            over = ui.target(key, edge - 6, top, 12, tall)
            if near or (lo, hi) != (0, 1):
                ui.rect(edge - 1, top, 2, tall, _TEXT if over else _ACCENT)
                ui.rect(edge - 3, middle - 5, 6, 10, _TEXT if over else _ACCENT, 2)
    if loaded and ui.hover == "hit:" + str(i):
        first = round(lo * len(_peaks))
        span = range(first, max(first + 1, round(hi * len(_peaks))))
        loudest = max(_peaks[n] for n in span if n < len(_peaks))
        mark = next(n for n in span if _peaks[n] >= 0.95 * loudest)
        ui.rect(x + width * (mark + 0.5) / len(_peaks) - 1, top, 2, tall, _TEXT)
    y += 65
    hot = ui.target("play:" + str(i), 8, y, 26, 22)
    ui.rect(8, y, 26, 22, _HOVER if hot else _LINE, 4)
    ui.icon("stop" if playing else "play", 21, y + 11, _TEXT, 0.85)
    if _can_add(item):
        on_object = _in_3d(bpy.context) and _target(bpy.context, p)[0]
        choices = [
            ("add:" + str(i), "Attach" if on_object else "Add", 1),
            ("hit:" + str(i), "Attach on hit" if on_object else "Add on hit", 1.5),
        ]
    else:
        choices = [("web", "See it on the site", 2.5)]
    choices.append(("similar", "Back" if _previous else "Similar", 0.95))
    share = (w - 46 - 4 * (len(choices) - 1)) / sum(c[2] for c in choices)
    left = 38
    for n, (key, text, size) in enumerate(choices):
        _text_button(ui, key, left, y, size * share, text, not n)
        left += size * share + 4


def _list(ui, p, y, bottom, i):
    w = ui.w
    count = max(1, int((bottom - y) / _ROW))
    ui.count = count
    start = min(max(0, p.first), max(0, len(_rows) - count))
    wave = 46 if w >= 250 else 0
    for j in range(start, min(start + count, len(_rows))):
        item = _rows[j]
        mid = y + _ROW / 2
        active = j == i
        hover = ui.target(f"select:{j}", 6, y, w - 12, _ROW) or ui.hover in (f"play:{j}", f"add:{j}")
        if active or hover:
            ui.rect(6, y, w - 12, _ROW, _LINE if active else _TILE, 4)
        hot = ui.target(f"play:{j}", 6, y, 22, _ROW)
        playing = active and _is_playing(item)
        color = _ACCENT if playing else (_TEXT if hot or active else _MUTED)
        ui.icon("stop" if playing else "play", 17, mid, color, 0.75)
        ui.sound_name(30, mid, item, 12, _TEXT if active or hover else "cfcfcf", limit=w - 94 - wave)
        peaks = (_peaks if p.wave_id == item["id"] else _mini.get(item["id"])) if wave else None
        if peaks:
            bars = wave // 3
            for k in range(bars):
                part = peaks[k * len(peaks) // bars : (k + 1) * len(peaks) // bars]
                h = max(1.5, 12 * max(part) ** 0.72)
                ui.rect(w - 58 - wave + k * 3, mid - h / 2, 2, h, _MUTED if active or hover else "6a6a6a")
        ui.label(w - 30, mid, f"{item['length_seconds']:.1f}", 11, _MUTED, align="right")
        if _can_add(item):
            hot = ui.target(f"add:{j}", w - 28, y, 22, _ROW)
            ui.icon("plus", w - 17, mid, _ACCENT if hot else _MUTED, 0.8)
        y += _ROW
    total = min(200, p.total) if p.tab == "search" else p.total
    if total > count:
        tall = count * _ROW
        size = max(12, tall * count / total)
        ui.rect(w - 4, y - tall + (tall - size) * start / (total - count), 2, size, "5a5a5a", 1)


def _results(ui, p, y):
    i = min(p.index, len(_rows) - 1)
    if not ui.wide:
        top = ui.h - _FOOT - _PLAYER
        _list(ui, p, y, top - 4, i)
        _player(ui, p, top, i)
        return
    _player(ui, p, y + 4, i)
    line, top = "", y + _PLAYER + 26
    for word in _rows[i].get("description", "").split() + [""]:
        if len(line) + len(word) > int((ui.w - 18) / 6.4) or not word:
            ui.label(9, top, line, 12, _MUTED, limit=ui.w - 18)
            top += 18
            line = ""
        line += word + " "
    _foot(ui, p)
    left = ui.w
    ui.ox = left + 1
    ui.w = ui.full - ui.ox
    _list(ui, p, 8, ui.h - 8, i)
    ui.ox, ui.w = 0, left


def _shortcut(context, event):
    p = context.window_manager.clatterkit
    if _focus or not _rows or (_job and _job["kind"] in _BUSY):
        return {"PASS_THROUGH"}
    count = _visible()
    if event.type.startswith("WHEEL"):
        _scroll(p, 3 if event.type == "WHEELDOWNMOUSE" else -3, count)
        return {"FINISHED"}
    i = p.index
    if event.type in {"UP_ARROW", "DOWN_ARROW"}:
        i = max(0, min(i + (1 if event.type == "DOWN_ARROW" else -1), len(_rows) - 1))
        first = max(i - count + 1, min(i, p.first))
        _scroll(p, first - p.first, count)
    playing = event.type == "SPACE" and (_handle or (_job and _job["kind"] == "preview"))
    action = ("stop" if _handle else "cancel") if playing else "preview"
    bpy.ops.clatterkit.action(action=action, index=i)
    return {"FINISHED"}


def _custom(context):
    if _floating(context) and not _failed:
        return True
    return (
        _handler is not None
        and not _failed
        and context.region
        and context.region.type == "UI"
        and context.area
        and context.area.type in _AREAS
        and getattr(context.region, "active_panel_category", None) == "Clatterkit"
        and context.region.width >= 200
        and context.region.height >= 220
        and not context.window_manager.clatterkit.native
    )


def _draw_browser():
    global _failed
    ctx = bpy.context
    if not _custom(ctx):
        return
    try:
        p = ctx.window_manager.clatterkit
        r = ctx.region
        scale = min(max(0.75, ctx.preferences.system.ui_scale), r.width / 246, r.height / 270)
        ui = _Canvas(r, scale)
        if _floating(ctx):
            ui.w = ui.full = r.width / scale
            ui.rect(0, 0, ui.w, ui.h, _BG)
            if ui.w >= 620 and _rows:
                ui.wide = True
                ui.w = min(340, ui.full * 0.45)
        y = _top(ui, p)
        if _rows:
            _results(ui, p, y)
        elif p.tab == "search" and not p.query.strip():
            _home(ui, p, y)
        else:
            ui.label(ui.w / 2, y + 36, p.status, 12, _MUTED, False, "center", ui.w - 20)
        if not ui.wide:
            _foot(ui, p)
        ui.flush()
        _views[r.as_pointer()] = dict(
            hover=ui.hover, mx=ui.mx, targets=ui.targets, scale=scale, count=ui.count
        )
    except Exception:
        import traceback

        traceback.print_exc()
        _failed = True
        ctx.area.tag_redraw()


def _hit(context, event):
    region = context.region
    view = _views.get(region.as_pointer())
    if not view:
        return None, 0
    x = event.mouse_region_x / view["scale"]
    y = (region.height - event.mouse_region_y) / view["scale"]
    for key, left, top, w, h in reversed(view["targets"]):
        if left <= x <= left + w and top <= y <= top + h:
            return key, (x - left) / w
    return None, 0


_drop = None
_drop_handler = None
_float_handler = None


def _drop_at(context, event):
    """Blender's view coordinates are frames horizontally and channels vertically."""
    window = context.window
    screen = context.screen
    mx, my = event.mouse_x, event.mouse_y
    if _floating(context):
        if 0 <= mx < window.width and 0 <= my < window.height:
            return None
        owner = window.parent
        if not owner or owner.workspace.sequencer_scene != window.workspace.sequencer_scene:
            return None
        mx += window.x - owner.x
        my += owner.y + owner.height - window.y - window.height
        screen = owner.screen
    for area in screen.areas:
        if area.type != "SEQUENCE_EDITOR" or area.spaces.active.view_type == "PREVIEW":
            continue
        for r in area.regions:
            if r.type != "WINDOW":
                continue
            x, y = mx - r.x, my - r.y
            if 0 <= x < r.width and 0 <= y < r.height - 22 * context.preferences.system.ui_scale:
                frame, lane = r.view2d.region_to_view(x, y)
                if 1 <= lane < 129:
                    return r.as_pointer(), round(frame), math.floor(lane)
    return None


def _available(scene, frame, end, channel):
    se = scene.sequence_editor
    if not se:
        return True
    if se.meta_stack or se.channels[channel].lock:
        return False
    strips = se.strips if hasattr(se, "strips") else se.sequences
    return not any(
        s.channel == channel and s.frame_final_start < end and s.frame_final_end > frame for s in strips
    )


def _drop_end(scene, p, item, frame):
    seconds = (
        _preview_seconds
        if p.wave_id == item["id"] and not item.get("preview_is_excerpt")
        else item["length_seconds"]
    )
    return frame + _span(item, seconds, scene)[1]


def _draw_drop():
    ctx = bpy.context
    r = ctx.region
    if not _drop or _drop[0] != r.as_pointer() or not _rows:
        return
    _, frame, ch = _drop
    p = ctx.window_manager.clatterkit
    item = _rows[p.index]
    scene = _scene(ctx)
    end = _drop_end(scene, p, item, frame)
    valid = _can_add(item) and _available(scene, frame, end, ch)
    x, y = r.view2d.view_to_region(frame, ch + 0.09, clip=False)
    right, top = r.view2d.view_to_region(end, ch + 0.91, clip=False)
    ui = _Canvas(r, 1)
    w, h = max(3, min(right, r.width) - x), max(6, top - y)
    color = "65e5be" if valid else "ff526e"
    ui.rect(x, r.height - top, w, h, color, 4)
    ui.rect(x + 2, r.height - top + 2, w - 4, h - 4, "183932" if valid else "46202b", 3)
    peaks = _peaks if p.wave_id == item["id"] else _mini.get(item["id"], [])
    if w > 16 and peaks:
        lo, hi = _cuts(item)
        peaks = peaks[round(lo * len(peaks)) : round(hi * len(peaks))] or peaks
        step = (right - x - 8) / len(peaks)
        for n, v in enumerate(peaks):
            if n * step + 8 > w:
                break
            height = max(1, (h - 12) * v**0.7)
            ui.rect(
                x + 4 + n * step, r.height - top + (h - height) / 2, min(3, max(1, step - 1)), height, color
            )
    label = f"Frame {frame}   ·   Ch {ch}" if valid else "Locked or occupied"
    if not _can_add(item):
        label = "Pro required"
    left = max(0, min(x, r.width - 176))
    above = max(2, r.height - top - 33)
    ui.rect(left, above, 174, 28, _BG, 6)
    ui.label(left + 12, above + 14, label, 13, color, True)
    ui.flush()


def _drag_event(op, context, event):
    global _drop
    p = context.window_manager.clatterkit
    if (
        event.type in {"WINDOW_DEACTIVATE", "RIGHTMOUSE", "ESC"}
        or not _rows
        or p.index >= len(_rows)
        or _rows[p.index]["id"] != op.sid
        or _scene(context).as_pointer() != op.scene_ptr
    ):
        _drop = None
        _redraw()
        return {"CANCELLED"}
    if event.type not in {"MOUSEMOVE", "LEFTMOUSE"}:
        return {"RUNNING_MODAL"}
    op.dragging |= math.hypot(event.mouse_x - op.x, event.mouse_y - op.y) > 5 * op.scale
    if op.dragging:
        _drop = _drop_at(context, event)
        _redraw()
    if event.type != "LEFTMOUSE" or event.value != "RELEASE":
        return {"RUNNING_MODAL"}
    target, _drop = _drop, None
    _redraw()
    item = _rows[p.index]
    if not op.dragging:
        loaded = p.wave_id == item["id"]
        if op.row_drag:
            bpy.ops.clatterkit.action(action="preview", index=p.index)
            return {"FINISHED"}
        if not _is_playing(item):
            bpy.ops.clatterkit.action(action="preview", index=p.index)
        if loaded and _handle:
            lo, hi = _cuts(item)
            _handle.position = max(0, min(op.fraction, hi - 0.001) - lo) * _preview_seconds
    elif target:
        _, frame, channel = target
        if not _can_add(item):
            p.status = "Sign in with Pro to add this sound"
            return {"CANCELLED"}
        scene = _scene(context)
        end = _drop_end(scene, p, item, frame)
        if not _available(scene, frame, end, channel):
            p.status = "Channel locked or occupied"
            return {"CANCELLED"}
        try:
            _request(context, p, item, False, frame, channel)
        except Exception as exc:
            print("Clatterkit:", exc)
            p.status = "Could not place sound"
            return {"CANCELLED"}
    return {"FINISHED"}


class CLATTERKIT_OT_pointer(bpy.types.Operator):
    bl_idname = "clatterkit.pointer"
    bl_label = "Browse Clatterkit sounds"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return _custom(context)

    def invoke(self, context, event):
        self.mode = "idle"
        return self.route(context, event)

    def route(self, context, event):
        global _focus, _active_view
        _active_view = context.region.as_pointer()
        if event.type in {"UP_ARROW", "DOWN_ARROW", "SPACE", "WHEELDOWNMOUSE", "WHEELUPMOUSE"}:
            return _shortcut(context, event)
        key, fraction = _hit(context, event)
        r = context.region
        hovering = self.mode == "hover"
        if event.type == "MOUSEMOVE":
            view = _views.get(r.as_pointer())
            if view and (key != view["hover"] or key == "wave"):
                view.update(hover=key, mx=event.mouse_region_x / view["scale"])
                r.tag_redraw()
            if not hovering and view:
                self.mode = "hover"
                context.window_manager.modal_handler_add(self)
                return {"RUNNING_MODAL"}
            return {"RUNNING_MODAL"} if hovering else {"PASS_THROUGH"}
        if not key:
            return {"CANCELLED"} if _floating(context) else {"PASS_THROUGH"}
        p = context.window_manager.clatterkit
        action, _, value = key.partition(":")
        if action == "copy_link" and _job and _job.get("auth_url"):
            context.window_manager.clipboard = _job["auth_url"]
            p.status = "Paste in your browser"
            r.tag_redraw()
            return {"FINISHED"}
        if _job and _job["kind"] in _BUSY and action != "cancel":
            return {"CANCELLED"}
        r.tag_redraw()
        if action in ("login", "account"):
            bpy.ops.clatterkit.action(action=action)
            return {"FINISHED"}
        if action == "expand":
            _expand(context)
            return {"FINISHED"}
        if action in ("back", "similar"):
            _related(p)
            _redraw()
            return {"FINISHED"}
        if action == "reset":
            _stop()
            _trim.pop(_rows[p.index]["id"], None)
            _redraw()
            return {"FINISHED"}
        if action in ("in", "out"):
            _stop()
            self.mode = action
            self.bounds = next((x, w) for k, x, y, w, h in _views[r.as_pointer()]["targets"] if k == "wave")
            self.scale = _views[r.as_pointer()]["scale"]
            if not hovering:
                context.window_manager.modal_handler_add(self)
            return {"RUNNING_MODAL"}
        if action == "input":
            _focus = dict(region=r.as_pointer(), text=p.query, cursor=len(p.query), all=bool(p.query))
            self.mode = "input"
            if not hovering:
                context.window_manager.modal_handler_add(self)
            return {"RUNNING_MODAL"}
        if action == "volume":
            p.volume = fraction
            self.mode = "volume"
            self.bounds = next(
                (x, w) for k, x, y, w, h in _views[r.as_pointer()]["targets"] if k == "volume"
            )
            self.scale = _views[r.as_pointer()]["scale"]
            if not hovering:
                context.window_manager.modal_handler_add(self)
            return {"RUNNING_MODAL"}
        if action == "native":
            # Open it on release: under a pressed button, the first entry would be chosen at once.
            self.mode = "menu"
            if not hovering:
                context.window_manager.modal_handler_add(self)
            return {"RUNNING_MODAL"}
        if action == "clear":
            if p.tab != "search":
                p.tab = "search"
            p.query = ""
        elif action == "tab":
            p.tab = value
        elif action == "free":
            p.free_only = not p.free_only
        elif action == "scroll":
            p.first = int(value)
        elif action == "recent":
            p.tab = "recent"
            bpy.ops.clatterkit.action(action="preview", index=int(value))
        elif action == "web":
            url = _rows[p.index].get("page_url", "")
            if url.startswith(SITE + "/sound/"):
                bpy.ops.wm.url_open(url=url)
        elif action in ("wave", "select"):
            self.row_drag = action == "select"
            if self.row_drag:
                bpy.ops.clatterkit.action(action="select", index=int(value))
            self.mode = "wave"
            self.sid = _rows[p.index]["id"]
            self.x, self.y = event.mouse_x, event.mouse_y
            self.fraction = fraction
            self.scene_ptr = _scene(context).as_pointer()
            self.scale = context.preferences.system.ui_scale
            self.dragging = False
            if not hovering:
                context.window_manager.modal_handler_add(self)
            return {"RUNNING_MODAL"}
        else:
            index = int(value) if action in ("play", "save", "select", "add", "hit", "use") else -1
            if action == "play":
                action = "stop" if index == p.index and _is_playing(_rows[index]) else "preview"
            bpy.ops.clatterkit.action(action=action, index=index, value=value)
        return {"FINISHED"}

    def modal(self, context, event):
        global _focus
        if self.mode == "hover":
            r = context.region
            if (
                not _custom(context)
                or event.type == "WINDOW_DEACTIVATE"
                or not (
                    r.x <= event.mouse_x < r.x + r.width - (0 if _floating(context) else 25)
                    and r.y <= event.mouse_y < r.y + r.height
                )
            ):
                return {"FINISHED", "PASS_THROUGH"}
            if event.type == "MOUSEMOVE":
                return self.route(context, event)
            if event.value == "PRESS" and event.type in {
                "SPACE",
                "UP_ARROW",
                "DOWN_ARROW",
                "WHEELDOWNMOUSE",
                "WHEELUPMOUSE",
            }:
                _shortcut(context, event)
                return {"RUNNING_MODAL"}
            if event.type == "LEFTMOUSE" and event.value == "PRESS":
                result = self.route(context, event)
                return {"FINISHED", "PASS_THROUGH"} if "PASS_THROUGH" in result else result
            return {"PASS_THROUGH"}
        if self.mode == "wave":
            return _drag_event(self, context, event)
        if self.mode == "menu":
            if event.type == "LEFTMOUSE" and event.value == "RELEASE":
                if _custom(context) and _hit(context, event)[0] == "native":
                    _menu(context)
                return {"FINISHED"}
            return {"CANCELLED"} if event.type in {"ESC", "WINDOW_DEACTIVATE"} else {"RUNNING_MODAL"}
        if not _custom(context):
            _focus = None
            return {"CANCELLED"}
        p = context.window_manager.clatterkit
        context.region.tag_redraw()
        if self.mode in ("in", "out"):
            if not _rows or p.index >= len(_rows):
                return {"CANCELLED"}
            if event.type == "MOUSEMOVE":
                x, w = self.bounds
                frac = min(1, max(0, (event.mouse_region_x / self.scale - x) / w))
                item = _rows[p.index]
                lo, hi = _cuts(item)
                gap = min(1, max(0.04, 0.05 / max(0.001, _preview_seconds)))
                _trim[item["id"]] = (
                    (min(hi - gap, frac), hi) if self.mode == "in" else (lo, max(lo + gap, frac))
                )
                _redraw()
            if event.type in {"LEFTMOUSE", "ESC", "WINDOW_DEACTIVATE"}:
                return {"FINISHED"}
            return {"RUNNING_MODAL"}
        if self.mode == "volume":
            if event.type == "MOUSEMOVE":
                x, w = self.bounds
                p.volume = (event.mouse_region_x / self.scale - x) / w
                return {"RUNNING_MODAL"}
            if event.type in {"LEFTMOUSE", "ESC", "WINDOW_DEACTIVATE"}:
                return {"FINISHED"}
            return {"RUNNING_MODAL"}
        f = _focus
        if not f or event.type in {"WINDOW_DEACTIVATE", "ESC", "RIGHTMOUSE"}:
            _focus = None
            return {"CANCELLED"}
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            _focus = None
            return {"PASS_THROUGH", "FINISHED"}
        if event.value != "PRESS":
            return {"RUNNING_MODAL"}
        key = event.type
        text, pos = f["text"], f["cursor"]
        if key in {"RET", "NUMPAD_ENTER"}:
            _focus = None
            if p.tab != "search":
                p.tab = "search"
            p.query = text.strip()
            return {"FINISHED"}
        if key == "A" and (event.ctrl or event.oskey):
            f["all"] = True
            return {"RUNNING_MODAL"}
        if key in {"HOME", "END", "LEFT_ARROW", "RIGHT_ARROW"}:
            pos = {
                "HOME": 0,
                "END": len(text),
                "LEFT_ARROW": max(0, pos - 1),
                "RIGHT_ARROW": min(len(text), pos + 1),
            }[key]
        elif key in {"BACK_SPACE", "DEL"}:
            if f["all"]:
                text, pos = "", 0
            elif key == "BACK_SPACE" and pos:
                text, pos = text[: pos - 1] + text[pos:], pos - 1
            elif key == "DEL":
                text = text[:pos] + text[pos + 1 :]
        else:
            char = (
                context.window_manager.clipboard
                if key == "V" and (event.ctrl or event.oskey)
                else event.unicode
            )
            if not char or not char.isprintable():
                return {"RUNNING_MODAL"}
            if f["all"]:
                text, pos = "", 0
            text, pos = (text[:pos] + char + text[pos:])[:96], min(96, pos + len(char))
        f.update(text=text, cursor=pos, all=False)
        return {"RUNNING_MODAL"}


def _register_browser():
    global _handler, _handler_3d, _failed, _drop_handler, _float_handler
    _failed = False
    if bpy.app.background or bpy.app.version < (4, 2, 0):
        return
    kc = bpy.context.window_manager.keyconfigs.addon
    if not kc:
        return
    km = kc.keymaps.new(name="Window")
    events = [("LEFTMOUSE", "PRESS"), ("MOUSEMOVE", "ANY")]
    events.extend(
        (key, "PRESS") for key in ("SPACE", "UP_ARROW", "DOWN_ARROW", "WHEELUPMOUSE", "WHEELDOWNMOUSE")
    )
    for event, value in events:
        _keys.append((km, km.keymap_items.new("clatterkit.pointer", event, value, head=True)))
    _float_handler = bpy.types.SpaceInfo.draw_handler_add(_draw_browser, (), "WINDOW", "POST_PIXEL")
    _drop_handler = bpy.types.SpaceSequenceEditor.draw_handler_add(_draw_drop, (), "WINDOW", "POST_PIXEL")
    _handler = bpy.types.SpaceSequenceEditor.draw_handler_add(_draw_browser, (), "UI", "POST_PIXEL")
    _handler_3d = bpy.types.SpaceView3D.draw_handler_add(_draw_browser, (), "UI", "POST_PIXEL")


def _unregister_browser():
    global _handler, _handler_3d, _focus, _drop_handler, _drop, _float_handler
    if _float_handler is not None:
        bpy.types.SpaceInfo.draw_handler_remove(_float_handler, "WINDOW")
        _float_handler = None
    _drop = None
    if _drop_handler is not None:
        bpy.types.SpaceSequenceEditor.draw_handler_remove(_drop_handler, "WINDOW")
        _drop_handler = None
    if _handler is not None:
        bpy.types.SpaceSequenceEditor.draw_handler_remove(_handler, "UI")
        _handler = None
    if _handler_3d is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_handler_3d, "UI")
        _handler_3d = None
    for km, kmi in _keys:
        km.keymap_items.remove(kmi)
    _keys.clear()
    _views.clear()
    _focus = None


class _Panel:
    bl_region_type = "UI"
    bl_category = "Clatterkit"
    bl_label = "Clatterkit"
    bl_options = {"HIDE_HEADER"}

    def draw(self, context):
        global _seen
        _seen = True
        p = context.window_manager.clatterkit
        if _custom(context):
            self.layout.separator()
            return
        col = self.layout.column()
        if _newer and _online():
            row = col.row(align=True)
            _button(row, "update", "IMPORT", "Update to " + _newer)
            _button(row, "later", "X")
        if _account:
            _button(col, "account", "USER", _account["name"])
        else:
            _button(col, "login", "USER", "Sign in to Clatterkit")
        if p.native:
            col.prop(
                p, "native", text="Standard controls · click to return", toggle=True, icon="PREFERENCES"
            )
        tabs = col.row(align=True)
        tabs.enabled = not _job or _job["kind"] not in _BUSY
        tabs.prop(p, "tab", expand=True)
        if not _online():
            box = col.box()
            box.label(text="Online access is off", icon="INFO")
            box.label(text="Preferences › System › Network")
        if p.tab == "search":
            row = col.row(align=True)
            row.enabled = tabs.enabled
            row.prop(p, "query", text="", icon="VIEWZOOM")
            _button(row, "search", "FILE_REFRESH")
            row = col.row()
            row.enabled = tabs.enabled
            row.prop(p, "free_only")
            if p.total:
                row.label(text="1 sound" if p.total == 1 else f"{p.total} sounds")
            if _rows and not p.query.strip():
                _button(col, "search", "BACK", "Browse categories")
            if not p.query.strip() and not _rows:
                daily = col.row()
                _button(daily, "daily", "SOLO_ON", "Sound of the day")
                col.label(text="Search by keyword or try a category")
                grid = col.grid_flow(columns=2, align=True)
                for tag, icon in [
                    ("Footsteps", "ARMATURE_DATA"),
                    ("Impact", "FORCE_FORCE"),
                    ("Whoosh", "FORCE_WIND"),
                    ("Rain", "MOD_FLUID"),
                    ("Animals", "MONKEY"),
                    ("Ambience", "WORLD"),
                    ("Interface", "MOUSE_LMB"),
                    ("Music", "SOUND"),
                ]:
                    _button(grid, "tag", icon, tag, value=tag.lower())
        in_3d = _in_3d(context)
        target, bone = _target(context, p) if in_3d else (None, "")
        if in_3d:
            row = col.row(align=True)
            name = bone or (target.name if target else "selected object")
            _button(row, "goes", "OBJECT_DATA", "On " + name, value="object", depress=p.attach)
            _button(row, "goes", "SEQUENCE", "On timeline", value="timeline", depress=not p.attach)
            if p.attach and not target:
                col.label(text="Nothing selected: sounds go on the timeline", icon="INFO")
        strip = _linked(context)[0]
        if strip:
            row = col.box().row(align=True)
            row.label(text=strip.name, icon="SOUND")
            _button(row, "try", "FILE_REFRESH", "Try another")
        if p.status:
            row = col.row(align=True)
            row.label(text=p.status, icon="TIME" if _job else "INFO")
            if _job:
                _button(row, "cancel", "X")
        if p.wall and _rows:
            link = _rows[p.index].get("page_url", "")
            if link.startswith(SITE + "/sound/"):
                col.operator("wm.url_open", text="Download via browser", icon="URL").url = link
            if p.tab == "search":
                _button(col, "daily", "SOLO_ON", "Try sound of the day")
        if not _rows:
            return

        i = min(p.index, len(_rows) - 1)
        item = _rows[i]
        box = col.box()
        row = box.row(align=True)
        row.label(text=item["name"], icon_value=_crown_icon if _premium(item) else 0)
        _button(row, "save", "SOLO_ON" if _saved(item) else "SOLO_OFF", index=i, emboss=False)
        free = item["access"] == "free"
        fmt = item.get("format", "mp3").upper()
        kind = (item.get("type") or item.get("kind") or "").title()
        license_name = (
            "CC0" if item.get("license", {}).get("id") == "CC0-1.0" else ("Beta" if free else "Pro")
        )
        box.label(text=f"{kind}   ·   {item['length_seconds']:.2f} s   ·   {fmt}   ·   {license_name}")
        if p.wave_id == item["id"]:
            wave = box.row()
            wave.alignment = "CENTER"
            wave.label(text=p.waveform)
        else:
            box.label(text="Play to see waveform", icon="SOUND")
        row = box.row(align=True)
        _play(row, p, i)
        if _can_add(item):
            _button(row, "add", "ADD", "Attach" if target else "Add", i)
        elif item.get("page_url", "").startswith(SITE + "/"):
            row.operator("wm.url_open", text="View Pro sound", icon="URL").url = item["page_url"]
        if _can_add(item):
            row = box.row(align=True)
            _button(row, "hit", "SNAP_ON", "Attach on hit" if target else "Add on hit", i)
            if strip:
                _button(row, "use", "UV_SYNC_SELECT", "Use this", i)
        box.prop(p, "volume", slider=True, icon="SPEAKER")
        listing = col.column(align=True)
        for n, sound in enumerate(_rows if len(_rows) > 1 else []):
            row = listing.row(align=True)
            _play(row, p, n)
            _button(
                row,
                "select",
                text=sound["name"],
                index=n,
                depress=n == i,
                icon_value=_crown_icon if _premium(sound) else 0,
            )
            if _can_add(sound):
                _button(row, "add", "ADD", index=n)
            else:
                _button(row, "select", "LOCKED", index=n)
        if p.total > PAGE:
            row = col.row(align=True)
            left = row.row()
            left.enabled = p.offset > 0
            _button(left, "prev", "TRIA_LEFT")
            page = row.row()
            page.alignment = "CENTER"
            page.label(text=f"{p.offset + 1} – {p.offset + len(_rows)} of {p.total}")
            right = row.row()
            right.enabled = p.offset + len(_rows) < p.total
            _button(right, "next", "TRIA_RIGHT")
        if not bpy.data.filepath:
            col.label(text="Save project for local copies", icon="FILE_FOLDER")


class CLATTERKIT_PT_panel(_Panel, bpy.types.Panel):
    bl_space_type = "SEQUENCE_EDITOR"


class CLATTERKIT_PT_view3d(_Panel, bpy.types.Panel):
    bl_space_type = "VIEW_3D"


classes = (
    CK_Props,
    CLATTERKIT_OT_insert,
    CLATTERKIT_OT_action,
    CLATTERKIT_OT_pointer,
    CLATTERKIT_PT_panel,
    CLATTERKIT_PT_view3d,
)


def register():
    global _crown_icon
    if __name__ != "clatterkit" and "clatterkit" in bpy.context.preferences.addons:
        # Installed as an extension over the old single-file add-on: keep only the new one.
        import addon_utils

        old = sys.modules.get("clatterkit")
        if old:
            # Version 1.4 frees its icon when switched off, which can crash Blender 4.2.
            old._crown_icon = 0
        addon_utils.disable("clatterkit", default_set=True)
    if not bpy.app.background:
        # No window, no icon: Blender 4.2 crashes on closing when one was made without a window.
        _crown_icon = _crown_icon or _new_crown_icon()
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.clatterkit = bpy.props.PointerProperty(type=CK_Props)
    _read_library()
    _sync_account()
    _register_browser()
    bpy.app.handlers.load_pre.append(_reset)
    bpy.app.timers.register(_tick, persistent=True)


def unregister():
    # The crown icon is left alone: releasing it can crash Blender 4.2.
    _unregister_browser()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)
    bpy.app.handlers.load_pre.remove(_reset)
    _reset()
    del bpy.types.WindowManager.clatterkit
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
