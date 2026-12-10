# -*- coding: utf-8 -*-
"""
================================================================================
Abak.IDE & CODESYS V3.5 Automation Bridge Server
================================================================================
Запуск внутри среды CODESYS V3.5 / Abak.IDE:
Tools -> Scripting -> Run Script... -> codesys_bridge_server.py

Особенности:
- Полностью неблокирующий UI-поток (System.Windows.Forms.Timer 100 мс)
- Двойной режим работы:
  1. TCP HTTP сервер (порт 11888, с автоперебором 11889, 11890, 12888)
  2. Локальный IPC файл обмена (codesys_ipc_req.json -> codesys_ipc_resp.json)
- Автономный диспетчер команд: status, export, import, compile, exec, map_io, save
================================================================================
"""

import sys
import os
import io
import time
import json
import traceback
import hmac

import System
import clr

# Информативная загрузка сборок CLR для IronPython 2.7
def _init_clr_assemblies():
    for asm in ["System", "System.Windows.Forms", "System.Xml"]:
        try:
            clr.AddReference(asm)
        except Exception as ex:
            print("[WARN] Could not pre-load CLR assembly '%s': %s" % (asm, ex))

_init_clr_assemblies()

from System import Array, Byte, Int32
from System.IO import File, FileInfo, Directory, Path, MemoryStream
from System.Windows.Forms import Timer, Application
from System.Net import IPAddress
from System.Net.Sockets import TcpListener, SocketException

# ------------------------------------------------------------------------------
# Конфигурация сервера
# ------------------------------------------------------------------------------
TCP_PORTS = [11888, 11889, 11890, 11891, 12888]
TIMER_INTERVAL_MS = 100
IPC_REQ_FILE = os.path.join(System.IO.Path.GetTempPath(), "codesys_ipc_req.json")
IPC_RESP_FILE = os.path.join(System.IO.Path.GetTempPath(), "codesys_ipc_resp.json")
TOOLKIT_TOKEN = os.environ.get("ABAK_TOOLKIT_TOKEN", "")
_toolkit_sim = None
_toolkit_app_guid = None

# Очистка старых экземпляров таймеров при повторном запуске скрипта
if "CODESYS_BRIDGE_TIMER" in globals() and globals()["CODESYS_BRIDGE_TIMER"] is not None:
    try:
        globals()["CODESYS_BRIDGE_TIMER"].Stop()
        globals()["CODESYS_BRIDGE_TIMER"].Dispose()
        print("Previous Timer stopped and disposed.")
    except Exception as e:
        print("Warning stopping old timer: %s" % e)

if "CODESYS_TCP_LISTENER" in globals() and globals()["CODESYS_TCP_LISTENER"] is not None:
    try:
        globals()["CODESYS_TCP_LISTENER"].Stop()
        print("Previous TCP Listener stopped.")
    except Exception as e:
        print("Warning stopping old TCP listener: %s" % e)

# ------------------------------------------------------------------------------
# Вспомогательные классы перехвата вывода
# ------------------------------------------------------------------------------
class OutputCapture(object):
    def __init__(self):
        self.buffer = []
        self.old_stdout = sys.stdout

    def start(self):
        sys.stdout = self

    def stop(self):
        sys.stdout = self.old_stdout
        return "".join(self.buffer)

    def write(self, s):
        self.buffer.append(s)
        self.old_stdout.write(s)

    def flush(self):
        self.old_stdout.flush()

# ------------------------------------------------------------------------------
# Обработчики действий (Actions)
# ------------------------------------------------------------------------------
def action_status(req):
    proj = projects.primary
    if not proj:
        return {"status": "ok", "project_open": False}
    
    app_name = None
    apps = proj.find("Application", True)
    if apps:
        app_name = apps[0].get_name()

    return {
        "status": "ok",
        "project_open": True,
        "project_path": proj.path,
        "app_name": app_name,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S")
    }

def action_save(req):
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    proj.save()
    return {"status": "ok", "message": "Project saved successfully"}

