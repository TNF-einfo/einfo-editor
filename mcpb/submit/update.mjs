// Auto-update for the submit binary. Flow:
//   fetch the latest latest.json and signature from einfo-dist -> verify the signature with the one ed25519 public key
//   hard-coded in the shell -> validate fields (if any check fails, drop the whole document) ->
//   store it (so disabled and min_shell apply even after an offline restart) -> if the version is newer than the current one,
//   download this platform's file -> check the size and recompute SHA-256 from disk ->
//   on Mac, remove the quarantine attribute -> rename into the cache -> run --selfcheck and --list-tools once ->
//   only if all pass, point "current" at the new version.
// On Windows the download is a zip (official embeddable Python + packages + sources): after verification, the system's tar.exe
//   unpacks it to <version>/py/, and the python.exe inside runs submit_docx.py (Smart App Control blocks unsigned
//   PyInstaller exes, while the official Python is signed).
// Only Node built-in modules, no packages. The download host is hard-coded, and no latest.json field is used as a URL or path.
// Cache: Windows %LOCALAPPDATA%\einfo-cms-mcp\bin\, macOS ~/Library/Application Support/einfo-cms-mcp/bin/
//   latest.json, latest.json.sig   the last accepted copy (disabled, min_shell, published_at only move forward)
//   current                        current version number
//   <version>/<binary or zip>, <version>/latest.json, <version>/latest.json.sig   each version with the copy that brought it; signature and SHA-256 are re-verified at startup
//   <version>/py/                  where the Windows zip is unpacked; startup only checks python.exe and the entry point exist, and re-unpacks from the verified zip if not
import { createHash, createPublicKey, generateKeyPairSync, randomBytes, sign, verify } from "node:crypto";
import { execFile } from "node:child_process";
import fs from "node:fs";
import fsp from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { Readable, Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import { childEnv, command, listTools, serial, spawnRaw } from "./run_submit.mjs";

export const DIST = "https://github.com/TNF-einfo/einfo-dist";
// The shell trusts only this one public key (no emergency key): the x value of the production key made by
// `python freeze/release.py keygen`. The private key is a password-protected PEM kept only on the maintainer's machine.
// Changing the key means shipping a new shell and reinstalling.
// The key cannot be swapped via environment variable or file; the self-test generates a test key on the spot and passes it to createUpdater.
export const RELEASE_PUBKEY_X = "8pV5PnIA7QDQBB0BJam7d4nEnt91RYF3qieH5YJwwj8";
// The binary version when this shell was packaged: even a fresh install or a shell with a cleared cache rejects a replayed older signed version.
// Windows has a zip only from this version on.
export const MIN_BINARY_VERSION = "0.15.0";
export const CHECK_EVERY_MS = 6 * 3600_000;
const RETRY_EVERY_MS = 10 * 60_000;                        // after a check that got no verified document (offline, or verification failed)

export const MSG = {
  firstUse: "第一次使用要連網下載上稿程式，請確認網路後再試；一直這樣請找負責的同事。",
  noKey: "這個安裝檔還沒放驗簽用的公鑰，不能下載上稿程式。請找負責的同事。",
  vanished: "上稿程式下載後不見了，多半是被防毒軟體隔離。請找負責的同事。",
  badBinary: "新下載的上稿程式在這台電腦上跑不起來（自我檢查沒過）。一直這樣請找負責的同事。",
  sacBlocked: "Windows 的「智慧型應用程式控制」擋下了上稿程式。請找負責的同事。",
  noTar: "這台 Windows 找不到內建的解壓縮程式（tar.exe，Windows 10 1803 起才有），解不開上稿程式。請找負責的同事。",
  reinstall: "環資編輯助手的安裝檔太舊，新版的上稿程式要配新的安裝檔：請到環資共用雲端硬碟下載最新的安裝檔重裝（別人寄來的不要裝）。",
  shellUpdate: "環資編輯助手有新的安裝檔，有空時請到環資共用雲端硬碟下載重裝。",
  // %p and %c: the folder or file that could not be written and the system's error code (the cause differs by machine: antivirus,
  // another shell holding the file, a sandbox such as Codex's), so the person can pass the exact place on
  cantWrite: "上稿程式寫不進這台電腦的資料夾：%p（錯誤碼 %c）。常見原因是防毒軟體正在掃描、另一個開著環資編輯助手的 App 鎖住了檔案，"
    + "或宿主的沙箱不讓寫入。關掉其他用到環資編輯助手的 App 再試；一直這樣，請把這段訊息原樣給負責的同事。",
};
const WRITE_CODES = ["EPERM", "EACCES", "EBUSY", "ENOSPC", "EROFS"];
const userError = (message) => Object.assign(new Error(message), { user: true });   // only these are relayed to the user as is
const VER = /^\d+\.\d+\.\d+$/;
const STAMP = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;
const SIG = /^[A-Za-z0-9+/]{86}==$/;                       // base64 of a 64-byte ed25519 signature
const MAX_BINARY = 300 * 1024 * 1024;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// The Windows key is windows-x64-py (zip). Old shells look at windows-x64 (exe), so a placeholder entry is left at release time so they still receive min_shell.
export function platformKey(p = process.platform, a = process.arch) {
  if (p === "win32") return "windows-x64-py";             // Windows on ARM also runs the x64 build (built-in emulation)
  if (p === "darwin") return a === "arm64" ? "macos-arm64" : "macos-x64";
  return null;
}
export const assetName = (key) => key && `einfo-submit-${key}${key.endsWith("-py") ? ".zip" : key.startsWith("windows") ? ".exe" : ""}`;

// Unpack the zip with the system's built-in tar (System32\tar.exe on Windows 10 1803+, Microsoft-signed; /usr/bin/tar on Mac), by full path.
// The zip is unpacked only after its signature and SHA-256 were checked; bsdtar also rejects absolute paths and ".." by default.
export function extractZip(zip, dest, platform = process.platform) {
  const tar = platform === "win32" ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "tar.exe") : "/usr/bin/tar";
  return new Promise((res, rej) => execFile(tar, ["-xf", zip, "-C", dest], { windowsHide: true, timeout: 120_000 },
    (e) => (!e ? res() : rej(e.code === "ENOENT" ? userError(MSG.noTar) : new Error(`解開上稿程式失敗：${e.message}`)))));
}

