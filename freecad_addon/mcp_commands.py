"""FreeCADGui commands and handler registry for FreeCAD Tutor MCP."""

import os
import sys

import FreeCAD
import FreeCADGui as Gui

from rpc_server import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    PROTOCOL_VERSION,
    RPCServer,
    get_or_create_auth_token,
)

_server: RPCServer | None = None


def _build_handler_map() -> dict:
    """Import and return all RPC handlers."""
    import activity_tracker
    from handlers import (
        document,
        error_kb,
        execution,
        inspection,
        modeling,
        partdesign,
        recompute,
        sketcher,
        techdraw,
        ui_discovery,
        ui_highlight,
        utilities,
        viewport,
    )

    return {
        # Document & inspection
        "list_documents": document.list_documents,
        "get_document_graph": document.get_document_graph,
        "create_document": document.create_document,
        "save_document": document.save_document,
        "open_document": document.open_document,
        "close_document": document.close_document,
        "export_document": document.export_document,
        "inspect_object": inspection.inspect_object,
        "analyze_shape": inspection.analyze_shape,
        "find_edges": inspection.find_edges,
        "find_faces": inspection.find_faces,
        "measure_distance": inspection.measure_distance,
        "get_sketch_diagnostics": sketcher.get_sketch_diagnostics,
        "tracked_recompute": recompute.tracked_recompute,
        "get_recent_activity": activity_tracker.get_recent_activity,
        "explain_freecad_error": error_kb.explain_freecad_error,
        # UI discovery & visual context
        "find_ui_command": ui_discovery.find_ui_command,
        "highlight_ui_element": ui_highlight.highlight_ui_element,
        "list_workbenches": ui_discovery.list_workbenches,
        "activate_workbench": ui_discovery.activate_workbench,
        "get_selection": ui_discovery.get_selection,
        "set_selection": ui_discovery.set_selection,
        "get_console_output": ui_discovery.get_console_output,
        "set_view": viewport.set_view,
        "get_view": viewport.get_view,
        # Undo / redo, Sketcher & PartDesign
        "undo": modeling.undo,
        "redo": modeling.redo,
        "get_undo_redo_status": modeling.get_undo_redo_status,
        "create_partdesign_body": modeling.create_partdesign_body,
        "create_sketch": modeling.create_sketch,
        "edit_sketch": modeling.edit_sketch,
        "pad_sketch": modeling.pad_sketch,
        "pocket_sketch": modeling.pocket_sketch,
        "partdesign_thickness": partdesign.partdesign_thickness,
        "partdesign_hole": partdesign.partdesign_hole,
        "partdesign_revolution": partdesign.partdesign_revolution,
        "partdesign_groove": partdesign.partdesign_groove,
        "partdesign_loft": partdesign.partdesign_loft,
        "partdesign_sweep": partdesign.partdesign_sweep,
        "partdesign_mirrored": partdesign.partdesign_mirrored,
        "partdesign_linear_pattern": partdesign.partdesign_linear_pattern,
        "partdesign_polar_pattern": partdesign.partdesign_polar_pattern,
        "partdesign_draft": partdesign.partdesign_draft,
        "create_datum_plane": partdesign.create_datum_plane,
        "create_varset": partdesign.create_varset,
        "set_property": partdesign.set_property,
        "set_appearance": partdesign.set_appearance,
        "delete_object": utilities.delete_object,
        "rename_object": utilities.rename_object,
        "duplicate_object": utilities.duplicate_object,
        "move_object_to_body": utilities.move_object_to_body,
        "set_body_tip": utilities.set_body_tip,
        "reorder_feature": utilities.reorder_feature,
        "set_placement": utilities.set_placement,
        "create_datum_line": utilities.create_datum_line,
        "create_datum_point": utilities.create_datum_point,
        "create_subshape_binder": utilities.create_subshape_binder,
        "create_std_part": utilities.create_std_part,
        "refine_shape": utilities.refine_shape,
        "part_extrude": utilities.part_extrude,
        "part_revolve": utilities.part_revolve,
        "part_mirror": utilities.part_mirror,
        "create_compound": utilities.create_compound,
        "map_sketch_to_face": utilities.map_sketch_to_face,
        "validate_sketch": utilities.validate_sketch,
        "sketch_trim": utilities.sketch_trim,
        "set_draw_style": utilities.set_draw_style,
        "isolate_objects": utilities.isolate_objects,
        "create_part_primitive": modeling.create_part_primitive,
        "boolean_operation": modeling.boolean_operation,
        "fillet_edges": modeling.fillet_edges,
        "chamfer_edges": modeling.chamfer_edges,
        # TechDraw
        "create_techdraw_page": modeling.create_techdraw_page,
        "add_techdraw_view": modeling.add_techdraw_view,
        "add_techdraw_dimension": techdraw.add_techdraw_dimension,
        "add_techdraw_section": techdraw.add_techdraw_section,
        "export_techdraw_page": techdraw.export_techdraw_page,
        # Escape hatch
        "execute_script": execution.execute_script,
    }


def _reload_handlers() -> dict:
    """Hot-reload handler modules without restarting FreeCAD."""
    import importlib

    for name in list(sys.modules):
        if name == "activity_tracker" or name == "handlers" or name.startswith("handlers."):
            importlib.reload(sys.modules[name])
    if _server is not None:
        _server.register_all(_build_handler_map())
    return {"reloaded": True, "protocol_version": PROTOCOL_VERSION}