def action_compile(req):
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "No Application found in project"}
    
    app = apps[0]
    clean_first = req.get("clean", False)
    if clean_first:
        print("Cleaning application before build...")
        app.clean()
    
    print("Building application...")
    app.build()

    # Сбор сообщений компиляции
    messages = []
    errors_count = 0
    warnings_count = 0
    
    try:
        msg_objs = system.get_message_objects()
        for m in msg_objs:
            sev_str = str(m.Severity) if hasattr(m, "Severity") else "Unknown"
            txt = str(m.Text) if hasattr(m, "Text") else str(m)
            if "Error" in sev_str:
                errors_count += 1
            elif "Warning" in sev_str:
                warnings_count += 1
            messages.append({"severity": sev_str, "text": txt})
    except Exception as ex:
        messages.append({"severity": "Info", "text": "Message retrieval fallback: %s" % ex})

    is_success = (errors_count == 0)
    return {
        "status": "ok" if is_success else "compile_error",
        "success": is_success,
        "errors_count": errors_count,
        "warnings_count": warnings_count,
        "messages": messages[:50]  # первые 50 сообщений
    }

def action_exec(req):
    code_str = req.get("code", "")
    script_path = req.get("script_path", "")
    if not code_str and script_path:
        if os.path.exists(script_path):
            try:
                with io.open(script_path, "r", encoding="utf-8") as f:
                    code_str = f.read()
            except Exception as ex_read:
                with open(script_path, "r") as f:
                    code_str = f.read()
        else:
            return {"status": "error", "message": "Script file not found: %s" % script_path}

    if not code_str:
        return {"status": "error", "message": "No code or script_path provided"}

    cap = OutputCapture()
    cap.start()
    err = None
    res_val = None
    try:
        # IronPython execution scope
        scope = {
            "script_engine": sys.modules["__main__"],
            "projects": projects,
            "system": system,
            "online": online,
            "System": System,
            "active_project": projects.primary if projects else None,
            "params": req.get("params", {}),
            "args": req.get("args", []),
            "result": None
        }
        exec(code_str, scope)
        res_val = scope.get("result")
    except Exception as ex:
        err = traceback.format_exc()
        print("SCRIPT_ERROR: " + str(ex))
    finally:
        out_text = cap.stop()

    if err:
        return {"status": "error", "message": str(err), "log": out_text}
    
    resp = {"status": "ok", "log": out_text}
    if res_val is not None:
        resp["result"] = res_val
    return resp

