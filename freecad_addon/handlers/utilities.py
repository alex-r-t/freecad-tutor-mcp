"""1-to-1 FreeCAD tree, placement, datum, Part CSG, Sketcher, and viewport utility handlers."""

from typing import Any

import FreeCAD

from handlers.common import (
    find_parent_body,
    require_gui,
    resolve_doc,
    resolve_origin_feature,
    set_attachment_support,
    undo_transaction,
    vec_to_list,
    verify_object_valid,
)


def _vec3(values: list[float] | tuple[float, ...], default: tuple[float, float, float]) -> Any:
    """Convert a 2- or 3-element numeric list into a FreeCAD.Vector."""
    if not values:
        return FreeCAD.Vector(*default)
    x = float(values[0])
    y = float(values[1]) if len(values) > 1 else 0.0
    z = float(values[2]) if len(values) > 2 else 0.0
    return FreeCAD.Vector(x, y, z)


def _resolve_target_support(doc: Any, body: Any | None, support_name: str, subelements: list[str] | None) -> tuple[Any, str]:
    """Resolve an attachment support object (Origin plane/axis or named document object) + subelement."""
    if body is not None:
        origin_feat = resolve_origin_feature(body, support_name)
        if origin_feat is not None:
            return origin_feat, ""
    target = doc.getObject(support_name)
    if target is None:
        raise ValueError(f"Support object not found: {support_name}")
    sub = subelements[0] if subelements else ""
    return target, sub


# ── Model Tree & Body Housekeeping ──────────────────────────────────────


