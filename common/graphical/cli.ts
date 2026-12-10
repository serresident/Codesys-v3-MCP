import { readFileSync } from "node:fs";
import { previewRename } from "./rename-preview.js";
import { ladderSchema, fbdSchema, sfcSchema, ladderXml, fbdXml, sfcXml, sfcProblems } from "./graphical.js";
import { describeGraphical } from "./graphical-read.js";
import { cfcChartSchema, cfcChartXml, planCfc } from "./cfc.js";

function generate(input: any) {
    const { name, declaration, kind, spec } = input;
    if (typeof name !== "string" || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name))
        throw new Error("Supply a valid IEC POU name.");
    const head = /^\s*(?:(?:\{[^}]*\}|\(\*[\s\S]*?\*\)|\/\/[^\n]*)\s*)*(PROGRAM|FUNCTION_BLOCK)\s+([A-Za-z_][A-Za-z0-9_]*)\b/i.exec(declaration);
    if (!head || head[2].toLowerCase() !== name.toLowerCase())
        throw new Error("Declaration must name the same program or function block.");
    const pouType = head[1].toUpperCase() === "PROGRAM" ? "program" : "functionBlock";
    switch (kind) {
        case "ld": return ladderXml(name, pouType, ladderSchema.parse(spec));
        case "fbd": return fbdXml(name, pouType, fbdSchema.parse(spec));
        case "cfc": return cfcChartXml(name, pouType, planCfc(cfcChartSchema.parse(spec)));
        case "sfc": {
            const validated = sfcSchema.parse(spec);
            const problems = sfcProblems(validated);
            if (problems.length) throw new Error(problems.join("\n"));
            return sfcXml(name, pouType, validated);
        }
        default: throw new Error("Specify ld, fbd, cfc or sfc.");
    }
}

try {
    const input = JSON.parse(readFileSync(0, "utf8"));
    const result = input.operation === "rename_preview"
        ? await previewRename(input)
        : input.operation === "decode"
        ? describeGraphical(input.xml)
        : generate(input);
    if (result === undefined) throw new Error("The XML contains no supported graphical body.");
    process.stdout.write(JSON.stringify({ status: "ok", result }));
} catch (error) {
    process.stdout.write(JSON.stringify({ status: "error", message: String(error) }));
    process.exitCode = 1;
}