// Only count it as blocked by Smart App Control when it is on (registry value is 1); checked only when the self-check fails
export function sacOn(platform = process.platform) {
  if (platform !== "win32") return Promise.resolve(false);
  const reg = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "reg.exe");
  return new Promise((res) => execFile(reg, ["query", "HKLM\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy", "/v", "VerifiedAndReputablePolicyState"],
    { windowsHide: true, timeout: 10_000 }, (e, out) => res(!e && /VerifiedAndReputablePolicyState\s+REG_DWORD\s+0x1\b/i.test(String(out)))));
}
// Blocked by application control: spawn's error code is UNKNOWN (the exe itself is blocked), or the program prints a blocked-DLL message (e.g. a new Pillow release that has not built reputation yet)
export const looksBlocked = (s) => /\bUNKNOWN\b|Application Control|應用程式控制/i.test(String(s ?? ""));

export function cacheRoot(env = process.env) {
  return path.join(env.LOCALAPPDATA || path.join(os.homedir(), "Library", "Application Support"), "einfo-cms-mcp", "bin");
}

// EINFO_DIST_BASE (for self-tests and pre-release rehearsals): it changes only the download point, not trust (the public key cannot be swapped), so only local http and https are accepted
export function distBase(env = process.env) {
  const raw = (env.EINFO_DIST_BASE ?? "").trim();
  if (!raw) return { base: DIST, test: false };
  let u = null;
  try { u = new URL(raw); } catch { /* rejected below along with the other checks */ }
  const ok = u && !u.username && !u.password && !u.search && !u.hash
    && (u.protocol === "https:" || (u.protocol === "http:" && ["127.0.0.1", "localhost"].includes(u.hostname)));
  if (!ok) throw new Error("EINFO_DIST_BASE 只收 https:// 開頭，或 http://127.0.0.1、http://localhost 開頭的網址。");
  return { base: u.href.replace(/\/+$/, ""), test: true };
}

// Compare versions segment by segment as numbers (a string comparison would put 0.10.0 below 0.9.0)
export function cmpVersion(a, b) {
  const x = a.split(".").map(Number), y = b.split(".").map(Number);
  for (let i = 0; i < 3; i++) if (x[i] !== y[i]) return x[i] < y[i] ? -1 : 1;
  return 0;
}

export const publicKey = (x = RELEASE_PUBKEY_X) =>
  x ? createPublicKey({ key: { kty: "OKP", crv: "Ed25519", x }, format: "jwk" }) : null;

// Verify the signature (over the downloaded raw bytes) before parsing; if any field check fails, drop the whole document. Returns the verified latest.json
export function parseDoc(bytes, sigText, { pubkey, pkey, asset, minBinary = MIN_BINARY_VERSION, tag, current, last }) {
  if (!pubkey) throw userError(MSG.noKey);
  const sig = String(sigText ?? "").trim();
  if (!SIG.test(sig) || !verify(null, bytes, pubkey, Buffer.from(sig, "base64"))) throw new Error("latest.json 的簽章驗不過");
  let d;
  try { d = JSON.parse(bytes.toString("utf8")); } catch { throw new Error("latest.json 不是 JSON"); }
  const a = d?.assets?.[pkey];
  const checks = [
    [d?.product === "einfo-submit" && d?.schema === 1, "product 或 schema 不對"],
    [[d?.binary_version, d?.min_shell, d?.shell_latest].every((v) => typeof v === "string" && VER.test(v)), "版本號格式不對"],
    [typeof d?.published_at === "string" && STAMP.test(d.published_at), "published_at 格式不對"],
    [d?.disabled === null || (typeof d?.disabled === "string" && d.disabled.length <= 2000), "disabled 欄位格式不對"],
    [d?.cms_site === undefined || d.cms_site === "prod" || d.cms_site === "test", "cms_site 欄位格式不對"],   // optional; absent means test (the shell hard-codes both URLs)
    [a?.name === asset, "這個平台的檔名不對"],
    [Number.isInteger(a?.size) && a.size > 0 && a.size <= MAX_BINARY && /^[0-9a-f]{64}$/.test(a?.sha256 ?? ""), "大小或 SHA-256 欄位不對"],
    [() => cmpVersion(d.binary_version, minBinary) >= 0, "版本比這個殼內建的最低版本舊"],
    [() => !current || cmpVersion(d.binary_version, current) >= 0, "版本比快取裡目前的舊"],
    [() => !last || d.published_at >= last, "published_at 比上次接受的那份舊"],
    [() => !tag || tag === `pipeline-v${d.binary_version}`, "Release 的 tag 跟版本對不上"],
  ];
  for (const [ok, why] of checks) if (!(typeof ok === "function" ? ok() : ok)) throw new Error(`latest.json 不收：${why}`);
  return d;
}

async function sha256File(file) {
  const h = createHash("sha256");
  for await (const c of fs.createReadStream(file)) h.update(c);
  return h.digest("hex");
}
async function fileMatches(file, want) {
  try { return (await fsp.stat(file)).size === want.size && (await sha256File(file)) === want.sha256; }
  catch { return false; }
}
async function renameRetry(src, dst) {
  for (let i = 0; ; i++) {
    try { return await fsp.rename(src, dst); }
    catch (e) {                                          // Defender often holds a new file while scanning it; wait and retry
      if (i >= 5 || !["EPERM", "EACCES", "EBUSY"].includes(e.code)) throw e;
      await sleep(250 * (i + 1));
    }
  }
}
export async function writeAtomic(file, data, mode) {    // write a temp file then rename: another shell process reads either the new or the old file, never a half-written one
  const tmp = `${file}.${process.pid}-${randomBytes(4).toString("hex")}.tmp`;
  try {
    await fsp.writeFile(tmp, data, { flag: "wx", ...(mode ? { mode } : {}) });
    await renameRetry(tmp, file);
  } finally {
    await fsp.rm(tmp, { force: true }).catch(() => {});
  }
}

