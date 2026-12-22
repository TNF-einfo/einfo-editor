// Spawn the submit pipeline (= `submit_docx.py`): on Mac a PyInstaller-built binary, on Windows the official Python plus the sources.
// Node **does not reimplement the pipeline**: one implementation, same input and same output.
// The submit program is not in the bundle: update.mjs downloads it from einfo-dist, verifies the signature and keeps it in a local cache; this file only handles how to run it.
// In development, set EINFO_SUBMIT_BIN=<local path> to name the file to run directly (this bypasses signature checks entirely, and index.js notes it in every reply);
// pointing it at the source submit_docx.py runs it with python, so the Node layer can be checked without building after a Python change.
import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { SCOPES } from "./gdoc_auth.mjs";

// The child process's environment is built from an allowlist: the binary gets only what submitting needs. The old doc-reading key variables (GDOC_KEY_JSON, GDOC_KEY_FILE) are never passed,
// and the doc-reading access token and authorized account email (gdoc_auth.mjs) are added only for the tool that needs them.
// System variables are passed through: without them Python or the browser cannot start, or the network (proxy, certificates) is unreachable.
const PASS = new Set([
  "CMS_GRAPHQL_URL", "EINFO_ALLOW_PROD", "EINFO_CHROME", "EINFO_CHROME_PROFILE", "EINFO_NO_AUTOCLOSE",
  "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
  "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
  "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432",
  "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "USERNAME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
  "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
]);
export function childEnv(extra = {}, env = process.env) {
  const out = {};
  // Windows variable names are case-insensitive. Empty strings are passed through. There is no CMS password login, so CMS_EMAIL and CMS_PASSWORD are never passed
  for (const [k, v] of Object.entries(env)) if (v !== undefined && PASS.has(k.toUpperCase())) out[k] = v;
  return { ...out, ...extra };
}

// The binary runs one at a time: browser login reads the same dedicated profile each time, and two reading at once collide and falsely report that the login browser is still open
// (Claude often calls several get_post in parallel). A version switch (update.mjs's download, verification and switch) joins this queue too, so it only happens between two calls.
// shortcut: everything is queued, so draft viewing waits for the minute or two of an upload; upgrade to per-profile queues if that wait becomes a problem.
let queue = Promise.resolve();
export function serial(fn) {
  const run = queue.then(fn);
  queue = run.catch(() => {});   // a failure in the previous one does not block the next
  return run;
}

// Run the binary once, returning { code, out, err }. A .py runs with python and a .mjs with this node (for development and self-tests;
// file names in the cache are computed per platform and are never these two). shortcut: tool calls have no timeout (uploading many images can take a minute or two, and the binary has its own httpx timeout);
// upgrade if a hung binary ever blocks the queue. Only the --selfcheck and --list-tools run during an update get a timeout.
// The environment a host gives an MCP server can be very sparse (some ChatGPT desktop installs failed the self-check). When Windows lacks TEMP, TMP or USERPROFILE,
// the PyInstaller-built submit program cannot even unpack itself and fails with "Could not create temporary directory" when only PATH and SYSTEMROOT are left.
// Whatever is missing is filled in (derived from the user's home directory), existing values are left alone, and other platforms are unchanged.
// APPDATA is needed too: when the default browser is Firefox, the submit program uses it to find Firefox's profile for the login (browser_session.firefox_base)
export function withSystemDirs(env, platform = process.platform, home = os.homedir()) {
  if (platform !== "win32") return env;
  const get = (k) => Object.entries(env).find(([x]) => x.toUpperCase() === k)?.[1];
  const prof = get("USERPROFILE") || home;
  const local = get("LOCALAPPDATA") || path.win32.join(prof, "AppData", "Local");
  const roaming = get("APPDATA") || path.win32.join(prof, "AppData", "Roaming");
  const tmp = get("TEMP") || get("TMP") || path.win32.join(local, "Temp");
  const out = { ...env };
  for (const [k, v] of [["USERPROFILE", prof], ["LOCALAPPDATA", local], ["APPDATA", roaming], ["TEMP", tmp], ["TMP", tmp]]) {
    if (!get(k)) out[k] = v;
  }
  return out;
}

const NO_PYTHON = "上稿程式少了同一個資料夾裡的 python.exe，多半是被防毒軟體隔離了。請重開 App 再試；一直這樣請找負責的同事。";

