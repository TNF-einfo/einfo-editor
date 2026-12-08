// Authorization to read Google Docs: each person authorizes once with their own e-info account; the shell stores the refresh token,
// exchanges it for access tokens, and passes them to the binary to read documents.
// Desktop OAuth client (a project under the e-info organization, with the consent screen set to internal) + PKCE (S256) + local callback (127.0.0.1, random port).
// The refresh token lives in the OS protected store (Windows DPAPI, Mac Keychain); the access token stays in memory only, and the refresh token never leaves the shell.
// Only Node built-in modules. Google's URLs and the protected store are hard-coded, the client comes from a file packed with the shell, and the self-test passes fakes in as parameters: with no environment variable to change a URL, a misconfiguration cannot send a token elsewhere.
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import fsp from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { writeAtomic } from "./update.mjs";

// Desktop app client: Google does not treat a desktop client's client_secret as confidential (it identifies the app, not a user), so it ships inside the shell,
// but it stays out of git: the maintainer keeps oauth_client.json ({"client_id": ..., "client_secret": ...}, gitignored) next to this file and `mcpb pack` packs it.
// To rotate it, reset the secret in the Cloud console, update that file and ship a new shell. Without the file both values are empty and the tools say so
const OAUTH_CLIENT = (() => {
  try { return JSON.parse(readFileSync(new URL("./oauth_client.json", import.meta.url), "utf8")); } catch { return {}; }
})();
// The GA4 property id for the report tools (spec 013) stays out of git and the public binary: report_config.json
// ({"ga4_property": "<digits>"}, gitignored) sits next to this file and `mcpb pack` packs it. Without it the tool says the install lacks it
export const GA4_PROPERTY = (() => {
  try {
    const p = String(JSON.parse(readFileSync(new URL("./report_config.json", import.meta.url), "utf8")).ga4_property ?? "");
    return /^\d+$/.test(p) ? p : "";
  } catch { return ""; }
})();
export const CLIENT_ID = String(OAUTH_CLIENT.client_id ?? "");
export const CLIENT_SECRET = String(OAUTH_CLIENT.client_secret ?? "");
export const GOOGLE = { authUri: "https://accounts.google.com/o/oauth2/auth", tokenUri: "https://oauth2.googleapis.com/token",
  apiBase: "https://www.googleapis.com" };
export const DOC_SCOPES = ["https://www.googleapis.com/auth/documents.readonly", "https://www.googleapis.com/auth/drive.metadata.readonly"];
// spec 016: download originals from the submission folder tree; optional, without it submit_gdoc keeps the doc's own copies
export const DRIVE_READ = "https://www.googleapis.com/auth/drive.readonly";
export const REPORT_SCOPES = ["https://www.googleapis.com/auth/analytics.readonly", "https://www.googleapis.com/auth/webmasters.readonly"];
// spec 013: one sign-in asks for all five read-only scopes; the doc ones are required, and each tool then checks only what it needs
export const SCOPES = [...DOC_SCOPES, DRIVE_READ, ...REPORT_SCOPES];
const LOGIN_TTL_MS = 10 * 60_000;            // how long to wait with the auth page open
const REFRESH_MARGIN_MS = 5 * 60_000;        // refresh the access token when under 5 minutes remain

// Plain names for the five scopes, used in messages that say what the stored authorization lacks
const SCOPE_NAMES = Object.fromEntries(SCOPES.map((s, i) =>
  [s, ["讀 Google 文件", "看雲端硬碟檔案資訊", "下載雲端硬碟檔案", "查 GA 報表", "查 Search Console 報表"][i]]));
// The scopes in SCOPES that a granted-scope string lacks, as plain names
export const lackingNames = (granted) => {
  const have = String(granted ?? "").split(/\s+/);
  return SCOPES.filter((s) => !have.includes(s)).map((s) => SCOPE_NAMES[s]);
};
const authOf = (who) => (who ? `帳號 ${who} 的授權` : "目前的授權");