// Run --selfcheck (no network) and --list-tools on the downloaded file, returning { version, tools }. A missing file is usually antivirus quarantine
export async function probeBinary(bin, ver) {
  if (!fs.existsSync(bin)) throw userError(MSG.vanished);
  // When the self-check fails, attach the program's last few lines so the cause can be found. The self-check uses no network and touches no account, so the output holds no secrets
  const detail = (s) => { const t = String(s || "").trim().split(/\r?\n/).slice(-3).join(" / ").slice(-300);
    return t ? `（技術細節：${t}）` : ""; };
  // When Smart App Control blocks it, the detail alone would read just "UNKNOWN"; if we can tell it was the cause, say so directly
  const why = async (s) => (looksBlocked(s) && await sacOn() ? MSG.sacBlocked : MSG.badBinary);
  let sc;
  try { sc = await spawnRaw(bin, ["--selfcheck"], childEnv(), 180_000); }
  catch (e) {
    throw userError((["ENOENT", "EACCES", "EPERM"].includes(e.code) ? MSG.vanished : await why(e.code)) + detail(e.code || e.message));
  }
  if (sc.code !== 0) throw userError(await why(sc.err) + detail(sc.err || sc.out || `結束碼 ${sc.code}`));
  let listed;
  try { listed = await listTools(bin, childEnv(), 60_000); } catch { throw userError(MSG.badBinary); }
  if (listed.version !== ver) throw userError(MSG.badBinary);
  return listed;
}