// How to run bin: returns { cmd, pre, cwd }.
// - The Windows build in the cache: if the official Python's python.exe sits beside the .py, run with it. -B avoids writing __pycache__, and -X utf8 keeps Chinese in stderr from garbling
//   (the embeddable build's ._pth disables the PYTHON* environment variables, so only flags work). PATH's python is used only in development (dev: EINFO_SUBMIT_BIN
//   pointing at the source); a cached build without its python.exe is refused instead of being handed to whatever python is first on PATH.
//   update.mjs also checks a cached build for python.exe at load time and at version switch.
// - A packaged program (given as a path): use the absolute path and set the working directory to its own folder (in the cache, writable), since the host's working directory may be a read-only install directory.
// - Running the source in development (python, node) and bare command names keep the working directory.
export function command(bin, platform = process.platform, dev = Boolean(process.env.EINFO_SUBMIT_BIN)) {
  if (bin.endsWith(".py")) {
    const py = path.join(path.dirname(bin), "python.exe");
    if (platform === "win32" && fs.existsSync(py)) {
      const file = path.resolve(bin);
      return { cmd: path.resolve(py), pre: ["-B", "-X", "utf8", file], cwd: path.dirname(file) };
    }
    if (!dev) throw Object.assign(new Error(NO_PYTHON), { code: "ENOENT" });
    return { cmd: "python", pre: [bin] };
  }
  if (bin.endsWith(".mjs")) return { cmd: process.execPath, pre: [bin] };
  if (/[\\/]/.test(bin)) { const exe = path.resolve(bin); return { cmd: exe, pre: [], cwd: path.dirname(exe) }; }
  return { cmd: bin, pre: [] };
}

export function spawnRaw(bin, args, env, timeoutMs = 0) {
  return new Promise((resolve, reject) => {
    const { cmd, pre, cwd } = command(bin);              // inside the executor, so a refusal rejects like a failed spawn
    const ch = spawn(cmd, [...pre, ...args], { env: withSystemDirs(env), ...(cwd ? { cwd } : {}),
      ...(timeoutMs ? { timeout: timeoutMs } : {}) });
    let so = "", se = "";
    ch.stdout.on("data", (d) => (so += d));
    ch.stderr.on("data", (d) => (se += d));
    ch.on("error", (e) => reject(Object.assign(new Error(`上稿程式無法執行：${e.message}`), { code: e.code })));
    ch.on("close", (code) => resolve({ code, out: so, err: se }));
  });
}

// The report is always the last line of JSON; clean errors from the pipeline itself (production guard, not logged in, bad arguments) are {"error": "..."}
export async function runJson(bin, args, env) {
  const { code, out, err } = await spawnRaw(bin, args, env);
  let parsed;
  try { parsed = JSON.parse(out.trim().split("\n").pop() ?? ""); }
  catch { throw new Error(`上稿程式結束（code=${code}）但沒有回報告：\n${(err || out).trim().slice(-800)}`); }
  if (parsed?.error) throw new Error(parsed.error);
  return parsed;                                       // get_post returns null when the post does not exist
}

// --list-tools: { version, tools: [{ name, description, inputSchema, needs_gdoc_token, google_scopes? }] }; if the shape is wrong, this binary is treated as unusable.
// google_scopes (spec 013) may only name the five read-only scopes the sign-in asks for, so a binary cannot get a token for anything else
export async function listTools(bin, env = childEnv(), timeoutMs = 0) {
  const { code, out } = await spawnRaw(bin, ["--list-tools"], env, timeoutMs);
  let got;
  try { got = JSON.parse(out.trim().split("\n").pop() ?? ""); } catch { got = null; }
  const ok = code === 0 && /^\d+\.\d+\.\d+$/.test(got?.version ?? "") && Array.isArray(got.tools) && got.tools.every((t) =>
    /^[a-z][a-z0-9_]{0,63}$/.test(t?.name ?? "") && typeof t.description === "string"
    && t.inputSchema?.type === "object" && typeof t.needs_gdoc_token === "boolean"
    && (t.google_scopes === undefined || (Array.isArray(t.google_scopes) && t.google_scopes.every((s) => SCOPES.includes(s)))));
  if (!ok) throw new Error("上稿程式給的工具清單看不懂（版本太舊，或檔案壞了）。");
  return got;
}

// tools/call: binary --tool <name> <arguments JSON>; the binary validates arguments against its own JSON Schema
export function runTool(bin, name, args, extraEnv = {}, env = process.env) {
  return serial(() => runJson(bin, ["--tool", name, JSON.stringify(args ?? {})], childEnv(extraEnv, env)));
}