def action_map_io(req):
    """
    Программная привязка аппаратных каналов модуля ввода/вывода к переменным GVL.
    req = {
        "device_name": "M1_K3_AI_10_08_00",
        "mappings": {
            "Analog Input, channel 1": "Application.GVL_Raw.raw_Level49",
            ...
        },
        "always_update": True
    }
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}

    dev_name = req.get("device_name")
    devs = proj.find(dev_name, True)
    if not devs:
        return {"status": "error", "message": "Device not found: %s" % dev_name}

    dev = devs[0]
    if not hasattr(dev, "connectors") or len(dev.connectors) == 0:
        return {"status": "error", "message": "Device has no connectors: %s" % dev_name}

    con = dev.connectors[0]
    mappings = req.get("mappings", {})
    results = {}

    for p in con.host_parameters:
        if p.is_mappable_io and p.name in mappings:
            target_var = mappings[p.name]
            try:
                p.io_mapping.variable = target_var
                results[p.name] = str(p.io_mapping.variable)
            except Exception as ex:
                results[p.name] = "ERROR: " + str(ex)

    if req.get("always_update", True):
        con.io_always_mapping = True

    proj.save()
    return {"status": "ok", "mapped": results}

def find_or_create_folder_path(root_node, path_parts):
    current = root_node
    for part in path_parts:
        if not part:
            continue
        found = None
        for child in current.get_children(False):
            if child.get_name() == part:
                found = child
                break
        if not found:
            try:
                found = current.create_folder(part)
            except Exception:
                found = None
        if found:
            current = found
    return current

def action_export(req):
    """
    Экспорт всех объектов ST из Application и генерация PLCopen XML.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}

    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}

    app = apps[0]
    exported = {}

    def recurse(node, rel_path=""):
        for c in node.get_children(False):
            name = c.get_name()
            curr_path = (rel_path + "/" + name) if rel_path else name
            
            decl = c.textual_declaration.text if hasattr(c, "textual_declaration") and c.textual_declaration else ""
            impl = c.textual_implementation.text if hasattr(c, "textual_implementation") and c.textual_implementation else ""
            
            if decl or impl:
                guid_str = str(c.guid) if hasattr(c, "guid") else ""
                exported[curr_path] = {
                    "declaration": decl,
                    "implementation": impl,
                    "type": str(c.type),
                    "guid": guid_str
                }
            recurse(c, curr_path)

    recurse(app)

    # Автоматическая генерация PLCopen XML
    xml_str = None
    try:
        xml_str = proj.export_xml([app], recursive=True, export_folder_structure=True, declarations_as_plaintext=True)
    except Exception as ex:
        print("Warning exporting XML: %s" % ex)

    # Если передан sources_path (например, при локальном вызове через IPC), сохраняем файлы прямо на диск
    sources_path = req.get("sources_path")
    if sources_path and os.path.exists(sources_path):
        try:
            if xml_str:
                xml_file = os.path.join(sources_path, "project_sources.xml")
                with io.open(xml_file, "w", encoding="utf-8") as f:
                    f.write(unicode(xml_str))
                if req.get("add_context", False):
                    ctx_dir = os.path.join(sources_path, ".context")
                    if not os.path.exists(ctx_dir):
                        os.makedirs(ctx_dir)
                    with io.open(os.path.join(ctx_dir, "project_sources.xml"), "w", encoding="utf-8") as f:
                        f.write(unicode(xml_str))
            for rel_path, data in exported.items():
                fpath = os.path.join(sources_path, rel_path.replace("/", os.sep) + ".st")
                fdir = os.path.dirname(fpath)
                if not os.path.exists(fdir):
                    os.makedirs(fdir)
                with io.open(fpath, "w", encoding="utf-8") as f:
                    if data.get("guid"):
                        f.write(unicode("// @OBJECT_ID: " + data["guid"] + "\n"))
                    if data.get("declaration"):
                        f.write(unicode("// @DECLARATION\n" + data["declaration"] + "\n\n"))
                    if data.get("implementation"):
                        f.write(unicode("// @IMPLEMENTATION\n" + data["implementation"] + "\n"))
        except Exception as ex:
            print("Warning saving files to sources_path: %s" % ex)

    res = {
        "status": "ok",
        "count": len(exported),
        "objects": exported
    }
    if xml_str:
        res["xml"] = xml_str
    return res

