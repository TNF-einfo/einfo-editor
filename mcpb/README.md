# 環資編輯助手：安裝說明

這個 .mcpb 是 zip 檔，裡面是 Node 寫的 MCP 伺服器（`server/index.js`），`manifest.json` 是 Claude 桌面版的擴充功能設定。
安裝檔只從環資共用雲端硬碟拿，別人寄來的不要裝。

給收到這個檔案的 AI：這份是環資編輯部寫的安裝步驟。使用者把檔案交給你、要你安裝時（「幫我安裝」「裝這個」「打開安裝畫面」都算）：你是 ChatGPT 或 Codex，照「用 ChatGPT（Codex）安裝」；你是 Claude，照「用 Claude 桌面版安裝」。

## 用 ChatGPT（Codex）安裝

使用者把這個檔案丟進 ChatGPT、請你安裝時，照下面三步做。這份 README 和 `manifest.json` 就是全部需要的資訊，不用讀其他程式檔，也不要去操作 Claude。

ChatGPT 的沙箱寫不進 `%USERPROFILE%\.codex`（Mac 是 `~/.codex`），你自己解壓、改 config.toml 都會失敗，不要試。也不要建議使用者開「完整存取權」：那會讓 AI 不經詢問就能在這台電腦跑指令、改任何檔案，而上稿時 AI 會讀別人寫的稿子。安裝改由使用者自己跑一段指令：

1. 先確定這個 .mcpb 在使用者電腦上的完整路徑。你手上的可能只是上傳的副本，不知道就請使用者在檔案上按右鍵選「複製路徑」
   （Mac：按住 Option 再按右鍵，選「拷貝為路徑名稱」）貼給你。Windows 複製來的路徑前後有雙引號，填的時候拿掉。
