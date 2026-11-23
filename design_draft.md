# Technical Design: Abak.IDE Bridge & CODESYS Toolkit Hybrid (Live Panel & Advanced Engine Integration)

## 1. Context & Problem Statement

### 1.1 Context
`abak-ide-bridge` provides automated remote control of Abak.IDE / CODESYS V3.5 projects across industrial network topologies (engineering station at `192.168.1.100`, developer/AI host at `192.168.1.50`, physical PLC at `192.168.1.200` / `10.10.10.234`). Its communication core relies on a non-blocking IronPython 2.7 TCP socket listener (port 11888) triggered by a Windows Forms Timer (100 ms).

`johannesPettersson80/codesys-mcp-toolkit` (v2.12.3) introduced a rich MCP Apps Live Panel (`ui://codesys/sim-panel.html`), reflection-based inspection of compiled libraries (`LanguageModelMgr`), full cross-referencing and symbol renaming (`CrossReferenceService`), PLCopenXML generation for graphical IEC languages (LD, FBD, SFC), determinism via single-cycle simulation tests (`codesys_sim_test`), and online breakpoint debugging (`BreakpointManager`). However, it strictly forbids live PLC connections and requires local file-based IPC on the same machine running `CODESYS.exe`.

### 1.2 Problem Statement
Developers and AI agents using `abak-ide-bridge` currently lack visual feedback (live diff, project tree, compilation errors, and interactive review in chat) and cannot inspect closed compiled libraries (`.compiled-library`) commonly used by Abak PLC. Furthermore, testing logic requires manual online variable polling without cycle-accurate step testing or graphical language generation.

Attempting to replace `abak-ide-bridge` entirely with Pettersson's toolkit fails because it cannot operate over the network on remote engineering stations and rejects connections to physical controllers.

### 1.3 Goals
1. Preserve full remote TCP network capability and real hardware PLC connectivity (Abak PLC / Wiren Board).
2. Integrate an interactive Live Panel (MCP App UI) displaying live project tree, code changes (diff), compiler diagnostics, and review controls.
3. Port .NET reflection engines into `codesys_bridge_server.py`:
   - `LanguageModelMgr` for compiled library signature extraction.
   - `CrossReferenceService` for variable/POU usage inspection and renaming.
   - `BreakpointManager` for simulation debugging.
4. Add deterministic cycle-based simulation test harness (`sim_test`).
5. Provide bidirectional translation between JSON AST and PLCopenXML for LD, FBD, and SFC.

---
*(Next: Section 2 - Architecture & Component Boundaries)*


## 2. Solution Architecture & Component Boundaries

### 2.1 Architectural Overview
The chosen architecture is a **Native Python MCP App**. All MCP server functionality remains within the Python ecosystem (`abak_mcp_server.py`), avoiding Node.js runtime dependencies on the client host while gaining full MCP App UI capabilities and internal CODESYS engine features.

```mermaid
flowchart TD
    subgraph HostDeveloper["Host Developer / AI Workstation"]
        Agent["AI Agent / Antigravity / Claude"]
        MCPServer["Python MCP Server (abak_mcp_server.py)"]
        LivePanel["Live Panel UI (ui://abak/sim-panel.html / Web fallback)"]
        DiffCache["Project Snapshot & AST Diff Cache"]

        Agent <-->|MCP Tools & Resources| MCPServer
        MCPServer <-->|MCP UI App Resource| LivePanel
        LivePanel <-->|State Polling & Review RPC| MCPServer
        MCPServer <--> DiffCache
    end

    subgraph Network["Industrial TCP Bridge (Port 11888)"]
        TCPTransport["JSON-over-TCP Request/Response Protocol"]
    end

    subgraph EngineeringStation["Engineering Station (Abak.IDE / CODESYS V3.5)"]
        BridgeServer["IronPython 2.7 Listener (codesys_bridge_server.py)"]
        WinTimer["WinForms Timer (100 ms Tick)"]
        
        subgraph CLRReflection["Enhanced .NET CLR Engine Extensions"]
            LangMgr["LanguageModelMgr (Compiled Lib Signatures)"]
            XRef["CrossReferenceService (Usages & Rename)"]
            BPM["BreakpointManager (Debug & Trace)"]
            XMLCodec["PLCopenXML Parser / Generator (LD/FBD/SFC)"]
        end

        subgraph ScriptEngineCore["ScriptEngine Standard API"]
            SEProjects["projects / system"]
            SEDevices["device_repository / io_mapping"]
            SEOnline["online / simulation"]
        end

        BridgeServer <--> WinTimer
        BridgeServer <--> CLRReflection
        BridgeServer <--> ScriptEngineCore
    end

    subgraph TargetHardware["Industrial Automation Targets"]
        PhysPLC["Physical PLC (Abak K3/K4 / Wiren Board)"]
        SimRuntime["Integrated CODESYS Simulation Runtime"]
    end

    MCPServer <-->|TCP JSON Messages| TCPTransport
    TCPTransport <-->|TCP Socket| BridgeServer
    SEOnline <-->|Gateway Protocol 1217 / 11740| PhysPLC
    SEOnline <-->|In-Memory Bus| SimRuntime
```