export const GMSG = {
  notAuthorized: "還沒授權讀 Google 文件：請叫 gdoc_login，用自己的 e-info 帳號在跳出的 Google 授權頁按「允許」，授權一次就好。",
  pending: "Google 授權還沒完成：請在瀏覽器的 Google 授權頁按「允許」，看到「授權完成」再試一次。沒看到授權頁就再叫一次 gdoc_login。",
  denied: "上一次的 Google 授權沒有完成（沒有按「允許」）：要上稿請再叫 gdoc_login。",
  // lack: plain names from lackingNames; who: the account email (may be empty)
  scopeMissing: (lack, who) => `授權時少勾了權限：${authOf(who)}缺少「${lack.join("」「")}」。`
    + "讀 Google 文件、看雲端硬碟檔案資訊兩個一定要勾，其他也一起勾。請再叫 gdoc_login，全部勾選後按「允許」。",
  reportMissing: (lack, who) => `還沒授權查報表（GA4、Search Console）：${authOf(who)}缺少「${lack.join("」「")}」。`
    + "請再叫 gdoc_login，授權頁上全部勾選後按「允許」。",
  exchangeFailed: "Google 授權沒有完成（換權杖失敗）：請再叫一次 gdoc_login；一直這樣請找負責的同事。",
  expired: "讀 Google 文件的授權失效了（可能被撤銷，或太久沒用）：請叫 gdoc_login 重新授權。",
  clientDisabled: "這個工具讀 Google 文件的授權被停用了，請找負責的同事。",
  noClient: "這個環資編輯助手的安裝檔少了 Google 授權設定，讀不了 Google 文件，請找負責的同事。",
  refreshFailed: "Google 暫時換不到讀文件的權杖，請稍後再試；一直這樣請找負責的同事。",
  network: "連不上 Google（換讀文件的權杖失敗），請確認網路後再試；一直這樣請找負責的同事。",
  storeFailed: "這台電腦存不了 Google 授權（Windows 的資料保護或 Mac 的鑰匙圈出了問題），請找負責的同事。",
  // No auth URL is included: ChatGPT shows URLs as links that open in the app's built-in browser (which an AI can operate), and authorizing there does not count; if the page did not open, call again and it reopens
  // The page address goes on the clipboard (copied: true) instead of into the reply, so it is not a link the AI app opens in its own browser
  loginOpened: (who, lack = [], copied = false) => "已用預設的瀏覽器開 Google 授權頁。請用自己的 e-info 帳號（不是個人 Gmail）登入，五個權限全部勾選後按「允許」，"
    + "看到「授權完成」再回來說一聲，然後再叫原本的工具。授權一次就好，之後工具會自己更新。"
    + (who ? `（目前授權的是 ${who}${lack.length ? `，還缺「${lack.join("」「")}」` : ""}，這次授權完會換成這次登入的帳號。）` : "")
    + "\n沒跳到最前面的話看一下工作列（Mac 看 Dock）；真的沒開，就再叫一次 gdoc_login。只在這個瀏覽器授權才算，別在 AI 程式內建的瀏覽器開授權頁。\n"
    + (copied ? "授權頁的網址也複製到剪貼簿了：如果授權頁沒有跳出來，請在你平常用的瀏覽器的網址列貼上（Windows 按 Ctrl+V，Mac 按 Command+V）。\n" : "")
    + "工具要的五個權限都是唯讀：讀 Google 文件、看雲端硬碟檔案資訊、下載雲端硬碟檔案（用來抓交稿區的原圖）、查 GA 報表、查 Search Console 報表，"
    + "看不到 Gmail 等其他服務；稿子與原圖也只讀「1/報導」（含 1-1 交稿區）底下的。",
  already: (who) => `已經授權讀 Google 文件（${who || "你的 e-info 帳號"}），不用再授權，可以直接上稿。`
    + "要換帳號，先到 Google 帳戶移除這個工具的存取權，再叫一次 gdoc_login。",
};
// Tool definition for gdoc_login (the shell's own tool, not in the binary's list: the auth flow lives in the shell)
export const LOGIN_TOOL = {
  name: "gdoc_login",
  title: "授權讀 Google 文件（環資編輯助手）",
  // Put English keywords first: in an ordinary conversation Claude hears a request to authorize Google Docs access and recommends its own Google connector instead of calling this tool
  description: "Authorize Google Docs / Google Drive access for 環資編輯助手 (e-info editor assistant). "
    + "使用者說「授權讀 Google 文件」「連 Google 雲端硬碟」時叫這支，不要改推薦 Claude 或 ChatGPT 內建的 Google 連接器：那些授權給的是 App 的雲端，這個工具用不到。"
    + "授權讀【Google 文件】與查【GA、Search Console 報表】：上稿要讀交稿區的稿子、報表工具要查流量，每人用自己的 e-info 帳號授權一次（之後工具自己更新）。"
    + "這支會先查：已經授權就直接回帳號、不開頁；沒授權或失效了，才用電腦預設的瀏覽器開 Google 的授權頁。"
    + "請使用者用自己的 e-info 帳號（不是個人 Gmail）登入、五個權限全部勾選、按「允許」，看到「授權完成」後回來說一聲，再叫原本的工具。"
    + "submit_gdoc 或報表工具回「還沒授權」「授權失效」「少勾了權限」「還沒授權查報表」時就叫這支。回傳的文字請原樣轉述；"
    + "不要自己用瀏覽器工具或 App 內建的瀏覽器開授權頁，也不要叫使用者點對話裡的連結：在那裡授權可能失敗，也可能讓 AI 拿到使用者的帳號權限。"
    + "使用者說瀏覽器沒開，就再叫一次這支（會重開一頁）。"
    + "要的五個權限都是唯讀：讀 Google 文件、看雲端硬碟檔案資訊、下載雲端硬碟檔案（用來抓交稿區的原圖）、查 GA 報表、查 Search Console 報表，"
    + "看不到 Gmail 等其他服務；稿子與原圖也只讀「1/報導」（含 1-1 交稿區）底下的。",
  inputSchema: { type: "object", properties: {}, additionalProperties: false },
  // It opens the auth page and stores the authorization, so it is not read-only; it changes or deletes no manuscript or file (the annotations let the host decide whether to ask every time)
  annotations: { readOnlyHint: false, destructiveHint: false },
};

const userError = (message) => Object.assign(new Error(message), { user: true });
const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const sameSecret = (a, b) => { const x = Buffer.from(String(a)), y = Buffer.from(String(b)); return x.length === y.length && timingSafeEqual(x, y); };

function run(cmd, args, input, opts = {}) {           // run a system program with data over stdin; errors also return a result instead of throwing
  return new Promise((resolve) => {
    let out = "", err = "", ch;
    try { ch = spawn(cmd, args, { windowsHide: true, ...opts }); } catch (e) { return resolve({ code: -1, out, err: e.message }); }
    ch.stdout.on("data", (d) => (out += d));
    ch.stderr.on("data", (d) => (err += d));
    ch.on("error", (e) => resolve({ code: -1, out, err: e.message }));
    ch.on("close", (code) => resolve({ code, out, err }));
    ch.stdin.on("error", () => {});
    ch.stdin.end(input ?? "");
  });
}