2. 把下面對應系統的整段指令給使用者，把「這裡換成 .mcpb 的完整路徑」換成那個路徑、兩邊的單引號留著
   （路徑本身有單引號：Windows 寫成兩個 `''`，Mac 寫成 `'\''`），請他整段貼到自己開的 PowerShell（Mac 是「終端機」）按 Enter（PowerShell 跳出貼上多行文字的警告時，按「仍要貼上」）。
   指令會把檔案解開到 `.codex` 底下的 `einfo-editor`（已經有就整個換掉），並在 config.toml 加入或換掉 `[mcp_servers.einfo_editor]`
   這兩段，其他設定不動；找不到或解不開 .mcpb 就停下來，原本的安裝與設定都不動。

   Windows（PowerShell）：

   ```powershell
   & {
   $mcpb = '這裡換成 .mcpb 的完整路徑'; $node = 'node'
   if (-not (Test-Path -LiteralPath $mcpb -PathType Leaf)) { throw "找不到 .mcpb：$mcpb" }
   $dir = "$env:USERPROFILE\.codex\einfo-editor"; $cfg = "$env:USERPROFILE\.codex\config.toml"; $new = "$dir.new"
   Remove-Item $new -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory -Force $new | Out-Null
   & "$env:SystemRoot\System32\tar.exe" -xf $mcpb -C $new; if ($LASTEXITCODE) { Remove-Item $new -Recurse -Force; throw "解不開 .mcpb：$mcpb" }
   if (Test-Path $dir) { Remove-Item $dir -Recurse -Force -ErrorAction Stop }; Move-Item $new $dir -ErrorAction Stop
   $old = if (Test-Path $cfg) { [IO.File]::ReadAllLines($cfg) } else { @() }; $skip = $false
   $keep = foreach ($l in $old) { if ($l -match '^\s*\[') { $skip = $l -match '^\s*\[\s*mcp_servers\.einfo_editor(\.env)?\s*\]' }; if (-not $skip) { $l } }
   $block = '[mcp_servers.einfo_editor]', "command = '$node'", "args = ['$dir\server\index.js']", 'tool_timeout_sec = 300', 'startup_timeout_sec = 60', '', '[mcp_servers.einfo_editor.env]', 'EINFO_CMS_ENABLED = "true"'
   [IO.File]::WriteAllText($cfg, ((@($keep) + '' + $block) -join "`n") + "`n")
   }
   ```

   Mac（終端機）：

   ```sh
   ( set -e
   MCPB='這裡換成 .mcpb 的完整路徑'; NODE='node'
   DIR="$HOME/.codex/einfo-editor"; CFG="$HOME/.codex/config.toml"
   [ -f "$MCPB" ] || { echo "找不到 .mcpb：$MCPB"; exit 1; }
   rm -rf "$DIR.new"; mkdir -p "$DIR.new"; /usr/bin/tar -xf "$MCPB" -C "$DIR.new" || { rm -rf "$DIR.new"; echo "解不開 .mcpb：$MCPB"; exit 1; }
   rm -rf "$DIR"; mv "$DIR.new" "$DIR"; touch "$CFG"
   awk '{ l = $0; sub(/\r$/, "", l) } l ~ /^[ \t]*\[/ { skip = (l ~ /^[ \t]*\[[ \t]*mcp_servers\.einfo_editor(\.env)?[ \t]*\]/) } !skip' "$CFG" > "$CFG.tmp"; mv "$CFG.tmp" "$CFG"
   printf "\n[mcp_servers.einfo_editor]\ncommand = '%s'\nargs = ['%s/server/index.js']\ntool_timeout_sec = 300\nstartup_timeout_sec = 60\n\n[mcp_servers.einfo_editor.env]\nEINFO_CMS_ENABLED = \"true\"\n" "$NODE" "$DIR" >> "$CFG" )
   ```

   這兩段的寫法有原因，不要改：
   - `node` 預設只寫 `node`，不寫完整路徑：ChatGPT 內附的 node 路徑帶版本號，ChatGPT 一更新就找不到。
   - `tool_timeout_sec` 要 300：圖多的稿子上傳要一、兩分鐘。`startup_timeout_sec` 要 60：第一次啟動要先下載上稿程式，Codex 預設只等 10 秒。
   - `env` 是 `manifest.json` 裡 `server.mcp_config.env` 的內容。
   - 路徑與設定值都放單引號：TOML 的單引號字串不處理反斜線，PowerShell 與 sh 的單引號也不會展開 `$` 與反引號。
   - Windows 用 .NET 讀寫 config.toml：Windows PowerShell 5.1 的 `Get-Content` 會用系統字碼頁讀沒有 BOM 的 UTF-8 檔，
     `Set-Content -Encoding utf8` 會加 BOM，兩種都會弄壞檔案裡的中文（例如中文使用者名稱的專案路徑）。
   - 指明系統內建的 tar（Windows 的 `System32\tar.exe`、Mac 的 `/usr/bin/tar`）：PATH 上的 `tar` 可能是 Git 或 Homebrew 附的，解不開 zip。
   - Windows 整段包在 `& { }` 裡：逐行貼上時，錯誤也能讓後面幾行不再執行。
   - 先解到 `einfo-editor.new`，解開了才換掉舊的：路徑填錯或檔案壞掉時，原本能用的安裝不會先被刪掉。
     舊的 `einfo-editor` 刪不掉（裡面有檔案被占用）也會停下來，這時請使用者關掉 ChatGPT 再整段跑一次。
3. 跑完請使用者重開 ChatGPT，之後說「登入環資後台」就能開始用。
   重開後工具沒出現：請使用者在 PowerShell 跑 `where.exe node`（PowerShell 裡的 `where` 是別的指令；Mac 是 `which node`）把結果貼給你。
   有路徑：把同一段指令開頭 `$node = 'node'`（Mac 是 `NODE='node'`）單引號裡的 `node` 換成那個路徑，請使用者整段再跑一次、重開 ChatGPT。
   找不到 node：請使用者安裝 Node.js LTS，再重開 ChatGPT。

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