def _set_status_bar(text: str) -> None:
    try:
        mw = Gui.getMainWindow()
        if mw is not None and hasattr(mw, "statusBar") and mw.statusBar() is not None:
            mw.statusBar().showMessage(text, 5000)
    except Exception:
        pass


_PREF_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeCADTutorMCP"


def get_autostart_pref() -> bool:
    """Read AutoStart preference. Defaults to True for zero-friction student use."""
    return FreeCAD.ParamGet(_PREF_GROUP).GetBool("AutoStart", True)


def set_autostart_pref(value: bool) -> None:
    FreeCAD.ParamGet(_PREF_GROUP).SetBool("AutoStart", value)


def should_autostart() -> bool:
    if os.environ.get("FREECAD_MCP_NO_AUTOSTART", "").strip() == "1":
        return False
    if os.environ.get("FREECAD_MCP_AUTOSTART", "").strip() == "1":
        return True
    return get_autostart_pref()


def schedule_autostart() -> None:
    """Schedule RPC auto-start after FreeCAD finishes GUI initialization."""
    if not should_autostart():
        return
    try:
        from PySide import QtCore
    except ImportError:
        try:
            from PySide6 import QtCore
        except ImportError:
            from PySide2 import QtCore

    QtCore.QTimer.singleShot(1000, lambda: ensure_started(silent_if_running=True))


def ensure_started(silent_if_running: bool = False) -> RPCServer | None:
    """Start the RPC server if not already running."""
    global _server
    if _server is not None and _server.is_running:
        if not silent_if_running:
            FreeCAD.Console.PrintMessage(
                f"FreeCAD Tutor MCP: RPC server already running on {_server.host}:{_server.port}\n"
            )
        return _server

    host = os.environ.get("FREECAD_MCP_HOST", DEFAULT_HOST)
    port = int(os.environ.get("FREECAD_MCP_PORT", str(DEFAULT_PORT)))
    auth_token = get_or_create_auth_token()

    srv = RPCServer(host=host, port=port, auth_token=auth_token)
    srv.register_all(_build_handler_map())
    srv.register("reload_handlers", _reload_handlers)

    try:
        srv.start()
        _server = srv
        try:
            import activity_tracker

            activity_tracker.install_activity_observer()
        except Exception:
            pass
        msg = (
            f"FreeCAD Tutor MCP: RPC server auto-started on {host}:{port} "
            f"(PID {os.getpid()}, protocol {PROTOCOL_VERSION})\n"
        )
        FreeCAD.Console.PrintMessage(msg)
        _set_status_bar(f"Tutor MCP listening on {host}:{port}")
        return _server
    except OSError as e:
        FreeCAD.Console.PrintError(
            f"FreeCAD Tutor MCP: Failed to bind {host}:{port} ({e}). "
            "Is another FreeCAD MCP server already using this port?\n"
        )
        _set_status_bar(f"Tutor MCP failed to bind port {port}")
        return None


def stop_server() -> None:
    """Stop the running RPC server."""
    global _server
    try:
        import activity_tracker

        activity_tracker.uninstall_activity_observer()
    except Exception:
        pass
    try:
        from handlers import ui_highlight

        ui_highlight.clear_ui_highlight()
    except Exception:
        pass
    if _server is None or not _server.is_running:
        FreeCAD.Console.PrintMessage("FreeCAD Tutor MCP: RPC server is not running\n")
        return
    _server.stop()
    _server = None
    FreeCAD.Console.PrintMessage("FreeCAD Tutor MCP: RPC server stopped\n")
    _set_status_bar("Tutor MCP stopped")


class StartTutorServerCommand:
    def GetResources(self):
        return {
            "MenuText": "Start Tutor RPC Server",
            "ToolTip": "Start the local TCP RPC server for Claude Desktop",
        }

    def Activated(self):
        ensure_started(silent_if_running=False)

    def IsActive(self):
        return _server is None or not _server.is_running


class StopTutorServerCommand:
    def GetResources(self):
        return {
            "MenuText": "Stop Tutor RPC Server",
            "ToolTip": "Stop the local TCP RPC server",
        }

    def Activated(self):
        stop_server()

    def IsActive(self):
        return _server is not None and _server.is_running


class ToggleTutorAutoStart:
    """Toggle whether the Tutor MCP RPC server auto-starts on FreeCAD launch."""

    def GetResources(self):
        on = get_autostart_pref()
        return {
            "MenuText": "Auto-Start Tutor Server [ON]" if on else "Auto-Start Tutor Server [OFF]",
            "ToolTip": "Toggle automatic startup of the FreeCAD Tutor MCP RPC server",
        }

    def Activated(self):
        new_val = not get_autostart_pref()
        set_autostart_pref(new_val)
        state = "ON" if new_val else "OFF"
        FreeCAD.Console.PrintMessage(
            f"FreeCAD Tutor MCP: Auto-start is now {state} (takes effect on next FreeCAD launch)\n"
        )

    def IsActive(self):
        return True


Gui.addCommand("StartTutorServer", StartTutorServerCommand())
Gui.addCommand("StopTutorServer", StopTutorServerCommand())
Gui.addCommand("ToggleTutorAutoStart", ToggleTutorAutoStart())
