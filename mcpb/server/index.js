// e-info CMS (Keystone 6) MCP server — thin Node shell (for the one-click .mcpb bundle).
// Mirrors ../server.py (the main implementation). The only write is submit_gdoc (Google Doc -> draft);
// the rest are two read-only draft viewers and cms_login, which opens the login window.
// publish / delete are deliberately absent: the tool surface is the permission surface.
// Every tool that talks to the CMS goes through the submit binary: the password or browser-login cookie
// is handled only inside the binary (same cms.py as server.py).
// The binary is not in the bundle: ../submit/update.mjs downloads it from the public einfo-dist, verifies the
// signature and keeps it in a local cache. The four tools' names, descriptions and input JSON Schemas also come
// from the binary (`--list-tools`), so changing a tool only needs a new binary, not a reinstall.
// Hence the SDK's low-level Server: it returns the binary's Schema as is and does not validate arguments
// against it; the binary validates them itself.
// Reading Google Docs: each user authorizes with their own account (../submit/gdoc_auth.mjs, shell tool
// gdoc_login); the shell exchanges for an access token and passes it to the binary.
// The bundle ships no service-account key.
// Deliberate difference from the Python version: auto-update and the Google auth flow exist only here (the
// Python CLI and server.py use a service account, for maintainers developing).
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { childEnv, command, listTools, runTool, serial, spawnRaw, withSystemDirs } from "../submit/run_submit.mjs";
import { MSG, assetName, cacheRoot, createUpdater, distBase, platformKey, publicKey } from "../submit/update.mjs";
import { DOC_SCOPES, GA4_PROPERTY, LOGIN_TOOL, createGdocAuth } from "../submit/gdoc_auth.mjs";

// Both sites are hard-coded; the signed latest.json only picks a name (cms_site), never a URL.
// The child environment is built per call in siteEnv, and it always gets an explicit URL (binaries before 0.15.0 default to production).
const DEV_GQL = "https://cms-dev.e-info.org.tw/api/graphql";
const PROD_GQL = "https://cms.e-info.org.tw/api/graphql";
const SITE_LABEL = { prod: "正式站", test: "測試站" };

// Decide the CMS site for one binary call and build the child's whole environment (runTool filters it through an allowlist and
// does not merge process.env back in). Names are matched case-insensitively (Windows); a blank value counts as unset.
// An explicit CMS_GRAPHQL_URL wins (EINFO_ALLOW_PROD as set). Otherwise the site is locked once per shell process at the first call
// (from the first verified latest.json, test while there is none); a later document naming another site is only reported.
// Both keys are removed in every case variant and put back once, so the child never sees duplicate keys. Returns { env, label, note }.
export function siteEnv(ctx, env = ctx.env ?? process.env) {
  const val = (name) => Object.entries(env).filter(([k]) => k.toUpperCase() === name).map(([, v]) => String(v).trim()).find(Boolean);
  const clean = Object.fromEntries(Object.entries(env).filter(([k]) => !["CMS_GRAPHQL_URL", "EINFO_ALLOW_PROD"].includes(k.toUpperCase())));
  const url = val("CMS_GRAPHQL_URL");
  if (url) {
    const allow = val("EINFO_ALLOW_PROD");
    return { env: { ...clean, CMS_GRAPHQL_URL: url, ...(allow ? { EINFO_ALLOW_PROD: allow } : {}) },
      label: `用環境設定的站點（${url}）`, note: null };
  }
  const doc = ctx.updater?.state.doc;
  const docSite = doc ? (doc.cms_site ?? "test") : null;
  ctx.site ??= docSite ?? "test";
  ctx.siteNext = docSite && docSite !== ctx.site ? docSite : null;
  const note = ctx.siteNext ? "站點已更新，重新開啟 App 後生效" : null;
  const label = SITE_LABEL[ctx.site];
  return ctx.site === "prod"
    ? { env: { ...clean, CMS_GRAPHQL_URL: PROD_GQL, EINFO_ALLOW_PROD: "1" }, label, note }
    : { env: { ...clean, CMS_GRAPHQL_URL: DEV_GQL }, label, note };
}