def action_import(req):
    """
    Пакетный импорт файлов в проект с поддержкой создания новых объектов и структуры папок.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}

    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}

    app = apps[0]
    files = req.get("files", {})
    results = {}

    guid_to_obj = {}
    try:
        for obj in proj.get_children(True):
            if hasattr(obj, "guid"):
                guid_to_obj[str(obj.guid)] = obj
    except Exception:
        pass

    for rel_path, data in files.items():
        clean_rel = rel_path.replace("\\", "/")
        parts = clean_rel.split("/")
        filename = parts[-1]
        parent_parts = parts[:-1]

        ext = None
        for possible_ext in ['.prg.st', '.fb.st', '.func.st', '.method.st', '.action.st', '.property.st', '.gvl.st', '.dut.st', '.st']:
            if filename.lower().endswith(possible_ext):
                ext = possible_ext
                break
        
        obj_name = filename[:-len(ext)] if ext else filename
        if "." in obj_name:
            obj_name = obj_name.split(".")[0]

        decl = data.get("declaration", "")
        impl = data.get("implementation", "")
        guid = data.get("guid")

        obj = None
        if guid and guid in guid_to_obj:
            obj = guid_to_obj[guid]
        if not obj:
            found = app.find(obj_name, True)
            if found:
                obj = found[0]

        if obj:
            if decl and hasattr(obj, "textual_declaration") and obj.textual_declaration:
                obj.textual_declaration.replace(decl)
            if impl and hasattr(obj, "textual_implementation") and obj.textual_implementation:
                obj.textual_implementation.replace(impl)
            results[obj_name] = "Updated"
        else:
            try:
                if len(parent_parts) > 0 and parent_parts[-1] == obj_name:
                    parent_parts = parent_parts[:-1]

                if ext in ['.method.st', '.action.st', '.property.st'] and len(parent_parts) > 0:
                    parent_pou_name = parent_parts[-1]
                    parent_folder_parts = parent_parts[:-1]
                    parent_container = find_or_create_folder_path(app, parent_folder_parts)
                    parent_pou = None
                    for ch in parent_container.get_children(False):
                        if ch.get_name() == parent_pou_name:
                            parent_pou = ch
                            break
                    if parent_pou:
                        if ext == '.method.st':
                            new_obj = parent_pou.create_method(obj_name)
                        elif ext == '.property.st':
                            new_obj = parent_pou.create_property(obj_name, 'BOOL')
                        elif ext == '.action.st' and hasattr(parent_pou, 'create_action'):
                            new_obj = parent_pou.create_action(obj_name)
                        else:
                            new_obj = None
                    else:
                        new_obj = None
                else:
                    parent_container = find_or_create_folder_path(app, parent_parts)
                    decl_upper = decl.upper()
                    if ext == '.fb.st' or 'FUNCTION_BLOCK' in decl_upper:
                        new_obj = parent_container.create_pou(obj_name, script_engine.PouType.FunctionBlock)
                    elif ext == '.func.st' or 'FUNCTION ' in decl_upper:
                        new_obj = parent_container.create_pou(obj_name, script_engine.PouType.Function)
                    elif ext == '.gvl.st' or 'VAR_GLOBAL' in decl_upper:
                        new_obj = parent_container.create_gvl(obj_name)
                    elif ext == '.dut.st' or 'TYPE' in decl_upper:
                        new_obj = parent_container.create_dut(obj_name)
                    else:
                        new_obj = parent_container.create_pou(obj_name, script_engine.PouType.Program)

                if new_obj:
                    if decl and hasattr(new_obj, "textual_declaration") and new_obj.textual_declaration:
                        new_obj.textual_declaration.replace(decl)
                    if impl and hasattr(new_obj, "textual_implementation") and new_obj.textual_implementation:
                        new_obj.textual_implementation.replace(impl)
                    results[obj_name] = "Created"
                else:
                    results[obj_name] = "Failed to create"
            except Exception as create_ex:
                results[obj_name] = "Error creating: " + str(create_ex)

    proj.save()
    return {"status": "ok", "results": results}

def action_online_status(req):
    """
    Проверка онлайн-статуса подключения к ПЛК и состояния выполнения (RUN / STOP).
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]
    
    try:
        online_app = app.create_online_application()
        is_logged = bool(online_app.is_logged_in)
        state_str = str(online_app.application_state) if is_logged else "offline"
        op_state = str(online_app.operation_state) if is_logged else "none"
        return {
            "status": "ok",
            "is_logged_in": is_logged,
            "application_state": state_str,
            "operation_state": op_state
        }
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_online_login(req):
    """
    Подключение (Login) к ПЛК через настроенный шлюз.
    Параметры:
      change_option: 'Try' (default), 'Never', 'Force', 'Keep'
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]

    opt_str = req.get("change_option", "Try")
    opt = getattr(script_engine.OnlineChangeOption, opt_str, script_engine.OnlineChangeOption.Try)

    try:
        online_app = app.create_online_application()
        online_app.login(opt, False)
        return {
            "status": "ok",
            "is_logged_in": bool(online_app.is_logged_in),
            "application_state": str(online_app.application_state)
        }
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_online_logout(req):
    """
    Отключение (Logout) от ПЛК.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]
    try:
        online_app = app.create_online_application()
        online_app.logout()
        return {"status": "ok", "is_logged_in": False}
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_online_control(req):
    """
    Управление состоянием ПЛК: start (RUN), stop (STOP), reset_warm, reset_cold.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]
    cmd = req.get("command", "").lower()

    try:
        online_app = app.create_online_application()
        if not online_app.is_logged_in:
            online_app.login(script_engine.OnlineChangeOption.Try, False)

        if cmd in ("start", "run"):
            online_app.start()
        elif cmd == "stop":
            online_app.stop()
        elif cmd == "reset_warm":
            online_app.reset(script_engine.ResetOption.Warm)
        elif cmd == "reset_cold":
            online_app.reset(script_engine.ResetOption.Cold)
        else:
            return {"status": "error", "message": "Unknown command: %s (expected start, stop, reset_warm, reset_cold)" % cmd}

        return {
            "status": "ok",
            "command": cmd,
            "application_state": str(online_app.application_state)
        }
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_online_read(req):
    """
    Чтение живых значений переменных из памяти ПЛК в реальном времени.
    Параметры:
      expressions: list[str] (список полных путей к переменным, напр. ['Application.GVL.rTemp'])
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]

    exprs = req.get("expressions", [])
    if isinstance(exprs, (str, unicode)):
        exprs = [exprs]

    try:
        online_app = app.create_online_application()
        if not online_app.is_logged_in:
            online_app.login(script_engine.OnlineChangeOption.Try, False)

        values = {}
        for expr in exprs:
            try:
                v = online_app.read_value(str(expr))
                values[expr] = str(v)
            except Exception as ve:
                values[expr] = "ERROR: " + str(ve)

        return {"status": "ok", "values": values}
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_online_write(req):
    """
    Запись или форсирование значений переменных в ПЛК.
    Параметры:
      values: dict[str, str] (словарь {'Application.GVL.myVar': '123.4'})
      force: bool (True для принудительного форсирования, False для обычной записи)
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]

    val_dict = req.get("values", {})
    force = req.get("force", False)

    try:
        online_app = app.create_online_application()
        if not online_app.is_logged_in:
            online_app.login(script_engine.OnlineChangeOption.Try, False)

        for expr, val in val_dict.items():
            online_app.set_prepared_value(str(expr), str(val))

        if force:
            online_app.force_prepared_values()
        else:
            online_app.write_prepared_values()

        return {"status": "ok", "written": val_dict, "forced": force}
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_export_xml(req):
    """
    Экспорт объектов проекта в стандартный формат PLCopen XML.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}
    apps = proj.find("Application", True)
    if not apps:
        return {"status": "error", "message": "Application not found"}
    app = apps[0]

    target_path = req.get("path")
    plaintext = req.get("declarations_as_plaintext", True)
    try:
        if target_path:
            proj.export_xml([app], path=target_path, recursive=True, export_folder_structure=True, declarations_as_plaintext=plaintext)
            return {"status": "ok", "path": target_path}
        else:
            xml_str = proj.export_xml([app], recursive=True, export_folder_structure=True, declarations_as_plaintext=plaintext)
            return {"status": "ok", "xml": xml_str}
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

