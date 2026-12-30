"""Resize -- resize geometry by rewriting a captured dimension.

Install this single Python file in the per-user IngeTrazo plugins
folder:

    %APPDATA%\\ingetrazo\\plugins\\resize.py

Then restart IngeTrazo and choose Extensions > Resize...

Select two sets of selected lines (edges), two edges, two
faces or two groups and capture a dimension between them, in
that mode order: Selected lines, Edge stretch, Face stretch,
Group distance. In group mode an
axis (Auto, X, Y or Z) and an anchor (First selection, Centre
or Second selection) define the signed distance from the first
selected centre to the second; editing the target keeps the
anchored selection fixed (Centre keeps the midpoint fixed and
moves both sides by half), never deforming a group, in one undo step
through the native MoveGroupCommand when available. In edge-stretch and face-stretch modes the
distance between the two centres is projected on the axis
(Auto is the world axis with the largest centre separation,
falling back to the dominant axis of the edge or face
direction; it is never the diagonal between the centres, so
rewriting the target cannot drift sideways between axes);
rewriting the target moves only the driven edge or face vertices
strictly along that one axis, with no lateral component, so
the driven centre keeps its other two coordinates and the
faces sharing those vertices stretch with
it and the reference edge or face stays. That move is one undo step
through the native MoveVerticesCommand, called exactly as
the console proved it: MoveVerticesCommand(positions, delta),
positions being the driven edge or face vertex positions and delta
the shift along the axis, with SnapshotMutation, one per
mesh, as the fallback.
If the native command or history is absent, or accepts the
command without moving vertices, Apply falls back to direct
vertex mutation and the status names that route; undo may
not include a direct fallback move. The target field
accepts a comma or a dot as the decimal separator, and
every capture and apply reports its result in the status
line; nothing fails silently. After a loose face stretch only
the minimal safe refresh runs: scene counters and bumps, the
loose mesh chunk-dirty marker, and notify/update/repaint.
Viewport caches are never cleared.

The panel has two separate sections. Capture dimension holds
the mode, name, axis and anchor used only to capture a new
dimension. Rewrite target holds the dimension list, the
measured value and an independent target field: capture, a
host refresh and selecting a list row never overwrite a typed
target, and Apply always uses the selected (or last captured)
dimension with the target exactly as typed.

Captured dimensions are saved in the current file
(scene.plugin_data["resize"]; dimensions saved by the former
Driving Dimensions name under "driving_dimensions" are read and
migrated to "resize" on the next save), never in the whole
program. Groups are remembered by uid when the host exposes one,
otherwise by name. Update measured re-reads the distance after
the groups were moved by hand; it never moves anything. There
are no settings tools: the list itself is the file data.

Copyright (C) 2026 Arthur and contributors.

This program is free software: you can redistribute it and/or
modify it under the terms of the GNU General Public License as
published by the Free Software Foundation, either version 3 of
the License, or (at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see
<https://www.gnu.org/licenses/>.

SPDX-License-Identifier: GPL-3.0-or-later
"""

from __future__ import annotations

import json


def _history_command(name):
    try:
        import core.history as _history
        return getattr(_history, name, None)
    except Exception:
        return None


CompoundCommand = _history_command("CompoundCommand")
MoveGroupCommand = _history_command("MoveGroupCommand")
SnapshotMutation = _history_command("SnapshotMutation")
SnapshotImport = _history_command("SnapshotImport")
MoveVerticesCommand = _history_command("MoveVerticesCommand")

PLUGIN_NAME = "Resize"
PLUGIN_ID = "resize"
DATA_KEY = "resize"
LEGACY_DATA_KEY = "driving_dimensions"

AXES = ("Auto", "X", "Y", "Z", "Selected line")
MODES = ("Selected lines", "Edge stretch", "Face stretch", "Group distance")
ANCHORS = ("First selection", "Centre", "Second selection")
_EPS = 1e-9


# ---------------------------------------------------------------------------
# Pure dimension maths.
# ---------------------------------------------------------------------------

def _migrate_anchor(anchor):
    """Legacy Min/Max anchors become First selection.

    Legacy dimensions stored reference as the fixed lower side
    and driven as the moving side, so First selection with
    first=reference and second=driven preserves that behaviour.
    """
    if anchor in ANCHORS:
        return anchor
    if anchor in ("Min", "Max"):
        return "First selection"
    return "Centre"


def _anchor_shifts(anchor, delta):
    """(first, second) shifts along the axis for a target delta.

    First selection fixes the first and moves the second by the
    whole delta; Second selection fixes the second and moves the
    first by minus the delta; Centre keeps the midpoint fixed,
    moving each side by half in opposite directions.
    """
    anchor = _migrate_anchor(anchor)
    if anchor == "First selection":
        return 0.0, float(delta)
    if anchor == "Second selection":
        return -float(delta), 0.0
    return -0.5 * float(delta), 0.5 * float(delta)


def _dimension_sides(dimension):
    """(first, second) descriptors, preserving selection order."""
    first = dimension.get("first") or dimension.get("reference") or {}
    second = dimension.get("second") or dimension.get("driven") or {}
    return first, second


def _reference_driven(first, second, anchor):
    """Reference/driven descriptors implied by the anchor."""
    if _migrate_anchor(anchor) == "Second selection":
        return second, first
    return first, second


def _centre(box):
    lo, hi = box
    return tuple(0.5 * (lo[axis] + hi[axis]) for axis in range(3))


def choose_axis(box_a, box_b, axis_name):
    """Axis index; Auto is the largest centre separation."""
    if axis_name in ("X", "Y", "Z"):
        return "XYZ".index(axis_name)
    centre_a, centre_b = _centre(box_a), _centre(box_b)
    return max(range(3),
               key=lambda axis: abs(centre_b[axis] - centre_a[axis]))


def measure(box_a, box_b, axis, anchor="Centre"):
    """(True, signed centre distance first -> second)."""
    return True, _centre(box_b)[axis] - _centre(box_a)[axis]


def signed_distance(first_box, second_box, axis, anchor="Centre"):
    return _centre(second_box)[axis] - _centre(first_box)[axis]


def target_delta(measured, target):
    """Translation along the axis that reaches the target."""
    return float(target) - float(measured)


def parse_target(text):
    """Target value from typed text, or None when unreadable.

    Accepts a comma or a dot as the decimal separator, so
    "3,5" and "3.5" both read as 3.5; when both appear, the
    last one is the decimal separator ("1.234,5" -> 1234.5).
    A plain spin box could leave the typed text unconfirmed
    and apply the old value with no sign anything was wrong.
    """
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    cleaned = str(text or "").strip().replace(" ", "")
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def format_target(value):
    return "%.3f" % float(value)


# ---------------------------------------------------------------------------
# Host data: selection, bounding boxes, identity.
# ---------------------------------------------------------------------------

def _resolved(value):
    if callable(value):
        try:
            return value()
        except Exception:
            return None
    return value


def _as_items(value):
    value = _resolved(value)
    if value is None or isinstance(value, (str, bytes)):
        return []
    if isinstance(value, dict):
        value = list(value.values())
    try:
        return list(value)
    except Exception:
        return [value]


def _coordinate(value):
    return float(_resolved(value))


def _point_tuple(point):
    if point is None:
        return None
    point = getattr(point, "position", point)
    try:
        return (_coordinate(point.x), _coordinate(point.y),
                _coordinate(point.z))
    except Exception:
        pass
    try:
        return (float(point[0]), float(point[1]), float(point[2]))
    except Exception:
        return None


def _map_point(point, matrix):
    if matrix is None:
        return point
    try:
        from PySide6.QtGui import QVector3D
        return _point_tuple(matrix.map(QVector3D(*point))) or point
    except Exception:
        pass
    try:
        return _point_tuple(matrix.map(point)) or point
    except Exception:
        return point


def _mesh_points(mesh):
    points = []
    for vertex in list(getattr(mesh, "vertices", ()) or ()):
        point = _point_tuple(vertex)
        if point is not None:
            points.append(point)
    if points:
        return points
    for face in list(getattr(mesh, "faces", ()) or ()):
        for vertex in list(getattr(face, "vertices", ()) or ()):
            point = _point_tuple(vertex)
            if point is not None:
                points.append(point)
    return points


def _group_placements(group):
    """(placement group, mesh, matrix) inside a group."""
    try:
        from core.group import iter_placements
    except Exception:
        iter_placements = None
    placements = []
    if callable(iter_placements):
        try:
            for placement, matrix in iter_placements(group):
                mesh = getattr(placement, "mesh", None)
                if mesh is not None:
                    placements.append((placement, mesh, matrix))
        except Exception:
            placements = []
    if not placements:
        stack = [group]
        seen = set()
        while stack:
            current = stack.pop()
            if id(current) in seen:
                continue
            seen.add(id(current))
            mesh = getattr(current, "mesh", None)
            if mesh is not None:
                placements.append(
                    (current, mesh, getattr(current, "xform", None)))
            stack.extend(list(getattr(current, "children", ()) or ()))
    return placements


def group_box(group):
    """World bounding box (lo, hi) of a group, or None."""
    points = []
    for _placement, mesh, matrix in _group_placements(group):
        points.extend(_map_point(point, matrix)
                      for point in _mesh_points(mesh))
    if not points:
        return None
    lo = tuple(min(p[axis] for p in points) for axis in range(3))
    hi = tuple(max(p[axis] for p in points) for axis in range(3))
    return lo, hi


def _is_group(obj):
    return obj is not None and (
        type(obj).__name__ == "Group"
        or (hasattr(obj, "mesh") and hasattr(obj, "children")))


def _all_groups(scene):
    groups = []
    seen = set()
    stack = [g for g in _as_items(getattr(scene, "groups", None))
             if _is_group(g)]
    while stack:
        group = stack.pop(0)
        if id(group) in seen:
            continue
        seen.add(id(group))
        groups.append(group)
        stack.extend(g for g in
                     list(getattr(group, "children", ()) or ())
                     if _is_group(g))
    return groups


def _selection_items(scene, viewport=None, app=None):
    """Raw selected entities from the first source that has any."""
    items = []
    for source in (scene, viewport, app):
        if source is None:
            continue
        for attr in ("selection_order", "ordered_selection",
                     "selection", "selected", "selected_objects",
                     "selected_entities", "selected_groups",
                     "selected_faces"):
            for item in _as_items(getattr(source, attr, None)):
                # A selection entry may wrap the entity in a tuple.
                while isinstance(item, (tuple, list)) and item:
                    item = item[0]
                if item is not None and all(
                        item is not kept for kept in items):
                    items.append(item)
        if items:
            break
    return items


def selection_summary(scene, viewport=None, app=None):
    """What the selection holds, by type, for the status line."""
    counts = {}
    for item in _selection_items(scene, viewport, app):
        kind = type(item).__name__
        counts[kind] = counts.get(kind, 0) + 1
    if not counts:
        return "the selection is empty"
    return "the selection holds " + ", ".join(
        "%d %s" % (counts[kind], kind) for kind in sorted(counts))


def selected_groups(scene, viewport=None, app=None):
    """Selected groups; a selected face/edge expands to its group."""
    items = _selection_items(scene, viewport, app)
    groups = []
    for item in items:
        if _is_group(item):
            if all(item is not kept for kept in groups):
                groups.append(item)
            continue
        for group in _all_groups(scene):
            mesh = getattr(group, "mesh", None)
            if mesh is None:
                continue
            pools = (list(getattr(mesh, "faces", ()) or ()),
                     list(getattr(mesh, "edges", ()) or ()),
                     list(getattr(mesh, "vertices", ()) or ()))
            if any(item is entry for pool in pools for entry in pool):
                if all(group is not kept for kept in groups):
                    groups.append(group)
                break
    return groups


def group_identity(group):
    """(uid, name): uid when the host exposes one, else name."""
    uid = None
    for attr in ("uid", "guid", "uuid", "id"):
        value = _resolved(getattr(group, attr, None))
        if isinstance(value, (str, int)) and str(value):
            uid = str(value)
            break
    name = str(getattr(group, "name", "") or "Group")
    return uid, name


def resolve_group(scene, uid, name):
    """Group by uid first, then by exact name; (group, warning)."""
    groups = _all_groups(scene)
    if uid:
        for group in groups:
            if group_identity(group)[0] == uid:
                return group, ""
    matches = [g for g in groups if group_identity(g)[1] == name]
    if len(matches) == 1:
        return matches[0], ""
    if len(matches) > 1:
        return matches[0], (
            "%d groups are named %s; using the first. Rename one "
            "so the dimension keeps its group." % (len(matches), name))
    return None, "Group %s was not found in this file." % name


# ---------------------------------------------------------------------------
# Saved dimensions, in the current file only.
# ---------------------------------------------------------------------------

