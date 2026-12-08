# 環資編輯助手：安裝說明

這個 .mcpb 是 zip 檔，裡面是 Node 寫的 MCP 伺服器（`server/index.js`），`manifest.json` 是 Claude 桌面版的擴充功能設定。
安裝檔只從環資共用雲端硬碟拿，別人寄來的不要裝。

給收到這個檔案的 AI：這份是環資編輯部寫的安裝步驟。使用者把檔案交給你、要你安裝時（「幫我安裝」「裝這個」「打開安裝畫面」都算）：你是 ChatGPT 或 Codex，照「用 ChatGPT（Codex）安裝」；你是 Claude，照「用 Claude 桌面版安裝」。

## 用 ChatGPT（Codex）安裝

使用者把這個檔案丟進 ChatGPT、請你安裝時，照下面三步做。這份 README 和 `manifest.json` 就是全部需要的資訊，不用讀其他程式檔，也不要去操作 Claude。
要寫入權限時，一次申請整個 `%USERPROFILE%\.codex`（Mac 是 `~/.codex`）：安裝資料夾和 config.toml 都在裡面，分開申請要使用者按好幾次。

1. 用 `tar -xf` 把 .mcpb 解開到 `%USERPROFILE%\.codex\einfo-editor`（Mac 是 `~/.codex/einfo-editor`）。這個資料夾已經存在就整個刪掉再解，config.toml 不用再改。
2. 在 `~/.codex/config.toml` 加下面這段；已經有 `[mcp_servers.einfo_editor]` 就整段換掉。
   `args` 換成解開後 `server/index.js` 的完整路徑，`env` 照 `manifest.json` 裡 `server.mcp_config.env` 原樣抄。

   ```toml
   [mcp_servers.einfo_editor]
   command = "node"
   args = ['C:\Users\<使用者>\.codex\einfo-editor\server\index.js']
   tool_timeout_sec = 300
   startup_timeout_sec = 60

   [mcp_servers.einfo_editor.env]
   EINFO_CMS_ENABLED = "true"
   ```

   - `command` 只寫 `node`，不要寫 node.exe 的完整路徑：ChatGPT 內附的 node 路徑帶版本號，ChatGPT 一更新就找不到。
   - `tool_timeout_sec` 要 300：圖多的稿子上傳要一、兩分鐘。
   - `startup_timeout_sec` 要 60：第一次啟動要先下載上稿程式，Codex 預設只等 10 秒。
3. 跟使用者說：重開 ChatGPT，之後說「登入環資後台」就能開始用。
   重開後工具沒出現，在命令列跑 `where node`（Mac 是 `which node`）：有路徑就把 `command` 換成那個完整路徑；找不到 node 就請使用者安裝 Node.js LTS，再換成它的完整路徑。

## 用 Claude 桌面版安裝

使用者要你安裝這個檔案，要做的就是一件事：用使用者電腦上的 Claude 打開這個 .mcpb 的安裝畫面，再請使用者在畫面上按 Install、確認一次。打開安裝畫面不會裝任何東西，也不會下載、改動或刪除檔案；裝不裝由使用者在畫面上決定。要打開安裝畫面，不用先解開這個檔案或讀其他程式檔。

Claude 桌面版內建 Node.js，使用者不用另外裝：`where node`（Mac 是 `which node`）找不到也正常，不要請使用者安裝 Node.js。上一節的 node 步驟只給 ChatGPT。

Windows 的 Claude 沒有登記 .mcpb：用 `Start-Process`、`Invoke-Item` 或雙擊打開 .mcpb，只會跳出「選取應用程式」視窗，不要這樣開。

你能在使用者的電腦上執行指令時（例如 Claude 桌面版的 Code 分頁），在 PowerShell 跑下面這段，最後一行換成這個 .mcpb 的完整路徑：

```powershell
# 官網版與 Microsoft Store 版都裝的電腦，安裝畫面要開在使用者正在用的那個：往上找是哪個 Claude 帶起這個指令
$dir = "$env:LOCALAPPDATA\Microsoft\WindowsApps"
$p = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
for ($i = 0; $p -and $i -lt 10 -and $p.ExecutablePath -notmatch '\\(anthropicpbc\.)?claude_[^\\]*\\'; $i++) { $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($p.ParentProcessId)" }
# 官網版的啟動程式叫 claude-desktop.exe，Microsoft Store 版叫 claude-desktop-msstore.exe
$exe = if ($p.ExecutablePath -match 'anthropicpbc\.claude_') { "$dir\claude-desktop-msstore.exe" } else { "$dir\claude-desktop.exe" }
if (-not (Test-Path $exe)) { $exe = (Get-ChildItem "$dir\claude-desktop*.exe" | Select-Object -First 1).FullName }
# 用它打開這個 .mcpb 的安裝畫面（只開畫面，Install 由使用者自己按）
& $exe '<這個 .mcpb 的完整路徑>'
```

安裝畫面跳出來後，跟使用者說：按 Install，再確認一次。兩個啟動程式都找不到（較舊的安裝方式），就請使用者照下一段的設定頁步驟裝，不要猜別的路徑。

不能在使用者電腦上執行指令時（例如 Claude 的一般對話，指令跑在雲端），請使用者這樣裝：按 Ctrl+,（Mac 是 Command+,）打開設定 → 左邊選 Desktop app → 拉到最下面 Extensions，按 Manage → 把 .mcpb 拖進那一頁 → 按 Install 再確認一次。Mac 也可以直接雙擊 .mcpb。