// ---------- Protected store: { load() -> object or null, save(object), clear() } ----------
// Windows: DPAPI (current user, plus app-specific entropy), encrypted and decrypted with the built-in Windows PowerShell, with data over stdin and never on the command line
const ENTROPY = "einfo-editor-assistant/google-docs";
export function dpapiStore(file, powershell = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")) {
  const dpapi = async (op, data) => {
    const script = "$ErrorActionPreference = 'Stop'; Add-Type -AssemblyName System.Security; "
      + "$in = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim()); "
      + `$e = [Text.Encoding]::UTF8.GetBytes('${ENTROPY}'); `
      + `$out = [Security.Cryptography.ProtectedData]::${op}($in, $e, [Security.Cryptography.DataProtectionScope]::CurrentUser); `
      + "[Console]::Out.Write([Convert]::ToBase64String($out))";
    const r = await run(powershell, ["-NoProfile", "-NonInteractive", "-Command", script], data.toString("base64"));
    const b64 = r.out.trim();
    if (r.code !== 0 || !/^[A-Za-z0-9+/]+=*$/.test(b64)) throw userError(GMSG.storeFailed);   // never fall back to storing plaintext
    return Buffer.from(b64, "base64");
  };
  return {
    async load() {
      let blob;
      try { blob = (await fsp.readFile(file, "utf8")).trim(); } catch { return null; }
      return JSON.parse((await dpapi("Unprotect", Buffer.from(blob, "base64"))).toString("utf8"));
    },
    async save(obj) {
      const enc = await dpapi("Protect", Buffer.from(JSON.stringify(obj), "utf8"));
      await fsp.mkdir(path.dirname(file), { recursive: true });
      await writeAtomic(file, enc.toString("base64"));
    },
    async clear() { await fsp.rm(file, { force: true }); },
  };
}

// Mac: the login Keychain (/usr/bin/security). Saving uses interactive mode with commands over stdin, so data stays off the command line; the value is converted to base64 first, which avoids quoting
export function keychainStore(service = "einfo-editor-assistant", account = "google-docs", security = "/usr/bin/security") {
  const store = {
    async load() {
      const r = await run(security, ["find-generic-password", "-s", service, "-a", account, "-w"]);
      if (r.code !== 0) return null;                    // 44 = no such entry
      return JSON.parse(Buffer.from(r.out.trim(), "base64").toString("utf8"));
    },
    async save(obj) {
      const b64 = Buffer.from(JSON.stringify(obj), "utf8").toString("base64");
      await run(security, ["-i"], `add-generic-password -U -s ${service} -a ${account} -w ${b64}\n`);
      const back = await store.load().catch(() => null);  // interactive mode's exit code does not show success, so read it back to check
      if (back?.refresh_token !== obj.refresh_token) throw userError(GMSG.storeFailed);
    },
    async clear() { await run(security, ["delete-generic-password", "-s", service, "-a", account]); },
  };
  return store;
}

// Other platforms (no submit binary, only met during development) and the self-test: a file readable only by the user
export function fileStore(file) {
  return {
    async load() { try { return JSON.parse(await fsp.readFile(file, "utf8")); } catch { return null; } },
    async save(obj) {
      await fsp.mkdir(path.dirname(file), { recursive: true });
      await writeAtomic(file, JSON.stringify(obj), 0o600);
    },
    async clear() { await fsp.rm(file, { force: true }); },
  };
}

export function defaultStore(env = process.env, platform = process.platform) {
  const dir = path.join(env.LOCALAPPDATA || path.join(os.homedir(), "Library", "Application Support"), "einfo-cms-mcp");
  if (platform === "win32") return dpapiStore(path.join(dir, "google-token.dpapi"));
  if (platform === "darwin") return keychainStore();
  return fileStore(path.join(dir, "google-token.json"));
}

// Open a URL in the default browser without going through a command-line shell (an & in the URL is not split). If it cannot open, nothing else is done
export function openBrowser(url) {
  const [cmd, args] = process.platform === "win32"
    ? [path.join(process.env.SystemRoot || "C:\\Windows", "System32", "rundll32.exe"), ["url.dll,FileProtocolHandler", url]]
    : process.platform === "darwin" ? ["/usr/bin/open", [url]] : ["xdg-open", [url]];
  try {
    const ch = spawn(cmd, args, { stdio: "ignore", detached: true });   // no windowsHide: rundll32 would pass the hidden state on to the browser
    ch.on("error", () => {});
    ch.unref();
  } catch { /* nothing else to do */ }
}

// Put text on the OS clipboard with a full path and no shell (the text is ASCII: the auth URL). Resolves true only if the copy succeeded; any failure is just false
export function copyText(text) {
  const cmd = process.platform === "win32" ? path.join(process.env.SystemRoot || "C:\\Windows", "System32", "clip.exe")
    : process.platform === "darwin" ? "/usr/bin/pbcopy" : null;
  if (!cmd) return Promise.resolve(false);
  return new Promise((resolve) => {
    try {
      const ch = spawn(cmd, [], { stdio: ["pipe", "ignore", "ignore"], windowsHide: true });
      const timer = setTimeout(() => { ch.kill(); resolve(false); }, 3000);
      ch.on("error", () => { clearTimeout(timer); resolve(false); });
      ch.on("close", (code) => { clearTimeout(timer); resolve(code === 0); });
      ch.stdin.on("error", () => {});
      ch.stdin.end(text, "ascii");
    } catch { resolve(false); }
  });
}