// entry: the file to run after unpacking the zip (submit_docx.py in production; a fake .mjs in the self-test)
export function createUpdater({ base, pubkey, root, pkey, asset, shellVersion, minBinary = MIN_BINARY_VERSION, queue = serial,
  ua = "einfo-editor-assistant", waitMs = 5000, checkEveryMs = CHECK_EVERY_MS, downloadMs = 300_000, entry = "submit_docx.py" }) {
  const zipped = asset.endsWith(".zip");
  const st = { doc: null, current: null, tools: null, lastCheck: 0, inflight: null, failed: new Map() };
  const self = { state: st, onSwitch: () => {} };
  const ctx = { pubkey, pkey, asset, minBinary };
  const headers = { "user-agent": ua };                   // carries no identifying data, only the tool name and shell version

  async function getBytes(url, max) {
    const r = await fetch(url, { headers, signal: AbortSignal.timeout(20_000) });
    if (!r.ok || !r.body) throw new Error(`下載失敗（HTTP ${r.status}）：${url}`);
    const chunks = [];
    let n = 0;
    for await (const c of Readable.fromWeb(r.body)) {
      if ((n += c.length) > max) throw new Error(`檔案太大：${url}`);
      chunks.push(c);
    }
    return Buffer.concat(chunks);
  }

  // GitHub's releases/latest/download/X first 302s to releases/download/<tag>/X, then on to the file host (whose URL has no tag),
  // so take the tag from the first redirect and fetch latest.json and the signature with that same tag: going through the latest redirect twice
  // during a release could return different versions
  async function latestTag() {
    const r = await fetch(`${base}/releases/latest/download/latest.json`, { headers, redirect: "manual", signal: AbortSignal.timeout(20_000) });
    await r.body?.cancel();
    const loc = r.headers.get("location");
    const m = loc && new URL(loc, base).pathname.match(/\/releases\/download\/(pipeline-v\d+\.\d+\.\d+)\/latest\.json$/);
    if (r.status < 300 || r.status > 399 || !m) throw new Error(`查不到最新版（HTTP ${r.status}）`);
    return m[1];
  }

  async function readDoc(dir, extra = {}) {
    const bytes = await fsp.readFile(path.join(dir, "latest.json"));
    return parseDoc(bytes, await fsp.readFile(path.join(dir, "latest.json.sig"), "utf8"), { ...ctx, ...extra });
  }

  // Whether the unpacked zip folder is usable: the entry point exists, and for a .py the python.exe beside it too (without it, do not fall back to PATH's python)
  const usable = (out) => [entry, ...(entry.endsWith(".py") ? ["python.exe"] : [])].every((f) => fs.existsSync(path.join(out, f)));

  // Unpack the verified zip to <version>/py: first into a temp folder named with pid and random bytes, rename once it is confirmed usable, so two shells
  // unpacking at once cannot corrupt each other; the later one uses the earlier one's result.
  // If it already exists but is unusable (e.g. antivirus removed python.exe), unpack it all again. Returns the file to run
  async function unpack(zip, dir) {
    const out = path.join(dir, "py");
    if (usable(out)) return path.join(out, entry);
    await fsp.rm(out, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 }).catch(() => {});
    const tmp = path.join(dir, `py.${process.pid}-${randomBytes(4).toString("hex")}.tmp`);
    try {
      await fsp.mkdir(tmp);
      await extractZip(zip, tmp);
      if (!usable(tmp)) throw new Error(`解開的上稿程式裡沒有 ${entry}`);
      try { await renameRetry(tmp, out); }
      catch (e) { if (!usable(out)) throw e; }            // another shell process unpacked and renamed it first
    } finally {
      await fsp.rm(tmp, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 }).catch(() => {});
    }
    return path.join(out, entry);
  }

  // At startup: re-verify the last accepted document (applying disabled) and the current version (that version's own signature, and the size and SHA-256 of the binary or zip); if any check fails, treat the cache as empty
  self.load = async () => {
    st.doc = await readDoc(root).catch(() => null);
    st.current = st.tools = null;
    try {
      const ver = (await fsp.readFile(path.join(root, "current"), "utf8")).trim();
      if (!VER.test(ver)) return;
      const dir = path.join(root, ver), file = path.join(dir, asset);
      const doc = await readDoc(dir);
      if (doc.binary_version === ver && await fileMatches(file, doc.assets[pkey])) {
        st.current = { version: ver, path: zipped ? await unpack(file, dir) : file };
      }
    } catch { /* no cache or verification failed: download again on the first tool call */ }
  };

  async function download(url, bin, want) {
    const tmp = `${bin}.${process.pid}-${randomBytes(6).toString("hex")}.part`;   // the name carries pid and random bytes and is created exclusively, so two shells never write the same file
    try {
      const r = await fetch(url, { headers, signal: AbortSignal.timeout(downloadMs) });
      if (!r.ok || !r.body) throw new Error(`下載上稿程式失敗（HTTP ${r.status}）`);
      let n = 0;
      const cap = new Transform({ transform(c, _e, cb) {   // abort once the bytes read exceed the size latest.json states
        n += c.length;
        cb(n > want.size ? new Error("下載的檔比 latest.json 寫的大，已中斷") : null, c);
      } });
      await pipeline(Readable.fromWeb(r.body), cap, fs.createWriteStream(tmp, { flags: "wx" }));
      if (n !== want.size) throw new Error("下載的檔大小跟 latest.json 寫的不一樣");
      if (await sha256File(tmp) !== want.sha256) throw new Error("下載的檔 SHA-256 跟 latest.json 寫的不一樣");
      if (process.platform === "darwin") {   // remove the quarantine attribute only after the signature and SHA-256 check out (our signature stands in for Gatekeeper)
        await new Promise((res) => execFile("/usr/bin/xattr", ["-d", "com.apple.quarantine", tmp], () => res()));
      }
      if (process.platform !== "win32") await fsp.chmod(tmp, 0o755);
      try { await renameRetry(tmp, bin); }
      catch (e) { if (!(await fileMatches(bin, want))) throw e; }   // another shell process downloaded at the same time and already renamed it
    } finally {   // leave no interrupted temp file, download again next time; temp files are never executed. On Windows a just-closed file may still be held, so retry a few times
      await fsp.rm(tmp, { force: true, recursive: true, maxRetries: 5, retryDelay: 100 }).catch(() => {});
    }
  }

  async function install(doc, bytes, sig) {
    const ver = doc.binary_version, want = doc.assets[pkey];
    if (st.failed.has(ver)) throw userError(st.failed.get(ver));   // a version that cannot run or was quarantined is not downloaded again by this process
    const dir = path.join(root, ver), file = path.join(dir, asset);
    await fsp.mkdir(dir, { recursive: true });
    if (!(await fileMatches(file, want))) await download(`${base}/releases/download/pipeline-v${ver}/${asset}`, file, want);
    await writeAtomic(path.join(dir, "latest.json"), bytes);
    await writeAtomic(path.join(dir, "latest.json.sig"), sig);
    let listed, bin;
    try {
      bin = zipped ? await unpack(file, dir) : file;
      listed = await probeBinary(bin, ver);
    } catch (e) { st.failed.set(ver, e.message); throw e; }
    const prev = st.current?.version;
    await writeAtomic(path.join(root, "current"), ver + "\n");
    st.current = { version: ver, path: bin };
    st.tools = listed.tools;
    // The cache keeps only the current and previous version; if another shell process is still running one and it cannot be deleted, so be it
    for (const e of await fsp.readdir(root, { withFileTypes: true }).catch(() => [])) {
      if (e.isDirectory() && VER.test(e.name) && ![ver, prev].includes(e.name)) {
        await fsp.rm(path.join(root, e.name), { recursive: true, force: true }).catch(() => {});
      }
    }
    self.onSwitch();
  }

  async function check() {
    // Until a document verifies, count this check as made RETRY_EVERY_MS short of the interval: a failure is retried 10 minutes later,
    // not on every call (each would wait waitMs while offline) and not 6 hours later (a disable switch would wait that long)
    st.lastCheck = Date.now() - checkEveryMs + RETRY_EVERY_MS;
    if (!pubkey) throw userError(MSG.noKey);
    const tag = await latestTag();
    const bytes = await getBytes(`${base}/releases/download/${tag}/latest.json`, 64 * 1024);
    const sig = (await getBytes(`${base}/releases/download/${tag}/latest.json.sig`, 1024)).toString("utf8");
    const doc = parseDoc(bytes, sig, { ...ctx, tag, current: st.current?.version, last: st.doc?.published_at });
    st.doc = doc;                                          // a verified disable switch applies even if saving it below fails
    st.lastCheck = Date.now();
    await fsp.mkdir(root, { recursive: true });
    await writeAtomic(path.join(root, "latest.json"), bytes);
    await writeAtomic(path.join(root, "latest.json.sig"), sig);
    if (self.gate() || doc.binary_version === st.current?.version) return;   // disabled, shell too old, or already latest: no download
    await queue(() => install(doc, bytes, sig));                            // the download also joins the binary's queue: a switch happens only between two calls
  }

  self.refresh = () => (st.inflight ??= check().finally(() => { st.inflight = null; }));

  // Before a tool call: if the cache is empty, wait for the download; otherwise, if the last check was over 6 hours ago (10 minutes after a failed one)
  // or a check is already running, wait for it at most 5 s and use the cache as before on timeout
  self.ready = async () => {
    if (!st.current) {
      let err = null;
      await self.refresh().catch((e) => { err = e; });
      if (!st.current && !self.gate()) {
        if (err?.user) throw userError(err.message);
        if (WRITE_CODES.includes(err?.code) && (err.dest || err.path))      // a file error is not a missing network: say where and which
          throw userError(MSG.cantWrite.replace("%p", err.dest || err.path).replace("%c", err.code));
        throw userError(MSG.firstUse);
      }
      return;
    }
    if (st.inflight || Date.now() - st.lastCheck >= checkEveryMs) await Promise.race([self.refresh().catch(() => {}), sleep(waitMs)]);
  };

  // disabled (everything off) and min_shell (shell too old): returns the message to show the user, or null if all is well
  self.gate = () => {
    const d = st.doc;
    if (d?.disabled) return d.disabled;
    return d && cmpVersion(d.min_shell, shellVersion) > 0 ? MSG.reinstall : null;
  };
  self.shellBehind = () => Boolean(st.doc && cmpVersion(st.doc.shell_latest, shellVersion) > 0);

  self.tools = async () => {
    const cur = st.current;
    if (!cur) return null;
    if (!st.tools) {
      const listed = await listTools(cur.path, childEnv(), 60_000);
      if (st.current === cur) st.tools = listed.tools;
      return listed.tools;
    }
    return st.tools;
  };
  return self;
}

// ---------- Self-test (no external network): a fake download point runs locally, a test key is generated on the spot, and the binary is a fake .mjs ----------
const FAKE_BIN = (ver, fail) => `const [cmd, name, raw] = process.argv.slice(2);
const say = (o) => process.stdout.write(JSON.stringify(o) + "\\n");
if (cmd === "--selfcheck") process.exit(${fail ? 1 : 0});
if (cmd === "--version") process.stdout.write("${ver}\\n");
if (cmd === "--list-tools") say({ version: "${ver}", tools: [
  { name: "list_posts", description: "列文章", inputSchema: { type: "object", properties: { n: { type: "integer" } } }, needs_gdoc_token: false,
    annotations: { readOnlyHint: true } },
  { name: "submit_gdoc", description: "上稿", inputSchema: { type: "object", properties: { url: { type: "string" } }, required: ["url"] }, needs_gdoc_token: true }] });
if (cmd === "--tool") say({ tool: name, args: JSON.parse(raw), version: "${ver}", env: Object.keys(process.env).sort(),
  cms: process.env.CMS_GRAPHQL_URL, allow: process.env.EINFO_ALLOW_PROD });
`;