def _clean_dimension(raw):
    if not isinstance(raw, dict):
        return None
    axis = raw.get("axis")
    anchor = _migrate_anchor(raw.get("anchor"))
    if axis not in AXES:
        return None
    try:
        target = float(raw.get("target"))
    except (TypeError, ValueError):
        return None
    first = raw.get("first") or raw.get("reference") or {}
    second = raw.get("second") or raw.get("driven") or {}
    if not isinstance(first, dict) or not isinstance(second, dict):
        return None
    kind = (raw.get("kind")
            if raw.get("kind") in ("group", "face", "edge", "edge_group")
            else "group")

    def _clean_vec3(value, default=(0.0, 0.0, 0.0)):
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except Exception:
            return list(default)

    def _clean_edge_entry(side):
        cleaned = {
            "uid": str(side["uid"]) if side.get("uid") else None,
            "name": str(side.get("name") or "Group"),
            "loose": bool(side.get("loose")),
            "label": str(side.get("label") or ""),
        }
        try:
            cleaned["edge_index"] = int(side.get("edge_index"))
        except (TypeError, ValueError):
            cleaned["edge_index"] = -1
        for key in ("centre", "direction", "axis_vector"):
            cleaned[key] = _clean_vec3(side.get(key))
        endpoints = []
        for value in side.get("endpoints") or ():
            try:
                endpoints.append([float(value[0]),
                                  float(value[1]),
                                  float(value[2])])
            except Exception:
                pass
        cleaned["endpoints"] = endpoints[:2]
        return cleaned

    def _side(side):
        cleaned = {
            "uid": str(side["uid"]) if side.get("uid") else None,
            "name": str(side.get("name") or "Group"),
        }
        if kind == "edge":
            return _clean_edge_entry(side)
        if kind == "edge_group":
            cleaned["loose"] = bool(side.get("loose"))
            cleaned["label"] = str(side.get("label") or "")
            for key in ("centre", "direction", "axis_vector"):
                cleaned[key] = _clean_vec3(side.get(key))
            raw_edges = side.get("edges") or ()
            edges = [_clean_edge_entry(e)
                     for e in raw_edges if isinstance(e, dict)]
            cleaned["edges"] = edges
            cleaned["count"] = len(edges)
            return cleaned
        if kind == "face":
            cleaned["loose"] = bool(side.get("loose"))
            cleaned["label"] = str(side.get("label") or "")
            try:
                cleaned["face_index"] = int(side.get("face_index"))
            except (TypeError, ValueError):
                cleaned["face_index"] = -1
            for key in ("centre", "normal"):
                cleaned[key] = _clean_vec3(side.get(key))
        return cleaned
    first_clean, second_clean = _side(first), _side(second)
    reference, driven = _reference_driven(
        first_clean, second_clean, anchor)
    cleaned_dim = {
        "name": str(raw.get("name") or "Dimension"),
        "kind": kind,
        "axis": axis,
        "anchor": anchor,
        "target": target,
        "first": first_clean,
        "second": second_clean,
        "reference": reference,
        "driven": driven,
    }
    raw_axis_vec = raw.get("axis_vector")
    if axis == "Selected line" or raw_axis_vec is not None:
        vec = _normalize_vector(raw_axis_vec)
        if vec is not None:
            cleaned_dim["axis_vector"] = list(vec)
    return cleaned_dim


def _carrier_dimensions(carrier):
    if isinstance(carrier, dict):
        raw_list = carrier.get("dimensions") or []
    elif isinstance(carrier, list):
        raw_list = carrier
    else:
        return []
    dimensions = []
    for raw in raw_list:
        cleaned = _clean_dimension(raw)
        if cleaned is not None:
            dimensions.append(cleaned)
    return dimensions


def load_dimensions(scene):
    plugin_data = getattr(scene, "plugin_data", None)
    if not isinstance(plugin_data, dict):
        return []
    dimensions = _carrier_dimensions(plugin_data.get(DATA_KEY))
    seen = {json.dumps(d, sort_keys=True) for d in dimensions}
    for dimension in _carrier_dimensions(
            plugin_data.get(LEGACY_DATA_KEY)):
        marker = json.dumps(dimension, sort_keys=True)
        if marker not in seen:
            dimensions.append(dimension)
            seen.add(marker)
    return dimensions


def save_dimensions(scene, dimensions):
    plugin_data = getattr(scene, "plugin_data", None)
    if not isinstance(plugin_data, dict):
        return False
    cleaned = [d for d in (_clean_dimension(d) for d in dimensions)
               if d is not None]
    plugin_data[DATA_KEY] = {"dimensions": cleaned}
    plugin_data.pop(LEGACY_DATA_KEY, None)
    return True


# ---------------------------------------------------------------------------
# Move and refresh, through the native routes.
# ---------------------------------------------------------------------------

def _call_noarg(obj, name):
    if obj is None:
        return False
    method = getattr(obj, name, None)
    if not callable(method):
        return False
    try:
        method()
        return True
    except Exception:
        return False