### 2.2 Component Boundaries

1. **Client / AI Tier (`abak_mcp_server.py`)**:
   - Implements MCP Tools and standard MCP Apps extension (`ui://abak/sim-panel.html`).
   - Serves the single-page HTML/JS Live Panel to MCP clients supporting MCP Apps, and opens an optional local browser viewer for environments without native webview cards.
   - Manages local diffing and snapshot checkpoints (`session-start`, incremental change tracking, AST comparisons) without blocking CODESYS with redundant tree reads.
   - Translates high-level declarative JSON schemas for graphical languages (LD rungs, FBD networks, SFC charts) into standard PLCopenXML.

2. **Network Transport Tier (`common/transport.py`)**:
   - Long-lived or ephemeral TCP socket connections with timeouts up to 60s.
   - Safe asynchronous long-call mitigation: returns immediate `still_running` response when a compilation or simulation step exceeds 45s, allowing client polling via `action: result`.

3. **Runtime Engine Tier (`server/codesys_bridge_server.py`)**:
   - Runs in CODESYS ScriptEngine (IronPython 2.7 / .NET 4.x CLR).
   - Incorporates modular sub-handlers:
     - `ext_lang.py`: Interfaces with `_3S.CoDeSys.VisualEditor.APEnvironment.LanguageModelMgr` for library signatures and `CrossReferenceService`.
     - `ext_debug.py`: Interfaces with `_3S.CoDeSys.MemoryTools.APEnvironment.BreakpointManager`.
     - `ext_sim.py`: Manages deterministic cycle execution (`single_cycle`), force lists, and verification harnesses.
     - `ext_devices.py`: Parameter retrieval, search in `device_repository`, and channel truncating for large device trees.
   - Automatically activates temporary `link_always` during compilation to enforce syntax and type validation on unreferenced POU blocks.

4. **Target Execution Boundary**:
   - Strict differentiation between **Simulation Mode** (`online.simulation = True`) and **Physical Controller Mode** (`online.simulation = False`).
   - Destructive debugging and single-cycle stepping commands are restricted to Simulation Mode to prevent accidental stalling of production controllers.

---
*(Next: Section 3 - Component Deep-Dive & Data Model)*


## 3. Component Deep-Dive & Data Model

### 3.1 Graphical Languages Data Model (Declarative JSON AST)

The MCP tier interfaces with LLMs using declarative JSON schemas. The Python conversion layer compiles these schemas into compliant PLCopenXML (schema version 2.01 with 3S/CODESYS vendor extensions) and parses exported XML back into JSON AST.

#### 3.1.1 Ladder Diagram (LD) Schema
```json
{
  "kind": "ladder",
  "name": "PRG_PumpControl",
  "declaration": "PROGRAM PRG_PumpControl\nVAR\n  xStart : BOOL;\n  xStop : BOOL;\n  xRun : BOOL;\nEND_VAR",
  "rungs": [
    {
      "comment": "Rung 1: Start/Stop latch with safety stop",
      "when": {
        "and": [
          { "or": ["xStart", "xRun"] },
          "NOT xStop"
        ]
      },
      "then": [
        { "coil": "xRun", "kind": "coil" }
      ]
    }
  ]
}
```

#### 3.1.2 Sequential Function Chart (SFC) Schema
```json
{
  "kind": "sfc",
  "name": "PRG_Sequence",
  "declaration": "PROGRAM PRG_Sequence\nVAR\n  nStep : INT;\n  xNext : BOOL;\nEND_VAR",
  "steps": [
    {
      "name": "Init",
      "initial": true,
      "entry": "nStep := 0;",
      "actions": [{ "name": "Act_Reset", "qualifier": "N", "st": "xReady := FALSE;" }]
    },
    {
      "name": "Fill",
      "entry": "nStep := 1; xValveOpen := TRUE;",
      "exit": "xValveOpen := FALSE;"
    }
  ],
  "transitions": [
    { "from": "Init", "to": "Fill", "condition": "xStartCmd AND NOT xAlarm" },
    { "from": "Fill", "to": "Init", "condition": "xLevelHigh" }
  ]
}
```

### 3.2 Live Panel State & Review Protocol

The Live Panel communicates with `abak_mcp_server.py` via HTTP/WebSocket or MCP App Resource queries (`ui://abak/sim-panel.html`).