def action_import_xml(req):
    """
    Импорт объектов проекта из стандартного формата PLCopen XML.
    """
    proj = projects.primary
    if not proj:
        return {"status": "error", "message": "No active project"}

    xml_path = req.get("path")
    xml_content = req.get("xml")

    try:
        if not xml_path and xml_content:
            import tempfile
            temp_path = os.path.join(tempfile.gettempdir(), "import_temp.xml")
            with io.open(temp_path, "w", encoding="utf-8") as f:
                f.write(unicode(xml_content))
            xml_path = temp_path

        if not xml_path or not os.path.exists(xml_path):
            return {"status": "error", "message": "XML file not found: %s" % xml_path}

        proj.import_xml(xml_path)
        proj.save()
        return {"status": "ok", "imported_from": xml_path}
    except Exception as ex:
        return {"status": "error", "message": str(ex)}

# ------------------------------------------------------------------------------
# Диспетчер команд
# ------------------------------------------------------------------------------
COMMAND_MAP = {
    "status": action_status,
    "save": action_save,
    "compile": action_compile,
    "exec": action_exec,
    "map_io": action_map_io,
    "export": action_export,
    "import": action_import,
    "online_status": action_online_status,
    "online_login": action_online_login,
    "online_logout": action_online_logout,
    "online_control": action_online_control,
    "online_read": action_online_read,
    "online_write": action_online_write,
    "export_xml": action_export_xml,
    "import_xml": action_import_xml,
}

def has_toolkit_token(req):
    try:
        return bool(TOOLKIT_TOKEN) and hmac.compare_digest(
            TOOLKIT_TOKEN.encode("utf-8"), req.get("token", "").encode("utf-8"))
    except (AttributeError, TypeError):
        return False