def delete_object(object_name: str, force: bool = False, doc_name: str = "") -> dict[str, Any]:
    """Delete an object from the document safely inside an undo transaction."""
    doc = resolve_doc(doc_name)
    obj = doc.getObject(object_name)
    if obj is None:
        raise ValueError(f"Object not found: {object_name}")

    # Ignore pure structural container back-references (Body / App::Part / Origin)
    # unless the container itself is what's being deleted.
    dependents = sorted({
        dep.Name
        for dep in (getattr(obj, "InList", []) or [])
        if dep is not obj
        and getattr(dep, "TypeId", "") not in ("PartDesign::Body", "App::Part", "App::Origin")
    })
    if dependents and not force:
        raise RuntimeError(
            f"Object '{obj.Name}' is referenced by downstream feature(s): {dependents}. "
            "Delete downstream features first or pass `force=True`."
        )

    body = find_parent_body(doc, obj)
    with undo_transaction(doc, f"Delete {obj.Name}"):
        # Remove children first when deleting a Body cleanly
        if getattr(obj, "TypeId", "") == "PartDesign::Body":
            for child in list(getattr(obj, "Group", []) or []):
                if doc.getObject(child.Name) is not None:
                    doc.removeObject(child.Name)
            origin = getattr(obj, "Origin", None)
            if origin is not None and doc.getObject(origin.Name) is not None:
                doc.removeObject(origin.Name)
        elif body is not None and getattr(body, "Tip", None) is obj:
            remaining = [
                g for g in (getattr(body, "Group", []) or [])
                if g is not obj and not getattr(g, "TypeId", "").startswith(("Sketcher::", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point"))
            ]
            body.Tip = remaining[-1] if remaining else None

        doc.removeObject(object_name)

    return {
        "deleted": True,
        "document": doc.Name,
        "object": object_name,
        "previous_dependents": dependents,
    }


def rename_object(object_name: str, new_label: str, doc_name: str = "") -> dict[str, Any]:
    """Rename an object's visible Label in the Model tree."""
    label = (new_label or "").strip()
    if not label:
        raise ValueError("new_label cannot be empty")
    doc = resolve_doc(doc_name)
    obj = doc.getObject(object_name)
    if obj is None:
        raise ValueError(f"Object not found: {object_name}")

    old_label = getattr(obj, "Label", obj.Name)
    with undo_transaction(doc, f"Rename {obj.Name}"):
        obj.Label = label

    return {"document": doc.Name, "name": obj.Name, "old_label": old_label, "new_label": obj.Label}


def duplicate_object(
    object_name: str,
    copy_dependencies: bool = False,
    doc_name: str = "",
) -> dict[str, Any]:
    """Duplicate an object using FreeCAD's Edit -> Duplicate selection (`copyObject`)."""
    doc = resolve_doc(doc_name)
    obj = doc.getObject(object_name)
    if obj is None:
        raise ValueError(f"Object not found: {object_name}")

    with undo_transaction(doc, f"Duplicate {obj.Name}"):
        copied = doc.copyObject(obj, bool(copy_dependencies))

    return {
        "document": doc.Name,
        "source": obj.Name,
        "name": getattr(copied, "Name", str(copied)),
        "label": getattr(copied, "Label", str(copied)),
        "copy_dependencies": bool(copy_dependencies),
    }


def move_object_to_body(object_name: str, body_name: str, doc_name: str = "") -> dict[str, Any]:
    """Move a Sketch or compatible feature into a PartDesign::Body."""
    doc = resolve_doc(doc_name)
    obj = doc.getObject(object_name)
    if obj is None:
        raise ValueError(f"Object not found: {object_name}")
    body = doc.getObject(body_name)
    if body is None or getattr(body, "TypeId", "") != "PartDesign::Body":
        raise ValueError(f"Target PartDesign::Body not found: {body_name}")

    old_body = find_parent_body(doc, obj)
    if old_body is body:
        return {"document": doc.Name, "object": obj.Name, "body": body.Name, "moved": False}

    with undo_transaction(doc, f"Move {obj.Name} into {body.Name}"):
        if old_body is not None and hasattr(old_body, "removeObject"):
            old_body.removeObject(obj)
        if hasattr(body, "addObject"):
            body.addObject(obj)
        else:
            body.Group = list(getattr(body, "Group", []) or []) + [obj]

    return {
        "document": doc.Name,
        "object": obj.Name,
        "previous_body": old_body.Name if old_body is not None else None,
        "body": body.Name,
        "moved": True,
    }


def set_body_tip(body_name: str, feature_name: str = "", doc_name: str = "") -> dict[str, Any]:
    """Set (or reset to the latest shape feature) a PartDesign::Body's Tip."""
    doc = resolve_doc(doc_name)
    body = doc.getObject(body_name)
    if body is None or getattr(body, "TypeId", "") != "PartDesign::Body":
        raise ValueError(f"PartDesign::Body not found: {body_name}")

    if feature_name:
        feat = doc.getObject(feature_name)
        if feat is None:
            raise ValueError(f"Feature not found: {feature_name}")
        if feat not in (getattr(body, "Group", []) or []):
            raise ValueError(f"Feature '{feature_name}' does not belong to Body '{body.Name}'.")
    else:
        candidates = [
            g for g in (getattr(body, "Group", []) or [])
            if not getattr(g, "TypeId", "").startswith(("Sketcher::", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::SubShapeBinder"))
        ]
        if not candidates:
            raise ValueError(f"Body '{body.Name}' has no solid features to set as Tip.")
        feat = candidates[-1]

    with undo_transaction(doc, f"Set Tip on {body.Name}"):
        body.Tip = feat

    return {"document": doc.Name, "body": body.Name, "tip": feat.Name}


def reorder_feature(
    feature_name: str,
    after_feature: str = "",
    body_name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Reorder a feature inside a PartDesign::Body's Group (empty `after_feature` moves to start)."""
    doc = resolve_doc(doc_name)
    feat = doc.getObject(feature_name)
    if feat is None:
        raise ValueError(f"Feature not found: {feature_name}")

    body = doc.getObject(body_name) if body_name else find_parent_body(doc, feat)
    if body is None or getattr(body, "TypeId", "") != "PartDesign::Body":
        raise ValueError(f"Owning PartDesign::Body not found for '{feature_name}'.")

    group = list(getattr(body, "Group", []) or [])
    if feat not in group:
        raise ValueError(f"Feature '{feature_name}' is not in Body '{body.Name}'.")

    group.remove(feat)
    if after_feature:
        anchor = doc.getObject(after_feature)
        if anchor is None or anchor not in group:
            raise ValueError(f"Anchor feature '{after_feature}' not found in Body '{body.Name}'.")
        group.insert(group.index(anchor) + 1, feat)
    else:
        group.insert(0, feat)

    with undo_transaction(doc, f"Reorder {feat.Name}"):
        body.Group = group
        doc.recompute()

    return {
        "document": doc.Name,
        "body": body.Name,
        "feature": feat.Name,
        "order": [o.Name for o in body.Group],
        "tip": getattr(getattr(body, "Tip", None), "Name", None),
    }


# ── Placement, Datums & Containers ───────────────────────────────────────


def set_placement(
    object_name: str,
    position: list[float] | None = None,
    rotation_euler_deg: list[float] | None = None,
    relative: bool = False,
    doc_name: str = "",
) -> dict[str, Any]:
    """Move or rotate an object cleanly via its Placement (absolute or relative delta)."""
    doc = resolve_doc(doc_name)
    obj = doc.getObject(object_name)
    if obj is None:
        raise ValueError(f"Object not found: {object_name}")
    if not hasattr(obj, "Placement"):
        raise ValueError(f"Object '{obj.Name}' does not have a Placement property.")

    with undo_transaction(doc, f"Place {obj.Name}"):
        cur = obj.Placement
        if position is not None:
            vec = _vec3(position, (0.0, 0.0, 0.0))
            base = FreeCAD.Vector(cur.Base.x + vec.x, cur.Base.y + vec.y, cur.Base.z + vec.z) if relative else vec
        else:
            base = cur.Base

        if rotation_euler_deg is not None:
            rx = float(rotation_euler_deg[0]) if len(rotation_euler_deg) > 0 else 0.0
            ry = float(rotation_euler_deg[1]) if len(rotation_euler_deg) > 1 else 0.0
            rz = float(rotation_euler_deg[2]) if len(rotation_euler_deg) > 2 else 0.0
            delta_rot = FreeCAD.Rotation(rz, ry, rx)
            rot = cur.Rotation.multiply(delta_rot) if (relative and hasattr(cur.Rotation, "multiply")) else delta_rot
        else:
            rot = cur.Rotation

        obj.Placement = FreeCAD.Placement(base, rot)

    return {
        "document": doc.Name,
        "object": obj.Name,
        "position": vec_to_list(obj.Placement.Base),
        "rotation_quaternion": list(obj.Placement.Rotation.Q),
    }


def _create_datum_geometry(
    type_id: str,
    default_name: str,
    body_name: str,
    attachment_support: str,
    subelements: list[str] | None,
    map_mode: str,
    offset: list[float] | None,
    rotation_deg: list[float] | None,
    name: str,
    doc_name: str,
) -> dict[str, Any]:
    import PartDesign  # noqa: F401 - registers PartDesign::Line / Point in 1.1+

    doc = resolve_doc(doc_name)
    body = doc.getObject(body_name)
    if body is None:
        raise ValueError(f"Body not found: {body_name}")

    target, sub_str = _resolve_target_support(doc, body, attachment_support, subelements)
    with undo_transaction(doc, f"Create {default_name}"):
        datum = body.newObject(type_id, name or default_name)
        set_attachment_support(datum, target, sub_str, map_mode=map_mode)
        if (offset or rotation_deg) and hasattr(datum, "AttachmentOffset"):
            ox, oy, oz = (float(v) for v in (offset or [0.0, 0.0, 0.0]))
            rx, ry, rz = (float(v) for v in (rotation_deg or [0.0, 0.0, 0.0]))
            datum.AttachmentOffset = FreeCAD.Placement(
                FreeCAD.Vector(ox, oy, oz),
                FreeCAD.Rotation(rz, ry, rx),
            )
        doc.recompute()
        verify_object_valid(datum, default_name)

    return {
        "document": doc.Name,
        "name": datum.Name,
        "body": body.Name,
        "type_id": type_id,
        "attachment_support": getattr(target, "Name", attachment_support),
        "map_mode": map_mode,
    }


def create_datum_line(
    body_name: str,
    attachment_support: str = "Z_Axis",
    subelements: list[str] | None = None,
    map_mode: str = "ObjectZ",
    offset: list[float] | None = None,
    rotation_deg: list[float] | None = None,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Create a PartDesign::Line Datum Line inside a Body (for custom Revolution/Groove axes)."""
    return _create_datum_geometry(
        "PartDesign::Line",
        "DatumLine",
        body_name,
        attachment_support,
        subelements,
        map_mode,
        offset,
        rotation_deg,
        name,
        doc_name,
    )


def create_datum_point(
    body_name: str,
    attachment_support: str = "XY_Plane",
    subelements: list[str] | None = None,
    map_mode: str = "ObjectOrigin",
    offset: list[float] | None = None,
    rotation_deg: list[float] | None = None,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Create a PartDesign::Point Datum Point inside a Body."""
    return _create_datum_geometry(
        "PartDesign::Point",
        "DatumPoint",
        body_name,
        attachment_support,
        subelements,
        map_mode,
        offset,
        rotation_deg,
        name,
        doc_name,
    )


def create_subshape_binder(
    body_name: str,
    source_objects: list[str],
    subelements: list[str] | None = None,
    bind_mode: str = "Synchronized",
    relative: bool = True,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Create a PartDesign::SubShapeBinder to reference geometry from another Body safely."""
    import PartDesign  # noqa: F401

    if not source_objects:
        raise ValueError("Provide at least one source object name for SubShapeBinder.")

    doc = resolve_doc(doc_name)
    body = doc.getObject(body_name)
    if body is None:
        raise ValueError(f"Body not found: {body_name}")

    support_items: list[tuple[Any, list[str]]] = []
    subs = list(subelements or [])
    for idx, src_name in enumerate(source_objects):
        src = doc.getObject(src_name)
        if src is None:
            raise ValueError(f"Source object not found: {src_name}")
        sub_list = [subs[idx]] if idx < len(subs) and subs[idx] else [""]
        support_items.append((src, sub_list))

    with undo_transaction(doc, f"SubShapeBinder in {body.Name}"):
        binder = body.newObject("PartDesign::SubShapeBinder", name or "Binder")
        binder.Support = support_items
        if hasattr(binder, "BindMode"):
            binder.BindMode = bind_mode
        if hasattr(binder, "Relative"):
            binder.Relative = bool(relative)
        doc.recompute()
        verify_object_valid(binder, "SubShapeBinder")

    return {
        "document": doc.Name,
        "name": binder.Name,
        "body": body.Name,
        "sources": list(source_objects),
    }


def create_std_part(
    name: str = "Part",
    object_names: list[str] | None = None,
    doc_name: str = "",
) -> dict[str, Any]:
    """Create an App::Part container (optionally grouping existing Bodies/objects cleanly)."""
    doc = resolve_doc(doc_name)
    to_add = []
    for obj_name in object_names or []:
        obj = doc.getObject(obj_name)
        if obj is None:
            raise ValueError(f"Object not found: {obj_name}")
        to_add.append(obj)

    with undo_transaction(doc, f"Create {name or 'Part'}"):
        part_grp = doc.addObject("App::Part", name or "Part")
        if to_add:
            part_grp.Group = list(getattr(part_grp, "Group", []) or []) + to_add

    return {
        "document": doc.Name,
        "name": part_grp.Name,
        "label": part_grp.Label,
        "objects": [o.Name for o in to_add],
    }


# ── Part Workbench (CSG) & Shape Repair ──────────────────────────────────


def refine_shape(object_name: str, name: str = "", doc_name: str = "") -> dict[str, Any]:
    """Create a Part::Refine feature removing redundant collinear/coplanar seam edges."""
    doc = resolve_doc(doc_name)
    src = doc.getObject(object_name)
    if src is None:
        raise ValueError(f"Source object not found: {object_name}")

    with undo_transaction(doc, f"Refine {src.Name}"):
        refined = doc.addObject("Part::Refine", name or f"{src.Name}_Refined")
        refined.Source = src
        doc.recompute()
        verify_object_valid(refined, "Refine")

    return {
        "document": doc.Name,
        "name": refined.Name,
        "source": src.Name,
        "face_count": len(refined.Shape.Faces) if hasattr(refined, "Shape") else None,
        "edge_count": len(refined.Shape.Edges) if hasattr(refined, "Shape") else None,
    }


def part_extrude(
    object_name: str,
    direction: list[float] | None = None,
    length_fwd: float = 10.0,
    length_rev: float = 0.0,
    solid: bool = True,
    symmetric: bool = False,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Extrude a 2D wire/sketch/face using the Part workbench (Part::Extrusion)."""
    doc = resolve_doc(doc_name)
    base = doc.getObject(object_name)
    if base is None:
        raise ValueError(f"Base object not found: {object_name}")

    with undo_transaction(doc, f"Part Extrude {base.Name}"):
        ext = doc.addObject("Part::Extrusion", name or "Extrude")
        ext.Base = base
        if direction is not None:
            ext.DirMode = "Custom"
            ext.Dir = _vec3(direction, (0.0, 0.0, 1.0))
        else:
            ext.DirMode = "Normal"
        ext.LengthFwd = float(length_fwd)
        ext.LengthRev = float(length_rev)
        ext.Solid = bool(solid)
        ext.Symmetric = bool(symmetric)
        doc.recompute()
        verify_object_valid(ext, "Part Extrude")

    return {
        "document": doc.Name,
        "name": ext.Name,
        "base": base.Name,
        "length_fwd": float(length_fwd),
        "solid": bool(solid),
    }


def part_revolve(
    object_name: str,
    angle: float = 360.0,
    axis: list[float] | None = None,
    base: list[float] | None = None,
    solid: bool = True,
    symmetric: bool = False,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Revolve a 2D profile around an axis using the Part workbench (Part::Revolution)."""
    doc = resolve_doc(doc_name)
    src = doc.getObject(object_name)
    if src is None:
        raise ValueError(f"Source object not found: {object_name}")

    with undo_transaction(doc, f"Part Revolve {src.Name}"):
        rev = doc.addObject("Part::Revolution", name or "Revolve")
        rev.Source = src
        rev.Angle = float(angle)
        rev.Axis = _vec3(axis or [], (0.0, 0.0, 1.0))
        rev.Base = _vec3(base or [], (0.0, 0.0, 0.0))
        rev.Solid = bool(solid)
        if hasattr(rev, "Symmetric"):
            rev.Symmetric = bool(symmetric)
        doc.recompute()
        verify_object_valid(rev, "Part Revolve")

    return {"document": doc.Name, "name": rev.Name, "source": src.Name, "angle": float(angle)}


def part_mirror(
    object_name: str,
    normal: list[float] | None = None,
    base: list[float] | None = None,
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Mirror a solid or shape across a plane using the Part workbench (Part::Mirroring)."""
    doc = resolve_doc(doc_name)
    src = doc.getObject(object_name)
    if src is None:
        raise ValueError(f"Source object not found: {object_name}")

    with undo_transaction(doc, f"Part Mirror {src.Name}"):
        mir = doc.addObject("Part::Mirroring", name or f"{src.Name}_Mirror")
        mir.Source = src
        mir.Normal = _vec3(normal or [], (1.0, 0.0, 0.0))
        mir.Base = _vec3(base or [], (0.0, 0.0, 0.0))
        doc.recompute()
        verify_object_valid(mir, "Part Mirror")

    return {"document": doc.Name, "name": mir.Name, "source": src.Name}


def create_compound(
    object_names: list[str],
    name: str = "",
    doc_name: str = "",
) -> dict[str, Any]:
    """Group multiple shapes into a Part::Compound object."""
    if not object_names:
        raise ValueError("Provide at least one object name for Part::Compound.")
    doc = resolve_doc(doc_name)
    links = []
    for obj_name in object_names:
        obj = doc.getObject(obj_name)
        if obj is None:
            raise ValueError(f"Object not found: {obj_name}")
        links.append(obj)

    with undo_transaction(doc, "Create Compound"):
        comp = doc.addObject("Part::Compound", name or "Compound")
        comp.Links = links
        doc.recompute()
        verify_object_valid(comp, "Compound")

    return {"document": doc.Name, "name": comp.Name, "links": [o.Name for o in links]}


# ── Sketcher Utilities ───────────────────────────────────────────────────


def map_sketch_to_face(
    sketch_name: str,
    support_object: str,
    subelements: list[str] | None = None,
    map_mode: str = "FlatFace",
    doc_name: str = "",
) -> dict[str, Any]:
    """Re-attach an existing Sketch onto an Origin plane, DatumPlane, or solid face."""
    doc = resolve_doc(doc_name)
    sketch = doc.getObject(sketch_name)
    if sketch is None or not hasattr(sketch, "ConstraintCount"):
        raise ValueError(f"Sketch not found: {sketch_name}")

    body = find_parent_body(doc, sketch)
    target, sub_str = _resolve_target_support(doc, body, support_object, subelements)

    with undo_transaction(doc, f"Map {sketch.Name}"):
        set_attachment_support(sketch, target, sub_str, map_mode=map_mode)
        doc.recompute()
        verify_object_valid(sketch, "Map Sketch")

    return {
        "document": doc.Name,
        "sketch": sketch.Name,
        "support": target.Name,
        "subelement": sub_str or None,
        "map_mode": map_mode,
    }


def validate_sketch(
    sketch_name: str,
    auto_fix_coincident: bool = False,
    tolerance: float = 1e-4,
    doc_name: str = "",
) -> dict[str, Any]:
    """Run Sketcher validation for missing coincidents & open vertices (with optional auto-fix)."""
    doc = resolve_doc(doc_name)
    sketch = doc.getObject(sketch_name)
    if sketch is None or not hasattr(sketch, "ConstraintCount"):
        raise ValueError(f"Sketch not found: {sketch_name}")

    open_before = len(getattr(sketch, "OpenVertices", []) or [])
    missing_before = 0
    if hasattr(sketch, "detectMissingPointOnPointConstraints"):
        try:
            missing_before = int(sketch.detectMissingPointOnPointConstraints(float(tolerance)))
        except TypeError:
            missing_before = int(sketch.detectMissingPointOnPointConstraints())

    fixed = False
    if auto_fix_coincident and missing_before > 0 and hasattr(sketch, "makeMissingPointOnPointCoincident"):
        with undo_transaction(doc, f"Heal Coincidents {sketch.Name}"):
            sketch.makeMissingPointOnPointCoincident(False)
            fixed = True

    open_after = len(getattr(sketch, "OpenVertices", []) or [])
    missing_after = open_after
    if hasattr(sketch, "detectMissingPointOnPointConstraints"):
        try:
            missing_after = int(sketch.detectMissingPointOnPointConstraints(float(tolerance)))
        except TypeError:
            missing_after = int(sketch.detectMissingPointOnPointConstraints())

    return {
        "document": doc.Name,
        "sketch": sketch.Name,
        "open_vertices_before": open_before,
        "missing_coincidents_before": missing_before,
        "auto_fixed": fixed,
        "open_vertices_after": open_after,
        "missing_coincidents_after": missing_after,
        "degrees_of_freedom": getattr(sketch, "DoF", None),
        "fully_constrained": getattr(sketch, "FullyConstrained", None),
    }


def sketch_trim(
    sketch_name: str,
    geometry_index: int,
    point: list[float],
    doc_name: str = "",
) -> dict[str, Any]:
    """Trim a sketch line/arc/circle segment near `[x, y]` using Sketcher's Trim tool."""
    doc = resolve_doc(doc_name)
    sketch = doc.getObject(sketch_name)
    if sketch is None or not hasattr(sketch, "ConstraintCount"):
        raise ValueError(f"Sketch not found: {sketch_name}")
    if not hasattr(sketch, "trim"):
        raise RuntimeError(f"Sketch '{sketch.Name}' does not expose trim().")
    if len(point) < 2:
        raise ValueError("Provide a 2D reference coordinate `point=[x, y]` on the segment to remove.")

    idx = int(geometry_index)
    geo_count = len(getattr(sketch, "Geometry", []) or [])
    if idx < 0 or idx >= geo_count:
        raise ValueError(f"geometry_index={idx} is out of range (GeometryCount={geo_count}).")

    vec = _vec3(point, (0.0, 0.0, 0.0))
    before_count = geo_count
    with undo_transaction(doc, f"Trim {sketch.Name}"):
        ok = sketch.trim(idx, vec)
        if ok is False:
            raise RuntimeError(
                f"Sketch.trim failed on geometry {idx} near {point}. Ensure the curve intersects another curve."
            )

    return {
        "document": doc.Name,
        "sketch": sketch.Name,
        "trimmed_index": idx,
        "geometry_count_before": before_count,
        "geometry_count_after": len(getattr(sketch, "Geometry", []) or []),
    }


# ── Viewport Inspection Utilities ────────────────────────────────────────


_DRAW_STYLE_CMD_INDEX = {
    "as is": 0,
    "default": 0,
    "points": 1,
    "point": 1,
    "wireframe": 2,
    "hidden line": 3,
    "hidden_line": 3,
    "no shading": 4,
    "shaded": 5,
    "flat lines": 6,
    "flat_lines": 6,
}

_DISPLAY_MODE_CANON = {
    "as is": "Flat Lines",
    "flat lines": "Flat Lines",
    "flat_lines": "Flat Lines",
    "shaded": "Shaded",
    "wireframe": "Wireframe",
    "points": "Points",
}


def set_draw_style(
    draw_style: str = "As is",
    object_names: list[str] | None = None,
    doc_name: str = "",
) -> dict[str, Any]:
    """Set viewport Draw Style (`As is`, `Wireframe`, `Hidden line`, `Shaded`, `Flat Lines`) or object DisplayMode."""
    gui = require_gui()
    key = (draw_style or "As is").strip().lower()
    if key not in _DRAW_STYLE_CMD_INDEX:
        raise ValueError(
            f"Unsupported draw_style '{draw_style}'. Use: As is, Flat Lines, Shaded, Wireframe, Hidden line, Points."
        )

    if object_names:
        doc = resolve_doc(doc_name)
        target_mode = _DISPLAY_MODE_CANON.get(key, "Flat Lines")
        updated = []
        for obj_name in object_names:
            obj = doc.getObject(obj_name)
            if obj is None:
                raise ValueError(f"Object not found: {obj_name}")
            vobj = getattr(obj, "ViewObject", None)
            if vobj is not None and hasattr(vobj, "DisplayMode"):
                vobj.DisplayMode = target_mode
                updated.append(obj.Name)
        return {"scope": "objects", "draw_style": target_mode, "objects": updated}

    gui.runCommand("Std_DrawStyle", _DRAW_STYLE_CMD_INDEX[key])
    return {"scope": "view", "draw_style": draw_style}


def isolate_objects(
    object_names: list[str] | None = None,
    show_all: bool = False,
    doc_name: str = "",
) -> dict[str, Any]:
    """Hide everything except `object_names` (or restore visibility with `show_all=True`)."""
    doc = resolve_doc(doc_name)
    targets = set(object_names or [])
    if not show_all and not targets:
        raise ValueError("Provide `object_names` to isolate, or pass `show_all=True` to show all solids.")

    for name in targets:
        if doc.getObject(name) is None:
            raise ValueError(f"Object not found: {name}")

    visible_now: list[str] = []
    hidden_now: list[str] = []
    for obj in getattr(doc, "Objects", []) or []:
        vobj = getattr(obj, "ViewObject", None)
        if vobj is None or not hasattr(vobj, "Visibility"):
            continue
        # Only control top-level/solid/shape visibility, skip Origins unless explicitly listed
        if getattr(obj, "TypeId", "").startswith(("App::Origin", "App::Line", "App::Plane")) and obj.Name not in targets:
            continue
        if show_all:
            is_vis = not getattr(obj, "TypeId", "").startswith(("Sketcher::", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point"))
        else:
            is_vis = obj.Name in targets
        vobj.Visibility = is_vis
        (visible_now if is_vis else hidden_now).append(obj.Name)

    return {"document": doc.Name, "show_all": bool(show_all), "visible": visible_now, "hidden": hidden_now}