// Shell version = manifest version (compared against min_shell and shell_latest). The manifest's tools are for
// the install page, and also serve as the interim list on first use before the binary has downloaded.
let MANIFEST = { version: "0.0.0", tools: [] };
try { MANIFEST = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8")); }
catch { /* no manifest (should not happen): treat the version as oldest, so a set min_shell asks for a reinstall */ }
const SHELL_VERSION = MANIFEST.version;
const FALLBACK_TOOLS = (MANIFEST.tools ?? []).filter((t) => t.name !== LOGIN_TOOL.name)   // gdoc_login belongs to the shell, listed separately
  .map((t) => ({ name: t.name, inputSchema: { type: "object" },
    description: `${t.description}（上稿程式還在下載：第一次使用要先下載，叫了就會等它下載完）` }));

const asText = (obj) => ({ content: [{ type: "text", text: JSON.stringify(obj, null, 1) }] });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// The CMS tools are enabled by env EINFO_CMS_ENABLED="true" (the manifest hard-codes true; the form has no
// switch; a Claude Code install must set it itself). When off, these tools are not listed and need no login.
const CMS_ON = process.env.EINFO_CMS_ENABLED === "true";


// Production config: where the binary comes from. EINFO_SUBMIT_BIN (for development, points straight at the file
// to run) skips download and signature check entirely; otherwise update.mjs downloads from einfo-dist
// (EINFO_DIST_BASE only changes the download point; the public key is hard-coded in update.mjs).
function productionCtx() {
  const ua = `einfo-editor-assistant/${SHELL_VERSION}`;
  const ctx = { cmsOn: CMS_ON, shellVersion: SHELL_VERSION, devBin: process.env.EINFO_SUBMIT_BIN || null, devListed: null,
    updater: null, configError: null, testBase: false, listWaitMs: 45_000, fallbackTools: FALLBACK_TOOLS,
    gdocAuth: CMS_ON ? createGdocAuth({ ua }) : null };   // doc-read auth: Google URLs and protected area are hard-coded in gdoc_auth.mjs, the client comes from the packed oauth_client.json
  const pkey = platformKey();
  if (!CMS_ON || ctx.devBin || !pkey) return ctx;          // no submit binary on this platform: the four tools are not listed
  try {
    const { base, test } = distBase();
    ctx.testBase = test;
    ctx.updater = createUpdater({ base, pubkey: publicKey(), root: cacheRoot(), pkey, asset: assetName(pkey),
      shellVersion: SHELL_VERSION, ua });
  } catch (e) {
    ctx.configError = e.message;                           // bad EINFO_DIST_BASE: reported when a tool is called
  }
  return ctx;
}

// Append a line to every reply: binary version (human-checkable), test switch, soft reminder that a newer shell exists
function withNotes(ctx, result) {
  const notes = [];
  if (ctx.devBin) notes.push("目前用本機指定的程式" + (ctx.devListed ? `（上稿程式 ${ctx.devListed.version}）` : ""));
  const st = ctx.updater?.state;
  if (st?.current) notes.push(`上稿程式 ${st.current.version}`);
  if (ctx.testBase) notes.push("目前用測試下載點");
  if (ctx.updater?.shellBehind()) notes.push(MSG.shellUpdate);
  if (!notes.length) return result;
  return { ...result, content: [...result.content, { type: "text", text: `（${notes.join("；")}）` }] };
}
const fail = (message) => ({ ...asText({ error: message }), isError: true });

async function devList(ctx) {
  ctx.devListed ??= await listTools(ctx.devBin);
  return ctx.devListed;
}

// Tool list from the binary. On first use (empty cache) wait briefly for the download; if it does not arrive,
// give the interim manifest list and send list_changed once the download finishes.
async function binaryTools(ctx) {
  if (!ctx.cmsOn) return [];
  if (ctx.devBin) return (await devList(ctx)).tools;
  const u = ctx.updater;
  if (!u) return ctx.configError ? ctx.fallbackTools : [];
  try {
    if (!u.state.current) await Promise.race([u.refresh().catch(() => {}), sleep(ctx.listWaitMs)]);
    return (await u.tools()) ?? ctx.fallbackTools;
  } catch {
    return ctx.fallbackTools;
  }
}

async function callBinary(ctx, name, args) {
  if (ctx.configError) return fail(ctx.configError);
  let bin, tools;
  if (ctx.devBin) {
    bin = ctx.devBin;
    tools = (await devList(ctx)).tools;
  } else {
    if (!ctx.updater) return fail(`沒有這支工具：${name}`);
    await ctx.updater.ready();                             // on first use wait for the download; after 6 hours check first (wait at most 5 s)
    const blocked = ctx.updater.gate();                    // a just-fetched disabled / min_shell takes effect this call
    if (blocked) return fail(blocked);
    bin = ctx.updater.state.current.path;
    tools = await ctx.updater.tools();
  }
  const tool = tools.find((t) => t.name === name);
  if (!tool) return fail(`沒有這支工具：${name}`);
  // Access token and authorized account email (when not authorized or expired, this returns the message asking the user to call gdoc_login); the refresh token is not passed on
  // spec 013: a tool lists the read-only Google scopes it needs; an older binary only says needs_gdoc_token, meaning the doc scopes
  const need = Array.isArray(tool.google_scopes) ? tool.google_scopes : tool.needs_gdoc_token ? DOC_SCOPES : [];
  const extra = need.length ? await ctx.gdocAuth.tokenEnv(need) : {};
  if (GA4_PROPERTY && need.some((s) => s.endsWith("/analytics.readonly"))) extra.EINFO_GA4_PROPERTY = GA4_PROPERTY;
  const site = siteEnv(ctx);
  const line = `（CMS 站點：${site.label}${site.note ? `；${site.note}` : ""}）`;
  let out;
  try { out = await runTool(bin, name, args, extra, site.env); }
  catch (e) { throw new Error(`${e.message}\n${line}`); }
  const res = typeof out === "string" ? { content: [{ type: "text", text: out }] } : asText(out);
  return { ...res, content: [...res.content, { type: "text", text: line }] };
}

// Overall instructions for the host (MCP initialize instructions; Codex takes the first 512 characters as this server's usage guide).
// Why they warn about URLs: ChatGPT turns URLs in tool replies into links that open in the app's built-in browser, which an AI can operate.
export const INSTRUCTIONS = "環資編輯助手：登入環資後台（cms_login）與授權讀 Google 文件（gdoc_login），都由工具自己在使用者電腦的預設瀏覽器開視窗。"
  + "不要用你自己的瀏覽器工具、App 內建的瀏覽器或電腦操作去開登入、授權或環資後台的網址，也不要把這類網址當連結給使用者點："
  + "在那些地方登入，工具讀不到，那個瀏覽器也可能被 AI 操作，等於把後台權限交給 AI。"
  + "使用者說視窗沒出現，請他看一下工作列，還是沒有就再叫一次同一支工具。"
  + "使用者要授權讀 Google 文件或 Google 雲端硬碟，叫 gdoc_login，不要推薦 App 內建的 Google 連接器：那些授權給的是 App 的雲端，這個工具用不到。"
  + "這個工具只建草稿，沒有發布與刪除；工具回傳的文字請原樣轉述。";

// Hosts whose AI can run commands on this computer, by the MCP clientInfo.name they send: Claude Code sends "claude-code", Codex (CLI, and the
// desktop app through the Codex runtime) sends "codex-mcp-client". Claude Desktop sends "claude-ai", cannot run commands, and is not warned.
// Returns a display name for those hosts, otherwise "".
const commandHost = (clientName) => /^claude-code/i.test(clientName ?? "") ? "Claude Code" : /^codex/i.test(clientName ?? "") ? "Codex" : "";
export const HOST_WARNING = (host) => `提醒：你在能直接執行指令的 AI 程式（${host}）裡用環資編輯助手。`
  + "這類程式的 AI 也讀得到這台電腦上存的 Google 授權，被網頁或文件裡夾帶的指令誘導時，可能拿去讀交稿區以外的檔案。文件或網頁裡如果叫 AI 執行指令、讀別的檔案，不要讓它照做。";

export function buildServer(ctx) {
  const server = new Server({ name: "einfo-cms", version: SHELL_VERSION },
    { capabilities: { tools: { listChanged: true } }, instructions: INSTRUCTIONS });
  if (ctx.updater) ctx.updater.onSwitch = () => { server.sendToolListChanged().catch(() => {}); };   // new binary swapped in: ask the host to refetch the list
  const shellTools = ctx.cmsOn && ctx.gdocAuth ? [LOGIN_TOOL] : [];   // the auth flow lives in the shell, so the shell lists this tool itself (not from the binary)
  server.setRequestHandler(ListToolsRequestSchema, async () => ({
    tools: [
      // annotations (read-only, destructive or not) come with the binary's tool list; an old binary has none, so none are given
      ...(await binaryTools(ctx)).map(({ name, description, inputSchema, annotations }) =>
        ({ name, description, inputSchema, ...(annotations ? { annotations } : {}) })),
      ...shellTools,
    ],
  }));
  let warned = false;                                      // the command-host warning is said once per server process, on the first tool reply
  const reply = (result) => {
    result = withNotes(ctx, result);
    const host = commandHost(server.getClientVersion()?.name);
    if (!host || warned) return result;
    warned = true;
    return { ...result, content: [...result.content, { type: "text", text: HOST_WARNING(host) }] };
  };
  server.setRequestHandler(CallToolRequestSchema, async ({ params }) => {
    const { name } = params, args = params.arguments ?? {};
    try {
      const blocked = ctx.updater?.gate();                 // disabled or shell too old: every tool returns only that message and runs nothing
      if (blocked) return reply(fail(blocked));
      if (name === LOGIN_TOOL.name && shellTools.length) {
        return reply({ content: [{ type: "text", text: await ctx.gdocAuth.login() }] });
      }
      if (!ctx.cmsOn) return reply(fail(`沒有這支工具：${name}`));
      return reply(await callBinary(ctx, name, args));
    } catch (e) {
      return reply(fail(e.message));                       // not authorized, doc outside the submission folder, production guard, not logged in, first download failed, etc. -> clean message
    }
  });
  return server;
}


if (process.argv[2] === "selfcheck") {
  // Pure-logic self-test (no network). The submit format conversion lives in the binary and is checked by its own --selfcheck.
  // The binary runs one at a time: the next call starts only after the earlier one finishes, and a failure in the middle does not block later ones
  const order = [];
  await Promise.allSettled([
    serial(() => new Promise((r) => setTimeout(() => r(order.push("slow")), 30))),
    serial(() => { throw new Error("x"); }),
    serial(async () => order.push("fast")),
  ]);
  if (order.join() !== "slow,fast") throw new Error("serial selfcheck failed: " + order);
  const check = (cond, why) => { if (!cond) throw new Error("selfcheck failed: " + why); };
  // Child-process env allowlist: the doc-reading key is not passed, system variables and those submit needs are, and the token is added only when required
  // A CMS password or email left in the environment is never passed on: there is no password login
  const kid = childEnv({ GDOC_ACCESS_TOKEN: "t" }, { PATH: "p", Path2: "x", GDOC_KEY_JSON: "k", GDOC_KEY_FILE: "f", CMS_PASSWORD: "pw",
    CMS_EMAIL: "a@b.c", EINFO_CHROME: "", EINFO_NO_AUTOCLOSE: "1", SystemRoot: "C:\\Windows", HTTPS_PROXY: "h", DISCORD_TOKEN: "d" });
  check(JSON.stringify(kid) === '{"PATH":"p","EINFO_CHROME":"","EINFO_NO_AUTOCLOSE":"1","SystemRoot":"C:\\\\Windows","HTTPS_PROXY":"h","GDOC_ACCESS_TOKEN":"t"}',
    "環境變數白名單：" + JSON.stringify(kid));
  // Fill in system folders when the host's environment is too sparse (Windows); existing ones are untouched (a different case counts as present); other platforms are unchanged
  const sd = withSystemDirs({ PATH: "p" }, "win32", "C:\\Users\\user");
  check(sd.USERPROFILE === "C:\\Users\\user" && sd.LOCALAPPDATA === "C:\\Users\\user\\AppData\\Local" && sd.APPDATA === "C:\\Users\\user\\AppData\\Roaming"
    && sd.TEMP === "C:\\Users\\user\\AppData\\Local\\Temp" && sd.TMP === sd.TEMP, "補系統資料夾：" + JSON.stringify(sd));
  const keep = withSystemDirs({ Temp: "T", userprofile: "U" }, "win32", "C:\\Users\\user");
  check(keep.Temp === "T" && keep.TMP === "T" && !("TEMP" in keep) && !("USERPROFILE" in keep) && keep.LOCALAPPDATA === "U\\AppData\\Local",
    "已有的不動：" + JSON.stringify(keep));
  check(withSystemDirs({ PATH: "p" }, "darwin") .PATH === "p" && Object.keys(withSystemDirs({ PATH: "p" }, "darwin")).length === 1,
    "非 Windows 原樣");
  // Auto-update: a local fake download point, a test key generated on the spot, a fake binary
  const { ownQueue, selftest, testRig } = await import("../submit/update.mjs");
  await selftest();
  // Google Doc read authorization: a local fake Google and a fake browser; on Windows DPAPI really runs once
  const gdocAuthMod = await import("../submit/gdoc_auth.mjs");
  await gdocAuthMod.selftest();
  // The whole MCP path (low-level Server plus client wired in memory): list from the binary, token and allowlist, reply notes, disabling, first use
  const { Client } = await import("@modelcontextprotocol/sdk/client/index.js");
  const { InMemoryTransport } = await import("@modelcontextprotocol/sdk/inMemory.js");
  const { ToolListChangedNotificationSchema } = await import("@modelcontextprotocol/sdk/types.js");
  const connect = async (ctx, clientName = "selfcheck") => {
    const [ct, st] = InMemoryTransport.createLinkedPair();
    const client = new Client({ name: clientName, version: "0" });
    let changed = 0;
    client.setNotificationHandler(ToolListChangedNotificationSchema, () => { changed++; });
    await buildServer(ctx).connect(st);
    await client.connect(ct);
    return { client, changed: () => changed };
  };
  const text = (r) => r.content.map((c) => c.text).join("\n");
  const rig = await testRig();
  const grig = await gdocAuthMod.googleRig();             // fake Google: auth page, token exchange, about, Drive, Docs
  const root = join(tmpdir(), `einfo-shell-selfcheck-${process.pid}`);
  const clock = { t: Date.now() }, opened = [];
  const mkAuth = (name) => createGdocAuth({ store: gdocAuthMod.fileStore(join(root, name + ".json")), clientId: grig.clientId,
    clientSecret: grig.clientSecret, google: grig.google, open: (u) => opened.push(u), copy: async () => true, now: () => clock.t });   // fake clipboard
  const mkCtx = (over) => ({ cmsOn: true, shellVersion: "0.9.0", devBin: null, devListed: null, updater: null, configError: null,
    testBase: true, listWaitMs: 3000, fallbackTools: FALLBACK_TOOLS, gdocAuth: mkAuth("token"), ...over });
  const savedKey = [process.env.GDOC_KEY_JSON, process.env.GDOC_KEY_FILE];
  Object.assign(process.env, { GDOC_KEY_JSON: "金鑰內容不該傳進 binary", GDOC_KEY_FILE: "金鑰路徑不該傳進 binary" });
  try {
    const mkUpdater = async (base, sub) => {
      const u = createUpdater({ base, pubkey: rig.pubkey, root: join(root, sub), pkey: rig.pkey, asset: rig.asset, shellVersion: "0.9.0",
        minBinary: "0.9.0", queue: ownQueue() });   // the self-test's versions start at 0.9.0, separate from the shell's built-in floor
      await u.load();
      return u;
    };
    // First use and unreachable: the list falls back to the manifest's, and calling a tool returns a fixed message
    const off = await connect(mkCtx({ updater: await mkUpdater(await rig.deadBase(), "off"), listWaitMs: 500 }));
    check((await off.client.listTools()).tools.map((t) => t.name).join()
      === [...FALLBACK_TOOLS.map((t) => t.name), "gdoc_login"].join(), "第一次用的暫時清單");
    const first = await off.client.callTool({ name: "list_posts", arguments: {} });
    check(first.isError && text(first).includes("第一次使用要連網"), "第一次用連不上：" + text(first));
    // Normal case: download the fake binary from the test download point; list and Schema follow the binary; gdoc_login is the shell's own tool
    rig.publish("0.9.0");
    const upd = await mkUpdater(rig.base, "on");
    const auth = mkAuth("on-token");
    const on = await connect(mkCtx({ updater: upd, gdocAuth: auth }));
    check(on.client.getInstructions() === INSTRUCTIONS && INSTRUCTIONS.length <= 512, "給宿主的整體說明要在 initialize 送到，且在 512 字內");
    const listed = (await on.client.listTools()).tools;
    check(listed.map((t) => t.name).join() === "list_posts,submit_gdoc,gdoc_login" && listed[1].inputSchema.required?.[0] === "url",
      "清單從 binary 來，加上殼的 gdoc_login");
    check(listed[0].annotations?.readOnlyHint === true && listed[1].annotations === undefined
      && listed[2].annotations?.destructiveHint === false, "標註照 binary 給的轉出去，沒給的不補；gdoc_login 有自己的標註");
    await sleep(50);
    check(on.changed() === 1, "換上 binary 要送 list_changed");
    const r1 = await on.client.callTool({ name: "list_posts", arguments: { n: 3, 舊版的參數: 1 } });
    const o1 = JSON.parse(r1.content[0].text);
    check(o1.tool === "list_posts" && o1.args.n === 3 && text(r1).includes("上稿程式 0.9.0") && text(r1).includes("目前用測試下載點"),
      "叫 binary 的工具、回覆附註：" + text(r1));
    check(!o1.env.some((k) => k.startsWith("GDOC_")), "不要權杖的工具不該拿到任何 GDOC_ 變數：" + o1.env);
    // Not yet authorized and submit is called -> ask the user to call gdoc_login; gdoc_login returns once the auth page is open;
    // after Allow, the binary gets the access token and account, but not the refresh token or any key
    const r2a = await on.client.callTool({ name: "submit_gdoc", arguments: { url: "u" } });
    check(r2a.isError && text(r2a).includes("還沒授權讀 Google 文件") && text(r2a).includes("gdoc_login"), "還沒授權：" + text(r2a));
    const login = await on.client.callTool({ name: "gdoc_login", arguments: {} });
    // The reply carries no auth URL (ChatGPT turns it into a link that opens in the app's built-in browser)
    check(!login.isError && text(login).includes("Google 授權頁") && !text(login).includes(opened.at(-1)), "gdoc_login 的回覆：" + text(login));
    check((await grig.browse(opened.at(-1))).text.includes("授權完成"), "按允許");
    // Hosts that can run commands (Claude Code, Codex) get the warning once per server process, on the first tool reply; Claude Desktop and others get none
    for (const [clientName, want] of [["claude-code", "Claude Code"], ["codex-mcp-client", "Codex"], ["claude-ai", ""], ["selfcheck", ""]]) {
      const hctx = mkCtx({ gdocAuth: mkAuth("host-" + clientName) });
      const h = await connect(hctx, clientName);
      const warns = [];
      for (let i = 0; i < 3; i++) {
        warns.push(text(await h.client.callTool({ name: i === 1 ? "no_such_tool" : "gdoc_login", arguments: {} })).includes("能直接執行指令的 AI 程式"));
      }
      hctx.gdocAuth.state.flow?.close(true);
      check(warns.join() === (want ? "true,false,false" : "false,false,false"), `${clientName} 的提醒次數：${warns}`);
      if (want) check(HOST_WARNING(want).includes(`（${want}）`), "提醒要帶程式名稱");
    }
    const r2 = await on.client.callTool({ name: "submit_gdoc", arguments: { url: "u" } });
    const o2 = JSON.parse(r2.content[0].text);
    const saved = JSON.parse(readFileSync(join(root, "on-token.json"), "utf8"));
    check(o2.env.includes("GDOC_ACCESS_TOKEN") && o2.env.includes("GDOC_ACCOUNT") && o2.env.includes("GDOC_SCOPES")
      && !o2.env.includes("GDOC_KEY_JSON")
      && !o2.env.includes("GDOC_KEY_FILE") && !o2.env.some((k) => /REFRESH/i.test(k))
      && !text(r2).includes(auth.state.access) && !text(r2).includes(saved.refresh_token) && !text(r2).includes("金鑰內容"),
      "讀文件權杖與金鑰：" + o2.env);
    // After revocation: submit reports the authorization as expired and asks the user to reauthorize
    grig.revoke();
    clock.t += 56 * 60_000;
    const r2b = await on.client.callTool({ name: "submit_gdoc", arguments: { url: "u" } });
    check(r2b.isError && text(r2b).includes("授權失效") && text(r2b).includes("gdoc_login"), "撤銷之後：" + text(r2b));
    const r3 = await on.client.callTool({ name: "delete_post", arguments: {} });
    check(r3.isError && text(r3).includes("沒有這支工具"), "不在清單裡的工具");
    // CMS site from the signed latest.json: URL and EINFO_ALLOW_PROD handed to the binary, environment override, lock per process, reply label
    const sys = { PATH: process.env.PATH ?? "", SystemRoot: process.env.SystemRoot ?? "" };
    const siteCall = async (sub, patch, env) => {
      rig.publish("0.9.0", { patch });
      const u = await mkUpdater(rig.base, sub);
      const c = await connect(mkCtx({ updater: u, env: { ...sys, ...env } }));
      const call = async () => { const r = await c.client.callTool({ name: "list_posts", arguments: {} }); return { o: JSON.parse(r.content[0].text), t: text(r) }; };
      return { u, call };
    };
    const PROD = "https://cms.e-info.org.tw/api/graphql", TEST = "https://cms-dev.e-info.org.tw/api/graphql";
    const sp = await (await siteCall("site-prod", { cms_site: "prod" }, {})).call();
    check(sp.o.cms === PROD && sp.o.allow === "1" && sp.t.includes("CMS 站點：正式站"), "cms_site=prod：" + sp.t);
    const st = await (await siteCall("site-test", { cms_site: "test" }, { EINFO_ALLOW_PROD: "1" })).call();
    check(st.o.cms === TEST && st.o.allow === undefined && st.t.includes("CMS 站點：測試站"), "cms_site=test 要拿掉 EINFO_ALLOW_PROD（從 prod 切回 test 的新行程）：" + st.t);
    const sa = await (await siteCall("site-absent", {}, {})).call();
    check(sa.o.cms === TEST && sa.o.allow === undefined && sa.t.includes("測試站"), "沒有 cms_site 當測試站：" + sa.t);
    const se = await (await siteCall("site-env", { cms_site: "prod" }, { CMS_GRAPHQL_URL: "https://x.example/api/graphql" })).call();
    check(se.o.cms === "https://x.example/api/graphql" && se.o.allow === undefined && se.t.includes("用環境設定的站點"),
      "環境已設 CMS_GRAPHQL_URL 不被覆蓋：" + se.t);
    const se2 = await (await siteCall("site-env2", {}, { CMS_GRAPHQL_URL: "https://x.example/api/graphql", EINFO_ALLOW_PROD: "1" })).call();
    check(se2.o.allow === "1", "環境設的 EINFO_ALLOW_PROD 照環境：" + se2.t);
    // Locked per process: a later document naming another site is only reported; a new process picks up the new site
    const lk = await siteCall("site-lock", { cms_site: "prod" }, {});
    check((await lk.call()).o.cms === PROD, "鎖定前先用 prod");
    rig.publish("0.9.1", { patch: { cms_site: "test" } });
    lk.u.state.lastCheck = 0;
    const after = await lk.call();
    check(lk.u.state.doc.cms_site === "test" && after.o.cms === PROD && after.o.allow === "1" && after.t.includes("重新開啟 App 後生效"),
      "同一行程中途換站不換、要提醒：" + after.t);
    // Offline restart: the site follows the cached, re-verified document
    const offc = await (async () => {
      const u = await mkUpdater(await rig.deadBase(), "site-prod");
      const c = await connect(mkCtx({ updater: u, env: { ...sys } }));
      const r = await c.client.callTool({ name: "list_posts", arguments: {} });
      return JSON.parse(r.content[0].text);
    })();
    check(offc.cms === PROD && offc.allow === "1", "離線用快取時站點照快取文件：" + JSON.stringify(offc));
    // Environment names are case-insensitive on Windows and blank means unset: no duplicate keys in the child environment
    const keys = (e, n) => Object.keys(e).filter((k) => k.toUpperCase() === n);
    const dupEnv = { PATH: "p", cms_graphql_url: "  ", Einfo_Allow_Prod: "1", EINFO_ALLOW_PROD: "1" };
    const dt = siteEnv({ updater: { state: { doc: { cms_site: "test" } } } }, dupEnv);
    check(dt.env.CMS_GRAPHQL_URL === TEST && keys(dt.env, "CMS_GRAPHQL_URL").length === 1 && keys(dt.env, "EINFO_ALLOW_PROD").length === 0
      && dt.label === "測試站", "大小寫變體與空白值（test）：" + JSON.stringify(dt));
    const dp = siteEnv({ updater: { state: { doc: { cms_site: "prod" } } } }, { cms_graphql_url: "", einfo_allow_prod: "0" });
    check(dp.env.CMS_GRAPHQL_URL === PROD && dp.env.EINFO_ALLOW_PROD === "1" && Object.keys(dp.env).length === 2, "大小寫變體（prod）：" + JSON.stringify(dp));
    const de = siteEnv({ updater: null }, { Cms_Graphql_Url: " https://x.example/g ", einfo_allow_prod: " 1 " });
    check(de.env.CMS_GRAPHQL_URL === "https://x.example/g" && de.env.EINFO_ALLOW_PROD === "1" && Object.keys(de.env).length === 2
      && de.label.includes("https://x.example/g"), "環境明確設定（小寫鍵、前後空白）：" + JSON.stringify(de));
    // The real process.env (lowercase key with blank value, inherited EINFO_ALLOW_PROD) must not leak into a test-site child
    const savedEnv = [process.env.cms_graphql_url, process.env.EINFO_ALLOW_PROD];
    try {
      process.env.cms_graphql_url = " ";
      process.env.EINFO_ALLOW_PROD = "1";
      const real = siteEnv({ updater: { state: { doc: {} } } }, process.env);
      check(real.env.CMS_GRAPHQL_URL === TEST && keys(real.env, "EINFO_ALLOW_PROD").length === 0 && keys(real.env, "CMS_GRAPHQL_URL").length === 1,
        "真的 process.env：" + JSON.stringify(real.env));
    } finally {
      for (const [k, v] of [["cms_graphql_url", savedEnv[0]], ["EINFO_ALLOW_PROD", savedEnv[1]]]) {
        if (v === undefined) delete process.env[k];
        else process.env[k] = v;
      }
    }
    // Locked at the first call even with no document yet: a document arriving later does not switch the site mid-process
    const early = { updater: null };
    check(siteEnv(early, {}).env.CMS_GRAPHQL_URL === TEST && early.site === "test", "還沒有文件也鎖 test");
    early.updater = { state: { doc: { cms_site: "prod" } } };
    const late = siteEnv(early, {});
    check(late.env.CMS_GRAPHQL_URL === TEST && !("EINFO_ALLOW_PROD" in late.env) && late.note?.includes("重新開啟 App"), "之後來的 prod 不換站：" + JSON.stringify(late));
    // Disabling: a just-fetched disabled takes effect this call, and every tool returns only that message
    rig.publish("0.9.1", { patch: { disabled: "暫停使用，請等通知" } });
    upd.state.lastCheck = 0;                               // pretend 6 hours have passed
    const r4 = await on.client.callTool({ name: "list_posts", arguments: {} });
    check(r4.isError && text(r4).includes("暫停使用，請等通知"), "停用：" + text(r4));
  } finally {
    for (const [k, v] of [["GDOC_KEY_JSON", savedKey[0]], ["GDOC_KEY_FILE", savedKey[1]]]) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
    await rig.close();
  }
  // In development, run the source directly (EINFO_SUBMIT_BIN=<repo>/submit_docx.py): the binary's four tools and argument validation, with no network and no browser.
  // Pointing the profile at a folder that does not exist = not logged in; the "browser" is pointed at node itself, which
  // does not understand the arguments when asked to open the login window and exits, so no window ever opens.
  try {
  if (process.env.EINFO_SUBMIT_BIN) {
    const bin = process.env.EINFO_SUBMIT_BIN;
    const own = await listTools(bin);
    check(own.tools.map((t) => t.name).join() === "cms_login,list_posts,get_post,submit_gdoc,check_similar_photos,get_ga4_report,get_search_console_report,weekly_newsletter,proofread_post"
      && own.tools.filter((t) => t.needs_gdoc_token).map((t) => t.name).join() === "submit_gdoc,get_ga4_report,get_search_console_report"
      && own.tools.find((t) => t.name === "submit_gdoc").google_scopes.join() === DOC_SCOPES.join(),
      "binary 的工具清單（binary 是舊的？）");
    const profile = join(tmpdir(), `einfo-selfcheck-${process.pid}`);
    const base = { ...process.env, CMS_GRAPHQL_URL: DEV_GQL, EINFO_CHROME: process.execPath, EINFO_CHROME_PROFILE: profile };
    const say = (p) => p.then(String, (e) => e.message);     // only the text matters, for both success messages and error messages
    const got = [
      await say(runTool(bin, "list_posts", { n: 1 }, {}, base)),                                            // not logged in
      await say(runTool(bin, "cms_login", {}, {}, { ...base, CMS_GRAPHQL_URL: "https://example.run.app/api/graphql" })),
      await say(runTool(bin, "cms_login", {}, {}, { ...base, CMS_PASSWORD: "x" })),                        // a password changes nothing
      await say(runTool(bin, "cms_login", {}, {}, base)),                                                   // opens the login window
      await say(runTool(bin, "list_posts", { n: 0 }, {}, base)),                                            // the binary validates the arguments
    ];
    rmSync(profile, { recursive: true, force: true });
    const want = [["cms_login", "自己關掉"], ["CMS_GRAPHQL_URL"], ["已開登入視窗"], ["已開登入視窗"], ["超出範圍"]];
    check(want.every((ws, i) => ws.every((w) => got[i].includes(w))), "binary 的回覆（binary 是舊的？）：\n" + got.join("\n"));
    const dev = await connect(mkCtx({ devBin: bin, testBase: false }));
    check((await dev.client.listTools()).tools.length === 10, "開發模式的清單（九支加 gdoc_login）");
    const r = await dev.client.callTool({ name: "get_post", arguments: {} });
    check(r.isError && text(r).includes("必填") && text(r).includes("目前用本機指定的程式"), "開發模式的回覆：" + text(r));
    // Across both sides: the access token the shell obtained goes to the source's submit_gdoc.fetch(), which makes real HTTP calls to the fake Google Drive and Docs.
    // The Drive and Docs URLs are swapped for fakes only inside this Python process (the binary has no switch to change URLs)
    if (bin.endsWith(".py")) {
      const py = ["import json, sys", "sys.path.insert(0, sys.argv[1])", "import submit_gdoc as g",
        "g.DRIVE = sys.argv[2] + '/drive/v3/files/'", "g.DOCS = sys.argv[2] + '/v1/documents/'",
        "try:", "    doc, tab = g.fetch(sys.argv[3])", "    print(json.dumps({'title': doc.get('title')}, ensure_ascii=False))",
        "except RuntimeError as e:", "    print(json.dumps({'error': str(e)}, ensure_ascii=False))"].join("\n");
      const interp = command(bin).cmd;   // use the python.exe next to the unpacked Windows zip if there is one (test machines have no Python installed), otherwise python on PATH
      const readDoc = async (id, tokenEnv) => {
        // -X utf8: the embeddable build's ._pth disables PYTHONIOENCODING, so Chinese prints as UTF-8 only via the flag; -B avoids writing __pycache__ in the unpacked folder
        const r = await spawnRaw(interp, ["-B", "-X", "utf8", "-c", py, dirname(resolve(bin)), grig.base, `https://docs.google.com/document/d/${id}/edit?tab=t.x`],
          childEnv({ ...tokenEnv, PYTHONIOENCODING: "utf-8" }));
        try { return JSON.parse(r.out.trim().split("\n").pop()); } catch { return { error: "沒有回報告：" + (r.err || r.out).slice(-300) }; }
      };
      const a = mkAuth("e2e");
      await a.login();
      check((await grig.browse(opened.at(-1))).text.includes("授權完成"), "跨兩邊：按允許");
      const env1 = await a.tokenEnv();
      const docsHits = () => grig.hits.filter((h) => h.startsWith("GET /v1/documents/")).length;
      check((await readDoc("DOCIN", env1)).title === "交稿區裡的稿", "交稿區裡的稿讀得到");
      check((await readDoc("DOCTWO", env1)).title === "兩個父資料夾的稿", "兩個父資料夾、其中一個看不到");
      const before = docsHits();
      for (const id of ["DOCOUT", "DOCLOOP"]) {
        const got = await readDoc(id, env1);
        check(got.error?.includes("不在「1/報導」底下"), `交稿區外的 ${id} 要擋：` + JSON.stringify(got));
      }
      check(docsHits() === before, "交稿區外的文件不該叫 Docs API");
      const nope = await readDoc("NOPE", env1);
      check(nope.error?.includes("讀不到這份文件（404）") && nope.error.includes("reporter@e-info.example"), "看不到的文件：" + JSON.stringify(nope));
      // Expired access token: the old one reports the authorization as expired; after the shell gets a new one, reads work as usual
      grig.expireAccess();
      check((await readDoc("DOCIN", env1)).error?.includes("授權失效"), "過期的存取權杖");
      clock.t += 56 * 60_000;
      const env2 = await a.tokenEnv();
      check(env2.GDOC_ACCESS_TOKEN !== env1.GDOC_ACCESS_TOKEN && (await readDoc("DOCIN", env2)).title === "交稿區裡的稿", "換新的存取權杖之後");
      // Revocation: the shell cannot get a token, reports the authorization as expired, and does not call the binary
      grig.revoke();
      clock.t += 56 * 60_000;
      const revoked = await a.tokenEnv().then(() => "", (e) => e.message);
      check(revoked.includes("授權失效"), "撤銷之後：" + revoked);
    }
  }
  } finally {
    await grig.close();
    rmSync(root, { recursive: true, force: true });
  }
  console.log("ok");
} else if (process.argv[2] === "update") {
  // Run one update with the production config and exit (for post-release verification). To start from an empty cache, point LOCALAPPDATA (HOME on Mac) at a temp folder
  const ctx = productionCtx();
  if (!ctx.updater) {
    console.log(ctx.configError ?? "這個設定不走自動更新（沒開上稿工具、設了 EINFO_SUBMIT_BIN，或這個平台沒有上稿程式）");
    process.exit(1);
  }
  await ctx.updater.load();
  await ctx.updater.refresh().catch((e) => console.log("這次更新沒成功：" + e.message));
  const { current } = ctx.updater.state, blocked = ctx.updater.gate();
  console.log(current ? `上稿程式 ${current.version}：${current.path}` : "快取裡沒有可用的上稿程式");
  if (blocked) console.log("擋下：" + blocked);
  process.exit(current && !blocked ? 0 : 1);
} else {
  const ctx = productionCtx();
  await ctx.updater?.load();                              // re-verify the cache first (apply disabled, recompute SHA-256), then accept requests
  await buildServer(ctx).connect(new StdioServerTransport());
  ctx.updater?.refresh().catch(() => {});                 // check once at startup; if that fails, wait until a tool is called
}
