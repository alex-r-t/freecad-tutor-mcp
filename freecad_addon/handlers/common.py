"""Shared helper functions used across all FreeCAD addon handlers.

These helpers centralize document lookup, UI edit-state checks, JSON
sanitization, Topological Naming Problem (TNP) warnings, and undo-safe
transaction handling so individual handler files stay simple and readable.
"""

from contextlib import contextmanager
from typing import Any, Iterator

import FreeCAD

from handlers.error_kb import explain_freecad_error
from json_utils import sanitize_json

try:
    import FreeCADGui
except ImportError:
    FreeCADGui = None


def resolve_doc(doc_name: str = "") -> Any:
    """Return the requested FreeCAD document by Name or unique Label, or ActiveDocument when empty."""
    if doc_name:
        doc = FreeCAD.getDocument(doc_name)
        if doc is not None:
            return doc
        if hasattr(FreeCAD, "listDocuments"):
            docs = list((FreeCAD.listDocuments() or {}).values())
            matches = [d for d in docs if getattr(d, "Label", None) == doc_name]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(
                    f"Multiple documents share label '{doc_name}': {[d.Name for d in matches]}. Use internal Name."
                )
        raise ValueError(f"Document not found: {doc_name}")

    doc = FreeCAD.ActiveDocument
    if doc is None:
        raise ValueError("No active document is open in FreeCAD")
    return doc


def resolve_obj(doc: Any, name_or_label: str, label: str = "Object") -> Any:
    """Resolve an object inside `doc` by internal Name first, then unique display Label."""
    target = (name_or_label or "").strip()
    if not target:
        raise ValueError(f"{label} name cannot be empty")
    obj = doc.getObject(target)
    if obj is not None:
        return obj
    matches = [o for o in (getattr(doc, "Objects", []) or []) if getattr(o, "Label", None) == target]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(
            f"Multiple objects share label '{target}': {[o.Name for o in matches]}. Use internal Name."
        )
    raise ValueError(f"{label} not found: {target}")


def require_gui() -> Any:
    """Return the FreeCADGui module, or raise a clear error if running headless."""
    if FreeCADGui is None or not getattr(FreeCAD, "GuiUp", False):
        raise RuntimeError("FreeCAD GUI is not available (running in headless mode?)")
    return FreeCADGui


def _import_qt_widgets():
    """Import QtWidgets across PySide / PySide6 / PySide2 (returns None if headless)."""
    for mod in ("PySide", "PySide6", "PySide2"):
        try:
            pkg = __import__(mod, fromlist=["QtWidgets"])
            return pkg.QtWidgets
        except (ImportError, AttributeError):
            continue
    return None


def _clean_widget_text(raw: str) -> str:
    return (raw or "").replace("&", "").strip()


