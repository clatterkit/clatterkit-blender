# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Clatterkit
#
# Clatterkit for Blender: search clatterkit.com sound effects from the Video Sequencer
# and drop them on the timeline at the playhead. Free sounds are CC0.
# Uses the public Clatterkit API (https://clatterkit.com/api/openapi.json). No key is needed
# for free sounds; paid sounds open on clatterkit.com, where the person signs in themselves.
# Install: see README.md. Then in the Video Sequencer press N and open the Clatterkit tab.
bl_info = {
    "name": "Clatterkit",
    "author": "Clatterkit",
    "version": (1, 0, 0),
    "blender": (3, 6, 0),
    "location": "Video Sequencer > Sidebar (N) > Clatterkit",
    "description": "Search Clatterkit sound effects and add them to the timeline at the playhead",
    "doc_url": "https://clatterkit.com/blender",
    "category": "Sequencer",
}

import json
import os
import re
import ssl
import urllib.parse
import urllib.request

import bpy

API = "https://clatterkit.com/api"
UA = "Clatterkit-Blender/1.0"


def _ctx():
    try:
        import certifi  # bundled with some Blender builds; helps on macOS
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _get(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
        return r.read()


def _online():
    return getattr(bpy.app, "online_access", True)


def _cache_dir():
    d = ""
    try:  # Blender 4.2+ extension: the add-on's own user folder
        d = bpy.utils.extension_path_user(__package__, path="cache", create=True)
    except Exception:
        pass
    if not d:
        try:  # legacy add-on (Blender 3.6 to 4.1)
            d = bpy.utils.user_resource("DATAFILES", path="clatterkit", create=True)
        except Exception:
            d = ""
    if not d:
        d = os.path.join(bpy.app.tempdir or os.path.expanduser("~"), "clatterkit")
    os.makedirs(d, exist_ok=True)
    return d


def _local_file(item):
    """Download once into the cache (or next to the .blend if saved) and return the path."""
    blend = bpy.data.filepath
    folder = os.path.join(os.path.dirname(blend), "sounds") if blend else _cache_dir()
    os.makedirs(folder, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", item.sid).strip("-") or "sound"
    path = os.path.join(folder, "clatterkit-" + name + "." + (item.fmt or "mp3"))
    if not os.path.exists(path) or os.path.getsize(path) < 64:
        data = _get(item.dl, timeout=60)
        with open(path, "wb") as f:
            f.write(data)
    return path


def _strips(scene):
    se = scene.sequence_editor or scene.sequence_editor_create()
    return se.strips if hasattr(se, "strips") else se.sequences  # Blender 5 renamed sequences to strips


def _free_channel(scene, start, end):
    se = scene.sequence_editor or scene.sequence_editor_create()
    allstrips = se.strips_all if hasattr(se, "strips_all") else se.sequences_all
    def span(s):  # Blender 5 names the ends left_handle / right_handle
        return (s.left_handle, s.right_handle) if hasattr(s, "left_handle") else (s.frame_final_start, s.frame_final_end)
    for ch in range(1, 129):
        if not any(s.channel == ch and span(s)[0] < end and span(s)[1] > start for s in allstrips):
            return ch
    return 1


class CK_Result(bpy.types.PropertyGroup):
    sid: bpy.props.StringProperty()
    label: bpy.props.StringProperty()
    info: bpy.props.StringProperty()
    dl: bpy.props.StringProperty()
    page: bpy.props.StringProperty()
    fmt: bpy.props.StringProperty(default="mp3")
    secs: bpy.props.FloatProperty()
    free: bpy.props.BoolProperty()


def _do_search(self, context):
    bpy.ops.clatterkit.search()


class CK_Props(bpy.types.PropertyGroup):
    query: bpy.props.StringProperty(name="Search", description="What sound do you need? Press Enter to search", update=_do_search)
    free_only: bpy.props.BoolProperty(name="Free only", default=True, description="Only free CC0 sounds (Pro sounds need the website)")
    results: bpy.props.CollectionProperty(type=CK_Result)
    status: bpy.props.StringProperty()


class CLATTERKIT_OT_search(bpy.types.Operator):
    bl_idname = "clatterkit.search"
    bl_label = "Search Clatterkit"
    bl_description = "Search clatterkit.com sound effects"

    def execute(self, context):
        p = context.window_manager.clatterkit
        p.results.clear()
        q = p.query.strip()
        if not q:
            p.status = ""
            return {"FINISHED"}
        if not _online():
            p.status = "Turn on Allow Online Access in Preferences > System"
            return {"CANCELLED"}
        try:
            args = {"q": q, "limit": 30, "used_for": "Blender video"}
            if p.free_only:
                args["free"] = 1
            j = json.loads(_get(API + "/search?" + urllib.parse.urlencode(args)))
        except Exception as e:
            p.status = "Couldn't reach clatterkit.com (%s)" % e.__class__.__name__
            return {"CANCELLED"}
        for r in j.get("results", []):
            it = p.results.add()
            it.sid = r.get("id", "")
            it.label = r.get("name", "")
            it.secs = float(r.get("length_seconds") or 0)
            it.info = "%s · %.1fs%s" % (r.get("type") or r.get("kind") or "", it.secs, "" if r.get("access") == "free" else " · Pro")
            it.free = r.get("access") == "free"
            it.dl = r.get("download_url", "") if it.free else ""
            it.page = r.get("page_url", "")
            it.fmt = r.get("format") or "mp3"
        p.status = "%d sounds" % j.get("total", len(p.results)) if p.results else "Nothing found. Try other words."
        return {"FINISHED"}


class CLATTERKIT_OT_add(bpy.types.Operator):
    bl_idname = "clatterkit.add"
    bl_label = "Add to timeline"
    bl_description = "Download this sound and add it at the playhead"
    index: bpy.props.IntProperty()

    def execute(self, context):
        p = context.window_manager.clatterkit
        if self.index >= len(p.results):
            return {"CANCELLED"}
        it = p.results[self.index]
        if not it.dl:
            bpy.ops.wm.url_open(url=it.page)
            return {"FINISHED"}
        if not _online():
            self.report({"ERROR"}, "Turn on Allow Online Access in Preferences > System")
            return {"CANCELLED"}
        try:
            path = _local_file(it)
        except Exception as e:
            self.report({"ERROR"}, "Download failed: %s" % e)
            return {"CANCELLED"}
        scene = context.scene
        start = scene.frame_current
        fps = scene.render.fps / scene.render.fps_base
        end = start + max(1, int(round((it.secs or 1) * fps)))
        ch = _free_channel(scene, start, end)
        strip = _strips(scene).new_sound(name=it.label[:60] or "Sound", filepath=path, channel=ch, frame_start=start)
        for s in (getattr(context, "selected_strips", None) or getattr(context, "selected_sequences", None) or []):
            s.select = False
        strip.select = True
        self.report({"INFO"}, "Added %s on channel %d" % (it.label, ch))
        return {"FINISHED"}


class CLATTERKIT_OT_preview(bpy.types.Operator):
    bl_idname = "clatterkit.preview"
    bl_label = "Play"
    bl_description = "Listen to this sound"
    index: bpy.props.IntProperty()
    _handle = None

    def execute(self, context):
        import aud
        p = context.window_manager.clatterkit
        it = p.results[self.index]
        if not it.dl:
            bpy.ops.wm.url_open(url=it.page)
            return {"FINISHED"}
        try:
            path = _local_file(it)
            if CLATTERKIT_OT_preview._handle:
                CLATTERKIT_OT_preview._handle.stop()
            CLATTERKIT_OT_preview._handle = aud.Device().play(aud.Sound(path))
        except Exception as e:
            self.report({"ERROR"}, "Can't play: %s" % e)
            return {"CANCELLED"}
        return {"FINISHED"}


class CLATTERKIT_PT_panel(bpy.types.Panel):
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = "Clatterkit"
    bl_label = "Clatterkit sounds"

    def draw(self, context):
        p = context.window_manager.clatterkit
        col = self.layout.column(align=True)
        row = col.row(align=True)
        row.prop(p, "query", text="", icon="VIEWZOOM")
        row.operator("clatterkit.search", text="", icon="FILE_REFRESH")
        col.prop(p, "free_only")
        if not _online():
            self.layout.label(text="Needs Allow Online Access:", icon="ERROR")
            self.layout.label(text="Preferences > System > Network")
        if p.status:
            self.layout.label(text=p.status)
        box = self.layout.column(align=True)
        for i, it in enumerate(p.results):
            r = box.row(align=True)
            r.operator("clatterkit.preview", text="", icon="PLAY" if it.dl else "LOCKED").index = i
            r.label(text=it.label)
            a = r.operator("clatterkit.add", text="" if it.dl else "Page", icon="ADD" if it.dl else "URL")
            a.index = i
        self.layout.separator()
        self.layout.operator("wm.url_open", text="clatterkit.com", icon="URL").url = "https://clatterkit.com"


classes = (CK_Result, CK_Props, CLATTERKIT_OT_search, CLATTERKIT_OT_add, CLATTERKIT_OT_preview, CLATTERKIT_PT_panel)


def register():
    for c in classes:
        bpy.utils.register_class(c)
    bpy.types.WindowManager.clatterkit = bpy.props.PointerProperty(type=CK_Props)


def unregister():
    del bpy.types.WindowManager.clatterkit
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