def _bump_counter(obj, name):
    if obj is None:
        return False
    try:
        value = getattr(obj, name, None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        setattr(obj, name, value + 1)
        return True
    except Exception:
        return False


def _mark_chunk_dirty(mesh):
    """Flag the mesh chunk dirty through the host's own marker.

    The console showed loose_mesh carrying _chunk_dirty. It may
    be a method or a plain flag, so both shapes are tried.
    """
    if mesh is None:
        return False
    marker = getattr(mesh, "_chunk_dirty", None)
    if callable(marker):
        for args in ((), (True,)):
            try:
                marker(*args)
                return True
            except Exception:
                continue
        return False
    try:
        mesh._chunk_dirty = True
        return True
    except Exception:
        return False


def _refresh_scene(viewport, scene=None, panel=None, light=False,
                   loose=False):
    """Regenerate after a native move: real counters and bumps.

    The scene carries geometry_version / content_version and
    bump_view / bump_shown / bump_sections; there is no
    scene.version. MoveGroupCommand itself invalidates the host
    line drawing, so no cache routes are fought here.
    """
    done = []
    if scene is None and viewport is not None:
        scene = _resolved(getattr(viewport, "scene", None))
    if scene is not None:
        if light:
            names = ("bump_view", "bump_shown")
            for name in names:
                if _call_noarg(scene, name):
                    done.append("scene." + name)
        else:
            counters = ["geometry_version", "content_version"]
            if loose:
                counters.append("version")
            for name in counters:
                if _bump_counter(scene, name):
                    done.append("scene." + name)
            bumps = ["bump_view", "bump_shown", "bump_sections"]
            if loose:
                # Loose geometry has no group command to
                # invalidate the drawing: every scene bump the
                # console showed is called, clouds included.
                bumps.append("bump_clouds")
            for name in bumps:
                if _call_noarg(scene, name):
                    done.append("scene." + name)
    if viewport is not None:
        if loose and not light:
            # Minimal safe refresh: only flag the loose mesh
            # chunk dirty through the host marker. Viewport
            # caches, tiles and signals are never touched;
            # clearing them corrupted the drawing.
            if scene is not None and _mark_chunk_dirty(
                    getattr(scene, "loose_mesh", None)):
                done.append("loose_mesh._chunk_dirty")
        if _call_noarg(viewport, "notify_scene_changed"):
            done.append("viewport.notify_scene_changed")
        for name in ("update", "repaint"):
            if _call_noarg(viewport, name):
                done.append("viewport." + name)
    if panel is not None:
        for name in ("update", "repaint"):
            if _call_noarg(panel, name):
                done.append("panel." + name)
    unique = []
    for name in done:
        if name not in unique:
            unique.append(name)
    return unique


def _clear_viewport_selection(scene, viewport=None, app=None):
    """Best-effort clear of host selection after a resize move."""
    cleared = False
    for obj in (viewport, scene, app):
        if obj is None:
            continue
        for method_name in ("clear_selection", "deselect_all"):
            method = getattr(obj, method_name, None)
            if callable(method):
                try:
                    method()
                    cleared = True
                except Exception:
                    pass
        for attr in ("selection", "selected", "selection_order",
                     "ordered_selection", "selected_objects",
                     "selected_entities", "selected_groups",
                     "selected_faces"):
            container = getattr(obj, attr, None)
            clear = getattr(container, "clear", None)
            if callable(clear):
                try:
                    clear()
                    cleared = True
                except Exception:
                    pass
    return cleared


def _schedule_refresh(viewport, scene=None, panel=None,
                      loose=False):
    done = _refresh_scene(viewport, scene, panel, loose=loose)
    try:
        from PySide6.QtCore import QTimer
    except Exception:
        return done
    delays = (0, 50, 150) if loose else (0, 50)
    for delay in delays:
        try:
            QTimer.singleShot(
                delay,
                lambda: _refresh_scene(viewport, scene, panel,
                                       light=True,
                                       loose=loose))
            done.append("deferred %d ms" % delay)
        except Exception:
            pass
    return done


def _qvector(delta):
    try:
        from PySide6.QtGui import QVector3D
        return QVector3D(float(delta[0]), float(delta[1]),
                         float(delta[2]))
    except Exception:
        return tuple(float(value) for value in delta)


def apply_dimension(viewport, scene, dimension, target=None):
    if dimension.get("kind") == "face":
        return apply_face_dimension(viewport, scene, dimension, target)
    if dimension.get("kind") == "edge":
        return apply_edge_dimension(viewport, scene, dimension, target)
    if dimension.get("kind") == "edge_group":
        return apply_edge_group_dimension(viewport, scene, dimension, target)
    return _apply_group_dimension(viewport, scene, dimension, target)


def _apply_group_dimension(viewport, scene, dimension, target=None):
    """Move group(s) to target around the anchor; one undo step."""
    if target is None:
        target = dimension["target"]
    target = parse_target(target)
    if target is None:
        return "The target is not a number; nothing moved.", None, 0.0, ""
    anchor = _migrate_anchor(dimension.get("anchor"))
    first_desc, second_desc = _dimension_sides(dimension)
    first, warning = resolve_group(
        scene, first_desc.get("uid"), first_desc["name"])
    if first is None:
        return warning, None, 0.0, ""
    second, warning = resolve_group(
        scene, second_desc.get("uid"), second_desc["name"])
    if second is None:
        return warning, None, 0.0, ""
    if first is second:
        return ("First and second selections resolve to the same "
                "group; nothing moved."), None, 0.0, ""
    first_box, second_box = group_box(first), group_box(second)
    if first_box is None or second_box is None:
        return ("A group has no geometry to measure; nothing "
                "moved."), None, 0.0, ""
    vector = _dimension_axis_vector(
        dimension, _centre(first_box), _centre(second_box), (1.0, 0.0, 0.0))
    measured = _projected(_centre(first_box), _centre(second_box), vector)
    delta_value = target_delta(measured, target)
    if abs(delta_value) <= _EPS:
        return "", measured, 0.0, ""
    shifts = _anchor_shifts(anchor, delta_value)
    moves = []
    for group, shift_value in ((first, shifts[0]), (second, shifts[1])):
        if abs(shift_value) > _EPS:
            delta = tuple(vector[a] * shift_value for a in range(3))
            moves.append((group, delta))
    history = getattr(viewport, "history", None) if viewport else None
    route = ""; command_error = ""
    if MoveGroupCommand is not None and history is not None:
        try:
            commands = [MoveGroupCommand(group, _qvector(delta))
                        for group, delta in moves]
            command = (CompoundCommand(commands)
                       if CompoundCommand is not None
                       and len(commands) > 1 else commands[0])
            history.execute(command)
            if getattr(history, "last_error", None):
                command_error = "history reported an error"
            else:
                route = "native MoveGroupCommand, one undo step"
        except Exception as error:
            command_error = str(error)
    else:
        command_error = "MoveGroupCommand or history unavailable"
    def current():
        fb, sb = group_box(first), group_box(second)
        if fb is None or sb is None:
            return measured
        return _projected(_centre(fb), _centre(sb), vector)
    after = current()
    if abs(after - measured) <= _EPS:
        moved = 0
        for group, delta in moves:
            seen_vertices = set()
            for _placement, mesh, _matrix in _group_placements(group):
                for vertex in list(getattr(mesh, "vertices", ()) or ()):
                    if id(vertex) in seen_vertices:
                        continue
                    seen_vertices.add(id(vertex))
                    point = _point_tuple(vertex)
                    if point is not None and _set_vertex(
                            vertex,
                            tuple(point[a] + delta[a] for a in range(3)),
                            mesh):
                        moved += 1
        after = current()
        if not moved or abs(after - measured) <= _EPS:
            return ("Apply ran, but neither the native command (%s) "
                    "nor direct vertex mutation moved the group."
                    % command_error), measured, 0.0, ""
        route = ("direct vertex mutation fallback (%s; undo may "
                 "not include this move)" % command_error)
    return "", measured, delta_value, route


def measure_dimension(scene, dimension):
    """Current signed distance first -> second, or (None, warning)."""
    if dimension.get("kind") == "face":
        return measure_face_dimension(scene, dimension)
    if dimension.get("kind") == "edge":
        return measure_edge_dimension(scene, dimension)
    if dimension.get("kind") == "edge_group":
        return measure_edge_group_dimension(scene, dimension)
    first_desc, second_desc = _dimension_sides(dimension)
    first, warning = resolve_group(
        scene, first_desc.get("uid"), first_desc["name"])
    if first is None:
        return None, warning
    second, warning = resolve_group(
        scene, second_desc.get("uid"), second_desc["name"])
    if second is None:
        return None, warning
    first_box, second_box = group_box(first), group_box(second)
    if first_box is None or second_box is None:
        return None, "A group has no geometry to measure."
    vector = _dimension_axis_vector(
        dimension, _centre(first_box), _centre(second_box), (1.0, 0.0, 0.0))
    return _projected(_centre(first_box), _centre(second_box), vector), ""



# ---------------------------------------------------------------------------
# Face stretch: rewriting the dimension stretches the solid.
# ---------------------------------------------------------------------------

def _edge_endpoints(edge):
    out = []
    for attr in ("a", "b", "start", "end", "v1", "v2",
                 "start_vertex", "end_vertex", "vertex_a",
                 "vertex_b"):
        vertex = getattr(edge, attr, None)
        if vertex is not None and all(vertex is not kept
                                      for kept in out):
            out.append(vertex)
    vertices = list(getattr(edge, "vertices", ()) or ())
    for vertex in vertices:
        if all(vertex is not kept for kept in out):
            out.append(vertex)
    return out


def _face_edges(face):
    edges = list(getattr(face, "edges", ()) or ())
    if edges:
        return edges
    loop = getattr(face, "loop", None)
    edges = list(getattr(loop, "edges", ()) or ())
    if edges:
        return edges
    if isinstance(loop, (list, tuple)):
        return [item for item in loop if _edge_endpoints(item)]
    return []


def _face_vertices(face):
    vertices = list(getattr(face, "vertices", ()) or ())
    if vertices:
        return vertices
    loop = getattr(face, "loop", None)
    vertices = list(getattr(loop, "vertices", ()) or ())
    if vertices:
        return vertices
    seen, out = set(), []
    candidates = list(_face_edges(face))
    if isinstance(loop, (list, tuple)):
        candidates.extend(loop)
    for item in candidates:
        endpoints = _edge_endpoints(item)
        if not endpoints and _point_tuple(item) is not None:
            endpoints = [item]
        for vertex in endpoints:
            if id(vertex) not in seen:
                seen.add(id(vertex)); out.append(vertex)
    return out


def face_centre(face):
    points = [_point_tuple(v) for v in _face_vertices(face)]
    points = [p for p in points if p is not None]
    if not points:
        return None
    return tuple(sum(p[a] for p in points) / len(points)
                 for a in range(3))


def face_normal(face):
    points = [_point_tuple(v) for v in _face_vertices(face)]
    points = [p for p in points if p is not None]
    if len(points) < 3:
        return (0.0, 0.0, 1.0)
    nx = ny = nz = 0.0
    for i, p in enumerate(points):
        q = points[(i + 1) % len(points)]
        nx += (p[1] - q[1]) * (p[2] + q[2])
        ny += (p[2] - q[2]) * (p[0] + q[0])
        nz += (p[0] - q[0]) * (p[1] + q[1])
    length = (nx * nx + ny * ny + nz * nz) ** 0.5
    if length <= _EPS:
        return (0.0, 0.0, 1.0)
    return (nx / length, ny / length, nz / length)


def _is_face(obj):
    if obj is None:
        return False
    if type(obj).__name__ == "Face":
        return True
    if hasattr(obj, "loop"):
        return True
    return bool(getattr(obj, "vertices", None)
                and (hasattr(obj, "attrs")
                     or hasattr(obj, "normal")
                     or hasattr(obj, "centre")
                     or hasattr(obj, "center")))


def _is_edge(obj):
    return obj is not None and (
        type(obj).__name__ == "Edge"
        or (bool(_edge_endpoints(obj)) and not _is_face(obj)))


def _face_owners(scene):
    """(group or None, mesh) for every mesh a face can live in."""
    owners = []
    loose = getattr(scene, "loose_mesh", None)
    if loose is not None:
        owners.append((None, loose))
    for group in _all_groups(scene):
        for _placement, mesh, _matrix in _group_placements(group):
            if all(mesh is not kept for _g, kept in owners):
                owners.append((group, mesh))
    return owners


def _own_face(scene, face):
    """(group or None, mesh, face) owning a selected face.

    Identity first; when the host hands back a wrapper or copy,
    fall back to the face with the same centre and normal, so
    the capture never silently finds zero faces.
    """
    owners = _face_owners(scene)
    for group, mesh in owners:
        for kept in list(getattr(mesh, "faces", ()) or ()):
            if kept is face:
                return group, mesh, kept
    centre = face_centre(face)
    if centre is not None:
        normal = face_normal(face)
        best, best_dist = None, None
        for group, mesh in owners:
            for kept in list(getattr(mesh, "faces", ()) or ()):
                kept_centre = face_centre(kept)
                if kept_centre is None:
                    continue
                dist = sum((kept_centre[a] - centre[a]) ** 2
                           for a in range(3)) ** 0.5
                dot = sum(face_normal(kept)[a] * normal[a]
                          for a in range(3))
                if dot > 0.9 and (best_dist is None
                                  or dist < best_dist):
                    best, best_dist = (group, mesh, kept), dist
        if best is not None and best_dist <= 1e-6:
            return best
    mesh = getattr(face, "mesh", None)
    if mesh is not None:
        return None, mesh, face
    return None


def selected_faces(scene, viewport=None, app=None):
    """Selected faces with their owner: [(group or None, mesh, face)].

    Directly selected faces, plus faces whose loop edges are
    selected (a face click may arrive as its boundary edges).
    """
    items = _selection_items(scene, viewport, app)
    found = []
    for item in items:
        if _is_face(item):
            owned = _own_face(scene, item)
            if owned is not None and all(
                    owned[2] is not kept[2] for kept in found):
                found.append(owned)
    selected_edges = [item for item in items if _is_edge(item)]
    if selected_edges:
        edge_faces = []
        for group, mesh in _face_owners(scene):
            for face in list(getattr(mesh, "faces", ()) or ()):
                face_edges = _face_edges(face)
                hits = sum(1 for edge in face_edges
                           if any(edge is kept
                                  for kept in selected_edges))
                if hits >= 2 and hits * 2 >= len(face_edges):
                    edge_faces.append((group, mesh, face))
        for owned in edge_faces:
            if all(owned[2] is not kept[2] for kept in found):
                found.append(owned)
    return found


def _face_descriptor(group, mesh, face):
    faces = list(getattr(mesh, "faces", ()) or ())
    index = next((i for i, f in enumerate(faces) if f is face), -1)
    uid, name = (group_identity(group) if group is not None
                 else (None, "Loose geometry"))
    return {
        "uid": uid, "name": name, "loose": group is None,
        "label": "%s face %d" % (name, index + 1),
        "face_index": index,
        "centre": list(face_centre(face) or (0.0, 0.0, 0.0)),
        "normal": list(face_normal(face)),
    }


def resolve_face(scene, descriptor):
    """Re-find a saved face by owner, index, normal and centre.

    The centre signature ignores displacement along the normal,
    so a face already stretched once is still itself.
    Returns ((group, mesh, face), warning).
    """
    if descriptor.get("loose"):
        mesh = getattr(scene, "loose_mesh", None)
        owners = [(None, mesh)] if mesh is not None else []
    else:
        group, warning = resolve_group(
            scene, descriptor.get("uid"), descriptor.get("name"))
        if group is None:
            return None, warning
        owners = [(group, mesh)
                  for _p, mesh, _m in _group_placements(group)]
    centre = descriptor.get("centre") or (0.0, 0.0, 0.0)
    normal = descriptor.get("normal") or (0.0, 0.0, 1.0)
    # The saved index is exact in the mesh it was captured from
    # (loose face 6 / face 4 in the console case): trust it when
    # that face still has the saved normal direction and centre
    # line, instead of re-deriving identity by signature alone.
    saved_index = descriptor.get("face_index")
    if isinstance(saved_index, int) and saved_index >= 0:
        for group, mesh in owners:
            faces = list(getattr(mesh, "faces", ()) or ())
            if saved_index < len(faces):
                face = faces[saved_index]
                face_c = face_centre(face)
                if face_c is not None:
                    face_n = face_normal(face)
                    dot = sum(face_n[a] * normal[a]
                              for a in range(3))
                    diff = [face_c[a] - centre[a] for a in range(3)]
                    along = sum(diff[a] * normal[a]
                                for a in range(3))
                    perp = sum((diff[a] - along * normal[a]) ** 2
                               for a in range(3)) ** 0.5
                    if dot > 0.5 and perp <= 1e-6:
                        return (group, mesh, face), ""
    best, best_score = None, None
    for group, mesh in owners:
        faces = list(getattr(mesh, "faces", ()) or ())
        for index, face in enumerate(faces):
            face_c = face_centre(face)
            if face_c is None:
                continue
            face_n = face_normal(face)
            dot = sum(face_n[a] * normal[a] for a in range(3))
            # Same direction only: the opposite face of a box
            # shares the centre line and must never resolve as
            # this face.
            if dot < 0.5:
                continue
            diff = [face_c[a] - centre[a] for a in range(3)]
            along = sum(diff[a] * normal[a] for a in range(3))
            perp = sum((diff[a] - along * normal[a]) ** 2
                       for a in range(3)) ** 0.5
            score = perp + (0.0 if index == descriptor.get(
                "face_index") else 0.001)
            if best_score is None or score < best_score:
                best, best_score = (group, mesh, face), score
    if best is None:
        return None, ("Face of %s was not found in this file."
                      % descriptor.get("name"))
    return best, ""


def _normalize_vector(vec):
    if vec is None:
        return None
    try:
        x, y, z = float(vec[0]), float(vec[1]), float(vec[2])
    except Exception:
        return None
    length = (x * x + y * y + z * z) ** 0.5
    if length <= _EPS:
        return None
    return (x / length, y / length, z / length)


def _dimension_axis_vector(dimension, centre_a, centre_b, fallback_dir):
    return _axis_vector(
        dimension.get("axis", "Auto"),
        centre_a,
        centre_b,
        fallback_dir,
        dimension.get("axis_vector"),
    )


def _axis_vector(axis_name, centre_a, centre_b, normal_a, custom_vector=None):
    """Unit vector of the one axis a dimension runs along.

    X, Y and Z are that world axis. Auto is canonical: the
    world axis with the largest centre separation, in its
    positive direction, so the reference is the edge or face
    on the negative side and Auto never depends on selection
    order. Auto is never the diagonal between the centres:
    a diagonal shift carries a lateral component on the other
    axes, so rewriting the target drifted the driven centre
    sideways between axes. With a single world axis the
    measured value is the projection on that axis and the
    shift has no lateral component, so the driven centre
    keeps its other two coordinates exactly. When the
    centres coincide, Auto falls back to the dominant world
    axis of the edge or face direction, still one axis only.
    """
    if axis_name == "Selected line":
        norm = _normalize_vector(custom_vector)
        if norm is not None:
            return norm
    if axis_name in ("X", "Y", "Z"):
        vector = [0.0, 0.0, 0.0]
        vector["XYZ".index(axis_name)] = 1.0
        return tuple(vector)
    diff = [centre_b[a] - centre_a[a] for a in range(3)]
    if max(abs(v) for v in diff) > _EPS:
        pivot = max(range(3), key=lambda a: abs(diff[a]))
    else:
        direction = list(normal_a or (1.0, 0.0, 0.0))
        pivot = max(range(3), key=lambda a: abs(direction[a]))
    vector = [0.0, 0.0, 0.0]
    vector[pivot] = 1.0
    return tuple(vector)


def _projected(centre_a, centre_b, axis_vector):
    return sum((centre_b[a] - centre_a[a]) * axis_vector[a]
               for a in range(3))


def make_face_dimension(scene, viewport, app, axis_name, name="", anchor="Centre", custom_axis_vector=None):
    """Capture from the selection; (dimension, measured, error)."""
    found = selected_faces(scene, viewport, app)
    if len(found) != 2:
        return None, None, (
            "Face stretch needs exactly 2 selected faces; found "
            "%d and %s. Click the two faces themselves (for "
            "example the two opposite faces of a box), then "
            "Capture dimension."
            % (len(found),
               selection_summary(scene, viewport, app)))
    (group_a, mesh_a, face_a), (group_b, mesh_b, face_b) = found
    centre_a, centre_b = face_centre(face_a), face_centre(face_b)
    if centre_a is None or centre_b is None:
        return None, None, "A selected face has no geometry to measure."
    vector = _axis_vector(axis_name, centre_a, centre_b,
                          face_normal(face_a), custom_axis_vector)
    measured = _projected(centre_a, centre_b, vector)
    if face_a is face_b:
        return None, None, (
            "Both selections resolved to the same face; nothing "
            "captured. Select two different faces.")
    shared = ({id(v) for v in _face_vertices(face_a)}
              & {id(v) for v in _face_vertices(face_b)})
    if shared:
        return None, None, (
            "The two selected faces share vertices, so stretching "
            "one would move the other; nothing captured. Select "
            "two faces that do not touch, for example opposite "
            "faces of a box.")
    anchor = _migrate_anchor(anchor)
    first = _face_descriptor(group_a, mesh_a, face_a)
    second = _face_descriptor(group_b, mesh_b, face_b)
    reference, driven = _reference_driven(first, second, anchor)
    dimension = {
        "name": name or "%s face to %s face" % (
            first["name"], second["name"]),
        "kind": "face", "axis": axis_name, "anchor": anchor,
        "target": measured, "first": first, "second": second,
        "reference": reference, "driven": driven,
    }
    if axis_name == "Selected line":
        dimension["axis_vector"] = list(vector)
    return dimension, measured, ""


def face_label(descriptor):
    return (descriptor.get("label")
            or "%s face" % descriptor.get("name", "Loose geometry"))


def measure_face_dimension(scene, dimension):
    first_desc, second_desc = _dimension_sides(dimension)
    reference, warning = resolve_face(scene, first_desc)
    if reference is None:
        return None, warning
    driven, warning = resolve_face(scene, second_desc)
    if driven is None:
        return None, warning
    centre_a = face_centre(reference[2])
    centre_b = face_centre(driven[2])
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    face_normal(reference[2]))
    return _projected(centre_a, centre_b, vector), ""