def _inspect_task_panel(main_window: Any) -> dict[str, Any] | None:
    """Serialize visible controls inside FreeCAD's active Tasks dock / TaskView."""
    if main_window is None or not hasattr(main_window, "findChildren"):
        return None
    QtWidgets = _import_qt_widgets()
    if QtWidgets is None:
        return None

    try:
        docks = main_window.findChildren(QtWidgets.QDockWidget)
    except Exception:
        return None

    task_dock = None
    for dock in docks:
        title = _clean_widget_text(dock.windowTitle()).lower() if hasattr(dock, "windowTitle") else ""
        obj_name = (dock.objectName() or "").lower() if hasattr(dock, "objectName") else ""
        if "task" in title or "task" in obj_name:
            task_dock = dock
            break
    if task_dock is None:
        return None

    controls: list[dict[str, Any]] = []
    buttons: list[dict[str, Any]] = []
    max_controls = 60

    try:
        children = task_dock.findChildren(QtWidgets.QWidget)
    except Exception:
        return None

    for widget in children:
        if len(controls) >= max_controls and len(buttons) >= 15:
            break
        try:
            if hasattr(widget, "isVisible") and not widget.isVisible():
                continue
            cls_name = type(widget).__name__
            enabled = bool(widget.isEnabled()) if hasattr(widget, "isEnabled") else True
            obj_name = widget.objectName() if hasattr(widget, "objectName") else ""

            if isinstance(widget, QtWidgets.QPushButton):
                text = _clean_widget_text(widget.text())
                if text and len(buttons) < 15:
                    buttons.append({"text": text, "enabled": enabled, "object_name": obj_name})
                continue

            if len(controls) >= max_controls:
                continue

            if isinstance(widget, (QtWidgets.QCheckBox, QtWidgets.QRadioButton)):
                controls.append({
                    "kind": "checkbox" if isinstance(widget, QtWidgets.QCheckBox) else "radio",
                    "label": _clean_widget_text(widget.text()),
                    "checked": bool(widget.isChecked()),
                    "enabled": enabled,
                })
            elif isinstance(widget, QtWidgets.QComboBox):
                controls.append({
                    "kind": "combo",
                    "object_name": obj_name,
                    "current": widget.currentText(),
                    "enabled": enabled,
                })
            elif hasattr(QtWidgets, "QAbstractSpinBox") and isinstance(widget, QtWidgets.QAbstractSpinBox):
                val_text = widget.text() if hasattr(widget, "text") else ""
                val = widget.value() if hasattr(widget, "value") else None
                controls.append({
                    "kind": cls_name,
                    "object_name": obj_name,
                    "text": val_text,
                    "value": sanitize_json(val),
                    "enabled": enabled,
                })
            elif isinstance(widget, QtWidgets.QLineEdit):
                controls.append({
                    "kind": "line_edit",
                    "object_name": obj_name,
                    "text": widget.text(),
                    "enabled": enabled,
                })
            elif isinstance(widget, QtWidgets.QLabel):
                text = _clean_widget_text(widget.text())
                if text and len(text) <= 200:
                    controls.append({"kind": "label", "text": text})
        except Exception:
            continue

    return {
        "dock_title": _clean_widget_text(task_dock.windowTitle()) if hasattr(task_dock, "windowTitle") else "Tasks",
        "buttons": buttons,
        "controls": controls,
    }


def get_ui_edit_state() -> dict[str, Any]:
    """Check whether FreeCAD currently has a Task panel open or an object in edit mode.

    Beginners frequently leave a Sketch or PartDesign Task panel open while
    asking why buttons are greyed out or why edits fail. Exposing this state
    lets the AI diagnose the UI state immediately.
    """
    if FreeCADGui is None or not getattr(FreeCAD, "GuiUp", False):
        return {"gui_up": False, "active_dialog": False, "in_edit": None, "task_panel": None}

    active_dialog = False
    try:
        control = getattr(FreeCADGui, "Control", None)
        if control is not None and hasattr(control, "activeDialog"):
            active_dialog = bool(control.activeDialog())
    except Exception:
        pass

    in_edit = None
    try:
        gui_doc = FreeCADGui.ActiveDocument
        if gui_doc is not None and hasattr(gui_doc, "getInEdit"):
            edit_view_provider = gui_doc.getInEdit()
            if (
                edit_view_provider is not None
                and hasattr(edit_view_provider, "Object")
                and edit_view_provider.Object is not None
            ):
                in_edit = edit_view_provider.Object.Name
    except Exception:
        pass

    task_panel = None
    if active_dialog and hasattr(FreeCADGui, "getMainWindow"):
        try:
            task_panel = _inspect_task_panel(FreeCADGui.getMainWindow())
        except Exception:
            task_panel = None

    return {
        "gui_up": True,
        "active_dialog": active_dialog,
        "in_edit": in_edit,
        "task_panel": task_panel,
    }


def vec_to_list(vec: Any) -> list[float]:
    """Convert a FreeCAD Vector/Point (supporting lowercase .x or uppercase .X) to [x, y, z]."""
    if hasattr(vec, "x"):
        return [float(vec.x), float(vec.y), float(vec.z)]
    return [float(vec.X), float(vec.Y), float(vec.Z)]