// CRC-32 of a zip entry, by hand: zlib.crc32 needs Node 20.15, and the bundle's manifest accepts Node 18
function crc32(buf) {
  let c = ~0;
  for (const b of buf) {
    c ^= b;
    for (let k = 0; k < 8; k++) c = (c >>> 1) ^ (0xEDB88320 & -(c & 1));
  }
  return ~c >>> 0;
}

// Zip for the self-test: stored only (no compression), which tar can unpack; file names flagged as UTF-8
function storeZip(files) {
  const locals = [], centrals = [];
  let off = 0;
  for (const [name, data] of files) {
    const n = Buffer.from(name), crc = crc32(data), lh = Buffer.alloc(30), ch = Buffer.alloc(46);
    lh.writeUInt32LE(0x04034b50, 0); lh.writeUInt16LE(20, 4); lh.writeUInt16LE(0x0800, 6); lh.writeUInt16LE(0x21, 12);
    lh.writeUInt32LE(crc, 14); lh.writeUInt32LE(data.length, 18); lh.writeUInt32LE(data.length, 22); lh.writeUInt16LE(n.length, 26);
    ch.writeUInt32LE(0x02014b50, 0); ch.writeUInt16LE(20, 4); ch.writeUInt16LE(20, 6); ch.writeUInt16LE(0x0800, 8); ch.writeUInt16LE(0x21, 14);
    ch.writeUInt32LE(crc, 16); ch.writeUInt32LE(data.length, 20); ch.writeUInt32LE(data.length, 24); ch.writeUInt16LE(n.length, 28);
    ch.writeUInt32LE(off, 42);
    locals.push(lh, n, data);
    centrals.push(ch, n);
    off += 30 + n.length + data.length;
  }
  const cd = Buffer.concat(centrals), end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0); end.writeUInt16LE(files.length, 8); end.writeUInt16LE(files.length, 10);
  end.writeUInt32LE(cd.length, 12); end.writeUInt32LE(off, 16);
  return Buffer.concat([...locals, cd, end]);
}