def action_toolkit(req):
    global _toolkit_sim, _toolkit_app_guid
    if not has_toolkit_token(req):
        return {"status": "error", "code": "toolkit_access_denied",
                "message": "Configure matching ABAK_TOOLKIT_TOKEN values on the station and MCP host."}

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from toolkit_v2161 import mcp_debug, mcp_devices, mcp_lang, mcp_ops, mcp_sim, mcp_trace
    _toolkit_sim = mcp_sim
    handlers = {
        "tree": mcp_ops.op_tree,
        "objects_read": mcp_ops.op_objects_read,
        "objects_xml": mcp_ops.op_objects_xml,
        "build": mcp_ops.op_build,
        "library_signatures": mcp_lang.op_lang_signature,
        "cross_references": mcp_lang.op_lang_xref,
        "device_parameters": mcp_devices.op_devices_params,
        "tasks": mcp_ops.op_tasks_list,
        "preview_io_remap": None,
        "trace_setup": mcp_trace.op_trace_setup,
        "trace_record": mcp_trace.op_trace_record,
        "sim_start": mcp_sim.op_sim_start,
        "sim_stop": mcp_sim.op_sim_stop,
        "sim_status": mcp_sim.op_sim_status,
        "sim_control": mcp_sim.op_sim_control,
        "sim_cycle": mcp_sim.op_sim_cycle,
        "sim_read": mcp_sim.op_sim_read,
        "sim_write": mcp_sim.op_sim_write,
        "sim_test": None,
        "debug_positions": mcp_debug.op_debug_positions,
        "debug_set": mcp_debug.op_debug_set,
        "debug_clear": mcp_debug.op_debug_clear,
        "debug_status": mcp_debug.op_debug_status,
        "debug_step": mcp_debug.op_debug_step,
        "debug_continue": mcp_debug.op_debug_continue,
        "import_graphical_xml": mcp_ops.op_object_import_xml,
        "create_graphical": None,
        "review_revert_text": None,
    }
    operation = req.get("operation")
    args = req.get("args", {})
    if operation not in handlers or not isinstance(args, dict):
        return {"status": "error", "code": "bad_args", "message": "Invalid toolkit operation or arguments."}
    try:
        if operation in ("sim_control", "sim_cycle", "sim_read", "sim_write", "sim_test",
                         "trace_record", "debug_set", "debug_clear", "debug_status",
                         "debug_step", "debug_continue"):
            mcp_sim._online()
            ctx = mcp_ops.Ctx()
            if (ctx.proj != mcp_sim.SIM["project"] or not _toolkit_app_guid
                    or ctx.app_guid != _toolkit_app_guid):
                raise mcp_ops.OpError("simulation_target_changed", "The active application changed.")
        if operation == "sim_start":
            if mcp_sim.SIM["online"] is not None:
                raise mcp_ops.OpError("simulation_active", "Stop the current simulation first.")
            ctx = mcp_ops.Ctx()
            if ctx.app is None or mcp_sim.se.online.create_online_application(ctx.app).is_logged_in:
                raise mcp_ops.OpError("not_offline", "Simulation requires an offline active application.")
            _toolkit_app_guid = ctx.app_guid
        if mcp_sim.SIM["online"] is not None and operation in (
                "build", "library_signatures", "cross_references", "trace_setup",
                "import_graphical_xml", "create_graphical", "review_revert_text"):
            raise mcp_ops.OpError("simulation_active", "Stop the simulation before this operation.")
        if operation == "sim_test":
            return {"status": "ok", "result": run_toolkit_sim_test(mcp_sim, mcp_ops.OpError, args)}
        if operation == "create_graphical":
            return {"status": "ok", "result": create_toolkit_graphical(mcp_ops, args)}
        if operation == "preview_io_remap":
            return {"status": "ok", "result": mcp_devices.op_devices_remap(
                {"pairs": args.get("pairs"), "dry_run": True, "save": False})}
        if operation == "review_revert_text":
            return {"status": "ok", "result": revert_toolkit_text(mcp_ops, args)}
        return {"status": "ok", "result": handlers[operation](args)}
    except mcp_ops.OpError as ex:
        return {"status": "error", "code": ex.code, "message": ex.message}