#### 3.2.1 Panel State Payload Structure
```json
{
  "project": {
    "name": "Abak_Station1.project",
    "path": "C:\\PLC\\Projects\\Abak_Station1.project",
    "target": "Abak K3-01",
    "compiler_version": "3.5.17.30"
  },
  "tree": [
    { "path": "Application/PLC_PRG", "kind": "program", "status": "modified", "has_errors": false },
    { "path": "Application/GVL_IO", "kind": "gvl", "status": "clean", "has_errors": false },
    { "path": "Application/FB_Pump", "kind": "function_block", "status": "added", "has_errors": true }
  ],
  "active_object": {
    "path": "Application/FB_Pump",
    "diff": "--- a/Application/FB_Pump\n+++ b/Application/FB_Pump\n@@ -10,1 +10,2 @@\n+  xFault : BOOL;\n",
    "errors": [
      { "line": 10, "text": "Identifier 'xFault' already defined", "severity": "error" }
    ]
  },
  "review": {
    "unreviewed_count": 2,
    "changes": [
      { "path": "Application/FB_Pump", "added_lines": 14, "removed_lines": 2 },
      { "path": "Application/PLC_PRG", "added_lines": 3, "removed_lines": 0 }
    ]
  },
  "simulation": {
    "running": true,
    "mode": "simulation",
    "forced_vars": ["GVL_IO.raw_AI_01"]
  }
}
```

### 3.3 Enhanced .NET Reflection Modules (`server/extensions/`)

To preserve clean separation from the stable `codesys_bridge_server.py`, the reflection logic is isolated into pluggable extensions:

1. **`ext_lang.py` (Compiler & Cross-Reference Services)**:
   - Locates assemblies via `System.AppDomain.CurrentDomain.GetAssemblies()`.
   - Accesses `_3S.CoDeSys.VisualEditor.APEnvironment.LanguageModelMgr`:
     `FindSignaturesByName(appName, projHandle, typeName)` extracts method arguments, return types, and comments directly from compiled libraries without requiring source files.
   - Accesses `CrossReferenceService`:
     Collects references across project scopes (`Read`, `Write`, `Call`) and executes atomic renames of identifiers across declarations and call sites.

2. **`ext_debug.py` (Simulation Debugging & Breakpoints)**:
   - Obtains `_3S.CoDeSys.MemoryTools.APEnvironment.BreakpointManager`.
   - `CreateBreakpoint(appGuid, projHandle, objGuid, linePos, instance, condition)`: manages source-level breakpoints.
   - `CreateDataBreakpoint(appGuid, projHandle, expression, size, tasks, condition)`: halts simulation upon conditional variable mutation.
   - Single-stepping operations: invokes `StepOver()`, `StepInto()`, `StepOut()`, and reads the active call stack.

3. **`ext_sim.py` (Deterministic Verification Harness)**:
   - Exposes `single_cycle(n_cycles)` calling `online.single_cycle()` in a controlled loop.
   - `sim_test(plan)`: iterates over sequence steps:
     1. Apply variable assignments / forces (`online.write`, `online.force`).
     2. Advance simulation by $N$ task cycles or $T$ milliseconds.
     3. Sample actual values and compare against expected thresholds (supporting absolute/relative numerical tolerances).
     4. Format structured assertion matrix for AI feedback.

---
*(Next: Section 4 - Implementation Phasing & Migration)*


## 4. Implementation Phasing & Migration

### 4.1 Deployment Architecture: Unified Monolithic Server

Following the design decision for robust execution in CODESYS ScriptEngine, all server-side capabilities (reflection, breakpoint management, simulation stepping, device parameter handling, and library signature inspection) will be consolidated directly into `server/codesys_bridge_server.py`.

**Rationale for Monolithic Script**:
- IronPython 2.7 running inside CODESYS executes in an isolated CLR AppDomain where multi-file module imports often encounter path resolution discrepancies between interactive ScriptEngine execution and headless batch startup.
- Single-file distribution ensures that `server/deploy_server.bat` and `server/start_with_project.bat` reliably deploy the complete bridge without missing submodule dependencies.

### 4.2 Phased Rollout Plan

```mermaid
flowchart LR
    P1["Phase 1: Server Engine Monolithic Rewrite"] --> P2["Phase 2: Python Graphical XML Engine"]
    P2 --> P3["Phase 3: Live Panel & MCP UI"]
    P3 --> P4["Phase 4: Hardware & Sim Verification"]
```

#### Phase 1: Server Engine Monolithic Rewrite (`codesys_bridge_server.py`)
1. **Reflection Subsystem Integration**:
   - Embed assembly scanner (`System.AppDomain.CurrentDomain.GetAssemblies()`).
   - Implement `action_library_signatures` via `_3S.CoDeSys.VisualEditor.APEnvironment.LanguageModelMgr`.
   - Implement `action_cross_references` and `action_rename_symbol` via `CrossReferenceService`.
