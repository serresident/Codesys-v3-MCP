#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
================================================================================
Abak.IDE & CODESYS Bridge MCP Server
================================================================================
Model Context Protocol (MCP) server providing tools for AI agents to interact
directly with Abak.IDE / CODESYS PLC projects over the network or local IPC.

Author: Antigravity Automation Suite
================================================================================
"""

import sys
import os
import json
import socket
import subprocess
from difflib import unified_diff
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from pathlib import Path
from typing import Optional, Dict, Any, List, Literal

from mcp.server.fastmcp import FastMCP

# Initialize MCP Server
app = FastMCP("abak-ide-bridge")

# Обеспечиваем доступ к пакету common при запуске MCP сервера
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if repo_root not in sys.path:
    sys.path.insert(0, repo_root)

from common.transport import BridgeTransport, send_tcp_request, DEFAULT_HOST, DEFAULT_PORT

ToolkitOperation = Literal[
    "tree", "objects_read", "objects_xml", "build", "library_signatures",
    "cross_references", "device_parameters", "trace_setup", "trace_record",
    "sim_start", "sim_stop", "sim_status", "sim_control", "sim_cycle", "sim_read",
    "sim_write", "sim_test", "debug_positions", "debug_set", "debug_clear", "debug_status",
    "debug_step", "debug_continue", "import_graphical_xml",
    "create_graphical", "tasks", "preview_io_remap", "review_revert_text",
]
PANEL_URI = "ui://abak/sim-panel.html"
PANEL_FILE = Path(__file__).with_name("panel") / "sim-panel.html"
REVIEW_BASELINES = {}
REVIEW_LOCK = Lock()


@app.resource(PANEL_URI, mime_type="text/html;profile=mcp-app")
def abak_panel_resource() -> str:
    return PANEL_FILE.read_text(encoding="utf-8-sig")


@app.tool(meta={"ui": {"resourceUri": PANEL_URI}})
def abak_open_panel() -> Dict[str, Any]:
    """Open the Abak.IDE project tree panel."""
    return {"status": "ok"}


@app.tool()
def abak_toolkit(
    operation: ToolkitOperation,
    arguments: Optional[Dict[str, Any]] = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> Dict[str, Any]:
    """Run a supported CODESYS Toolkit v2.16.1 operation on the engineering station.

    Build accepts check_all; library_signatures accepts names; cross_references
    accepts name, kind, and build. Trace setup accepts name, variables or
    diagrams, buffer_size, in_place, task, and every_n_cycles. Simulation and
    debug use a simulation started by this bridge. Consult the Toolkit
    integration guide for the complete operation argument contract.
    sim_test accepts steps with write, cycles and expect (exact CODESYS strings).
    """
    token = os.environ.get("ABAK_TOOLKIT_TOKEN")
    if not token:
        return {"status": "error", "code": "toolkit_access_denied",
                "message": "Set ABAK_TOOLKIT_TOKEN on the MCP host."}
    try:
        return send_tcp_request(
            host, port,
            {"action": "toolkit", "token": token, "operation": operation, "args": arguments or {}},
            timeout=180.0,
        )
    except OSError as error:
        return {"status": "error", "code": "bridge_unavailable", "message": str(error)}


def convert_graphical(payload: Dict[str, Any]) -> Dict[str, Any]:
    converter = Path(repo_root) / "common" / "graphical" / "dist" / "cli.mjs"
    if not converter.is_file():
        return {"status": "error", "message": "Build the graphical converter with npm in common/graphical."}
    try:
        timeout = 360 if payload.get("operation") == "rename_preview" else 20
        process = subprocess.run(
            ["node", str(converter)], input=json.dumps(payload), capture_output=True,
            encoding="utf-8", timeout=timeout, check=False,
        )
        return json.loads(process.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        return {"status": "error", "message": str(error)}


@app.tool()
def abak_create_graphical(
    name: str,
    declaration: str,
    kind: Literal["ld", "fbd", "cfc", "sfc"],
    spec: Dict[str, Any],
    parent: Optional[str] = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
) -> Dict[str, Any]:
    """Create a new graphical POU in the active project; does not replace existing POUs."""
    converted = convert_graphical({"name": name, "declaration": declaration, "kind": kind, "spec": spec})
    if converted["status"] != "ok":
        return converted
    return abak_toolkit("create_graphical", {
        "name": name, "xml": converted["result"], "declaration": declaration, "parent": parent,
    }, host, port)


@app.tool()
def abak_read_graphical(path: str, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Read a graphical POU as a structured LD/FBD/CFC/SFC description."""
    response = abak_toolkit("objects_xml", {"paths": [path], "max_chars": 1000000}, host, port)
    if response["status"] != "ok":
        return response
    records = response["result"]["objects"]
    if not records or not records[0].get("xml") or records[0].get("truncated"):
        return {"status": "error", "message": "A complete PLCopen XML object is required."}
    return convert_graphical({"operation": "decode", "xml": records[0]["xml"]})