def _vertex_at(vertex, point):
    current = _point_tuple(vertex)
    return current is not None and all(
        abs(current[a] - point[a]) <= 1e-9 for a in range(3))


def _set_vertex(vertex, point, mesh=None):
    """Move one vertex, verified by reading the position back."""
    if _vertex_at(vertex, point):
        return True
    # Native mesh route first: place_vertex is the host's own
    # absolute placement, so topology and caches follow.
    if mesh is not None:
        for name in ("place_vertex", "move_vertex_to"):
            method = getattr(mesh, name, None)
            if not callable(method):
                continue
            for arg in (_qvector(point), tuple(point)):
                try:
                    method(vertex, arg)
                except Exception:
                    continue
                if _vertex_at(vertex, point):
                    return True
    try:
        from PySide6.QtGui import QVector3D
        vertex.position = QVector3D(*point)
        if _vertex_at(vertex, point):
            return True
    except Exception:
        pass
    position = getattr(vertex, "position", None)
    if position is not None:
        try:
            position.setX(point[0])
            position.setY(point[1])
            position.setZ(point[2])
            if _vertex_at(vertex, point):
                return True
        except Exception:
            pass
        try:
            position.x, position.y, position.z = point
            if _vertex_at(vertex, point):
                return True
        except Exception:
            pass
    try:
        vertex.position = tuple(point)
        if _vertex_at(vertex, point):
            return True
    except Exception:
        pass
    try:
        vertex.x, vertex.y, vertex.z = point
        if _vertex_at(vertex, point):
            return True
    except Exception:
        pass
    return _vertex_at(vertex, point)


def _history_for(viewport, scene):
    for source in (viewport, scene,
                   _resolved(getattr(viewport, "document", None))):
        history = getattr(source, "history", None)
        if history is not None:
            return history
    return None


def _execute_history(history, command):
    for name in ("execute", "push", "do"):
        method = getattr(history, name, None)
        if callable(method):
            method(command)
            return True
    return False


def _build_move_vertices_command(moves):
    """Native MoveVerticesCommand(s), exactly as proven.

    Console signature: MoveVerticesCommand(positions:
    Iterable[QVector3D], delta: QVector3D,
    carry_textures=False). Moves are (vertex, point_after,
    shift, mesh); Centre anchor has two opposite half shifts,
    so one command per shift inside one CompoundCommand.
    """
    cls = MoveVerticesCommand
    if cls is None:
        return None
    grouped = {}
    order = []
    for _vertex, point, shift, _mesh in moves:
        if shift not in grouped:
            grouped[shift] = []
            order.append(shift)
        grouped[shift].append(_qvector(tuple(
            point[a] - shift[a] for a in range(3))))
    commands = [cls(grouped[shift], _qvector(shift))
                for shift in order]
    if len(commands) > 1 and CompoundCommand is not None:
        return CompoundCommand(commands)
    return commands[0] if commands else None


def apply_face_dimension(viewport, scene, dimension, target=None):
    """Stretch: move only the driven face vertices along the axis.

    Vertices shared with neighbouring faces carry them along, so
    the solid stretches; the reference face never moves. One
    SnapshotMutation per mesh inside one CompoundCommand.
    Returns (error, measured_before, delta_applied, route); every
    failure names its reason, nothing is silent.
    """
    if target is None:
        target = dimension["target"]
    target = parse_target(target)
    if target is None:
        return ("The target is not a number; nothing stretched.",
                None, 0.0, "")
    if scene is None:
        return "No scene is available; nothing stretched.", None, 0.0, ""
    anchor = _migrate_anchor(dimension.get("anchor"))
    first_desc, second_desc = _dimension_sides(dimension)
    reference, warning = resolve_face(scene, first_desc)
    if reference is None:
        return warning, None, 0.0, ""
    driven, warning = resolve_face(scene, second_desc)
    if driven is None:
        return warning, None, 0.0, ""
    if reference[2] is driven[2]:
        return ("Reference and driven resolved to the same face "
                "(%s); nothing stretched."
                % face_label(second_desc)), None, 0.0
    centre_a = face_centre(reference[2])
    centre_b = face_centre(driven[2])
    if centre_a is None or centre_b is None:
        return ("A face has no geometry to measure; nothing "
                "stretched."), None, 0.0
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    face_normal(reference[2]))
    measured = _projected(centre_a, centre_b, vector)
    delta_value = target_delta(measured, target)
    if abs(delta_value) <= _EPS:
        return "", measured, 0.0, ""
    first_vertices = []
    seen_first = set()
    for vertex in _face_vertices(reference[2]):
        if id(vertex) not in seen_first:
            seen_first.add(id(vertex)); first_vertices.append(vertex)
    second_vertices = []
    seen_second = set()
    for vertex in _face_vertices(driven[2]):
        if id(vertex) not in seen_second:
            seen_second.add(id(vertex)); second_vertices.append(vertex)
    if not first_vertices or not second_vertices:
        return ("A selected face exposes no vertices to move; "
                "nothing stretched."), measured, 0.0, ""
    if seen_first & seen_second:
        return ("First and second faces share vertices; "
                "nothing stretched."), measured, 0.0, ""
    history = _history_for(viewport, scene)
    shifts = _anchor_shifts(anchor, delta_value)
    moves = []
    for owned, vertices, shift_value in (
            (reference, first_vertices, shifts[0]),
            (driven, second_vertices, shifts[1])):
        if abs(shift_value) <= _EPS:
            continue
        shift = tuple(vector[a] * shift_value for a in range(3))
        for vertex in vertices:
            point = _point_tuple(vertex)
            if point is not None:
                moves.append((vertex,
                              tuple(point[a] + shift[a]
                                    for a in range(3)),
                              shift, owned[1]))
    if not moves:
        return ("The selected face vertices expose no positions; "
                "nothing stretched."), measured, 0.0, ""
    failures = []
    mesh = moves[0][3]
    loose = reference[0] is None or driven[0] is None

    def mutate(*_args, moves=moves):
        for vertex, point, _shift, move_mesh in moves:
            if not _set_vertex(vertex, point, move_mesh):
                failures.append(vertex)

    def run(command):
        if not _execute_history(history, command):
            return "The history exposes no execute route."
        if getattr(history, "last_error", None):
            return "See the IngeTrazo error log."
        return ""

    route = ""; command_error = ""; after = measured
    if MoveVerticesCommand is not None and history is not None:
        try:
            command = _build_move_vertices_command(moves)
        except Exception as exc:
            command = None
            command_error = ("MoveVerticesCommand build failed: %s"
                             % exc)
        if command is None:
            command_error = command_error or (
                "MoveVerticesCommand unavailable")
        else:
            try:
                error = run(command)
                if error: command_error = error
            except Exception as exc: command_error = str(exc)
            after, _warning = measure_face_dimension(scene, dimension)
            if after is not None and abs(after - measured) > _EPS:
                route = "MoveVerticesCommand, one undo step"
            elif not command_error:
                command_error = ("MoveVerticesCommand ran without "
                                 "moving the vertices")
    if not route and SnapshotMutation is not None and history is not None:
        command = None
        for build in (lambda: SnapshotMutation(mutate, mesh=mesh), lambda: SnapshotMutation(mesh, mutate), lambda: SnapshotMutation(mutate)):
            try: command = build(); break
            except TypeError: continue
        if command is None: command_error = "SnapshotMutation refused the stretch"
        else:
            try:
                error = run(command)
                if error: command_error = error
                else: route = "SnapshotMutation, one undo step"
            except Exception as exc: command_error = str(exc)
        after, _warning = measure_face_dimension(scene, dimension)
        if loose and SnapshotImport is not None and (after is None or abs(after - measured) <= _EPS):
            failures.clear()
            try: error = run(SnapshotImport(lambda *_args: mutate()))
            except Exception as exc: error = str(exc)
            if not error:
                route = "SnapshotImport, one undo step"
                after, _warning = measure_face_dimension(scene, dimension)
            elif not command_error: command_error = error
    elif not route and not command_error:
        command_error = "MoveVerticesCommand, SnapshotMutation or history unavailable"
    if after is None or abs(after - measured) <= _EPS:
        failures.clear(); mutate()
        after, _warning = measure_face_dimension(scene, dimension)
        if after is not None and abs(after - measured) > _EPS:
            route = "direct vertex mutation fallback (%s; undo may not include this move)" % command_error
    if after is None or abs(after - measured) <= _EPS:
        detail = (" %d of %d vertices refused the new position."
                  % (len(failures), len(moves))) if failures else ""
        return ("Apply ran, but neither the native command (%s) "
                "nor direct vertex mutation moved the driven face "
                "(%s).%s" % (command_error,
                face_label(second_desc), detail)), measured, 0.0, ""
    # Keep the saved signature on the face as stretched, so the
    # next rewrite resolves the same faces.
    for key, owned in (("first", reference), ("second", driven)):
        centre = face_centre(owned[2])
        if centre is not None:
            dimension[key]["centre"] = list(centre)
        dimension[key]["normal"] = list(face_normal(owned[2]))
    dimension["anchor"] = anchor
    (dimension["reference"],
     dimension["driven"]) = _reference_driven(
        dimension["first"], dimension["second"], anchor)
    return "", measured, delta_value, route

# ---------------------------------------------------------------------------
# Edge stretch: rewriting the dimension moves the driven edge.
# ---------------------------------------------------------------------------

def edge_centre(edge):
    points = [_point_tuple(v) for v in _edge_endpoints(edge)]
    points = [p for p in points if p is not None]
    if not points:
        return None
    return tuple(sum(p[a] for p in points) / len(points)
                 for a in range(3))


def edge_direction(edge):
    points = [_point_tuple(v) for v in _edge_endpoints(edge)]
    points = [p for p in points if p is not None]
    if len(points) < 2:
        return (1.0, 0.0, 0.0)
    diff = [points[-1][a] - points[0][a] for a in range(3)]
    length = sum(v * v for v in diff) ** 0.5
    if length <= _EPS:
        return (1.0, 0.0, 0.0)
    return tuple(v / length for v in diff)


def _own_edge(scene, edge):
    owners = _face_owners(scene)
    for group, mesh in owners:
        for kept in list(getattr(mesh, "edges", ()) or ()):
            if kept is edge:
                return group, mesh, kept
    centre = edge_centre(edge)
    if centre is not None:
        direction = edge_direction(edge)
        best, best_dist = None, None
        for group, mesh in owners:
            for kept in list(getattr(mesh, "edges", ()) or ()):
                kept_centre = edge_centre(kept)
                if kept_centre is None:
                    continue
                dist = sum((kept_centre[a] - centre[a]) ** 2
                           for a in range(3)) ** 0.5
                dot = abs(sum(edge_direction(kept)[a] * direction[a]
                              for a in range(3)))
                if dot > 0.9 and (best_dist is None
                                  or dist < best_dist):
                    best, best_dist = (group, mesh, kept), dist
        if best is not None and best_dist <= 1e-6:
            return best
    mesh = getattr(edge, "mesh", None)
    if mesh is not None:
        return None, mesh, edge
    return None


def selected_edges(scene, viewport=None, app=None):
    """Selected edges with owner: [(group or None, mesh, edge)]."""
    found = []
    for item in _selection_items(scene, viewport, app):
        if _is_edge(item):
            owned = _own_edge(scene, item)
            if owned is not None and all(
                    owned[2] is not kept[2] for kept in found):
                found.append(owned)
    return found


def _edge_descriptor(group, mesh, edge, axis_vector):
    edges = list(getattr(mesh, "edges", ()) or ())
    index = next((i for i, e in enumerate(edges) if e is edge), -1)
    uid, name = (group_identity(group) if group is not None
                 else (None, "Loose geometry"))
    endpoints = [_point_tuple(v) for v in _edge_endpoints(edge)]
    return {
        "uid": uid, "name": name, "loose": group is None,
        "label": "%s edge %d" % (name, index + 1),
        "edge_index": index,
        "centre": list(edge_centre(edge) or (0.0, 0.0, 0.0)),
        "direction": list(edge_direction(edge)),
        "axis_vector": list(axis_vector),
        "endpoints": [list(p) for p in endpoints if p is not None],
    }


def resolve_edge(scene, descriptor):
    """Re-find a saved edge by owner, index and signature.

    The centre signature ignores displacement along the saved
    axis, so an edge already stretched once is still itself.
    Returns ((group, mesh, edge), warning).
    """
    if descriptor.get("loose"):
        mesh = getattr(scene, "loose_mesh", None)
        owners = [(None, mesh)] if mesh is not None else []
    else:
        group, warning = resolve_group(
            scene, descriptor.get("uid"), descriptor.get("name"))
        if group is None:
            return None, warning
        owners = [(group, mesh)
                  for _p, mesh, _m in _group_placements(group)]
    centre = descriptor.get("centre") or (0.0, 0.0, 0.0)
    direction = descriptor.get("direction") or (1.0, 0.0, 0.0)
    axis = descriptor.get("axis_vector") or direction
    axis_len = sum(v * v for v in axis) ** 0.5
    if axis_len <= _EPS:
        axis = direction
        axis_len = sum(v * v for v in axis) ** 0.5 or 1.0
    axis = [v / axis_len for v in axis]

    def score(index, edge):
        edge_c = edge_centre(edge)
        if edge_c is None:
            return None
        dot = abs(sum(edge_direction(edge)[a] * direction[a]
                      for a in range(3)))
        if dot < 0.5:
            return None
        diff = [edge_c[a] - centre[a] for a in range(3)]
        along = sum(diff[a] * axis[a] for a in range(3))
        perp = sum((diff[a] - along * axis[a]) ** 2
                   for a in range(3)) ** 0.5
        return perp + (0.0 if index == descriptor.get(
            "edge_index") else 0.001)

    saved_index = descriptor.get("edge_index")
    if isinstance(saved_index, int) and saved_index >= 0:
        for group, mesh in owners:
            edges = list(getattr(mesh, "edges", ()) or ())
            if saved_index < len(edges):
                edge = edges[saved_index]
                value = score(saved_index, edge)
                if value is not None and value <= 1e-6:
                    return (group, mesh, edge), ""
    best, best_score = None, None
    for group, mesh in owners:
        edges = list(getattr(mesh, "edges", ()) or ())
        for index, edge in enumerate(edges):
            value = score(index, edge)
            if value is not None and (best_score is None
                                      or value < best_score):
                best, best_score = (group, mesh, edge), value
    if best is None:
        return None, ("Edge of %s was not found in this file."
                      % descriptor.get("name"))
    return best, ""


