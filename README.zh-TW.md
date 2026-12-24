# cdswap

cdswap 讓多個 Claude 桌面 app（Claude Desktop）帳號看到**同一份 Code session 清單、封存和本機 routine**，並能**直接切換 app 登入的帳號**，不必每次重新登入。它是一個 Python 命令列工具，附全螢幕終端機介面，建立在 [claude-swap](https://github.com/realiti4/claude-swap)（`cswap`，終端機的帳號切換工具）之上，帳號編號跟 `cswap list` 一致。支援 macOS 與 Windows。

[English README → README.md](README.md)

> ⚠️ **非官方工具。** cdswap 與 Anthropic 沒有任何關係，未經 Anthropic 認可或支援。「Claude」是 Anthropic 的商標。
> 它依賴 Claude 桌面 app 未公開說明的內部檔案，app 任何一次改版都可能改變格式。遇到看不懂的檔案時，cdswap 會停手、不寫任何檔，而不是用猜的。寫入前一律先備份會被改動的檔。
> 請只用在你自己擁有的帳號，並遵守 Anthropic 的服務條款。使用風險自負。

## 為什麼需要

桌面 app 把 Code 側邊欄清單和本機 routine 排程表**按帳號分開存**，切換帳號後清單看起來就空了。但對話本體（`~/.claude/projects`）是所有帳號共用的，所以只要把清單補齊，任何帳號都能打開並續寫同一個 session。而 app 自己切換帳號，每次都要重新登入。

```
~/Library/Application Support/Claude/          （Windows：%APPDATA%\Claude\）
  claude-code-sessions/<帳號>/<org>/
    local_<id>.json          session 索引（標題、cwd、模型、最後活動時間…）
    deleted_<id>             app 自己的刪除標記（內容＝刪除時間 ms）
    archived-sessions.idx    封存清單
    scheduled-tasks.json     本機 routine 排程表
  config.json                app 狀態，含加密的登入快取
  Local Storage/             app 內嵌網頁的儲存：側邊欄分組、開新 session 預設
```

## 功能

- 任意數量帳號之間雙向同步 Code session、封存、釘選、標題與本機 routine，以「上次同步後的狀態」做三方合併。
- 尊重 app 自己的刪除標記：在任一帳號刪掉的 session，其他帳號也一起刪。
- 用存好的登入快照切換 app 登入的帳號（第一次之後不用再登入）。
- 選用：終端機的 `cswap` 帳號跟著 app 切（`link-cli`）。
- 記下目前帳號的側邊欄分組與釘選當範本；在另一個帳號用 `/cdswap-groups` 斜線指令，透過 app 自己的側邊欄工具套用。
- 每次寫入前先備份；任何一次同步、切換或還原都能用 `cdswap restore` 退回。
- 全螢幕介面，外觀跟 cswap 一樣。
- 介面預設英文，系統語系是中文時顯示繁體中文。

## 需求

- macOS 或 Windows 上的 Claude 桌面 app。不支援 Linux（沒有 Linux 版 Claude 桌面 app）。
- Python 3.12 以上。`uv` 和 `pipx` 會自動抓合適的 Python。
- 相依套件：[claude-swap](https://github.com/realiti4/claude-swap)（MIT 授權），提供全螢幕介面的元件，安裝 cdswap 時會一起裝。
- 終端機要能直接打 `cswap` 指令（見下方安裝）。沒有的話也能用 cdswap，只是帳號沒有編號、`link-cli` 也沒有對象可切；這時改用帳號 UUID 開頭切換。

## 安裝

```bash
uv tool install cdswap --with-executables-from claude-swap   # 連 cswap 指令一起建好
cdswap install-command          # 安裝後跑一次，之後每次升級也要再跑：把 /cdswap-groups 裝到 ~/.claude/commands
```

- claude-swap 會裝在 cdswap 的環境裡，但 uv 只替主套件建全域指令；加 `--with-executables-from claude-swap` 才會把 `cswap` 也建出來，之後升級會保留。
- 已經裝過 cdswap、當時沒加這個參數：同一行再跑一次就好。
- 更新：先關掉所有 cdswap 視窗，再跑 `uv tool upgrade cdswap` 和 `cdswap install-command`。Windows 上 uv 換不掉使用中的檔案，cdswap 開著時更新會做到一半失敗，之後 cdswap 就打不開（`No module named 'cdswap'`）。關掉視窗，再跑 `uv tool upgrade --reinstall cdswap` 就會修好。
- 已經另外單獨裝過 cswap（`uv tool install claude-swap`）：不要加這個參數，uv 不會覆蓋已存在的 `cswap` 指令，會直接報錯。
- 用 pipx：`pipx install cdswap`，另外再 `pipx install claude-swap` 取得 `cswap` 指令。

從原始碼目錄安裝：`uv tool install . --with-executables-from claude-swap`

有設定 `CLAUDE_CONFIG_DIR` 的話，`install-command` 會裝到那裡。

## 快速上手

請在你自己的終端機（macOS 的「終端機」、Windows 的 PowerShell）執行，**不要叫 Claude 代跑**：switch／sync／restore／add 會關閉 Claude 桌面 app，連帶中斷下指令的那個 Claude session。在 Claude Code 裡對真資料執行這些指令時，cdswap 會拒絕。

```bash
cdswap list               # app 的帳號，含 cswap 編號與 session 數
cdswap sync --dry-run     # 預覽同步會改什麼（app 開著也可以）
cdswap sync               # 預覽 → 確認 → 關 app → 同步 → 重開 app
cdswap switch 2           # 把 app 切到 2 號帳號
```

切換之後，在 app 任一個 Claude session 打 `/cdswap-groups` 套用側邊欄分組與釘選。

## 指令

| 指令 | 做什麼 |
|---|---|
| `cdswap` | 在互動終端機開全螢幕介面；不是互動終端機時等同 `cdswap list` |
| `cdswap tui` | 明確開啟全螢幕介面 |
| `cdswap help`、`-h`、`--help` | 顯示說明 |
| `cdswap --version` | 顯示版本 |
| `cdswap list` | 列出 app 帳號：cswap 編號、email、帳號 UUID 開頭、session 數、`(current)`、`[saved]` |
| `cdswap status` | 只顯示 app 目前登入的帳號 |
| `cdswap switch <編號\|email\|UUID 開頭>` | 切換 app 登入的帳號（關 app → 存目前登入 → 同步 → 換上目標登入 → 重開）。UUID 開頭至少 6 碼 |
| `cdswap add` | 存下 app 目前登入帳號的登入快照（像 `cswap add`） |
| `cdswap add --new` | 加新帳號：存好目前的登入、在本機登出，app 重開停在登入畫面 |
| `cdswap sync` | 同步 session、封存、routine，並記下目前帳號的側邊欄分組當範本 |
| `cdswap sync --dry-run` | 只預覽，不寫任何檔，app 開著也可以 |
| `cdswap sync --relink` | 另外讓手機或 claude.ai 的訊息回到原本的 session；同步時有提示才需要 |
| `cdswap groups [--json]` | 顯示套用到目前帳號的分組與釘選範本（`/cdswap-groups` 用 `--json`） |
| `cdswap groups --applying` | 目前帳號的釘選變動先不同步，直到 `--applied`（由 `/cdswap-groups` 在移動已釘選的 session 前執行） |
| `cdswap groups --applied` | 記下目前帳號的釘選已對齊範本（由 `/cdswap-groups` 執行） |
| `cdswap link-cli [on\|off]` | 切 app 時終端機 `cswap` 也跟著切；不帶參數顯示目前設定（預設 off） |
| `cdswap restore [備份編號]` | 退回某次同步或切換（預設最近一次）。還原前也會先備份，可以再撤銷 |
| `cdswap backups` | 列出備份 |
| `cdswap install-command` | 安裝 Claude Code 的 `/cdswap-groups` 斜線指令 |

選項：

| 選項 | 意思 |
|---|---|
| `-y`、`--yes` | 不問直接做 |
| `--no-app` | 不幫你關／開 app；app 必須已經關閉 |
| `--root <資料夾>` | 改用另一個 `claude-code-sessions` 資料夾（在複本上測試用） |
| `--state <資料夾>` | 改用另一個狀態資料夾（預設 `~/.local/state/cdswap`） |

結束代碼：`0` 成功；`1` 取消、另一個 cdswap 正在跑，或用法問題（例如找不到帳號、磁碟空間不夠）；`2` 檔案格式不符（沒有寫入任何檔）；`3` 為了安全停手（判斷不了 app 狀態、app 關不掉、加了 `--no-app` 但 app 還開著，或在 Claude Code 裡執行；沒有寫入任何檔），或是檔案寫不進去、登入沒換成（被別的程式占住、磁碟滿了），這時訊息會說明退回了什麼、怎麼復原。

## 切換帳號

`cdswap switch <目標>` 會：關閉 app → 存下目前帳號的登入快照 → 同步 → 換上目標帳號的登入快照 → 重開 app。

- **登入快照**＝`config.json` 裡加密的登入項目、`cowork-enabled-cli-ops.json`、Cookies 資料庫、claude.ai 的 IndexedDB。cdswap 只搬檔，**不解密、不輸出、不上傳**。快照存在 `~/.local/state/cdswap/logins/<帳號>/`，權限 `0700`。
- 存過快照的帳號（列表標 `[saved]`、介面標 `saved`）切過去不用登入。從某個帳號切走時會自動存，也可以隨時用 `cdswap add` 存。
- **第一次切到某個帳號**時還沒有快照：cdswap 會先存好目前帳號、在本機把 app 登出，app 重開就停在登入畫面，登入那個帳號一次即可，之後就能直接切。
- cswap 存的是終端機 CLI 的登入，**不能拿來給桌面 app 用**：app 用的是自己的 OAuth token 加 claude.ai 網頁 cookie，並以 app 自己的金鑰加密。所以每個帳號都要在 app 裡登入過一次。
- **加新帳號**：`cdswap add --new`（介面 Add account… → Sign in a new account…）。登入新帳號後，**在那個帳號開一次 Code 分頁**讓 app 記下它，下次同步就會把所有 session 補過去。建議在終端機也 `cswap add` 它，編號才會一致；沒加的話可以用帳號 UUID 開頭切，例如 `cdswap switch 1a2b3c4d`。
- **不要在 app 裡按「登出」**：app 的登出會通知伺服器作廢那個帳號的登入，存好的快照也跟著失效，下次切回去就得重新登入（2026-10-15 實測）。cdswap 是在本機刪檔登出，不會作廢伺服器上的登入。
- 存快照前會核對 app 記錄「目前帳號」的兩處是否一致，對不上就停手，不存錯快照。
- 快照過期時，app 會要你重新登入一次，不會壞掉東西。快照因斷電而損壞時，cdswap 會說明並且不使用它；重新登入那個帳號一次就會修好。
- 你在 app 裡自己換帳號也沒關係：全螢幕介面每次輪詢都會重讀目前登入的帳號。
- 切換後，在從別的帳號同步過來的 session 送第一則訊息時，Claude Code 可能先問「This session belongs to another account」、要你選用哪個帳號繼續；按繼續就能照常使用。

## 側邊欄分組與釘選（`/cdswap-groups`）

側邊欄分組和開新 session 預設存在 app 內嵌網頁的儲存裡，外部程式無法安全地修改；`claude_desktop_config.json` 裡的分組只是 app 寫出的副本，改了會在 app 啟動時被蓋回（2026-10-15 實測）。所以：

1. `cdswap switch`／`sync` 會記下**目前登入帳號**的分組當範本。
2. 切到別的帳號後，在 app 任一個 Claude session 打 **`/cdswap-groups`**，Claude 會用 app 自己的側邊欄工具建立缺的分組、把 session 歸組（已封存的、掛在父 session 底下的會略過）。多出來的分組只列出，問過你才刪。
3. 它也會套用**釘選**。新版 app（約 2026 年 12 月中起）直接讀 session 檔裡的釘選，所以同步過的釘選切過去就看得到；每個帳號第一次用新版開啟時，app 還會把那個帳號自己的舊釘選帶回來一次。把已釘選的 session 直接移進分組時，app 會取消它的釘選，還會把它從你排好的順序裡拿掉。所以 `/cdswap-groups` 會先取消釘選、移動、再釘回去，這樣**位置不會變**。已經在正確分組的釘選完全不動；範本裡有、這個帳號還沒釘的，會補釘在其他釘選下面。這個帳號多出來的釘選只列出，問過你才取消。
4. 還沒跑過 `/cdswap-groups` 的帳號，它的釘選變動**不會**同步到其他帳號（同步報告會提醒），免得舊釘選擴散。每個帳號只要跑過**一次**，之後改的釘選就會一直同步，再切換也不用重跑。只有 `/cdswap-groups` 正在移動已釘選的 session 時會暫停同步，免得跑到一半中斷，把釘選在所有帳號都取消掉。
5. 開新 session 的預設沒有對應的 app 工具，無法同步；需要的話在各帳號自己設定。

`/cdswap-groups` 透過 Claude Code 的 Bash 工具執行 `cdswap groups --json` 和 `cdswap groups --applied`，所以 Claude Code 看得到的 `PATH` 裡要有 `cdswap`。

## 終端機跟著切（`link-cli`）

- 預設關閉。用 `cdswap link-cli on` 打開後（介面選單 Terminal follows app），`cdswap switch` 把 app 切好之後會接著跑 `cswap switch <同一個編號>`，效果跟你自己在終端機跑一樣。app 本來就在目標帳號時，也會對齊一次終端機。
- 目標帳號在 cswap 沒有編號（還沒 `cswap add`）就略過並提醒；`cswap` 失敗也只提醒，不影響 app 已經切好的結果。
- 只有「app 帶動終端機」這個方向：切 app 要關掉 app、中斷 app 裡所有 session，不該因為終端機切帳號就被觸發。
- 終端機的對話本來就跟 app 共用（`~/.claude/projects`），任何帳號登入都能用 `claude --resume` 接續 app 的 session，不需要同步。

## 終端機開的對話進 app 側邊欄

app 內建匯入功能：選單 **Troubleshooting › Import Claude Code CLI Sessions…**（macOS 找不到的話，在選單列「說明」的搜尋框打 Import）。它會掃描 `~/.claude/projects`，把還不在任何帳號側邊欄的終端機對話加進目前帳號；已經在其他帳號出現過的、刪掉過的、還沒信任過的資料夾裡的對話都會略過。匯入之後，下次 `cdswap sync`／`switch` 會把它們補到其他帳號。

cdswap 不自己做匯入：它只讀 app log 裡 app 自己回報的數字（`[CCD-SessionRecovery] Probe: N importable CLI transcript(s)`），有可匯入的就在 `list`、同步報告和全螢幕介面提醒你。`claude -p` 這類非互動執行的對話不在 app 的匯入範圍內。

## 同步規則：三方合併

cdswap 會記住「上次同步後的樣子」（`~/.local/state/cdswap/state.json`），每一項都只採用**之後真的有人改過**的那一份。

| 項目 | 怎麼合併 |
|---|---|
| session 對話進度 | 所有帳號取聯集；以「最後活動時間」最新的那份為準，避免舊副本蓋掉新進度 |
| 封存、釘選、標題 | 取上次同步後改過的那份（多份都改過就取最晚改的）；再依 `isArchived` 重建每個帳號的封存清單。釘選（`isStarred`）只採信跑過一次 `/cdswap-groups` 的帳號 |
| connector 設定 | `remoteMcpServersConfig`、`enabledMcpTools` 是各帳號自己的，覆寫時保留目標帳號原本的值 |
| Remote Control | 連到 Remote Control 雲端 session 的資料（`bridgeSessionIds` 和相關欄位）屬於開啟它的帳號：各帳號保留自己的，新複製到別的帳號時不帶過去。0.1.4 以前的版本把它們複製到每個帳號，切換後 app 會報「Previous session is unavailable」；升到 0.1.5 後的第一次同步會在所有帳號一次清掉，需要的 session 再打 `/remote-control` 重開。清掉之後，app 會把舊的雲端副本另外列成一筆筆 session；後續版本會把它們接回原本的 session，側邊欄就不再列出（本機和雲端都不刪任何東西）。由手機或 claude.ai 開啟的 session 也會因為那次清除而斷開，手機再傳訊息時 app 會另開一個同名的空 session；0.1.7 起同步會自動接回（最近 10 份備份裡還要有清除前的那份）；已經多出一個、名稱又不同的，同步時會提示，跑 `cdswap sync --relink` 就讓訊息回到原本的 session（兩個 session 都保留）。每個帳號要先重新用過一次 Remote Control，下一次同步才會接回它的舊連結；太舊、認不出屬於哪個帳號的連結維持原狀。對話檔（`~/.claude/projects`）也會記下最後一個雲端 session，而且所有帳號共用：`cdswap switch` 會在還指向別帳號的未封存對話檔尾加一行，讓 Remote Control 接回新帳號自己的雲端 session，沒有的話就開新的。0.1.8 以前會漏掉一部分：在另一個帳號聊了很多之後切回來，會多開一個叫「Chat on 電腦名稱」的雲端 session，舊的那個停在封存；0.1.9 起會接回原本的，名稱也就不變。在另一個帳號從手機開的 session 是全新的，就算同名也一樣。從手機（或 claude.ai）開的 session，只要名稱和資料夾相同就當成同一個：同步或切換帳號時，會讓每個帳號的手機都改用最早的那個，並列出名稱。所以要讓所有帳號共用一個，在每個帳號的手機各開一次，再同步或切換就好。其他幾個會留在清單上變成一般 session，裡面聊過的內容不會搬過去。`cdswap sync --dry-run` 會先列出名稱。只是剛好同名的，把比較晚開的那個改名就好，併之前或併之後都可以：下一次同步，它的手機就會回到它那裡。有兩種情況不會動，同步時會提示：同一個帳號從手機開了第二個同名的；以及那個 session 在該帳號已經有 Remote Control 連結，而 cdswap 分不出哪個比較新（要併就跑 `cdswap sync --relink`） |
| 刪除 | 任一帳號刪掉的 session，其他帳號也一起刪並補上刪除標記；但刪除之後又有新對話的，**不動它、列出來讓你決定** |
| 本機 routine | 逐筆、逐欄位合併；`lastRunAt` 取最晚，避免切換帳號後重複補跑；某帳號刪掉的 routine 各帳號一起刪，但**整張表被清空視為 app 重設**，用上次同步的版本補回 |

上次同步時還沒有 session 的帳號，沒有資格表示刪除。routine 由**當下登入的帳號**執行，用量也算那個帳號的。

## 安全設計

- 只在 app 關閉後才寫檔，關閉後會重新掃描一次再套用。
- 寫入前先把會被覆蓋或刪除的原檔備份到 `~/.local/state/cdswap/backups/<編號>/`（權限 `0700`），備份完整落地後才動 app 的檔；只保留最近 10 份。對話檔不會被覆寫：切換帳號，或同步時手機改用另一個 session，可能會在檔尾加一行 Remote Control 紀錄。`restore` 不會移除這一行；下一次同步或切換會補上正確的。
- 每個檔都用暫存檔＋fsync＋改名的方式寫入；中斷留下的暫存檔下次會自動清掉。
- 檔案格式跟預期不符（例如 app 改版）時，一律停手、不寫任何檔（結束代碼 2）；判斷不了 app 有沒有在執行時也停手（結束代碼 3）。
- 每個帳號的主 org 第一次判定後就記住。同一個組織的多個帳號（例如同一個 Team 的成員）也支援；對應 cswap 編號時以帳號為準，不看組織。
- 寫入前先檢查磁碟空間，不夠就不做。
- 在 Claude Code 裡對真資料執行 switch／sync／restore／add 時一律拒絕。
- 用鎖檔防止兩個 cdswap 同時執行。

## 做不到的事

- **雲端 routine 和 claude.ai 網頁版 session** 存在 Anthropic 伺服器上、綁定帳號，本機工具同步不到。
- **開新 session 的預設**沒有可用的 app 工具，無法同步。
- **claude.ai connector**（Gmail、Drive、日曆…）在伺服器上按帳號各自授權，要到每個帳號各連一次。本機 MCP（`~/.claude.json` 的使用者層、資料夾的 `.mcp.json` 或 local scope、plugin 帶的）存在這台電腦上，所有帳號本來就共用。
- **Cowork（local-agent-mode）session** 不在範圍內。
- 每台電腦只同步自己電腦上的帳號，不會跨電腦同步。
- 不要用多個 app 實例同時登入不同帳號，routine 會重複執行。
- 組織帳號（Team／Enterprise）同步後也會看到你的個人 session；在組織帳號下續聊，對話走的是組織的方案，請留意公司規範。
- cdswap 依賴 app 未公開說明的檔案格式。app 改版後可能失效，屆時工具會停手，而不是寫錯東西。

## Windows 注意事項

同一份程式，在 Windows 上會自動改用 Windows 的位置與做法（依 2026-10-20 實機探針結果）：

- **位置**：app 裝在 `%LOCALAPPDATA%\AnthropicClaude`，2026 年 12 月起也可能是 Windows 套件（MSIX），裝在 `C:\Program Files\WindowsApps\Claude_…`，兩種都支援；資料通常在 `%APPDATA%\Claude`（session 在裡面的 `claude-code-sessions`），套件版也可能放在 `%LOCALAPPDATA%\Claude-Data` 或套件自己的資料夾，cdswap 會用 app 最後寫入的那一個，發現開著的 app 用的是別處就停下來、不寫入；終端機對話匯入提醒讀 `%LOCALAPPDATA%\Claude\logs\main.log`。
- **登入快照**：Cookies 在 `Network\` 底下，用 `Local State` 裡的 DPAPI 金鑰加密；`Local State` 在同一台電腦、同一個 Windows 使用者之間共用，不換。
- **關閉 app**：cdswap 只對 app 主行程送一般關閉訊號（不強制結束）。沒有 session 在跑時大約一秒內結束；有 Code session 在跑時 app 會要求確認、不會自己結束：請在確認視窗選「Quit anyway」（仍要結束），或在系統匣的 Claude 圖示按右鍵選 Quit。cdswap 最多等 5 分鐘，app 結束後才開始寫檔，之後用開始選單的 AppID 重開 app。
- 只有這兩個安裝資料夾底下的 `claude.exe` 算是 app；終端機版 Claude Code 的 `claude.exe` 不會被誤判，也不會被關掉。

## 全螢幕介面

在互動終端機執行 `cdswap` 會開全螢幕介面，直接沿用 cswap 自己的介面程式：主題、樣式表、帳號卡片、用量條、切換畫面、確認視窗、用量輪詢。cdswap 換掉的部分：選單（Switch、Sync、Restore、Add account…、Terminal follows app、Theme、Quit）、「● active」標的是 **app 目前登入的帳號**、標籤補上 session 數、面板底下的同步狀態，以及執行動作時即時顯示每一步的進度視窗。

按鍵：`s` 切換、`y` 同步、`r` 還原、`q` 離開、`Ctrl+T` 主題。

介面建立在 claude-swap 的內部元件上（對照版本 claude-swap 0.24.1、Textual 8.2.8），claude-swap 升版可能改到這些元件；介面載入失敗時，cdswap 會自動退回文字列表。

## 語言

介面預設英文；系統語系是中文時（`LC_ALL`、`LC_MESSAGES` 或 `LANG` 以 `zh` 開頭；Windows 看使用者的介面語言）顯示繁體中文。要強制指定就設 `CDSWAP_LANG=en` 或 `CDSWAP_LANG=zh-TW`。

## 開發

```bash
python tests/test_cdswap.py        # 核心自測（只用標準函式庫、在暫存資料夾跑、不碰真資料）
python tests/test_cdswap_tui.py    # 介面自測（無頭、假資料、不連網）；需要裝好 claude-swap 的環境
```

結尾要印出 `cdswap self-test: all passed`／`cdswap UI self-test: all passed` 才算數；只看到結束代碼 0 不代表測試真的跑過。

結構：

```
cdswap/cli.py                    核心：掃描、規劃、套用、備份、登入快照、指令（只用標準函式庫）
cdswap/tui.py                    全螢幕介面，繼承 claude-swap 的 Textual app
cdswap/commands/cdswap-groups.md Claude Code 斜線指令 /cdswap-groups
tests/test_cdswap.py             核心自測（標準函式庫）
tests/test_cdswap_tui.py         介面自測（需要 claude-swap）
tools/probe_windows.py           Windows 診斷工具：回報 app 的資料位置與執行方式
```

`tools/probe_windows.py` 不改任何 app 檔案、不印出憑證，報告寫到腳本旁的 `probe-out/`。選用的 `--quit-test` 會關閉 app（執行前會先問），用來確認 app 怎麼結束與重開。在 macOS 上執行就是它自己的自測。

貢獻者與 agent 的開發守則在 [CLAUDE.md](CLAUDE.md)（英文）。

## 致謝與來源

- [claude-swap](https://github.com/realiti4/claude-swap)，作者 realiti4（MIT 授權）：cdswap 的指令、帳號編號與全螢幕介面都以 cswap 為範本，介面直接建立在它的元件上。
- 2026 年 10 月評估過的現成方案：[jeremy9682/ccd-session-sync](https://github.com/jeremy9682/ccd-session-sync) 和 [ANGELBERRIOS23/claude-session-sync](https://github.com/ANGELBERRIOS23/claude-session-sync)。兩者都沒有處理兩個以上帳號之間的雙向更新、app 自己的刪除標記、本機 routine，也都不能切換帳號，所以 cdswap 改為從頭寫起。

## 授權

GPL-3.0-or-later，詳見 [LICENSE](LICENSE)。

專案：https://github.com/HPoyisis/cdswap