@app.tool()
def abak_rename_preview(
    renames: List[Dict[str, Any]], host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
) -> Dict[str, Any]:
    """Preview upstream batch renames, including I/O and task-event effects."""
    return convert_graphical({"operation": "rename_preview", "arguments": {"renames": renames},
                              "host": host, "port": port})


@app.tool()
def abak_review_text(
    operation: Literal["accept", "diff", "revert"],
    path: str,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    expected: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Review one textual object. Revert requires expected from a previous diff."""
    try:
        status = abak_status(host, port)
    except OSError as error:
        return {"status": "error", "message": str(error)}
    if not status.get("project_open") or not status.get("project_path"):
        return {"status": "error", "message": "No active project."}
    response = abak_toolkit("objects_read", {"paths": [path]}, host, port)
    if response["status"] != "ok":
        return response
    record = response["result"]["objects"][0]
    current = {field: record[field] for field in ("declaration", "implementation")
               if isinstance(record.get(field), str)}
    if record.get("error") or not current:
        return {"status": "error", "message": record.get("error", "Object has no textual content.")}
    canonical = record["path"]
    key = (host, port, status["project_path"], canonical)
    with REVIEW_LOCK:
        if operation == "accept":
            REVIEW_BASELINES[key] = current
            return {"status": "ok", "path": canonical}
        baseline = REVIEW_BASELINES.get(key)
    if baseline is None:
        return {"status": "error", "message": "Accept a baseline for this object first."}
    if baseline.keys() != current.keys():
        return {"status": "error", "message": "The object's textual sections changed."}
    if operation == "revert":
        if expected != current:
            return {"status": "error", "message": "Read a fresh diff before reverting."}
        return abak_toolkit("review_revert_text", {"path": canonical, "expected": current,
                            "replacement": baseline, "project_path": status["project_path"]}, host, port)
    changes = {
        field: "".join(unified_diff(before.splitlines(keepends=True),
                                    current[field].splitlines(keepends=True),
                                    fromfile="review/" + field, tofile="current/" + field))
        for field, before in baseline.items()
    }
    return {"status": "ok", "path": canonical, "diff": changes, "expected": current}


@app.tool()
def abak_status(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Check connectivity to Abak.IDE CODESYS Bridge, active project, and environment status.
    
    Args:
        host: IP address of the engineering station running Abak.IDE (default: 127.0.0.1).
        port: TCP port where codesys_bridge_server.py is listening (default: 11888).
    """
    return send_tcp_request(host, port, {"action": "status"}, timeout=3.0)


@app.tool()
def abak_build_project(clean: bool = False, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Compile the active PLC project in Abak.IDE.
    
    Args:
        clean: If True, performs a deep clean & build (rebuild all). If False, does incremental build.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "compile", "clean": clean}, timeout=60.0)