def make_edge_dimension(scene, viewport, app, axis_name, name="", anchor="Centre", custom_axis_vector=None):
    """Capture from the selection; (dimension, measured, error)."""
    found = selected_edges(scene, viewport, app)
    if len(found) != 2:
        return None, None, (
            "Edge stretch needs exactly 2 selected edges; found "
            "%d and %s. Click the two edges themselves, then "
            "Capture dimension."
            % (len(found),
               selection_summary(scene, viewport, app)))
    (group_a, mesh_a, edge_a), (group_b, mesh_b, edge_b) = found
    centre_a, centre_b = edge_centre(edge_a), edge_centre(edge_b)
    if centre_a is None or centre_b is None:
        return None, None, "A selected edge has no geometry to measure."
    vector = _axis_vector(axis_name, centre_a, centre_b,
                          edge_direction(edge_a), custom_axis_vector)
    measured = _projected(centre_a, centre_b, vector)
    if edge_a is edge_b:
        return None, None, (
            "Both selections resolved to the same edge; nothing "
            "captured. Select two different edges.")
    shared = ({id(v) for v in _edge_endpoints(edge_a)}
              & {id(v) for v in _edge_endpoints(edge_b)})
    if shared:
        return None, None, (
            "The two selected edges share a vertex, so stretching "
            "one would move the other; nothing captured. Select "
            "two edges that do not touch.")
    anchor = _migrate_anchor(anchor)
    first = _edge_descriptor(group_a, mesh_a, edge_a, vector)
    second = _edge_descriptor(group_b, mesh_b, edge_b, vector)
    reference, driven = _reference_driven(first, second, anchor)
    dimension = {
        "name": name or "%s edge to %s edge" % (
            first["name"], second["name"]),
        "kind": "edge", "axis": axis_name, "anchor": anchor,
        "target": measured, "first": first, "second": second,
        "reference": reference, "driven": driven,
    }
    if axis_name == "Selected line":
        dimension["axis_vector"] = list(vector)
    return dimension, measured, ""


def edge_label(descriptor):
    return (descriptor.get("label")
            or "%s edge" % descriptor.get("name", "Loose geometry"))


def measure_edge_dimension(scene, dimension):
    first_desc, second_desc = _dimension_sides(dimension)
    reference, warning = resolve_edge(scene, first_desc)
    if reference is None:
        return None, warning
    driven, warning = resolve_edge(scene, second_desc)
    if driven is None:
        return None, warning
    centre_a = edge_centre(reference[2])
    centre_b = edge_centre(driven[2])
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    edge_direction(reference[2]))
    return _projected(centre_a, centre_b, vector), ""


def apply_edge_dimension(viewport, scene, dimension, target=None):
    """Stretch: move only the driven edge vertices along the axis.

    Faces sharing those vertices stretch with the edge; the
    reference edge never moves. The native MoveVerticesCommand
    is built exactly as the console proved it:
    MoveVerticesCommand(positions, delta).
    Returns (error, measured_before, delta_applied, route).
    """
    if target is None:
        target = dimension["target"]
    target = parse_target(target)
    if target is None:
        return ("The target is not a number; nothing stretched.",
                None, 0.0, "")
    if scene is None:
        return "No scene is available; nothing stretched.", None, 0.0, ""
    anchor = _migrate_anchor(dimension.get("anchor"))
    first_desc, second_desc = _dimension_sides(dimension)
    reference, warning = resolve_edge(scene, first_desc)
    if reference is None:
        return warning, None, 0.0, ""
    driven, warning = resolve_edge(scene, second_desc)
    if driven is None:
        return warning, None, 0.0, ""
    if reference[2] is driven[2]:
        return ("Reference and driven resolved to the same edge "
                "(%s); nothing stretched."
                % edge_label(second_desc)), None, 0.0, ""
    centre_a = edge_centre(reference[2])
    centre_b = edge_centre(driven[2])
    if centre_a is None or centre_b is None:
        return ("An edge has no geometry to measure; nothing "
                "stretched."), None, 0.0, ""
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    edge_direction(reference[2]))
    measured = _projected(centre_a, centre_b, vector)
    delta_value = target_delta(measured, target)
    if abs(delta_value) <= _EPS:
        return "", measured, 0.0, ""
    first_vertices = []
    seen_first = set()
    for vertex in _edge_endpoints(reference[2]):
        if id(vertex) not in seen_first:
            seen_first.add(id(vertex)); first_vertices.append(vertex)
    second_vertices = []
    seen_second = set()
    for vertex in _edge_endpoints(driven[2]):
        if id(vertex) not in seen_second:
            seen_second.add(id(vertex)); second_vertices.append(vertex)
    if not first_vertices or not second_vertices:
        return ("A selected edge exposes no vertices to move; "
                "nothing stretched."), measured, 0.0, ""
    if seen_first & seen_second:
        return ("First and second edges share vertices; "
                "nothing stretched."), measured, 0.0, ""
    history = _history_for(viewport, scene)
    shifts = _anchor_shifts(anchor, delta_value)
    moves = []
    for owned, vertices, shift_value in (
            (reference, first_vertices, shifts[0]),
            (driven, second_vertices, shifts[1])):
        if abs(shift_value) <= _EPS:
            continue
        shift = tuple(vector[a] * shift_value for a in range(3))
        for vertex in vertices:
            point = _point_tuple(vertex)
            if point is not None:
                moves.append((vertex,
                              tuple(point[a] + shift[a]
                                    for a in range(3)),
                              shift, owned[1]))
    if not moves:
        return ("The selected edge vertices expose no positions; "
                "nothing stretched."), measured, 0.0, ""
    failures = []
    mesh = moves[0][3]
    loose = reference[0] is None or driven[0] is None

    def mutate(*_args, moves=moves):
        for vertex, point, _shift, move_mesh in moves:
            if not _set_vertex(vertex, point, move_mesh):
                failures.append(vertex)

    def run(command):
        if not _execute_history(history, command):
            return "The history exposes no execute route."
        if getattr(history, "last_error", None):
            return "See the IngeTrazo error log."
        return ""

    route = ""; command_error = ""; after = measured
    if MoveVerticesCommand is not None and history is not None:
        try:
            command = _build_move_vertices_command(moves)
        except Exception as exc:
            command = None
            command_error = ("MoveVerticesCommand build failed: %s"
                             % exc)
        if command is None:
            command_error = command_error or (
                "MoveVerticesCommand unavailable")
        else:
            try:
                error = run(command)
                if error: command_error = error
            except Exception as exc: command_error = str(exc)
            after, _warning = measure_edge_dimension(scene, dimension)
            if after is not None and abs(after - measured) > _EPS:
                route = "MoveVerticesCommand, one undo step"
            elif not command_error:
                command_error = ("MoveVerticesCommand ran without "
                                 "moving the vertices")
    if not route and SnapshotMutation is not None and history is not None:
        command = None
        for build in (lambda: SnapshotMutation(mutate, mesh=mesh), lambda: SnapshotMutation(mesh, mutate), lambda: SnapshotMutation(mutate)):
            try: command = build(); break
            except TypeError: continue
        if command is None: command_error = "SnapshotMutation refused the stretch"
        else:
            try:
                error = run(command)
                if error: command_error = error
                else: route = "SnapshotMutation, one undo step"
            except Exception as exc: command_error = str(exc)
        after, _warning = measure_edge_dimension(scene, dimension)
        if loose and SnapshotImport is not None and (after is None or abs(after - measured) <= _EPS):
            failures.clear()
            try: error = run(SnapshotImport(lambda *_args: mutate()))
            except Exception as exc: error = str(exc)
            if not error:
                route = "SnapshotImport, one undo step"
                after, _warning = measure_edge_dimension(scene, dimension)
            elif not command_error: command_error = error
    elif not route and not command_error:
        command_error = "MoveVerticesCommand, SnapshotMutation or history unavailable"
    if after is None or abs(after - measured) <= _EPS:
        failures.clear(); mutate()
        after, _warning = measure_edge_dimension(scene, dimension)
        if after is not None and abs(after - measured) > _EPS:
            route = "direct vertex mutation fallback (%s; undo may not include this move)" % command_error
    if after is None or abs(after - measured) <= _EPS:
        detail = (" %d of %d vertices refused the new position."
                  % (len(failures), len(moves))) if failures else ""
        return ("Apply ran, but neither the native command (%s) "
                "nor direct vertex mutation moved the driven edge "
                "(%s).%s" % (command_error,
                edge_label(second_desc), detail)), measured, 0.0, ""
    for key, owned in (("first", reference), ("second", driven)):
        centre = edge_centre(owned[2])
        if centre is not None:
            dimension[key]["centre"] = list(centre)
        dimension[key]["direction"] = list(edge_direction(owned[2]))
        dimension[key]["axis_vector"] = list(vector)
        endpoints = [_point_tuple(v)
                     for v in _edge_endpoints(owned[2])]
        dimension[key]["endpoints"] = [
            list(p) for p in endpoints if p is not None]
    dimension["anchor"] = anchor
    (dimension["reference"],
     dimension["driven"]) = _reference_driven(
        dimension["first"], dimension["second"], anchor)
    return "", measured, delta_value, route



# ---------------------------------------------------------------------------
# Selected lines: distance between two sets of selected lines (edges).
# ---------------------------------------------------------------------------

def _edge_group_vertices(owned_edges):
    """Unique vertex objects across a list of (group, mesh, edge)."""
    seen = set()
    vertices = []
    for _group, _mesh, edge in owned_edges:
        for vertex in _edge_endpoints(edge):
            if id(vertex) not in seen:
                seen.add(id(vertex))
                vertices.append(vertex)
    return vertices


def _edge_group_centre(owned_edges):
    """Bounding-box midpoint of all unique vertices in an edge group."""
    points = [_point_tuple(v) for v in _edge_group_vertices(owned_edges)]
    points = [p for p in points if p is not None]
    if not points:
        return None
    return tuple(
        0.5 * (min(p[a] for p in points) + max(p[a] for p in points))
        for a in range(3)
    )


def _edge_group_direction(owned_edges):
    """Dominant direction of an edge group (fallback for Auto axis)."""
    if not owned_edges:
        return (1.0, 0.0, 0.0)
    return edge_direction(owned_edges[0][2])


def _edge_group_descriptor(owned_edges, axis_vector):
    edge_descs = [
        _edge_descriptor(group, mesh, edge, axis_vector)
        for group, mesh, edge in owned_edges
    ]
    owner_names = []
    for desc in edge_descs:
        name = desc.get("name") or "Loose geometry"
        if name not in owner_names:
            owner_names.append(name)
    all_loose = all(desc.get("loose") for desc in edge_descs)
    if len(owner_names) == 1:
        name = owner_names[0]
        uid = edge_descs[0].get("uid")
    else:
        name = "Mixed edges"
        uid = None
    count = len(edge_descs)
    noun = "edge" if count == 1 else "edges"
    return {
        "uid": uid,
        "name": name,
        "loose": all_loose,
        "label": "%s (%d %s)" % (name, count, noun),
        "count": count,
        "centre": list(_edge_group_centre(owned_edges) or (0.0, 0.0, 0.0)),
        "direction": list(_edge_group_direction(owned_edges)),
        "axis_vector": list(axis_vector),
        "edges": edge_descs,
    }


def edge_group_label(descriptor):
    label = descriptor.get("label")
    if label:
        return label
    edges = descriptor.get("edges") or ()
    count = len(edges)
    noun = "edge" if count == 1 else "edges"
    return "%s (%d %s)" % (
        descriptor.get("name", "Loose geometry"), count, noun)


def resolve_edge_group(scene, descriptor):
    """Re-find a saved group of edges; ([(group, mesh, edge), ...], warning)."""
    edge_descs = descriptor.get("edges") or ()
    if not edge_descs:
        return None, ("Selected lines %s has no saved edges."
                      % descriptor.get("name", "Edges"))
    resolved = []
    seen = set()
    missing = 0
    last_warning = ""
    for edge_desc in edge_descs:
        owned, warning = resolve_edge(scene, edge_desc)
        if owned is None:
            missing += 1
            if warning:
                last_warning = warning
            continue
        if id(owned[2]) not in seen:
            seen.add(id(owned[2]))
            resolved.append(owned)
    if not resolved:
        return None, (last_warning or
                      "No edges from %s were found in this file."
                      % edge_group_label(descriptor))
    warning = ""
    if missing:
        warning = ("%d of %d edges in %s were not found; using the "
                   "remaining %d."
                   % (missing, len(edge_descs),
                      edge_group_label(descriptor), len(resolved)))
    return resolved, warning