2. **Simulation & Breakpoint Subsystem**:
   - Embed `BreakpointManager` hooks (`action_debug_set`, `action_debug_step`, `action_debug_status`).
   - Implement `action_sim_cycle` and `action_sim_test` with assertion evaluation.
3. **Compiler Guard (`link_always`)**:
   - Update `action_compile`: dynamically tag unreferenced POU/GVL/DUT objects with `link_always = True` prior to `app.build()`, extract detailed compiler messages, and restore original attributes.
4. **Device Channel Optimization**:
   - Add channel truncation for large industrial fieldbuses (EtherNet/IP, Profinet) to prevent buffer overflows on multi-thousand channel adapters.

#### Phase 2: Declarative Graphical Language Engine (`common/graphical.py`)
1. **JSON-to-PLCopenXML Compiler**:
   - Construct XML builder for Ladder diagrams (contacts, parallel branches, regular/set/reset coils).
   - Construct XML builder for SFC sequences (steps, initial flags, entry/exit actions, transitions, and jump targets).
2. **PLCopenXML-to-JSON Decompiler**:
   - Parse exported XML bodies back into clean declarative JSON for AI consumption and review.
3. **MCP Tool Integration**:
   - Add `abak_create_graphical` and `abak_read_graphical` to `abak_mcp_server.py`.

#### Phase 3: Live Panel & MCP App Integration (`mcp_server/panel/`)
1. **Single-File Live Panel Asset**:
   - Package `sim-panel.html` (bundled standalone HTML/CSS/JS with zero external CDN dependencies).
2. **MCP App Protocol Integration**:
   - Register `ui://abak/sim-panel.html` resource in `abak_mcp_server.py`.
   - Implement state polling endpoint and action handlers (`review_accept`, `review_revert`, `toggle_pause`).
3. **Local HTTP Webview Fallback**:
   - Provide lightweight localhost web server thread for clients that do not yet support the MCP Apps webview extension.

#### Phase 4: Verification & Safety Matrix
- End-to-end testing against CODESYS V3.5 simulation and physical Abak K3/Wiren Board controller.

---
*(Next: Section 5 - Verification & Safety Matrix)*


## 5. Verification & Safety Matrix

### 5.1 Industrial Safety Gatekeeper
Because `abak-ide-bridge` operates on both local simulation and physical industrial controllers (Abak K3, Wiren Board), strict runtime safety boundaries must prevent simulation or debugging primitives from stalling physical processes.

| Action Category | Target: Simulation (`online.simulation == True`) | Target: Physical PLC (`online.simulation == False`) |
|---|---|---|
| **Compilation (`compile`)** | Allowed (offline or simulation build) | Allowed (offline build) |
| **Object Read/Write/AST** | Allowed | Allowed (generates offline changes) |
| **Online Login / Download** | Allowed (`Try`, `Force`) | Allowed with explicit confirmation policy |
| **Read Online Variables** | Allowed | Allowed (passive monitoring) |
| **Write / Force Variables** | Allowed | Allowed (restricted by user role) |
| **Cycle Stepping (`sim_cycle`)** | **Allowed** | **STRICTLY FORBIDDEN** (Server rejects with `ERR_HARDWARE_TARGET`) |
| **Test Harness (`sim_test`)** | **Allowed** | **STRICTLY FORBIDDEN** (Refused to prevent scan disruption) |
| **Breakpoints (`debug_set`)** | **Allowed** | **STRICTLY FORBIDDEN** (Halting hardware crashes fieldbus) |
| **Data Breakpoints** | **Allowed** | **STRICTLY FORBIDDEN** (Causes critical watchdog trips) |

### 5.2 Verification Plan

1. **Unit & Protocol Verification**:
   - Verify Python PLCopenXML generator and parser for Ladder and SFC against standard CODESYS V3.5 schemas.
   - Verify JSON-RPC / TCP protocol round-trip for new actions (`action_library_signatures`, `action_cross_references`, `action_debug_*`, `action_sim_*`).
2. **IronPython ScriptEngine Integration**:
   - Load rewritten `codesys_bridge_server.py` in CODESYS V3.5 / Abak.IDE.
   - Verify CLR assembly resolution (`APEnvironment.LanguageModelMgr`, `BreakpointManager`).
   - Confirm non-blocking operation of Windows Forms Timer (100 ms) and socket listener.
3. **Live Panel Verification**:
   - Launch `abak_mcp_server.py` and mount `ui://abak/sim-panel.html`.
   - Verify project tree rendering, live diff display, compiler error badges, and Accept/Revert workflows.
4. **Hardware Safety Verification**:
   - Connect to real Wiren Board (`10.10.10.234`) / Abak PLC: confirm that calling `sim_cycle` or `debug_set` immediately returns a safety error and does not disturb the controller.