@app.tool()
def abak_map_io(
    device_name: str,
    mappings: Dict[str, str],
    always_update: bool = True,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT
) -> Dict[str, Any]:
    """Programmatically map hardware I/O channels of a module to GVL variables.
    
    Args:
        device_name: Name of the hardware device node in CODESYS tree (e.g. 'M1_K3_AI_10_08_00').
        mappings: Dictionary mapping channel parameter name to full variable identifier.
                  Example: {"Analog Input, channel 1": "Application.GVL_Raw.raw_Level49"}
                  NOTE: Target variables must be scalar identifiers in GVL, not array subscripts!
        always_update: If True, sets io_always_mapping = True (Always update variables in bus cycle).
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    req = {
        "action": "map_io",
        "device_name": device_name,
        "mappings": mappings,
        "always_update": always_update
    }
    return send_tcp_request(host, port, req, timeout=30.0)


@app.tool()
def abak_inspect_device_tree(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Inspect the full project tree: Application POUs, tasks, and hardware devices.
    
    Args:
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    code = """
proj = script_engine.projects.primary
print('=== APPLICATION OBJECTS ===')
apps = proj.find('Application', True)
if apps:
    app = apps[0]
    stack = [('', app)]
    while stack:
        p, n = stack.pop(0)
        for c in n.get_children(False):
            curr = p + '/' + c.get_name()
            print('  ' + curr + ' [' + str(c.type) + ']')
            stack.append((curr, c))

print('\\n=== HARDWARE DEVICES ===')
devs = proj.find('Device', True)
if devs:
    dev_stack = [('', devs[0])]
    while dev_stack:
        p, n = dev_stack.pop(0)
        for c in n.get_children(False):
            curr = p + '/' + c.get_name()
            print('  ' + curr + ' [' + str(c.type) + ']')
            dev_stack.append((curr, c))
"""
    return send_tcp_request(host, port, {"action": "exec", "code": code}, timeout=30.0)


@app.tool()
def abak_inspect_device_parameters(device_name: str, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Inspect all parameters, connector channels, and current I/O mappings of a specific hardware device.
    
    Args:
        device_name: Device node name in project (e.g. 'M1_K3_AI_10_08_00').
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    code = """
device_name = %r
devs = script_engine.projects.primary.find(device_name, True)
if not devs:
    print('DEVICE_NOT_FOUND: ' + device_name)
else:
    dev = devs[0]
    print('Device: ' + dev.get_name())
    if hasattr(dev, 'connectors') and len(dev.connectors) > 0:
        con = dev.connectors[0]
        print('always_mapping: ' + str(getattr(con, 'io_always_mapping', False)))
        for p in con.host_parameters:
            if p.is_mappable_io:
                var = p.io_mapping.variable if hasattr(p, 'io_mapping') else 'None'
                print('  [MAPPABLE] ' + p.name + ' --> ' + str(var))
            else:
                print('  [PARAM] ' + p.name + ' = ' + str(getattr(p, 'value', '')))