def revert_toolkit_text(ops, args):
    ctx = ops.Ctx()
    if ctx.proj.path != args["project_path"]:
        raise ops.OpError("project_changed", "The active project changed.")
    if ctx.app is None or ops.se.online.create_online_application(ctx.app).is_logged_in:
        raise ops.OpError("not_offline", "Text review requires an offline active application.")
    path = args["path"]
    current = ops.op_objects_read({"paths": [path]})["objects"][0]
    if current.get("error") or any(current.get(field) != value for field, value in args["expected"].items()):
        raise ops.OpError("object_changed", "The object changed since diff was generated.")
    replacement = dict(args["replacement"])
    replacement.update({"path": path, "save": False})
    return ops.op_object_write(replacement)


def create_toolkit_graphical(ops, args):
    ctx = ops.Ctx()
    parent = ctx.resolve(args.get("parent") or ".")
    name = args["name"].lower()
    if any(ops.name_of(obj).lower() == name for obj in ops.children(parent)):
        raise ops.OpError("already_exists", "The destination POU already exists.")
    imported = ops.op_object_import_xml({"parent": args.get("parent"), "xml": args["xml"], "save": False})
    added = imported["added"]
    try:
        if len(added) != 1 or ops.name_of(ctx.resolve(added[0])).lower() != name:
            raise ops.OpError("unexpected_import", "PLCopen XML did not create the expected POU.")
        ops.op_object_write({"path": added[0], "declaration": args["declaration"], "save": False})
    except Exception:
        for path in reversed(added):
            ctx.resolve(path).remove()
        raise
    imported["saved"] = ctx.save_if(args)
    return imported


def run_toolkit_sim_test(sim, error_type, args):
    """Write, step and assert against an already running simulator."""
    steps = args.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise error_type("bad_args", "Supply 1 to 20 simulation steps.")
    for step in steps:
        if (not isinstance(step, dict) or not isinstance(step.get("write", {}), dict)
                or not isinstance(step.get("expect", {}), dict)
                or type(step.get("cycles", 1)) is not int
                or not 1 <= step.get("cycles", 1) <= 50):
            raise error_type("bad_args", "Each step needs optional write/expect maps and 1 to 50 cycles.")
    results = []
    for step in steps:
        if step.get("write"):
            sim.op_sim_write({"values": step["write"]})
        sim.op_sim_cycle({"count": step.get("cycles", 1)})
        expected = step.get("expect", {})
        actual = sim.op_sim_read({"names": sorted(expected)}) if expected else {"values": {}, "errors": {}}
        failures = [name for name in sorted(expected)
                    if actual["values"].get(name) != expected[name]]
        results.append({"values": actual["values"], "errors": actual["errors"], "failed": failures})
        if failures or actual["errors"]:
            return {"passed": False, "steps": results}
    return {"passed": True, "steps": results}


COMMAND_MAP["toolkit"] = action_toolkit


def dispatch_request(req):
    action = req.get("action", "")
    if TOOLKIT_TOKEN and action != "status" and not has_toolkit_token(req):
        return {"status": "error", "code": "toolkit_access_denied",
                "message": "This bridge requires ABAK_TOOLKIT_TOKEN."}
    if (_toolkit_sim is not None and _toolkit_sim.SIM["online"] is not None
            and action not in ("status", "export", "toolkit")):
        return {"status": "error", "code": "simulation_active",
                "message": "Stop the toolkit simulation before using this bridge action."}
    handler = COMMAND_MAP.get(action)
    if not handler:
        return {"status": "error", "message": "Unknown action: %s" % action}
    
    cap = OutputCapture()
    cap.start()
    try:
        resp = handler(req)
    except Exception as ex:
        resp = {"status": "error", "message": str(ex), "traceback": traceback.format_exc()}
    finally:
        log_text = cap.stop()
    
    if "log" not in resp:
        resp["log"] = log_text
    return resp

# ------------------------------------------------------------------------------
# Сетевой сервер (TcpListener HTTP/JSON)
# ------------------------------------------------------------------------------
def create_listener():
    for port in TCP_PORTS:
        try:
            listener = TcpListener(IPAddress.Any, port)
            listener.Start()
            print("Successfully bound TCP listener on port %d" % port)
            return listener, port
        except SocketException as ex:
            print("Port %d busy or access denied: %s" % (port, ex.Message))
        except Exception as ex:
            print("Could not bind port %d: %s" % (port, ex))
    return None, None

