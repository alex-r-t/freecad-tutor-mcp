"""Undo-transaction-wrapped Python execution escape hatch."""

import contextlib
import io
import traceback
from typing import Any

import FreeCAD

from handlers.common import (
    collect_downstream_errors,
    resolve_doc,
    snapshot_invalid_objects,
    undo_transaction,
)
from handlers.error_kb import explain_freecad_error

try:
    import FreeCADGui
except ImportError:
    FreeCADGui = None


def execute_script(
    script: str,
    doc_name: str = "",
    wrap_transaction: bool = True,
) -> dict[str, Any]:
    """Execute Python inside FreeCAD's main thread, optionally wrapped in an undo transaction."""
    stdout_capture = io.StringIO()
    stderr_capture = io.StringIO()

    doc = None
    if doc_name or FreeCAD.ActiveDocument is not None:
        doc = resolve_doc(doc_name)

    before_invalid = snapshot_invalid_objects(doc) if doc is not None else set()

    namespace: dict[str, Any] = {
        "FreeCAD": FreeCAD,
        "App": FreeCAD,
        "FreeCADGui": FreeCADGui,
        "Gui": FreeCADGui,
        "doc": doc,
        "__builtins__": __builtins__,
    }

    try:
        with contextlib.redirect_stdout(stdout_capture), contextlib.redirect_stderr(stderr_capture):
            if wrap_transaction and doc is not None:
                with undo_transaction(doc, "MCP Execute Script"):
                    exec(script, namespace)
            else:
                exec(script, namespace)

        new_errors = collect_downstream_errors(doc, before_invalid) if doc is not None else []
        res: dict[str, Any] = {
            "success": True,
            "stdout": stdout_capture.getvalue(),
            "stderr": stderr_capture.getvalue(),
            "error": None,
            "has_errors": bool(new_errors),
            "new_errors": new_errors,
        }
        if new_errors:
            names = ", ".join(e["object"] for e in new_errors)
            res["warning"] = (
                f"Script completed, but object(s) failed recompute: {names}. "
                "Inspect `new_errors` for causes/fixes."
            )
        return res
    except Exception as exc:
        return {
            "success": False,
            "stdout": stdout_capture.getvalue(),
            "stderr": stderr_capture.getvalue(),
            "error": f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}",
            "error_explanation": explain_freecad_error(str(exc)),
        }