""" % device_name
    return send_tcp_request(host, port, {"action": "exec", "code": code}, timeout=30.0)


@app.tool()
def abak_export_sources(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Export all ST source objects (POUs, GVLs, DUTs) from the active CODESYS Application as JSON.
    
    Args:
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "export"}, timeout=30.0)


@app.tool()
def abak_save_project(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Save the active project in Abak.IDE.
    
    Args:
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "save"}, timeout=15.0)


@app.tool()
def abak_exec_python(code: str = "", script_path: str = "", params: Optional[Dict[str, Any]] = None, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Execute arbitrary Python 2.7 / IronPython code directly inside CODESYS / Abak.IDE ScriptEngine.
    
    Best Practice Recommendation:
      - Recommended for inspecting hardware device trees, configuring device parameters, Modbus channels, or running automation scripts.
      - For creating or modifying POU, GVL, or DUT program logic, prefer `abak_import_plcopen_xml` / `abak_export_plcopen_xml` to avoid textual AST replace caching desyncs in IDE tabs.
    
    The script has access to:
      - `projects.primary` / `active_project` (Active project)
      - `system` (CODESYS System API)
      - `online` (CODESYS Online API)
      - `params` (Dictionary of passed parameters)
      - `result` (Assign result = {...} in script to return structured data in response['result'])
      - `print` (captured and returned in response log)
    
    Args:
        code: Python code string to execute inside CODESYS (or omit if using script_path).
        script_path: Optional path to a .py script file on the engineering station.
        params: Optional dictionary of arguments/parameters injected into the script scope.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    req: Dict[str, Any] = {"action": "exec"}
    if code:
        req["code"] = code
    if script_path:
        req["script_path"] = script_path
    if params:
        req["params"] = params
    return send_tcp_request(host, port, req, timeout=60.0)


@app.tool()
def abak_online_status(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Check online connection status to PLC and execution state (RUN, STOP, etc.).
    
    Args:
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "online_status"}, timeout=10.0)


@app.tool()
def abak_online_login(change_option: str = "Try", host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Connect online (Login) to the physical or simulated PLC via CODESYS Gateway.
    
    Args:
        change_option: Online change strategy ('Try', 'Never', 'Force', 'Keep').
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "online_login", "change_option": change_option}, timeout=20.0)


@app.tool()
def abak_online_logout(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Disconnect (Logout) from the PLC.
    
    Args:
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "online_logout"}, timeout=10.0)


@app.tool()
def abak_online_control(command: str, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Control PLC execution state: start (RUN), stop (STOP), reset_warm, reset_cold.
    
    Args:
        command: Command to execute: 'start', 'stop', 'reset_warm', or 'reset_cold'.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "online_control", "command": command}, timeout=15.0)


@app.tool()
def abak_online_read_vars(expressions: List[str], host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Read live values of PLC variables in real-time from controller memory.
    
    Args:
        expressions: List of full variable paths to read (e.g. ['Application.GVL.rTemp', 'Application.GVL_Raw.raw_Press']).
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "online_read", "expressions": expressions}, timeout=15.0)


@app.tool()
def abak_online_write_vars(
    values: Dict[str, str],
    force: bool = False,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT
) -> Dict[str, Any]:
    """Write or force variable values directly into PLC controller memory.
    
    Args:
        values: Dictionary mapping variable paths to their new string values (e.g. {'Application.GVL.SP_Temp': '75.5'}).
        force: If True, forces values in PLC. If False, performs standard write.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    req = {
        "action": "online_write",
        "values": values,
        "force": force
    }
    return send_tcp_request(host, port, req, timeout=15.0)


@app.tool()
def abak_export_plcopen_xml(file_path: Optional[str] = None, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Export project application to standard PLCopen XML format.
    
    Args:
        file_path: Optional target file path on the engineering station. If omitted, returns XML text in response.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    req = {"action": "export_xml"}
    if file_path:
        req["path"] = file_path
    return send_tcp_request(host, port, req, timeout=30.0)


@app.tool()
def abak_import_plcopen_xml(file_path: str, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT) -> Dict[str, Any]:
    """Import PLCopen XML file into active project in Abak.IDE.
    
    Best Practice Recommendation:
      - Recommended Gold Standard for updating or adding POUs, GVLs, and DUTs into the active project.
      - Preserves AST formatting, declarations, and types cleanly without editor tab desynchronization.
    
    Args:
        file_path: Full file path to the PLCopen XML file on the engineering station.
        host: IP address of the engineering station.
        port: TCP port of the bridge server.
    """
    return send_tcp_request(host, port, {"action": "import_xml", "path": file_path}, timeout=30.0)


def main():
    if sys.argv[1:] == ["--panel"]:
        with ThreadingHTTPServer(("127.0.0.1", 8765), PanelHandler) as server:
            print("http://127.0.0.1:8765/", flush=True)
            server.serve_forever()
        return
    # Run MCP server using standard IO transport
    app.run(transport="stdio")


class PanelHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("Host") != "127.0.0.1:8765":
            self.send_error(403)
            return
        if self.path == "/":
            data = PANEL_FILE.read_bytes()
            content_type = "text/html; charset=utf-8"
        elif self.path == "/tree":
            try:
                result = abak_toolkit("tree")
            except (OSError, TimeoutError) as error:
                result = {"status": "error", "message": str(error)}
            data = json.dumps(result, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    main()