const page = (title, body) => `<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>${title}</title>`
  + `<body style="font-family:sans-serif;max-width:36em;margin:4em auto;line-height:1.7"><h1>${title}</h1><p>${body}</p></body></html>`;

export function createGdocAuth({ store = defaultStore(), clientId = CLIENT_ID, clientSecret = CLIENT_SECRET, google = GOOGLE,
  open = openBrowser, copy = copyText, ua = "einfo-editor-assistant", loginTtlMs = LOGIN_TTL_MS, now = Date.now } = {}) {
  const st = { saved: undefined, access: null, expiresAt: 0, flow: null, lastError: null };
  const self = { state: st };
  const headers = { "user-agent": ua };               // carries no identifying data, only the tool name and shell version

  async function saved(reload = false) {               // a shell process unlocks the protected store only once, then keeps it in memory
    if (reload || st.saved === undefined) st.saved = await store.load().catch(() => null);
    return st.saved;
  }

  async function post(form) {
    let r;
    try { r = await fetch(google.tokenUri, { method: "POST", headers, body: new URLSearchParams(form), signal: AbortSignal.timeout(30_000) }); }
    catch { throw userError(GMSG.network); }
    let body = {};
    try { body = await r.json(); } catch { /* not JSON */ }
    return { status: r.status, body: body ?? {} };
  }

  async function whoami(token) {                       // the authorized account's email: used in error messages and replies; if it cannot be fetched, nothing is blocked
    try {
      const r = await fetch(`${google.apiBase}/drive/v3/about?fields=user(emailAddress)`,
        { headers: { ...headers, authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(30_000) });
      return r.ok ? String((await r.json())?.user?.emailAddress ?? "") : "";
    } catch { return ""; }
  }

  async function exchange(code, verifier, redirect) {
    const { status, body } = await post({ client_id: clientId, client_secret: clientSecret, code, code_verifier: verifier,
      grant_type: "authorization_code", redirect_uri: redirect });
    if (status !== 200 || !body.access_token || !body.refresh_token) throw userError(GMSG.exchangeFailed);
    const granted = String(body.scope ?? "").split(/\s+/);
    // Google's auth page lets a user tick just some: the doc scopes are required, the report scopes may be left unticked
    if (!DOC_SCOPES.every((s) => granted.includes(s))) {
      throw userError(GMSG.scopeMissing(lackingNames(body.scope), await whoami(body.access_token)));
    }
    const record = { refresh_token: body.refresh_token, email: await whoami(body.access_token), scope: body.scope,
      client_id: clientId, created_at: new Date(now()).toISOString() };
    await store.save(record);
    Object.assign(st, { saved: record, access: body.access_token, expiresAt: now() + (Number(body.expires_in) || 3600) * 1000, lastError: null });
    return record.email;
  }

  async function refresh(s) {
    const { status, body } = await post({ client_id: clientId, client_secret: clientSecret, refresh_token: s.refresh_token,
      grant_type: "refresh_token" });
    if ([400, 401].includes(status) && ["invalid_grant", "invalid_client", "unauthorized_client"].includes(body.error)) {
      const again = await saved(true);                 // another shell process may have just reauthorized: if there is a newer one, use it and do not delete it
      if (again && again.refresh_token !== s.refresh_token) return refresh(again);
      await store.clear().catch(() => {});
      Object.assign(st, { saved: null, access: null, expiresAt: 0 });
      throw userError(body.error === "invalid_grant" ? GMSG.expired : GMSG.clientDisabled);
    }
    if (status !== 200 || !body.access_token) throw userError(GMSG.refreshFailed);
    Object.assign(st, { access: body.access_token, expiresAt: now() + (Number(body.expires_in) || 3600) * 1000 });
  }

  // gdoc_login: check first. If the stored authorization can still be exchanged for a token, do not open the auth page, one less chance of it opening in an AI app's built-in browser.
  // Only when it cannot (not authorized, expired, unreachable) start the local callback, open the auth page in the default browser and return without waiting for the click (MCP tools time out). Calling again while the page is open replaces the previous attempt
  self.login = async () => {
    if (!clientId) throw userError(GMSG.noClient);       // a shell packed without oauth_client.json: say so instead of opening a broken auth page
    const s = st.flow ? null : await saved(true);        // reread: another shell process may have just authorized
    // "already" only when every scope is granted: a sign-in from an older shell (doc scopes only) must be able to add the report ones
    if (s && SCOPES.every((x) => String(s.scope ?? "").split(/\s+/).includes(x))) {
      try { await refresh(s); return GMSG.already(st.saved?.email || s.email); }
      catch { /* expired (refresh already deleted the stored authorization) or unreachable: open the auth page as usual */ }
    }
    st.flow?.close(true);
    const verifier = randomBytes(48).toString("base64url");
    const challenge = createHash("sha256").update(verifier).digest("base64url");
    const state = randomBytes(24).toString("base64url");
    let settled = false, redirect = "", timer = null;
    const server = http.createServer(async (req, res) => {
      const u = new URL(req.url, "http://127.0.0.1");
      const reply = (status, title, body) => {
        res.writeHead(status, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
        res.end(page(title, body));                    // only hard-coded text and the email Google returned (escaped); URL parameters are never echoed back
      };
      if (u.pathname !== "/" || settled) return reply(404, "找不到", "這個網址不是這次授權用的。");
      if (!sameSecret(u.searchParams.get("state") ?? "", state)) {
        return reply(400, "授權沒有完成", "這不是這次授權的回應。請回到 Claude 再叫一次授權（gdoc_login）。");
      }
      settled = true;
      try {
        const code = u.searchParams.get("code");
        if (u.searchParams.get("error") || !code) {
          st.lastError = GMSG.denied;
          return reply(200, "沒有授權", "這次沒有按「允許」。要上稿請回到 Claude 再叫一次授權（gdoc_login）。");
        }
        const email = await exchange(code, verifier, redirect);
        reply(200, "授權完成", `已用 ${escapeHtml(email || "你的 e-info 帳號")} 授權讀 Google 文件。可以關掉這個分頁，回到 Claude 繼續。`);
      } catch (e) {
        st.lastError = e.user ? e.message : GMSG.exchangeFailed;
        reply(200, "授權沒有完成", escapeHtml(st.lastError));
      } finally {
        flow.close(false);
      }
    });
    const flow = {
      close(force) {
        clearTimeout(timer);
        server.close();
        if (force) server.closeAllConnections();
        if (st.flow === flow) st.flow = null;
      },
    };
    await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, "127.0.0.1", resolve); });
    redirect = `http://127.0.0.1:${server.address().port}`;
    timer = setTimeout(() => flow.close(true), loginTtlMs);
    timer.unref?.();
    flow.url = `${google.authUri}?${new URLSearchParams({ client_id: clientId, redirect_uri: redirect, response_type: "code",
      scope: SCOPES.join(" "), code_challenge: challenge, code_challenge_method: "S256", state,
      access_type: "offline", prompt: "consent" })}`;   // offline + consent: a refresh token is issued every time
    st.flow = flow;
    st.lastError = null;
    open(flow.url);
    let copied = false;
    try { copied = (await copy(flow.url)) === true; } catch { /* a failed copy only drops that sentence from the reply */ }
    const prev = await saved();
    return GMSG.loginOpened(prev?.email, prev ? lackingNames(prev.scope) : [], copied);
  };

  // Before calling a tool that needs the doc-reading token: returns the two values to add to the binary's environment. The refresh token never leaves the shell
  // need: the scopes this tool needs (the doc scopes by default); a sign-in from an older shell or with the report boxes unticked lacks the report ones
  self.tokenEnv = async (need = DOC_SCOPES) => {
    if (!clientId) throw userError(GMSG.noClient);       // before refresh: an invalid_client reply would delete the person's stored authorization
    const s = await saved();
    if (!s) throw userError(st.flow ? GMSG.pending : st.lastError ?? GMSG.notAuthorized);
    const granted = String(s.scope ?? "").split(/\s+/);
    const lack = need.filter((x) => !granted.includes(x));
    if (lack.length) {
      const msg = lack.some((x) => DOC_SCOPES.includes(x)) ? GMSG.scopeMissing : GMSG.reportMissing;
      throw userError(msg(lackingNames(s.scope), s.email));
    }
    if (!st.access || now() > st.expiresAt - REFRESH_MARGIN_MS) await refresh(s);
    return { GDOC_ACCESS_TOKEN: st.access, GDOC_ACCOUNT: st.saved?.email ?? "", GDOC_SCOPES: granted.join(" ") };
  };
  return self;
}