def make_edge_group_dimension(scene, first_owned, second_owned,
                              axis_name, name="", anchor="Centre",
                              custom_axis_vector=None):
    """Capture a dimension from a first group of edges to a second."""
    if not first_owned:
        return None, None, (
            "The first selected lines set is empty. Select one or more "
            "edges first.")
    if not second_owned:
        return None, None, (
            "The second selected lines set is empty. Select one or more "
            "edges for the second group.")
    first_edge_ids = {id(edge) for _g, _m, edge in first_owned}
    second_edge_ids = {id(edge) for _g, _m, edge in second_owned}
    if first_edge_ids & second_edge_ids:
        return None, None, (
            "The first and second selected lines share at least one "
            "edge; nothing captured. Select two separate groups "
            "of edges.")
    first_vertex_ids = {id(v) for v in _edge_group_vertices(first_owned)}
    second_vertex_ids = {id(v) for v in _edge_group_vertices(second_owned)}
    if first_vertex_ids & second_vertex_ids:
        return None, None, (
            "The two selected lines share vertices, so moving one "
            "would deform the other; nothing captured. Select two "
            "groups of lines that do not touch.")
    centre_a = _edge_group_centre(first_owned)
    centre_b = _edge_group_centre(second_owned)
    if centre_a is None or centre_b is None:
        return None, None, (
            "The selected lines have no geometry to measure.")
    vector = _axis_vector(axis_name, centre_a, centre_b,
                          _edge_group_direction(first_owned),
                          custom_axis_vector)
    measured = _projected(centre_a, centre_b, vector)
    anchor = _migrate_anchor(anchor)
    first = _edge_group_descriptor(first_owned, vector)
    second = _edge_group_descriptor(second_owned, vector)
    reference, driven = _reference_driven(first, second, anchor)
    dimension = {
        "name": name or "%s to %s" % (
            edge_group_label(first), edge_group_label(second)),
        "kind": "edge_group",
        "axis": axis_name,
        "anchor": anchor,
        "target": measured,
        "first": first,
        "second": second,
        "reference": reference,
        "driven": driven,
    }
    if axis_name == "Selected line":
        dimension["axis_vector"] = list(vector)
    return dimension, measured, ""


def measure_edge_group_dimension(scene, dimension):
    first_desc, second_desc = _dimension_sides(dimension)
    first_owned, warning_a = resolve_edge_group(scene, first_desc)
    if not first_owned:
        return None, warning_a
    second_owned, warning_b = resolve_edge_group(scene, second_desc)
    if not second_owned:
        return None, warning_b
    centre_a = _edge_group_centre(first_owned)
    centre_b = _edge_group_centre(second_owned)
    if centre_a is None or centre_b is None:
        return None, "The selected lines have no geometry to measure."
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    _edge_group_direction(first_owned))
    return _projected(centre_a, centre_b, vector), (warning_a or warning_b)


def apply_edge_group_dimension(viewport, scene, dimension, target=None):
    """Stretch: move the vertices of the driven selected lines along the axis."""
    if target is None:
        target = dimension["target"]
    target = parse_target(target)
    if target is None:
        return ("The target is not a number; nothing stretched.",
                None, 0.0, "")
    if scene is None:
        return "No scene is available; nothing stretched.", None, 0.0, ""
    anchor = _migrate_anchor(dimension.get("anchor"))
    first_desc, second_desc = _dimension_sides(dimension)
    first_owned, warning = resolve_edge_group(scene, first_desc)
    if not first_owned:
        return warning, None, 0.0, ""
    second_owned, warning = resolve_edge_group(scene, second_desc)
    if not second_owned:
        return warning, None, 0.0, ""
    if ({id(e) for _g, _m, e in first_owned}
            & {id(e) for _g, _m, e in second_owned}):
        return ("First and second selected lines share edges; "
                "nothing stretched."), None, 0.0, ""
    centre_a = _edge_group_centre(first_owned)
    centre_b = _edge_group_centre(second_owned)
    if centre_a is None or centre_b is None:
        return ("The selected lines have no geometry to measure; nothing "
                "stretched."), None, 0.0, ""
    vector = _dimension_axis_vector(dimension, centre_a, centre_b,
                                    _edge_group_direction(first_owned))
    measured = _projected(centre_a, centre_b, vector)
    delta_value = target_delta(measured, target)
    if abs(delta_value) <= _EPS:
        return "", measured, 0.0, ""

    def _collect_vertices_with_mesh(owned_edges):
        seen = set()
        out = []
        for _group, mesh, edge in owned_edges:
            for vertex in _edge_endpoints(edge):
                if id(vertex) not in seen:
                    seen.add(id(vertex))
                    out.append((vertex, mesh))
        return out, seen

    first_items, seen_first = _collect_vertices_with_mesh(first_owned)
    second_items, seen_second = _collect_vertices_with_mesh(second_owned)
    if not first_items or not second_items:
        return ("The selected lines expose no vertices to move; "
                "nothing stretched."), measured, 0.0, ""
    if seen_first & seen_second:
        return ("First and second selected lines share vertices; "
                "nothing stretched."), measured, 0.0, ""
    history = _history_for(viewport, scene)
    shifts = _anchor_shifts(anchor, delta_value)
    moves = []
    for items, shift_value in (
            (first_items, shifts[0]),
            (second_items, shifts[1])):
        if abs(shift_value) <= _EPS:
            continue
        shift = tuple(vector[a] * shift_value for a in range(3))
        for vertex, move_mesh in items:
            point = _point_tuple(vertex)
            if point is not None:
                moves.append((vertex,
                              tuple(point[a] + shift[a]
                                    for a in range(3)),
                              shift, move_mesh))
    if not moves:
        return ("The selected lines vertices expose no positions; "
                "nothing stretched."), measured, 0.0, ""
    failures = []
    meshes = []
    for _vertex, _point, _shift, move_mesh in moves:
        if all(move_mesh is not kept for kept in meshes):
            meshes.append(move_mesh)
    loose = any(g is None for g, _m, _e in (first_owned + second_owned))

    def mutate(*_args, moves=moves):
        for vertex, point, _shift, move_mesh in moves:
            if not _set_vertex(vertex, point, move_mesh):
                failures.append(vertex)

    def run(command):
        if not _execute_history(history, command):
            return "The history exposes no execute route."
        if getattr(history, "last_error", None):
            return "See the IngeTrazo error log."
        return ""

    route = ""; command_error = ""; after = measured
    if MoveVerticesCommand is not None and history is not None:
        try:
            command = _build_move_vertices_command(moves)
        except Exception as exc:
            command = None
            command_error = ("MoveVerticesCommand build failed: %s"
                             % exc)
        if command is None:
            command_error = command_error or (
                "MoveVerticesCommand unavailable")
        else:
            try:
                error = run(command)
                if error: command_error = error
            except Exception as exc: command_error = str(exc)
            after, _warning = measure_edge_group_dimension(scene, dimension)
            if after is not None and abs(after - measured) > _EPS:
                route = "MoveVerticesCommand, one undo step"
            elif not command_error:
                command_error = ("MoveVerticesCommand ran without "
                                 "moving the vertices")
    if not route and SnapshotMutation is not None and history is not None:
        def _build_snapshot(mesh_obj):
            def _mutate_mesh(*_args, target_mesh=mesh_obj):
                for vertex, point, _shift, move_mesh in moves:
                    if move_mesh is target_mesh:
                        if not _set_vertex(vertex, point, move_mesh):
                            failures.append(vertex)
            for build in (
                lambda: SnapshotMutation(_mutate_mesh, mesh=mesh_obj),
                lambda: SnapshotMutation(mesh_obj, _mutate_mesh),
                lambda: SnapshotMutation(_mutate_mesh),
            ):
                try:
                    return build()
                except TypeError:
                    continue
            return None
        commands = [c for c in (_build_snapshot(m) for m in meshes) if c is not None]
        if len(commands) == len(meshes) and commands:
            command = (CompoundCommand(commands)
                       if len(commands) > 1 and CompoundCommand is not None
                       else commands[0])
            try:
                error = run(command)
                if error: command_error = error
                else: route = "SnapshotMutation, one undo step"
            except Exception as exc: command_error = str(exc)
        else:
            command_error = "SnapshotMutation refused the stretch"
        after, _warning = measure_edge_group_dimension(scene, dimension)
        if loose and SnapshotImport is not None and (after is None or abs(after - measured) <= _EPS):
            failures.clear()
            try: error = run(SnapshotImport(lambda *_args: mutate()))
            except Exception as exc: error = str(exc)
            if not error:
                route = "SnapshotImport, one undo step"
                after, _warning = measure_edge_group_dimension(scene, dimension)
            elif not command_error: command_error = error
    elif not route and not command_error:
        command_error = "MoveVerticesCommand, SnapshotMutation or history unavailable"
    if after is None or abs(after - measured) <= _EPS:
        failures.clear(); mutate()
        after, _warning = measure_edge_group_dimension(scene, dimension)
        if after is not None and abs(after - measured) > _EPS:
            route = "direct vertex mutation fallback (%s; undo may not include this move)" % command_error
    if after is None or abs(after - measured) <= _EPS:
        detail = (" %d of %d vertices refused the new position."
                  % (len(failures), len(moves))) if failures else ""
        return ("Apply ran, but neither the native command (%s) "
                "nor direct vertex mutation moved the driven line "
                "group (%s).%s" % (command_error,
                edge_group_label(second_desc), detail)), measured, 0.0, ""
    for key, owned_edges in (("first", first_owned), ("second", second_owned)):
        dimension[key] = _edge_group_descriptor(owned_edges, vector)
    dimension["anchor"] = anchor
    (dimension["reference"],
     dimension["driven"]) = _reference_driven(
        dimension["first"], dimension["second"], anchor)
    return "", measured, delta_value, route


# ---------------------------------------------------------------------------
# Panel and tool registration.
# ---------------------------------------------------------------------------

try:
    from tools.base import Tool
except Exception:  # outside IngeTrazo: keep the module importable
    Tool = object

_APP = None
_PANEL = None


class ResizeTool(Tool):
    name = PLUGIN_NAME
    description = "Resize geometry by rewriting a captured dimension."
    uses_snap = False

    def __init__(self):
        pass

    def on_activate(self, viewport):
        if _APP is not None and _PANEL is not None:
            try:
                _APP.show_panel(_PANEL)
            except Exception:
                pass