def check_tnp_attachment(obj: Any) -> str | None:
    """Warn if an object is attached directly to a generated Face/Edge/Vertex.

    Even with FreeCAD 1.0+ TNP mitigations, attaching sketches to generated
    solid faces is less stable than attaching to Origin planes or DatumPlanes.
    """
    support = None
    if hasattr(obj, "AttachmentSupport"):
        # FreeCAD 1.0+ property name
        support = getattr(obj, "AttachmentSupport", None)
    elif hasattr(obj, "Support"):
        # FreeCAD 0.21 legacy property name
        support = getattr(obj, "Support", None)

    if not support:
        return None

    items = list(support) if isinstance(support, (list, tuple)) else [support]
    # Legacy Support can be a single 2-tuple: (target_obj, ["Face1"])
    if len(items) == 2 and hasattr(items[0], "TypeId") and isinstance(items[1], (list, tuple, str)):
        items = [items]

    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        target, sub_refs = item[0], item[1]
        sub_list = list(sub_refs) if isinstance(sub_refs, (list, tuple)) else [sub_refs]
        for sub_name in sub_list:
            if not isinstance(sub_name, str):
                continue
            if sub_name.startswith(("Face", "Edge", "Vertex")):
                target_name = getattr(target, "Name", str(target))
                return (
                    f"Attached to generated sub-element '{target_name}.{sub_name}', which is "
                    "vulnerable to the Topological Naming Problem (TNP) if earlier features change. "
                    "Prefer attaching to an Origin plane or DatumPlane when possible."
                )
    return None


def safe_is_valid(obj: Any) -> bool | None:
    """Return obj.isValid() if supported, or None if the object type lacks isValid()."""
    try:
        return bool(obj.isValid())
    except AttributeError:
        return None


def safe_error_description(obj: Any) -> str | None:
    """Return FreeCAD's human-readable error description for an object, if any.

    In FreeCAD's C++ Python bindings (DocumentObjectPyImp.cpp), `obj.getStatusString()`
    returns `Document::getErrorDescription(obj)` when the object is in error state,
    or 'Valid' / 'Touched' / 'Freezed' otherwise.
    """
    if hasattr(obj, "getStatusString"):
        try:
            status = str(obj.getStatusString())
            if status and status not in ("Valid", "Touched", "Freezed"):
                return status
        except Exception:
            pass

    # Fallback for mocks or custom objects providing getErrorDescription()
    if hasattr(obj, "getErrorDescription"):
        try:
            desc = obj.getErrorDescription()
            if desc:
                return str(desc)
        except Exception:
            pass
    return None


@contextmanager
def undo_transaction(doc: Any, label: str, *, allow_during_dialog: bool = False) -> Iterator[None]:
    """Wrap a document mutation in a FreeCAD Ctrl+Z undo transaction.

    If an exception occurs (including post-recompute validation errors), the
    transaction is aborted cleanly so no half-broken objects remain in the tree.
    """
    if not allow_during_dialog:
        ui_state = get_ui_edit_state()
        if ui_state["active_dialog"]:
            editing = ui_state["in_edit"] or "unknown"
            raise RuntimeError(
                f"A FreeCAD Task panel is currently open (editing: {editing}). "
                "Ask the user to click OK or Cancel in the Tasks panel before modifying the model."
            )

    doc.openTransaction(label)
    try:
        yield
        doc.recompute()
        doc.commitTransaction()
        try:
            from handlers.document import mark_doc_dirty

            mark_doc_dirty(getattr(doc, "Name", None))
        except Exception:
            pass
    except Exception:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise


def find_parent_body(doc: Any, obj: Any) -> Any:
    """Return the PartDesign::Body that owns ``obj``, or None if standalone."""
    for candidate in doc.Objects:
        if candidate.TypeId == "PartDesign::Body" and obj in getattr(candidate, "Group", []):
            return candidate
    return None


_ORIGIN_ROLE_ALIASES = {
    "xy": "XY_Plane",
    "xy_plane": "XY_Plane",
    "xy plane": "XY_Plane",
    "xz": "XZ_Plane",
    "xz_plane": "XZ_Plane",
    "xz plane": "XZ_Plane",
    "yz": "YZ_Plane",
    "yz_plane": "YZ_Plane",
    "yz plane": "YZ_Plane",
    "x": "X_Axis",
    "x_axis": "X_Axis",
    "x axis": "X_Axis",
    "y": "Y_Axis",
    "y_axis": "Y_Axis",
    "y axis": "Y_Axis",
    "z": "Z_Axis",
    "z_axis": "Z_Axis",
    "z axis": "Z_Axis",
}