// ---------- Self-test (no external network): a local fake Google (auth page, token exchange, about, Drive, Docs) and a fake browser ----------
export const SUBMISSION_FOLDER = "1hLHqRPwVFs-UgNHz93ze20pFc04G45fd";   // the same constant as in submit_gdoc.py, used by the fake folder tree

export async function googleRig() {
  const codes = new Map(), refreshTokens = new Map(), access = new Set();
  const rig = { clientId: "test-client", clientSecret: "test-secret", mode: "allow", scopes: SCOPES.join(" "), email: "reporter@e-info.example",
    expiresIn: 3600, clientError: null, hits: [] };
  // Drive: id -> parents. One document inside the submission folder (one subfolder deep), one outside it, one with two parent folders of which one is in the submission folder, and two folders pointing at each other
  rig.tree = { DOCIN: ["SUB"], SUB: [SUBMISSION_FOLDER], [SUBMISSION_FOLDER]: ["TOP"], DOCOUT: ["OTHER"], OTHER: [],
    DOCTWO: ["HIDDEN", "SUB"], LOOPA: ["LOOPB"], LOOPB: ["LOOPA"], DOCLOOP: ["LOOPA"] };
  rig.docs = { DOCIN: { documentId: "DOCIN", title: "交稿區裡的稿", tabs: [] }, DOCOUT: { documentId: "DOCOUT", title: "交稿區外的稿", tabs: [] },
    DOCTWO: { documentId: "DOCTWO", title: "兩個父資料夾的稿", tabs: [] } };
  const issue = (withRefresh) => {
    const a = "ya29.fake-" + randomBytes(9).toString("hex");
    access.add(a);
    const out = { access_token: a, expires_in: rig.expiresIn, scope: rig.scopes, token_type: "Bearer" };
    if (withRefresh) { out.refresh_token = "1//fake-" + randomBytes(9).toString("hex"); refreshTokens.set(out.refresh_token, { revoked: false }); }
    return out;
  };
  const json = (res, status, obj) => { res.writeHead(status, { "content-type": "application/json" }); res.end(JSON.stringify(obj)); };
  const server = http.createServer(async (req, res) => {
    const u = new URL(req.url, "http://x");
    rig.hits.push(`${req.method} ${u.pathname}`);
    if (u.pathname === "/o/oauth2/auth") {             // auth page: after the user clicks Allow (or not), 302 back to the local callback
      const q = u.searchParams, redirect = q.get("redirect_uri") ?? "";
      const ok = q.get("client_id") === rig.clientId && q.get("response_type") === "code" && q.get("code_challenge_method") === "S256"
        && q.get("code_challenge") && /^http:\/\/127\.0\.0\.1:\d+$/.test(redirect) && q.get("access_type") === "offline"
        && q.get("prompt") === "consent" && SCOPES.every((s) => (q.get("scope") ?? "").split(" ").includes(s));
      if (!ok) return json(res, 400, { error: "invalid_request" });
      const back = new URLSearchParams({ state: rig.mode === "wrong-state" ? "不是這次的" : q.get("state") });
      if (rig.mode === "deny") back.set("error", "access_denied");
      else {
        const code = "4/fake-" + randomBytes(9).toString("hex");
        codes.set(code, { challenge: q.get("code_challenge"), redirect });
        back.set("code", code);
        back.set("scope", rig.scopes);
      }
      return res.writeHead(302, { location: `${redirect}/?${back}` }).end();
    }
    if (u.pathname === "/token" && req.method === "POST") {
      let raw = "";
      for await (const c of req) raw += c;
      const f = new URLSearchParams(raw);
      if (rig.clientError) return json(res, 401, { error: rig.clientError });
      if (f.get("client_id") !== rig.clientId || f.get("client_secret") !== rig.clientSecret) return json(res, 401, { error: "invalid_client" });
      if (f.get("grant_type") === "authorization_code") {
        const c = codes.get(f.get("code") ?? "");
        codes.delete(f.get("code") ?? "");               // an auth code can be exchanged only once
        const pkce = c && createHash("sha256").update(f.get("code_verifier") ?? "").digest("base64url") === c.challenge;
        if (!pkce || f.get("redirect_uri") !== c.redirect) return json(res, 400, { error: "invalid_grant" });
        return json(res, 200, issue(true));
      }
      if (f.get("grant_type") === "refresh_token") {
        const t = refreshTokens.get(f.get("refresh_token") ?? "");
        return !t || t.revoked ? json(res, 400, { error: "invalid_grant", error_description: "Token has been expired or revoked." })
          : json(res, 200, issue(false));
      }
      return json(res, 400, { error: "unsupported_grant_type" });
    }
    const bearer = (req.headers.authorization ?? "").replace(/^Bearer /, "");
    if (!access.has(bearer)) return json(res, 401, { error: { code: 401, message: "Request had invalid authentication credentials." } });
    if (u.pathname === "/drive/v3/about") return json(res, 200, { user: { emailAddress: rig.email } });
    let m = u.pathname.match(/^\/drive\/v3\/files\/([^/]+)$/);
    if (m) {
      const id = decodeURIComponent(m[1]);
      if (u.searchParams.get("supportsAllDrives") !== "true" || !(id in rig.tree)) return json(res, 404, { error: { code: 404 } });
      return json(res, 200, { id, parents: rig.tree[id] });
    }
    m = u.pathname.match(/^\/v1\/documents\/([^/]+)$/);
    if (m && rig.docs[decodeURIComponent(m[1])]) return json(res, 200, rig.docs[decodeURIComponent(m[1])]);
    return json(res, 404, { error: { code: 404 } });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  rig.base = `http://127.0.0.1:${server.address().port}`;
  rig.google = { authUri: `${rig.base}/o/oauth2/auth`, tokenUri: `${rig.base}/token`, apiBase: rig.base };
  rig.revoke = (token) => {                            // revoke: the refresh token and all access tokens become invalid together (the user revokes this app on the account page)
    for (const [k, v] of refreshTokens) if (!token || k === token) v.revoked = true;
    access.clear();
  };
  rig.expireAccess = () => access.clear();             // access token expiry
  rig.browse = async (url) => {                        // fake browser: open the auth page, follow the 302 to the local callback, and return the callback page's text
    const r = await fetch(url, { redirect: "manual" });
    const loc = r.headers.get("location");
    if (!loc) return { status: r.status, text: await r.text() };
    const back = await fetch(loc);
    return { status: back.status, text: await back.text() };
  };
  rig.close = () => { server.closeAllConnections(); return new Promise((r) => server.close(r)); };
  return rig;
}

export async function selftest() {
  const fail = (why) => { throw new Error("gdoc_auth selfcheck failed: " + why); };
  const expect = (cond, why) => { if (!cond) fail(why); };
  const rejects = async (p, want, why) => {
    const msg = await p.then(() => null, (e) => e.message);
    expect(msg !== null && msg.includes(want), `${why}：該擋沒擋或訊息不對（${msg}）`);
  };
  const rig = await googleRig();
  const tmp = await fsp.mkdtemp(path.join(os.tmpdir(), "einfo-gdoc-auth-"));
  let clock = Date.now();
  const opened = [], clipped = [];                      // the fake clipboard: the real one is never touched
  const mk = (name, opts = {}) => createGdocAuth({ store: fileStore(path.join(tmp, name + ".json")), clientId: rig.clientId,
    clientSecret: rig.clientSecret, google: rig.google, open: (u) => opened.push(u), copy: async (t) => { clipped.push(t); return true; },
    now: () => clock, ...opts });
  try {
    // Not authorized yet: a fixed message is returned before calling the tool
    const a = mk("a");
    await rejects(a.tokenEnv(), "還沒授權讀 Google 文件", "還沒授權");
    // A shell packed without oauth_client.json: both tools say so and no auth page opens
    const nc = mk("nc", { clientId: "" });
    await rejects(nc.login(), "少了 Google 授權設定", "沒有用戶端設定（login）");
    await rejects(nc.tokenEnv(), "少了 Google 授權設定", "沒有用戶端設定（tokenEnv）");
    expect(opened.length === 0, "沒有用戶端設定時不開授權頁");
    // Return once the auth page is open (without waiting for the click); the auth URL carries PKCE (S256), state, offline and consent, and both scopes, with the callback on 127.0.0.1
    const said = await a.login();
    const url = new URL(opened.at(-1));
    // The reply carries no URL (ChatGPT turns it into a link that opens in the app's built-in browser); if the page did not open, ask the user to call again
    expect(!/https?:/.test(said) && said.includes("再叫一次 gdoc_login")
      && url.searchParams.get("code_challenge_method") === "S256" && url.searchParams.get("state")
      && url.searchParams.get("access_type") === "offline" && url.searchParams.get("prompt") === "consent"
      && /^http:\/\/127\.0\.0\.1:\d+$/.test(url.searchParams.get("redirect_uri")) && url.searchParams.get("scope") === SCOPES.join(" "),
      "授權網址的參數");
    // The address goes on the clipboard, not into the reply; if the copy fails the reply just omits that sentence and the login still proceeds
    expect(clipped.at(-1) === opened.at(-1) && said.includes("複製到剪貼簿"), "授權網址要複製到剪貼簿，回覆要說：" + said);
    await rejects(a.tokenEnv(), "還沒完成", "授權頁開著還沒按");
    // A callback with the wrong state is rejected (another program hitting the local port with a fake code), and this authorization keeps waiting
    const bad = await fetch(`${url.searchParams.get("redirect_uri")}/?state=x&code=4/假的`);
    expect(bad.status === 400 && a.state.flow, "state 不對要擋，授權照樣等");
    const done = await rig.browse(opened.at(-1));
    expect(done.text.includes("授權完成") && done.text.includes("reporter@e-info.example") && !a.state.flow, "按允許之後的回呼頁：" + done.text);
    const env1 = await a.tokenEnv();
    expect(env1.GDOC_ACCESS_TOKEN.startsWith("ya29.fake-") && env1.GDOC_ACCOUNT === "reporter@e-info.example"
      && Object.keys(env1).join() === "GDOC_ACCESS_TOKEN,GDOC_ACCOUNT,GDOC_SCOPES" && env1.GDOC_SCOPES === SCOPES.join(" "),
      "傳給 binary 的只有存取權杖、信箱與授權範圍");
    const saved = JSON.parse(await fsp.readFile(path.join(tmp, "a.json"), "utf8"));
    expect(saved.refresh_token.startsWith("1//fake-") && saved.email === "reporter@e-info.example" && !("access_token" in saved),
      "存的是 refresh token，存取權杖只在記憶體");
    expect(!JSON.stringify(said).includes(saved.refresh_token) && !said.includes(env1.GDOC_ACCESS_TOKEN), "回覆不帶權杖");
    // An expired access token is refreshed automatically (not refreshed before it is due)
    expect((await a.tokenEnv()).GDOC_ACCESS_TOKEN === env1.GDOC_ACCESS_TOKEN, "還沒到期不該換");
    clock += 56 * 60_000;
    rig.expireAccess();
    const env2 = await a.tokenEnv();
    expect(env2.GDOC_ACCESS_TOKEN !== env1.GDOC_ACCESS_TOKEN, "快到期要換新的存取權杖");
    // A restarted shell (new process) reads the stored authorization and exchanges for an access token directly
    const a2 = mk("a");
    expect((await a2.tokenEnv()).GDOC_ACCOUNT === "reporter@e-info.example", "重開殼讀得到存的授權");
    // When already authorized, gdoc_login returns "already authorized" with the account and does not open the auth page
    const before = opened.length, again = await a2.login();
    expect(again.includes("已經授權") && again.includes("reporter@e-info.example") && opened.length === before && !a2.state.flow,
      "已授權時不開授權頁：" + again);
    // After revocation it returns "authorization expired" and deletes the stored authorization; reauthorizing restores it
    rig.revoke();
    clock += 56 * 60_000;
    await rejects(a.tokenEnv(), "授權失效", "撤銷之後");
    expect(await fileStore(path.join(tmp, "a.json")).load() === null, "失效的授權要刪掉");
    await rejects(a.tokenEnv(), "還沒授權", "刪掉之後要請人重新授權");
    await a.login();
    expect((await rig.browse(opened.at(-1))).text.includes("授權完成"), "重新授權");
    expect((await a.tokenEnv()).GDOC_ACCESS_TOKEN.startsWith("ya29.fake-"), "重新授權之後恢復");
    // Two shell processes share one authorization. b reads the old one first; after the old one is invalidated on Google's side, a reauthorizes (the page opens only when the exchange fails);
    // when b hits the expiry it rereads, uses the new one and does not delete it
    const b = mk("a");
    await b.tokenEnv();
    const oldRefresh = (await fileStore(path.join(tmp, "a.json")).load()).refresh_token;
    rig.revoke(oldRefresh);
    clock += 56 * 60_000;
    await a.login();
    await rig.browse(opened.at(-1));
    expect((await b.tokenEnv()).GDOC_ACCESS_TOKEN.startsWith("ya29.fake-"), "另一個殼重新授權過，要用新的");
    expect((await fileStore(path.join(tmp, "a.json")).load())?.refresh_token !== oldRefresh, "新的授權不能被刪掉");
    // Allow not clicked, a scope not ticked, no callback within 10 minutes, and calling again replacing the previous attempt
    const c = mk("c");
    rig.mode = "deny";
    await c.login();
    expect((await rig.browse(opened.at(-1))).text.includes("沒有授權"), "沒按允許的回呼頁");
    await rejects(c.tokenEnv(), "沒有完成", "沒按允許之後叫工具");
    rig.mode = "allow";
    rig.scopes = SCOPES[0];
    await c.login();
    expect((await rig.browse(opened.at(-1))).text.includes("少勾了權限"), "少勾權限的回呼頁");
    await rejects(c.tokenEnv(), "少勾了權限", "少勾權限之後叫工具");
    expect(await fileStore(path.join(tmp, "c.json")).load() === null, "少勾權限不存");
    rig.scopes = DOC_SCOPES.join(" ");                  // spec 013: the report boxes left unticked
    const nocopy = mk("nocopy", { copy: async () => { throw new Error("no clipboard"); } });
    const saidNo = await nocopy.login();
    expect(!saidNo.includes("剪貼簿") && !/https?:/.test(saidNo) && nocopy.state.flow && opened.at(-1).startsWith(rig.google.authUri),
      "複製失敗時回覆不提剪貼簿，授權照樣開：" + saidNo);
    nocopy.state.flow.close(true);
    const rep = mk("rep");
    await rep.login();
    await rig.browse(opened.at(-1));
    const docOnly = await rep.tokenEnv();
    expect(docOnly.GDOC_ACCESS_TOKEN.startsWith("ya29.fake-"), "只勾文件權限也能上稿");
    expect(!docOnly.GDOC_SCOPES.split(" ").includes(DRIVE_READ), "沒勾下載權限時，傳給上稿程式的範圍裡沒有它（spec 016）");
    await rejects(rep.tokenEnv(REPORT_SCOPES), "還沒授權查報表", "沒勾報表權限就叫報表工具");
    // The message names exactly the three missing permissions (not the two granted ones) and the account
    const lackMsg = await rep.tokenEnv(REPORT_SCOPES).then(() => "", (e) => e.message);
    expect(["下載雲端硬碟檔案", "查 GA 報表", "查 Search Console 報表"].every((n) => lackMsg.includes(n))
      && !lackMsg.includes("讀 Google 文件") && !lackMsg.includes("看雲端硬碟檔案資訊") && lackMsg.includes("reporter@e-info.example"),
      "缺的權限與帳號：" + lackMsg);
    rig.scopes = SCOPES.join(" ");
    const saidLack = await rep.login();                 // the sign-in page opens again, and the reply says what the stored authorization lacks
    expect(saidLack.includes("reporter@e-info.example") && saidLack.includes("還缺「下載雲端硬碟檔案」「查 GA 報表」「查 Search Console 報表」"),
      "再登入時說缺什麼：" + saidLack);
    await rig.browse(opened.at(-1));
    expect((await rep.tokenEnv(REPORT_SCOPES)).GDOC_ACCESS_TOKEN.startsWith("ya29.fake-"), "全部勾選之後能查報表");
    expect((await rep.tokenEnv()).GDOC_SCOPES.split(" ").includes(DRIVE_READ), "全部勾選之後上稿程式拿得到下載權限");
    const d = mk("d", { loginTtlMs: 50 });
    await d.login();
    const stale = opened.at(-1);
    await new Promise((r) => setTimeout(r, 120));
    expect(!d.state.flow && (await rig.browse(stale).then(() => "還收", () => "關了")) === "關了", "10 分鐘沒回呼要關掉");
    await rejects(d.tokenEnv(), "還沒授權", "逾時之後");
    const e = mk("e");
    await e.login();
    const first = opened.at(-1);
    await e.login();
    expect((await rig.browse(first).then(() => "還收", () => "關了")) === "關了"
      && (await rig.browse(opened.at(-1))).text.includes("授權完成"), "再叫一次要蓋掉前一次");
    // Client deleted or disabled (kill switch): delete the stored authorization and return a fixed message; also the case where Google is unreachable
    rig.clientError = "invalid_client";
    clock += 56 * 60_000;
    await rejects(e.tokenEnv(), "被停用", "用戶端被停用");
    rig.clientError = null;
    const f = mk("f", { google: { ...rig.google, tokenUri: "http://127.0.0.1:9/token" } });
    await f.login();
    expect((await rig.browse(opened.at(-1))).text.includes("連不上 Google"), "連不上 Google 的回呼頁");
    // Protected store: on Windows DPAPI encryption and decryption really run once; on Mac the Keychain runs under a different service name and is deleted afterwards
    const probe = { refresh_token: "1//自測用的值-" + randomBytes(6).toString("hex"), email: "x@e-info.example" };
    const real = process.platform === "win32" ? dpapiStore(path.join(tmp, "google-token.dpapi"))
      : process.platform === "darwin" ? keychainStore("einfo-editor-assistant.selftest") : null;
    if (real) {
      await real.save(probe);
      if (process.platform === "win32") {
        expect(!(await fsp.readFile(path.join(tmp, "google-token.dpapi"), "utf8")).includes("自測用的值"), "DPAPI 的密文看得到原文");
      }
      expect((await real.load())?.refresh_token === probe.refresh_token, "保護區存進去讀不回來");
      await real.clear();
      expect(await real.load() === null, "保護區刪不掉");
    }
  } finally {
    await rig.close();
    await fsp.rm(tmp, { recursive: true, force: true }).catch(() => {});
  }
}