// zip: when true, simulates the Windows zip (with a fake .mjs as the entry point)
export async function testRig({ zip = false } = {}) {
  const keys = generateKeyPairSync("ed25519");
  const releases = new Map(), hits = new Map();
  let latest = null, clock = 0;
  const rig = { pubkey: keys.publicKey, pkey: zip ? "windows-x64-py" : "windows-x64", asset: zip ? "fake-submit.zip" : "fake-submit.mjs",
    entry: "fake-submit.mjs", cut: false, hits };
  const server = http.createServer((req, res) => {
    const p = new URL(req.url, "http://x").pathname;
    hits.set(p, (hits.get(p) ?? 0) + 1);
    if (p === "/releases/latest/download/latest.json") {
      return latest ? res.writeHead(302, { location: `/releases/download/${latest}/latest.json` }).end() : res.writeHead(404).end();
    }
    const m = p.match(/^\/releases\/download\/([^/]+)\/([^/]+)$/);
    const body = m && releases.get(m[1])?.[m[2]];
    if (!body) return res.writeHead(404).end();
    res.writeHead(200, { "content-length": body.length });
    if (rig.cut && m[2] === rig.asset) {                 // send half and then drop the connection
      rig.cut = false;
      res.write(body.subarray(0, body.length >> 1));
      return setTimeout(() => res.destroy(), 20);
    }
    res.end(body);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  rig.base = `http://127.0.0.1:${server.address().port}`;
  rig.stamp = () => new Date(Date.UTC(2026, 10, 10, 8, 0, clock++)).toISOString().replace(/\.\d{3}Z$/, "Z");
  // Publish a version: patch changes latest.json fields, assetPatch changes this platform's entry, extraAssets adds more entries (placeholders for old shells),
  // serve(bin) replaces the file actually sent, key swaps the signing private key, tag swaps the tag, zipEntry swaps the file name inside the zip
  rig.publish = (ver, { patch = {}, assetPatch = {}, extraAssets = {}, serve = (b) => b, key = keys.privateKey, tag = `pipeline-v${ver}`,
    fail = false, zipEntry = rig.entry } = {}) => {
    const raw = Buffer.from(FAKE_BIN(ver, fail));
    const bin = zip ? storeZip([[zipEntry, raw]]) : raw;
    const doc = { product: "einfo-submit", schema: 1, binary_version: ver, published_at: rig.stamp(), source_commit: "0".repeat(40),
      min_shell: "0.9.0", shell_latest: "0.9.0", disabled: null,
      assets: { [rig.pkey]: { name: rig.asset, size: bin.length, sha256: createHash("sha256").update(bin).digest("hex"), ...assetPatch },
        ...extraAssets },
      ...patch };
    const bytes = Buffer.from(JSON.stringify(doc, null, 2) + "\n");
    releases.set(tag, { "latest.json": bytes, "latest.json.sig": sign(null, bytes, key).toString("base64") + "\n", [rig.asset]: serve(bin) });
    latest = tag;
    return doc;
  };
  rig.deadBase = async () => {                            // an unreachable download point (offline)
    const s = http.createServer();
    await new Promise((r) => s.listen(0, "127.0.0.1", r));
    const port = s.address().port;
    await new Promise((r) => s.close(r));
    return `http://127.0.0.1:${port}`;
  };
  rig.close = () => { server.closeAllConnections(); return new Promise((r) => server.close(r)); };
  return rig;
}

export function ownQueue() {                              // the self-test simulates two shell processes: each has its own queue
  let q = Promise.resolve();
  return (fn) => { const run = q.then(fn); q = run.catch(() => {}); return run; };
}

export async function selftest() {
  const fail = (why) => { throw new Error("update selfcheck failed: " + why); };
  const expect = (cond, why) => { if (!cond) fail(why); };
  const rejects = async (p, want, why) => {
    const msg = await p.then(() => null, (e) => e.message);
    expect(msg !== null && msg.includes(want), `${why}：該擋沒擋或訊息不對（${msg}）`);
  };
  // Pure functions: version comparison, platform, download-point restriction, public-key placeholder
  expect(cmpVersion("0.10.0", "0.9.0") > 0 && cmpVersion("0.9.0", "0.10.0") < 0 && cmpVersion("1.2.3", "1.2.3") === 0, "版本比較");
  expect(platformKey("win32", "arm64") === "windows-x64-py" && platformKey("darwin", "arm64") === "macos-arm64"
    && platformKey("darwin", "x64") === "macos-x64" && platformKey("linux", "x64") === null, "平台");
  expect(assetName("windows-x64-py") === "einfo-submit-windows-x64-py.zip" && assetName("windows-x64") === "einfo-submit-windows-x64.exe"
    && assetName("macos-arm64") === "einfo-submit-macos-arm64", "檔名");
  // A .py uses the python.exe beside it only if present (Windows only); only development (EINFO_SUBMIT_BIN) falls back to PATH's python,
  // and a cached build without its python.exe is refused, also when run through spawnRaw
  const pyDir = await fsp.mkdtemp(path.join(os.tmpdir(), "einfo-py-"));
  try {
    const entryPy = path.join(pyDir, "submit_docx.py");
    expect(command(entryPy, "win32", true).cmd === "python", "開發模式沒有 python.exe 時退回 PATH 的 python");
    let refused = null;
    try { command(entryPy, "win32", false); } catch (e) { refused = e; }
    expect(refused?.code === "ENOENT" && refused.message.includes("python.exe"), "快取的程式少了 python.exe 不能退回 PATH 的 python");
    if (!process.env.EINFO_SUBMIT_BIN) {                  // spawnRaw takes the mode from the environment
      await rejects(spawnRaw(entryPy, ["--selfcheck"], childEnv()), "python.exe", "spawnRaw 碰到少了 python.exe 要拒絕");
    }
    await fsp.writeFile(path.join(pyDir, "python.exe"), "");
    const c = command(entryPy, "win32", false);
    expect(c.cmd === path.join(pyDir, "python.exe") && c.pre.join() === ["-B", "-X", "utf8", entryPy].join() && c.cwd === pyDir,
      "同一層的 python.exe，加 -B -X utf8，工作資料夾設在那一層");
    expect(command(entryPy, "darwin", true).cmd === "python", "Mac 不走 python.exe");
  } finally {
    await fsp.rm(pyDir, { recursive: true, force: true });
  }
  expect(looksBlocked("UNKNOWN") && looksBlocked("ImportError: DLL load failed: An Application Control policy has blocked this file.")
    && looksBlocked("應用程式控制原則已封鎖此檔案") && !looksBlocked("ENOENT") && !looksBlocked("KeyError: 'data'"), "被應用程式控制擋的樣子");
  expect(!(await sacOn("darwin")), "非 Windows 不查智慧型應用程式控制");
  expect(distBase({}).base === DIST && !distBase({}).test && distBase({ EINFO_DIST_BASE: "http://127.0.0.1:8/" }).base === "http://127.0.0.1:8"
    && distBase({ EINFO_DIST_BASE: "https://dl.example/x" }).test, "下載點");
  for (const bad of ["http://evil.example", "http://127.0.0.1.evil.example", "http://localhost@evil.example", "file:///c:/x",
    "ftp://127.0.0.1", "https://x/?a=1", "不是網址"]) {
    let threw = false;
    try { distBase({ EINFO_DIST_BASE: bad }); } catch { threw = true; }
    expect(threw, "EINFO_DIST_BASE 該擋沒擋：" + bad);
  }
  // The production public key is null until installed; once installed it must be 32 bytes of base64url and must build a public key
  expect(publicKey(null) === null && (RELEASE_PUBKEY_X === null
    || (/^[A-Za-z0-9_-]{43}$/.test(RELEASE_PUBKEY_X) && publicKey(RELEASE_PUBKEY_X).asymmetricKeyType === "ed25519")), "公鑰常數");
  await rejects(probeBinary(path.join(os.tmpdir(), "沒有這個檔-" + process.pid), "0.9.0"), "防毒", "下載後不見了");

  const rig = await testRig();
  const tmp = await fsp.mkdtemp(path.join(os.tmpdir(), "einfo-update-"));
  const mk = (name, opts = {}) => createUpdater({ base: rig.base, pubkey: rig.pubkey, root: path.join(tmp, name), pkey: rig.pkey,
    asset: rig.asset, shellVersion: "0.9.0", minBinary: "0.9.0", queue: ownQueue(), waitMs: 1500, ...opts });   // the self-test's versions start at 0.9.0
  const reopen = async (name) => { const u = mk(name, { base: await rig.deadBase() }); await u.load(); return u; };   // reopen offline
  const parts = async (name) => (await fsp.readdir(path.join(tmp, name), { recursive: true })).filter((f) => f.endsWith(".part"));
  try {
    // No cache and cannot fetch -> fixed message
    const a = mk("a");
    await a.load();
    await rejects(a.ready(), "第一次使用要連網", "還沒有任何 Release");
    await rejects((await reopen("a")).ready(), "第一次使用要連網", "離線又沒快取");
    // Empty cache: the first tool call downloads, verifies and passes --selfcheck before switching in; the list comes from the binary
    let switched = 0;
    a.onSwitch = () => switched++;
    rig.publish("0.9.0");
    // Writing into the cache keeps failing (EPERM, as reported from Codex): the message names the place and the code, not the network
    const w = mk("w");
    await w.load();
    const realRename = fsp.rename;
    fsp.rename = async (src, dst) => { throw Object.assign(new Error("EPERM: operation not permitted"), { code: "EPERM", path: src, dest: dst }); };
    let werr = null;
    try { await w.ready(); } catch (e) { werr = e; } finally { fsp.rename = realRename; }
    expect(werr?.user && werr.message.includes("錯誤碼 EPERM") && werr.message.includes(path.join(tmp, "w"))
      && !werr.message.includes("第一次使用要連網"), `改名一直 EPERM：訊息要有路徑與錯誤碼（${werr?.message}）`);
    await a.ready();
    expect(a.state.current?.version === "0.9.0" && switched === 1, "第一次下載");
    expect((await a.tools()).map((t) => t.name).join() === "list_posts,submit_gdoc", "工具清單從 binary 來");
    expect((await fsp.readFile(path.join(tmp, "a", "current"), "utf8")).trim() === "0.9.0", "目前版本的指標");
    // With a cache, work offline as usual (signature and SHA-256 are re-verified at startup)
    const off = await reopen("a");
    expect(off.state.current?.version === "0.9.0", "離線重開讀得到快取");
    await off.ready();
    expect(off.state.current?.version === "0.9.0", "離線叫工具照用快取");
    // 0.10.0 is greater than 0.9.x; the cache keeps only the current and previous version
    rig.publish("0.9.1");
    await a.refresh();
    rig.publish("0.10.0");
    await a.refresh();
    expect(a.state.current?.version === "0.10.0", "0.10.0 要比 0.9.1 新");
    expect((await fsp.readdir(path.join(tmp, "a"))).filter((f) => VER.test(f)).sort().join() === "0.10.0,0.9.1", "快取只留兩版");
    // Every kind of broken version is dropped whole, and the old version in the cache stays intact (an offline reopen still gives 0.10.0 with the right SHA-256)
    const intact = async (why) => {
      expect(a.state.current?.version === "0.10.0", why + "：目前版本被換掉了");
      expect((await reopen("a")).state.current?.version === "0.10.0", why + "：快取被弄壞了");
      expect((await parts("a")).length === 0, why + "：留下暫存檔");
    };
    const other = generateKeyPairSync("ed25519").privateKey;
    const bad = [
      ["簽章錯", () => rig.publish("0.10.1", { key: other }), "簽章"],
      ["SHA-256 錯", () => rig.publish("0.10.1", { assetPatch: { sha256: "0".repeat(64) } }), "SHA-256"],
      ["大小比實際小", () => rig.publish("0.10.1", { assetPatch: { size: 10 } }), "比 latest.json 寫的大"],
      ["大小比實際大", () => rig.publish("0.10.1", { assetPatch: { size: 99999 } }), "大小跟 latest.json"],
      ["送來的檔被換掉（大小一樣）", () => rig.publish("0.10.1", { serve: (b) => { const x = Buffer.from(b); x[x.length - 2] ^= 1; return x; } }), "SHA-256"],
      ["檔名不對", () => rig.publish("0.10.1", { assetPatch: { name: "evil.exe" } }), "檔名"],
      ["版本號格式不對", () => rig.publish("0.10.1", { patch: { binary_version: "0.10" } }), "版本號格式"],
      ["min_shell 格式不對", () => rig.publish("0.10.1", { patch: { min_shell: "v1" } }), "版本號格式"],
      ["product 不對", () => rig.publish("0.10.1", { patch: { product: "other" } }), "product"],
      ["schema 不對", () => rig.publish("0.10.1", { patch: { schema: 2 } }), "schema"],
      ["published_at 比上次舊", () => rig.publish("0.10.1", { patch: { published_at: "2026-01-01T00:00:00Z" } }), "published_at 比上次"],
      ["published_at 格式不對", () => rig.publish("0.10.1", { patch: { published_at: "2026-11-10 08:00" } }), "published_at 格式"],
      ["簽章正確但比快取舊", () => rig.publish("0.9.5"), "比快取裡目前的舊"],
      ["tag 跟版本對不上", () => rig.publish("0.10.1", { tag: "pipeline-v0.10.9" }), "tag"],
      ["disabled 不是字串", () => rig.publish("0.10.1", { patch: { disabled: { x: 1 } } }), "disabled"],
    ];
    for (const [why, publish, want] of bad) {
      publish();
      await rejects(a.refresh(), want, why);
      await intact(why);
    }
    // Below the shell's built-in MIN_BINARY_VERSION is rejected even with a valid signature (a fresh shell with an empty cache blocks replay of old versions)
    rig.publish("0.10.1");
    await rejects(mk("m", { minBinary: "0.11.0" }).refresh(), "最低版本", "低於 MIN_BINARY_VERSION");
    // A too-high min_shell is a hard block with no download; a set disabled stops everything, even after an offline reopen; it recovers only when the next version removes it
    rig.publish("0.10.2", { patch: { min_shell: "0.9.1" } });
    await a.refresh();
    expect(a.gate() === MSG.reinstall && a.state.current.version === "0.10.0" && !rig.hits.has(`/releases/download/pipeline-v0.10.2/${rig.asset}`),
      "min_shell 太高要硬擋、不下載");
    rig.publish("0.10.3", { patch: { disabled: "停用測試：這段話要原樣回給使用者" } });
    await a.refresh();
    expect(a.gate() === "停用測試：這段話要原樣回給使用者", "disabled 要停用");
    expect((await reopen("a")).gate() === "停用測試：這段話要原樣回給使用者", "disabled 離線重開仍要停用");
    rig.publish("0.10.4", { patch: { shell_latest: "0.9.1" } });
    await a.refresh();
    expect(a.gate() === null && a.state.current.version === "0.10.4" && a.shellBehind(), "下一版拿掉 disabled 要恢復；shell_latest 只提醒");
    // A version that cannot run: not switched in, the old one stays in use, and this process does not download it repeatedly
    rig.publish("0.10.5", { fail: true });
    await rejects(a.refresh(), "自我檢查沒過", "selfcheck 沒過");
    await rejects(a.refresh(), "自我檢查沒過", "selfcheck 沒過的第二次");
    expect(a.state.current.version === "0.10.4" && rig.hits.get(`/releases/download/pipeline-v0.10.5/${rig.asset}`) === 1, "跑不起來的版本不重下");
    // A mid-download disconnect leaves no temp file, runs nothing, and downloads again next time
    rig.publish("0.10.6");
    rig.cut = true;
    await rejects(a.refresh(), "", "下載中斷");
    expect(a.state.current.version === "0.10.4" && (await parts("a")).length === 0, "中斷的暫存檔要清掉、不換版");
    await a.refresh();
    expect(a.state.current.version === "0.10.6", "中斷後下次重下");
    // Two shell processes (each with its own queue) download the same version at once, and the file on disk has the right SHA-256
    const [p, q] = [mk("b"), mk("b")];
    await Promise.all([p.load(), q.load()]);
    await Promise.all([p.ready(), q.ready()]);
    const both = await reopen("b");
    expect(p.state.current.version === "0.10.6" && q.state.current.version === "0.10.6" && both.state.current?.version === "0.10.6"
      && (await parts("b")).length === 0, "兩個殼同時下載");
    // No re-check within 6 hours; only after that (waiting synchronously, at most waitMs)
    const hitsBefore = rig.hits.get("/releases/latest/download/latest.json");
    await a.ready();
    expect(rig.hits.get("/releases/latest/download/latest.json") === hitsBefore, "6 小時內不該重查");
    a.state.lastCheck = 0;
    await a.ready();
    expect(rig.hits.get("/releases/latest/download/latest.json") === hitsBefore + 1, "超過 6 小時要先查");
    // A check that got no verified document is retried 10 minutes later: not on every call (each would wait waitMs offline),
    // and not 6 hours later (a disable switch would wait that long)
    const flaky = await reopen("a");
    await flaky.ready();
    const since = Date.now() - flaky.state.lastCheck;
    expect(since < CHECK_EVERY_MS && since >= CHECK_EVERY_MS - RETRY_EVERY_MS, `查不到時 10 分鐘後再查（${since} ms）`);
    // A call arriving while a check runs waits for it (at most waitMs), so a disable switch that check fetches applies to that call
    rig.publish("0.10.7", { patch: { disabled: "停用測試二" } });
    a.state.lastCheck = 0;
    const running = a.refresh();
    await a.ready();
    expect(a.gate() === "停用測試二", "檢查進行中叫工具要等它查完");
    await running;
    // cms_site: optional; prod, test and absent are accepted as written, anything else (null, empty, other strings) drops the whole document
    for (const [label, patch, want] of [["prod", { cms_site: "prod" }, "prod"], ["test", { cms_site: "test" }, "test"], ["缺席", {}, undefined]]) {
      rig.publish("0.11.0", { patch });
      const u = mk("site-" + label);
      await u.refresh();
      expect(u.state.doc.cms_site === want, "cms_site 接受：" + label);
    }
    for (const bad of [null, "", "staging", "PROD", 1, true]) {
      rig.publish("0.11.0", { patch: { cms_site: bad } });
      await rejects(mk("site-bad").refresh(), "cms_site", "cms_site 不收：" + JSON.stringify(bad));
    }
    // Tampered cache: content changed to prod but the signature no longer matches -> not accepted at startup, no document, so the shell falls back to test
    rig.publish("0.11.0", { patch: { cms_site: "test" } });
    const tam = mk("site-tamper");
    await tam.refresh();
    const tf = path.join(tmp, "site-tamper", "latest.json");
    const orig = await fsp.readFile(tf, "utf8");
    expect(orig.includes('"cms_site": "test"'), "竄改測試的前提");
    await fsp.writeFile(tf, orig.replace('"cms_site": "test"', '"cms_site": "prod"'));
    expect((await reopen("site-tamper")).state.doc === null, "竄改過的快取要不收");
    // A null public key (production key not installed yet): reject everything
    await rejects(mk("n", { pubkey: null }).ready(), "公鑰", "沒有公鑰");
  } finally {
    await rig.close();
    await fsp.rm(tmp, { recursive: true, force: true }).catch(() => {});
  }

  // Windows downloads a zip, unpacks it to <version>/py and runs the entry point inside; if py disappears it is re-unpacked from the verified zip; two shells unpacking at once do not break it
  const zr = await testRig({ zip: true });
  const ztmp = await fsp.mkdtemp(path.join(os.tmpdir(), "einfo-zip-"));
  const zmk = (name, opts = {}) => createUpdater({ base: zr.base, pubkey: zr.pubkey, root: path.join(ztmp, name), pkey: zr.pkey,
    asset: zr.asset, entry: zr.entry, shellVersion: "0.10.0", minBinary: "0.9.0", queue: ownQueue(), waitMs: 1500, ...opts });
  const zreopen = async (name) => { const u = zmk(name, { base: await zr.deadBase() }); await u.load(); return u; };
  try {
    zr.publish("0.10.0");
    const z = zmk("z");
    await z.load();
    await z.ready();
    const py = path.join(ztmp, "z", "0.10.0", "py");
    expect(z.state.current?.path === path.join(py, zr.entry), "zip 解開後跑裡面的進入點");
    expect((await z.tools()).map((t) => t.name).join() === "list_posts,submit_gdoc", "zip 版的工具清單");
    await fsp.rm(py, { recursive: true, force: true });
    const again = await zreopen("z");
    expect(again.state.current?.path === path.join(py, zr.entry) && fs.existsSync(path.join(py, zr.entry)), "py 不見了要從驗過的 zip 重解");
    const [p, q] = [zmk("y"), zmk("y")];
    await Promise.all([p.load(), q.load()]);
    await Promise.all([p.ready(), q.ready()]);
    const left = (await fsp.readdir(path.join(ztmp, "y", "0.10.0"))).filter((f) => f.endsWith(".tmp") || f.endsWith(".part"));
    expect(p.state.current?.version === "0.10.0" && q.state.current?.version === "0.10.0" && left.length === 0, "兩個殼同時解");
    zr.publish("0.10.1", { zipEntry: "other.mjs" });   // ASCII: tar.exe on a UTF-8 code page cannot unpack a CJK name at all
    await rejects(z.refresh(), `沒有 ${zr.entry}`, "zip 裡沒有進入點");
    expect(z.state.current.version === "0.10.0", "解不出進入點的版本不換上");
    // An old shell (0.9.3, which looks at the windows-x64 exe) meeting a new latest.json: with a placeholder entry and min_shell 0.10.0 -> accepts it, does not download, and asks for a reinstall
    zr.publish("0.10.2", { patch: { min_shell: "0.10.0", shell_latest: "0.10.0" }, extraAssets: { "windows-x64": {
      name: "einfo-submit-windows-x64.exe", size: 17730838, sha256: "5c1dbdd9d5fca0e6cd1973099f094209dc06970ead359407935e3d48aad2d0c2" } } });
    const old = zmk("old", { pkey: "windows-x64", asset: "einfo-submit-windows-x64.exe", shellVersion: "0.9.3" });
    await old.load();
    await old.refresh();
    expect(old.gate() === MSG.reinstall && old.state.current === null
      && !zr.hits.has("/releases/download/pipeline-v0.10.2/einfo-submit-windows-x64.exe"), "舊殼收下佔位、不下載、叫人重裝");
    await z.refresh();
    expect(z.gate() === null && z.state.current.version === "0.10.2", "新殼照常換上同一版");
  } finally {
    await zr.close();
    await fsp.rm(ztmp, { recursive: true, force: true }).catch(() => {});
  }
}