def resolve_origin_feature(body: Any, role_name: str) -> Any:
    """Look up an Origin axis or plane by Role (multi-body and shorthand-alias safe in FreeCAD 1.x).

    When a document has more than one Body, FreeCAD names the second Body's
    Origin features ``XY_Plane001``, ``X_Axis001``, etc., while keeping their
    ``Role`` property as ``XY_Plane`` / ``X_Axis``. Searching by ``Role`` first
    avoids ``getObject('XY_Plane') -> None`` bugs on secondary Bodies.
    """
    canonical = _ORIGIN_ROLE_ALIASES.get((role_name or "").strip().lower(), role_name)
    origin = getattr(body, "Origin", None)
    if origin is None:
        return None
    for feat in getattr(origin, "OriginFeatures", []) or []:
        if getattr(feat, "Role", "") == canonical or getattr(feat, "Name", "") == canonical:
            return feat
    if hasattr(origin, "getObject"):
        return origin.getObject(canonical)
    return None


def set_attachment_support(obj: Any, target: Any, sub: str = "", map_mode: str = "FlatFace") -> None:
    """Attach a Sketch or Datum feature using FreeCAD 1.x AttachmentSupport (or 0.21 Support)."""
    if hasattr(obj, "AttachmentSupport"):
        obj.AttachmentSupport = [(target, sub)]
    else:
        obj.Support = (target, [sub])
    if hasattr(obj, "MapMode"):
        obj.MapMode = map_mode


def _explain_with_context(detail: str, action_label: str = "") -> dict[str, Any]:
    """Run error_kb lookup on `detail`, falling back to `action_label + detail` for generic OCC errors."""
    explanation = explain_freecad_error(detail)
    if action_label and (not explanation.get("matched") or explanation.get("code") == "BREP_API_GENERIC"):
        contextual = explain_freecad_error(f"{action_label}: {detail}")
        if contextual.get("matched") and contextual.get("code") != "BREP_API_GENERIC":
            return contextual
    return explanation


def verify_object_valid(obj: Any, action_label: str) -> None:
    """Confirm a created/edited feature recomputed cleanly; raise to trigger rollback if invalid."""
    state = list(obj.State) if hasattr(obj, "State") else []
    valid = safe_is_valid(obj)
    err_desc = safe_error_description(obj)
    if valid is False or "Invalid" in state or "Error" in state:
        detail = err_desc or f"state={state}"
        explanation = _explain_with_context(detail, action_label=action_label)
        hint = f" Tutor hint: {explanation['summary']}" if explanation.get("matched") else ""
        if explanation.get("how_to_fix"):
            hint += f" Fix: {explanation['how_to_fix'][0]}"
        raise RuntimeError(
            f"{action_label} produced an invalid feature '{obj.Name}' ({detail}); rolled back.{hint}"
        )


def snapshot_invalid_objects(doc: Any) -> set[str]:
    """Capture names of objects currently in Invalid/Error state before an edit."""
    invalid: set[str] = set()
    for candidate in getattr(doc, "Objects", []) or []:
        state = list(candidate.State) if hasattr(candidate, "State") else []
        if safe_is_valid(candidate) is False or "Invalid" in state or "Error" in state:
            invalid.add(candidate.Name)
    return invalid


def collect_downstream_errors(doc: Any, previously_invalid: set[str], edited_name: str = "") -> list[dict[str, Any]]:
    """Return newly invalid objects in `doc` after a parametric edit + recompute."""
    issues: list[dict[str, Any]] = []
    for candidate in getattr(doc, "Objects", []) or []:
        if candidate.Name == edited_name or candidate.Name in previously_invalid:
            continue
        state = list(candidate.State) if hasattr(candidate, "State") else []
        if safe_is_valid(candidate) is False or "Invalid" in state or "Error" in state:
            err_desc = safe_error_description(candidate) or f"state={state}"
            issues.append({
                "object": candidate.Name,
                "type_id": getattr(candidate, "TypeId", None),
                "error_description": err_desc,
                "error_explanation": _explain_with_context(err_desc, action_label=candidate.Name),
            })
    return issues
