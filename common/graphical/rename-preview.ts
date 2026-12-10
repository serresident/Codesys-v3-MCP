import { registerRenameAction } from "./refactor.js";

const readOperations = {
    "tree": "tree",
    "lang.xref": "cross_references",
    "objects.read": "objects_read",
    "tasks.list": "tasks",
    "devices.remap": "preview_io_remap",
};

export async function previewRename(input: any) {
    const token = process.env.ABAK_TOOLKIT_TOKEN;
    if (!token) throw new Error("Set ABAK_TOOLKIT_TOKEN on the MCP host.");
    const url = new URL("http://127.0.0.1/api");
    url.hostname = input.host;
    url.port = String(input.port);
    if (url.hostname !== input.host || !url.port) throw new Error("Invalid configured bridge address.");
    const bridge = {
        async call(name: keyof typeof readOperations, args: unknown, options?: { timeoutMs?: number }) {
            const operation = readOperations[name];
            if (!operation) throw new Error("Preview cannot execute " + name);
            const response = await fetch(url, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                redirect: "error",
                body: JSON.stringify({ action: "toolkit", operation, args, token }),
                signal: AbortSignal.timeout(options?.timeoutMs ?? 30000),
            });
            const payload = await response.json();
            if (payload.status !== "ok") throw new Error(payload.message);
            return payload.result;
        },
    };
    let preview: (() => Promise<unknown>) | undefined;
    registerRenameAction(
        (_name, config, handler) => {
            const args = config.inputSchema.parse({ ...input.arguments, dry_run: true });
            preview = () => handler(args);
        },
        { bridge } as any,
        (run) => run() as any,
    );
    if (!preview) throw new Error("Rename preview is unavailable.");
    return preview();
}