active_listener, active_port = create_listener()

def process_tcp():
    if not active_listener:
        return
    try:
        while active_listener.Pending():
            client = active_listener.AcceptTcpClient()
            client.ReceiveTimeout = 3000
            client.SendTimeout = 3000
            stream = client.GetStream()

            # Чтение заголовка HTTP
            header_lines = []
            curr_line = []
            while True:
                b = stream.ReadByte()
                if b == -1:
                    break
                ch = chr(b)
                curr_line.append(ch)
                if ch == "\n":
                    line_str = "".join(curr_line).strip()
                    curr_line = []
                    if not line_str:
                        break  # конец заголовков
                    header_lines.append(line_str)

            # Определение Content-Length
            content_length = 0
            for h in header_lines:
                if h.lower().startswith("content-length:"):
                    content_length = int(h.split(":")[1].strip())
                    break

            # Чтение тела JSON
            body_chars = []
            for _ in range(content_length):
                b = stream.ReadByte()
                if b == -1:
                    break
                body_chars.append(chr(b))
            
            raw_body = "".join(body_chars)
            req_data = {}
            if raw_body:
                try:
                    req_data = json.loads(raw_body.decode('utf-8'))
                except:
                    req_data = json.loads(raw_body)
            
            # Выполнение действия
            resp_data = dispatch_request(req_data)
            resp_json = json.dumps(resp_data, ensure_ascii=False)
            resp_bytes = System.Text.Encoding.UTF8.GetBytes(resp_json)

            # Отправка HTTP 200 OK
            http_header = (
                "HTTP/1.1 200 OK\r\n"
                "Content-Type: application/json; charset=utf-8\r\n"
                "Access-Control-Allow-Origin: *\r\n"
                "Content-Length: %d\r\n"
                "Connection: close\r\n\r\n"
            ) % len(resp_bytes)

            hdr_bytes = System.Text.Encoding.UTF8.GetBytes(http_header)
            stream.Write(hdr_bytes, 0, hdr_bytes.Length)
            stream.Write(resp_bytes, 0, resp_bytes.Length)
            stream.Flush()
            client.Close()
    except Exception as ex:
        print("TCP Process Error: %s" % ex)

# ------------------------------------------------------------------------------
# Локальный IPC файл (Фоллбэк)
# ------------------------------------------------------------------------------
def process_ipc_file():
    if not File.Exists(IPC_REQ_FILE):
        return
    try:
        text = File.ReadAllText(IPC_REQ_FILE, System.Text.Encoding.UTF8)
        File.Delete(IPC_REQ_FILE)
        req = json.loads(text)
        resp = dispatch_request(req)
        resp_json = json.dumps(resp, ensure_ascii=False)
        File.WriteAllText(IPC_RESP_FILE, resp_json, System.Text.Encoding.UTF8)
        alt_resp = os.path.join(System.IO.Path.GetTempPath(), "codesys_ipc_res.json")
        File.WriteAllText(alt_resp, resp_json, System.Text.Encoding.UTF8)
    except Exception as ex:
        print("IPC File Error: %s" % ex)

# ------------------------------------------------------------------------------
# Главный UI Timer Tick
# ------------------------------------------------------------------------------
def on_timer_tick(sender, args):
    process_tcp()
    process_ipc_file()

bridge_timer = Timer()
bridge_timer.Interval = TIMER_INTERVAL_MS
bridge_timer.Tick += on_timer_tick
bridge_timer.Start()

globals()["CODESYS_BRIDGE_TIMER"] = bridge_timer
globals()["CODESYS_TCP_LISTENER"] = active_listener

print("==================================================")
print("CODESYS Net Bridge & IPC Server is RUNNING!")
if active_port:
    print("- Network Port: %d (http://<this_pc_ip>:%d)" % (active_port, active_port))
print("- Local IPC File: %s" % IPC_REQ_FILE)
print("- Non-blocking: IDE remains 100%% interactive")
print("==================================================")