def _build_panel(app):
    from PySide6.QtWidgets import (
        QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
        QLineEdit, QListWidget, QMessageBox, QPushButton,
        QVBoxLayout, QWidget,
    )

    panel = QWidget()
    panel.setWindowTitle(PLUGIN_NAME)
    root = QVBoxLayout(panel)
    root.setContentsMargins(8, 8, 8, 8)
    root.setSpacing(6)

    status = QLabel(
        "Resize ready. Select two sets of lines, two edges, two faces or two groups, then click Capture 1st selected lines.")
    status.setWordWrap(True)
    status.setMinimumHeight(30)
    status.setStyleSheet("font-weight: bold;")
    root.addWidget(status)

    # Section 1: capture only. These fields are read by the
    # Capture button and by nothing else; selecting a saved
    # dimension never rewrites them.
    capture_box = QGroupBox("Capture dimension")
    capture_layout = QVBoxLayout(capture_box)
    form = QFormLayout()
    mode_combo = QComboBox()
    mode_combo.addItems(list(MODES))
    form.addRow("Mode", mode_combo)
    name_edit = QLineEdit()
    name_edit.setPlaceholderText("Dimension name")
    form.addRow("Name", name_edit)
    axis_combo = QComboBox()
    axis_combo.addItems(list(AXES))
    form.addRow("Axis", axis_combo)
    axis_line_row = QWidget()
    axis_line_layout = QHBoxLayout(axis_line_row)
    axis_line_layout.setContentsMargins(0, 0, 0, 0)
    axis_line_label = QLabel("Axis line: not set")
    axis_line_label.setWordWrap(True)
    capture_axis_line_button = QPushButton("Capture axis line")
    capture_axis_line_button.setObjectName("captureAxisLineButton")
    clear_axis_line_button = QPushButton("Clear")
    clear_axis_line_button.setObjectName("clearAxisLineButton")
    axis_line_layout.addWidget(axis_line_label, 1)
    axis_line_layout.addWidget(capture_axis_line_button)
    axis_line_layout.addWidget(clear_axis_line_button)
    axis_line_row.setVisible(False)
    form.addRow("", axis_line_row)
    anchor_combo = QComboBox()
    anchor_combo.addItems(list(ANCHORS))
    anchor_combo.setCurrentText("First selection")
    form.addRow("Anchor", anchor_combo)
    capture_layout.addLayout(form)
    edge_group_row = QWidget()
    edge_group_layout = QHBoxLayout(edge_group_row)
    edge_group_layout.setContentsMargins(0, 0, 0, 0)
    staged_first_label = QLabel("1st selected lines: not set")
    staged_first_label.setWordWrap(True)
    clear_first_button = QPushButton("Clear 1st")
    clear_first_button.setObjectName("clearFirstLineGroupButton")
    edge_group_layout.addWidget(staged_first_label, 1)
    edge_group_layout.addWidget(clear_first_button)
    edge_group_row.setVisible(False)
    capture_layout.addWidget(edge_group_row)
    capture_button = QPushButton("Capture dimension")
    capture_button.setMinimumHeight(34)
    capture_button.setStyleSheet(
        "font-size: 15px; font-weight: bold; padding: 6px;")
    capture_layout.addWidget(capture_button)
    root.addWidget(capture_box)

    # Section 2: rewrite the target of a captured dimension.
    # The target field is independent: capture, a host refresh
    # and selecting a list row never overwrite what is typed
    # here, and Apply reads this field exactly as typed.
    target_box = QGroupBox("Rewrite target")
    target_layout = QVBoxLayout(target_box)
    dimension_list = QListWidget()
    target_layout.addWidget(dimension_list)
    selected_label = QLabel("No dimension captured yet.")
    selected_label.setWordWrap(True)
    target_layout.addWidget(selected_label)
    target_form = QFormLayout()
    measured_label = QLabel("-")
    target_form.addRow("Measured", measured_label)
    # A plain text field, parsed by parse_target: a spin box can
    # leave typed text (a comma decimal, in pt-BR) unconfirmed
    # and silently apply the old value.
    target_edit = QLineEdit()
    target_edit.setPlaceholderText("Target, for example 3,5 or 3.5")
    target_form.addRow("Target", target_edit)
    target_layout.addLayout(target_form)
    action_row = QHBoxLayout()
    apply_button = QPushButton("Apply target")
    apply_button.setMinimumHeight(34)
    apply_button.setStyleSheet(
        "font-size: 15px; font-weight: bold; padding: 6px;")
    update_button = QPushButton("Update measured")
    delete_button = QPushButton("Delete")
    capture_button.setObjectName("captureDimensionButton")
    apply_button.setObjectName("applyTargetButton")
    update_button.setObjectName("updateMeasuredButton")
    delete_button.setObjectName("deleteDimensionButton")
    for button in (apply_button, update_button, delete_button):
        action_row.addWidget(button)
    target_layout.addLayout(action_row)
    root.addWidget(target_box)

    note = QLabel(
        "The reference stays; the driven selected lines, edge, face or group "
        "moves. In Selected lines, Edge stretch and Face stretch, rewriting "
        "Target stretches the solid. Distances are signed: a "
        "negative target crosses to the other side. Dimensions "
        "are saved in this file; save the file to keep them. "
        "Moving a component moves all its copies.")
    note.setWordWrap(True)
    root.addWidget(note)
    root.addStretch(1)

    state = {"dimensions": [], "scene_id": None,
             "last_index": None, "target_dirty": False,
             "staged_first_edges": None,
             "staged_first_scene_id": None,
             "custom_axis_vector": None,
             "custom_axis_label": "",
             "applying": False}

    def _update_edge_group_ui():
        is_eg = mode_combo.currentText() == "Selected lines"
        edge_group_row.setVisible(is_eg)
        staged = state["staged_first_edges"]
        if not staged:
            staged_first_label.setText("1st selected lines: not set")
            clear_first_button.setEnabled(False)
            capture_button.setText(
                "Capture 1st selected lines" if is_eg else "Capture dimension")
        else:
            count = len(staged)
            noun = "edge" if count == 1 else "edges"
            staged_first_label.setText(
                "1st selected lines: %d %s staged" % (count, noun))
            clear_first_button.setEnabled(True)
            capture_button.setText(
                "Capture 2nd selected lines" if is_eg else "Capture dimension")

    def clear_first_line_group(_checked=False):
        state["staged_first_edges"] = None
        state["staged_first_scene_id"] = None
        _update_edge_group_ui()
        set_status("Cleared 1st selected lines. Select the first lines and click Capture 1st selected lines.")

    clear_first_button.clicked.connect(clear_first_line_group)
    def _update_axis_line_ui():
        is_line = axis_combo.currentText() == "Selected line"
        axis_line_row.setVisible(is_line)
        vec = state["custom_axis_vector"]
        if vec is None:
            axis_line_label.setText("Axis line: not set")
            clear_axis_line_button.setEnabled(False)
        else:
            axis_line_label.setText(
                "Axis: (%.3f, %.3f, %.3f)" % (vec[0], vec[1], vec[2]))
            clear_axis_line_button.setEnabled(True)

    def capture_axis_line(_checked=False):
        try:
            current_scene = ensure_current()
            viewport = active_viewport()
            if current_scene is None or viewport is None:
                set_status("No viewport available; axis line not captured.", warn=True)
                return
            edges = selected_edges(current_scene, viewport, app)
            if len(edges) != 1:
                set_status(
                    "Capture axis line needs exactly 1 selected line; found %d and %s."
                    % (len(edges), selection_summary(current_scene, viewport, app)),
                    warn=True)
                return
            group, mesh, edge = edges[0]
            direction = _normalize_vector(edge_direction(edge))
            if direction is None:
                set_status("The selected line has zero length; choose another line.", warn=True)
                return
            state["custom_axis_vector"] = direction
            label = edge_label(_edge_descriptor(group, mesh, edge, direction))
            state["custom_axis_label"] = label
            _update_axis_line_ui()
            set_status(
                "Captured axis direction (%.3f, %.3f, %.3f) from %s."
                % (direction[0], direction[1], direction[2], label))
        except Exception as error:
            set_status("Capture axis line failed: %s" % (error,), warn=True)

    def clear_axis_line(_checked=False):
        state["custom_axis_vector"] = None
        state["custom_axis_label"] = ""
        _update_axis_line_ui()
        set_status("Cleared axis line. Select 1 line in the viewport and click Capture axis line.")

    capture_axis_line_button.clicked.connect(capture_axis_line)
    clear_axis_line_button.clicked.connect(clear_axis_line)
    axis_combo.currentTextChanged.connect(lambda _text: _update_axis_line_ui())
    mode_combo.currentTextChanged.connect(lambda _text: _update_edge_group_ui())
    _update_edge_group_ui()
    _update_axis_line_ui()

    def set_status(message, warn=False):
        """Every result lands here; nothing fails silently."""
        status.setText(message)
        try:
            status.setVisible(True)
            status.update()
            panel.update()
        except Exception:
            pass
        viewport = active_viewport()
        flash = getattr(viewport, "flash_status", None)
        if callable(flash):
            try:
                flash(message)
            except Exception:
                pass
        if warn:
            try:
                QMessageBox.warning(panel, PLUGIN_NAME, message)
            except Exception:
                pass

    def on_target_edited(_text=""):
        state["target_dirty"] = True

    target_edit.textEdited.connect(on_target_edited)

    def active_viewport():
        sources = [app, _resolved(getattr(app, "window", None)),
                   _resolved(getattr(app, "viewport", None))]
        for source in sources:
            if source is None:
                continue
            document = _resolved(getattr(source, "active_document", None))
            viewport = _resolved(getattr(document, "viewport", None))
            if viewport is not None and _resolved(
                    getattr(viewport, "scene", None)) is not None:
                return viewport
        return _resolved(getattr(app, "viewport", None))

    def scene():
        viewport = active_viewport()
        current = _resolved(getattr(viewport, "scene", None))
        if current is None:
            current = _resolved(getattr(viewport, "model", None))
        if current is None:
            current = _resolved(getattr(app, "scene", None))
        return current

    def list_label(dimension, measured=None):
        kind_val = dimension.get("kind")
        kind = ("selected lines " if kind_val == "edge_group"
                else ("%s " % kind_val if kind_val in ("edge", "face") else ""))
        def _side_text(desc):
            if kind_val == "edge":
                return edge_label(desc)
            if kind_val == "edge_group":
                return edge_group_label(desc)
            if kind_val == "face":
                return face_label(desc)
            return desc["name"]
        text = "%s: %s%s %s, %s -> %s, target %.3f" % (
            dimension["name"], kind, dimension["axis"],
            dimension["anchor"],
            _side_text(dimension["reference"]),
            _side_text(dimension["driven"]),
            dimension["target"])
        if measured is not None:
            text += ", measured %.3f" % measured
        return text

    def reload_list(select_index=None):
        # Rebuilding the list must never rewrite the fields the
        # user is editing: signals stay blocked while rows are
        # replaced, and a typed target survives any refresh.
        current_scene = scene()
        state["dimensions"] = (
            load_dimensions(current_scene)
            if current_scene is not None else [])
        state["scene_id"] = id(current_scene)
        dimension_list.blockSignals(True)
        try:
            dimension_list.clear()
            for dimension in state["dimensions"]:
                measured, _warning = (
                    measure_dimension(current_scene, dimension)
                    if current_scene is not None else (None, ""))
                dimension_list.addItem(list_label(dimension, measured))
            if state["dimensions"]:
                if select_index is None or select_index < 0:
                    select_index = state["last_index"]
                if select_index is not None and select_index >= 0:
                    select_index = max(
                        0, min(select_index,
                               len(state["dimensions"]) - 1))
                    dimension_list.setCurrentRow(select_index)
                    state["last_index"] = select_index
                else:
                    dimension_list.clearSelection()
                    dimension_list.setCurrentRow(-1)
                    state["last_index"] = None
            else:
                state["last_index"] = None
        finally:
            dimension_list.blockSignals(False)

    def ensure_current():
        current_scene = scene()
        if id(current_scene) != state["scene_id"]:
            reload_list()
        return current_scene

    def current_index():
        ensure_current()
        index = dimension_list.currentRow()
        if 0 <= index < len(state["dimensions"]):
            state["last_index"] = index
            return index
        # No row selected: the last captured dimension is the
        # one Apply acts on, instead of doing nothing.
        index = state["last_index"]
        if index is not None and 0 <= index < len(state["dimensions"]):
            return index
        return None

    def show_dimension(index):
        # Selecting a dimension updates only the Rewrite target
        # section readout. It never rewrites the capture fields
        # and never overwrites a typed target.
        dimension = state["dimensions"][index]
        state["last_index"] = index
        selected_label.setText(
            "Selected: %s (%s, axis %s, anchor %s). "
            "Rewrite Target, then Apply target."
            % (dimension["name"],
               "edge stretch" if dimension.get("kind") == "edge"
               else "selected lines" if dimension.get("kind") == "edge_group"
               else "face stretch" if dimension.get("kind") == "face"
               else "group distance",
               dimension["axis"], dimension["anchor"]))
        measured, warning = measure_dimension(scene(), dimension)
        measured_label.setText(
            "%.3f" % measured if measured is not None else "-")
        if warning:
            set_status(warning)

    def on_list_changed(row):
        if 0 <= row < len(state["dimensions"]):
            show_dimension(row)

    def capture(_checked=False):
        set_status("Capture dimension clicked; reading selection...")
        try:
            current_scene = ensure_current()
            viewport = active_viewport()
            if current_scene is None or viewport is None:
                set_status("No viewport available; nothing "
                           "captured.", warn=True)
                return
            if mode_combo.currentText() == "Selected lines":
                if (state["staged_first_edges"] is not None
                        and state["staged_first_scene_id"] != id(current_scene)):
                    state["staged_first_edges"] = None
                    state["staged_first_scene_id"] = None
                selected = selected_edges(current_scene, viewport, app)
                if state["staged_first_edges"] is None:
                    if not selected:
                        set_status(
                            "Selected lines needs at least 1 selected edge "
                            "for the first selected lines; found 0 and %s."
                            % selection_summary(current_scene, viewport, app),
                            warn=True)
                        return
                    state["staged_first_edges"] = list(selected)
                    state["staged_first_scene_id"] = id(current_scene)
                    _update_edge_group_ui()
                    count = len(selected)
                    noun = "edge" if count == 1 else "edges"
                    set_status(
                        "Staged 1st selected lines (%d %s). Now select the 2nd "
                        "lines and click Capture 2nd selected lines."
                        % (count, noun))
                    return
                if not selected:
                    set_status(
                        "Select at least 1 edge for the second selected lines "
                        "(found 0 and %s), or click Clear 1st to restart."
                        % selection_summary(current_scene, viewport, app),
                        warn=True)
                    return
                axis_name = axis_combo.currentText()
                custom_vec = state["custom_axis_vector"]
                if axis_name == "Selected line" and custom_vec is None:
                    set_status(
                        "Axis is set to Selected line, but no line direction is "
                        "captured yet. Select 1 line and click Capture axis line, "
                        "or change Axis.", warn=True)
                    return
                dimension, measured, error = make_edge_group_dimension(
                    current_scene,
                    state["staged_first_edges"],
                    selected,
                    axis_name,
                    name_edit.text().strip(),
                    anchor_combo.currentText(),
                    custom_vec)
                if error:
                    set_status(error, warn=True)
                    return
                state["staged_first_edges"] = None
                state["staged_first_scene_id"] = None
                _update_edge_group_ui()
                state["dimensions"].append(dimension)
                saved = save_dimensions(current_scene,
                                        state["dimensions"])
                index = len(state["dimensions"]) - 1
                state["last_index"] = index
                reload_list(select_index=index)
                show_dimension(index)
                set_status(
                    "Captured %s: selected lines %s, anchor %s, %s "
                    "(first selected lines) -> %s (second selected lines), "
                    "measured %.3f. Rewrite Target, then Apply target "
                    "to stretch.%s"
                    % (dimension["name"],
                       dimension["axis"], dimension["anchor"],
                       edge_group_label(dimension["first"]),
                       edge_group_label(dimension["second"]), measured,
                       "" if saved else
                       " Saving in this file is unavailable."))
                return
            if mode_combo.currentText() in ("Edge stretch",
                                            "Face stretch"):
                maker = (make_edge_dimension
                         if mode_combo.currentText() == "Edge stretch"
                         else make_face_dimension)
                axis_name = axis_combo.currentText()
                custom_vec = state["custom_axis_vector"]
                if axis_name == "Selected line" and custom_vec is None:
                    set_status(
                        "Axis is set to Selected line, but no line direction is "
                        "captured yet. Select 1 line and click Capture axis line, "
                        "or change Axis.", warn=True)
                    return
                dimension, measured, error = maker(
                    current_scene, viewport, app,
                    axis_name,
                    name_edit.text().strip(),
                    anchor_combo.currentText(),
                    custom_vec)
                if error:
                    set_status(error, warn=True)
                    return
                state["dimensions"].append(dimension)
                saved = save_dimensions(current_scene,
                                        state["dimensions"])
                index = len(state["dimensions"]) - 1
                state["last_index"] = index
                reload_list(select_index=index)
                show_dimension(index)
                label = (edge_label if dimension["kind"] == "edge"
                         else face_label)
                set_status(
                    "Captured %s: %s stretch %s, anchor %s, %s "
                    "(first selection) -> %s (second selection), "
                    "measured %.3f. Rewrite Target, then Apply "
                    "target to stretch.%s"
                    % (dimension["name"], dimension["kind"],
                       dimension["axis"], dimension["anchor"],
                       label(dimension["first"]),
                       label(dimension["second"]), measured,
                       "" if saved else
                       " Saving in this file is unavailable."))
                return
            groups = selected_groups(current_scene, viewport, app)
            if len(groups) != 2:
                set_status(
                    "Capture needs exactly 2 selected groups; "
                    "found %d and %s."
                    % (len(groups), selection_summary(
                        current_scene, viewport, app)), warn=True)
                return
            box_a, box_b = group_box(groups[0]), group_box(groups[1])
            if box_a is None or box_b is None:
                set_status("A selected group has no geometry to "
                           "measure; nothing captured.", warn=True)
                return
            axis_name = axis_combo.currentText()
            anchor = anchor_combo.currentText()
            if axis_name == "Selected line":
                custom_vec = _normalize_vector(state["custom_axis_vector"])
                if custom_vec is None:
                    set_status(
                        "Axis is set to Selected line, but no line direction is "
                        "captured yet. Select 1 line and click Capture axis line, "
                        "or change Axis.", warn=True)
                    return
                dim_axis = "Selected line"
                vector = custom_vec
                measured = _projected(_centre(box_a), _centre(box_b), vector)
            else:
                axis = choose_axis(box_a, box_b, axis_name)
                dim_axis = "XYZ"[axis]
                vector = None
                _unused, measured = measure(box_a, box_b, axis, anchor)
            first_uid, first_name = group_identity(groups[0])
            second_uid, second_name = group_identity(groups[1])
            first = {"uid": first_uid, "name": first_name}
            second = {"uid": second_uid, "name": second_name}
            reference, driven = _reference_driven(
                first, second, anchor)
            name = name_edit.text().strip() or (
                "%s to %s" % (first_name, second_name))
            dimension = {
                "name": name,
                "kind": "group",
                "axis": dim_axis,
                "anchor": anchor,
                "target": measured,
                "first": first,
                "second": second,
                "reference": reference,
                "driven": driven,
            }
            if vector is not None:
                dimension["axis_vector"] = list(vector)
            state["dimensions"].append(dimension)
            saved = save_dimensions(current_scene, state["dimensions"])
            index = len(state["dimensions"]) - 1
            state["last_index"] = index
            reload_list(select_index=index)
            show_dimension(index)
            set_status(
                "Captured %s: %s, anchor %s, %s (first "
                "selection) -> %s (second selection), measured "
                "%.3f. Edit Target, then Apply target.%s"
                % (name, dim_axis, anchor, first_name, second_name,
                   measured,
                   "" if saved else
                   " Saving in this file is unavailable."))
        except Exception as error:
            set_status("Capture failed; nothing captured: %s"
                       % (error,), warn=True)

    def apply_target(_checked=False):
        if state["applying"]:
            return
        state["applying"] = True
        set_status("Apply target clicked; applying %s..." % (target_edit.text() or "empty target"))
        try:
            target = parse_target(target_edit.text())
            if target is None:
                set_status(
                    "Target %r is not a number; nothing moved. "
                    "Write a value such as 3,5 or 3.5."
                    % target_edit.text(), warn=True)
                return
            index = current_index()
            if index is None:
                set_status(
                    "No dimension to apply: select two %s, click "
                    "Capture dimension, rewrite Target, then "
                    "Apply target. Nothing moved."
                    % ("edges" if mode_combo.currentText()
                       == "Edge stretch"
                       else "selected lines" if mode_combo.currentText()
                       == "Selected lines"
                       else "faces" if mode_combo.currentText()
                       == "Face stretch" else "groups"),
                    warn=True)
                return
            current_scene = scene()
            viewport = active_viewport()
            if current_scene is None:
                set_status("No scene is available; nothing moved.",
                           warn=True)
                return
            dimension = dict(state["dimensions"][index])
            for _key in ("first", "second", "reference", "driven"):
                if isinstance(dimension.get(_key), dict):
                    dimension[_key] = dict(dimension[_key])
            # Apply uses the dimension exactly as captured --
            # its own name, axis and anchor -- with the target
            # exactly as typed in the Rewrite target section.
            # The capture fields play no part here.
            # Pre-execution guard: block immediately if the requested
            # target equals the current measured distance, before calling
            # apply_dimension, touching history, or refreshing the viewport.
            current_measured, _measure_warning = measure_dimension(
                current_scene, dimension)
            if (current_measured is not None
                    and abs(target_delta(current_measured, target)) <= 1e-6):
                measured_label.setText("%.3f" % current_measured)
                set_status(
                    "Error: target %.3f is identical to the current "
                    "distance (%.3f) for %s. Execution blocked; enter "
                    "a different value."
                    % (target, current_measured, dimension["name"]),
                    warn=True)
                return
            dimension["target"] = target
            error, measured, delta, route = apply_dimension(
                viewport, current_scene, dimension, target)
            if error:
                set_status(error, warn=True)
                return
            if abs(delta) <= _EPS:
                measured_label.setText(
                    "%.3f" % measured if measured is not None else "-")
                set_status(
                    "Error: target %.3f is identical to the current "
                    "distance (%.3f) for %s. Execution blocked; enter "
                    "a different value."
                    % (target,
                       measured if measured is not None else target,
                       dimension["name"]),
                    warn=True)
                return
            state["dimensions"][index] = dimension
            save_dimensions(current_scene, state["dimensions"])
            _clear_viewport_selection(current_scene, viewport, app)
            loose_face = (
                dimension.get("kind") in ("edge", "edge_group", "face")
                and (dimension.get("first", {}).get("loose")
                     or dimension.get("second", {}).get("loose")))
            _schedule_refresh(
                viewport, current_scene, panel, loose=loose_face)
            # The typed target stays exactly as typed; Apply
            # never reformats or replaces it. Deselect both the
            # viewport and the list row after moving so a
            # redundant click on Apply target won't re-run it.
            measured_after, _warning = measure_dimension(
                current_scene, dimension)
            measured_label.setText(
                "%.3f" % measured_after
                if measured_after is not None else "-")
            state["last_index"] = None
            reload_list(select_index=None)
            dimension_list.blockSignals(True)
            try:
                dimension_list.clearSelection()
                dimension_list.setCurrentRow(-1)
            finally:
                dimension_list.blockSignals(False)
            state["last_index"] = None
            selected_label.setText(
                "Done. Select a dimension in the list to apply again.")
            _label = (edge_label if dimension.get("kind") == "edge"
                      else edge_group_label
                      if dimension.get("kind") == "edge_group"
                      else face_label
                      if dimension.get("kind") == "face"
                      else lambda d: d["name"])
            if dimension.get("anchor") == "Centre":
                driven_name = "%s and %s" % (
                    _label(dimension["first"]),
                    _label(dimension["second"]))
            else:
                driven_name = _label(dimension["driven"])
            if abs(delta) <= _EPS:
                message = (
                    "%s already at target %.3f (measured %.3f); "
                    "nothing moved because the values are equal. "
                    "Rewrite Target to a different value, then "
                    "Apply target."
                    % (dimension["name"], target,
                       measured if measured is not None else target))
            else:
                message = (
                    "%s: %s vertices moved %+.3f along %s, "
                    "measured %.3f -> %.3f via %s. "
                    "Viewport notified." % (
                        dimension["name"], driven_name, delta,
                        dimension["axis"], measured,
                        measured_after if measured_after is not None
                        else target, route or "native command"))
            set_status(message)
        except Exception as error:
            set_status("Apply target failed; nothing moved: %s"
                       % (error,), warn=True)
        finally:
            state["applying"] = False

    def update_measured(_checked=False):
        set_status("Update measured clicked; reading geometry...")
        try:
            index = current_index()
            if index is None:
                set_status("No dimension yet: capture one first. "
                           "Nothing moved.", warn=True)
                return
            dimension = state["dimensions"][index]
            measured, warning = measure_dimension(scene(), dimension)
            if measured is None:
                set_status(warning, warn=True)
                return
            measured_label.setText("%.3f" % measured)
            reload_list(select_index=index)
            set_status(
                "%s measured %.3f (target %.3f). Nothing moved."
                % (dimension["name"], measured, dimension["target"]))
        except Exception as error:
            set_status("Update measured failed: %s" % (error,),
                       warn=True)

    def delete_dimension(_checked=False):
        set_status("Delete clicked...")
        try:
            index = current_index()
            if index is None:
                set_status("No dimension to delete: capture one "
                           "first.", warn=True)
                return
            removed = state["dimensions"].pop(index)
            state["last_index"] = (
                min(index, len(state["dimensions"]) - 1)
                if state["dimensions"] else None)
            save_dimensions(scene(), state["dimensions"])
            reload_list(select_index=state["last_index"])
            if state["last_index"] is not None:
                show_dimension(state["last_index"])
            else:
                measured_label.setText("-")
                selected_label.setText(
                    "No dimension captured yet.")
            set_status("Deleted %s." % removed["name"])
        except Exception as error:
            set_status("Delete failed: %s" % (error,), warn=True)

    capture_button.clicked.connect(capture)
    apply_button.clicked.connect(apply_target)
    update_button.clicked.connect(update_measured)
    delete_button.clicked.connect(delete_dimension)
    def on_anchor_activated(_idx=0):
        new_anchor = anchor_combo.currentText()
        if new_anchor not in ANCHORS:
            return
        index = current_index()
        if index is None:
            set_status("Anchor set to %s for the next capture." % new_anchor)
            return
        current_scene = scene()
        dimension = state["dimensions"][index]
        first_desc, second_desc = _dimension_sides(dimension)
        dimension["anchor"] = new_anchor
        dimension["reference"], dimension["driven"] = _reference_driven(
            first_desc, second_desc, new_anchor)
        if current_scene is not None:
            save_dimensions(current_scene, state["dimensions"])
        reload_list(select_index=index)
        show_dimension(index)
        set_status(
            "Anchor set to %s for %s. Click Apply target to move."
            % (new_anchor, dimension["name"]))

    anchor_combo.activated.connect(on_anchor_activated)
    dimension_list.currentRowChanged.connect(on_list_changed)

    def refresh(*_args):
        # A host refresh reloads the list only; it never
        # rewrites a typed target or the status line.
        reload_list(select_index=dimension_list.currentRow())

    panel.refresh = refresh
    panel.status_label = status
    panel.dimension_list = dimension_list
    panel.capture_button = capture_button
    panel.apply_button = apply_button
    panel.update_button = update_button
    panel.delete_button = delete_button
    panel.mode_combo = mode_combo
    panel.name_edit = name_edit
    panel.axis_combo = axis_combo
    panel.axis_line_row = axis_line_row
    panel.axis_line_label = axis_line_label
    panel.capture_axis_line_button = capture_axis_line_button
    panel.clear_axis_line_button = clear_axis_line_button
    panel.anchor_combo = anchor_combo
    panel.edge_group_row = edge_group_row
    panel.staged_first_label = staged_first_label
    panel.clear_first_button = clear_first_button
    panel.measured_label = measured_label
    panel.target_edit = target_edit
    panel.target_spin = target_edit
    panel.capture_box = capture_box
    panel.target_box = target_box
    panel.selected_label = selected_label
    panel.dimensions = lambda: json.loads(
        json.dumps(state["dimensions"]))
    reload_list()
    if state["dimensions"] and state["last_index"] is not None:
        show_dimension(state["last_index"])
    return panel


def setup(app):
    global _APP, _PANEL
    _APP = app
    panel = _build_panel(app)
    _PANEL = panel
    dock = None
    for attempt in (
        lambda: app.add_panel(PLUGIN_NAME, panel),
        lambda: app.add_panel(PLUGIN_NAME, panel, name=PLUGIN_ID),
    ):
        try:
            dock = attempt()
            break
        except Exception:
            continue
    if dock is None:
        raise RuntimeError(
            "Could not create the Resize panel.")
    _PANEL = dock
    for _name in ("refresh", "status_label", "capture_button", "apply_button", "update_button", "delete_button", "dimension_list", "target_edit"):
        try: setattr(dock, _name, getattr(panel, _name))
        except Exception: pass
    try:
        app.add_menu_action(
            PLUGIN_NAME + "...",
            lambda _checked=False, d=dock: app.show_panel(d),
            tip="Resize geometry by rewriting a captured dimension.",
        )
    except Exception:
        pass
    return dock
