# 電腦採集端安裝與維護

[返回首頁](../../README.md) · [文件中心](../README.md) · [掌機顯示端安裝](https://github.com/KarlSideProjects/JWJhome-handheld/blob/main/docs/installation.md)

本文件說明 Windows／Linux／PVE 採集端的安裝、權限變更與維護。採集端透過 MQTT 傳送資料，掌機顯示端需使用同一個 broker 與相符的主題設定。

- [Linux／PVE 安裝](#在-linux-或-pve-安裝-sender)，script：[bootstrap-source.sh](../../bootstrap-source.sh)。
- [Windows 安裝](#windows-sender-安裝與注意事項)，script：[bootstrap-source.ps1](../../bootstrap-source.ps1)。

## 一台主機只執行一個 sender

首次安裝和更新都用下方同一行指令。安裝器會自動下載、驗證並解壓縮。更新時，先停止能辨識的舊版，確認沒有殘留的 sender 才啟動新版。Linux 取代原有的 `sys-agent` 容器，PVE 停用舊服務後以同名的 `hwmonitor-mqtt-pve.service` 取代，Windows 先移除舊排程再註冊 `HWMonitorMQTTSender`。更新期間監控會短暫中斷。

若偵測到其他安裝來源、無法查詢本機 Docker、舊程序無法停止或無法確認新程序的身分，請保留錯誤訊息與備份。先查明來源，勿手動再啟動 sender 或同時從另一個目錄安裝。若無法安全回復，主機可能暫時沒有資料。這項檢查涵蓋官方來源安裝流程，無法禁止其他工具事後另開程序。

### 唯讀診斷與安裝結果

使用支援診斷的來源版更新後，安裝器會列出完整 commit、執行中的 sender 數量與 PID、舊啟動項檢查結果。舊版沒有足夠資料時，請先依上方說明確認原本的安裝來源。診斷失敗時不要再手動開一個 sender。

在已下載的官方腳本所在目錄執行。Linux／PVE 使用 root，Windows 使用系統管理員的 64 位元 PowerShell。

```bash
bash bootstrap-source.sh --doctor
```

```powershell
.\bootstrap-source.ps1 -Doctor
```

診斷只讀本機狀態，不下載套件、不停止服務，也不調整舊容器。看到 `Sender instances: 1`、`Legacy startup: no conflicts found` 且指令成功才代表本次本機檢查通過。Windows 的 Python 虛擬環境與其子程序屬於同一個 sender。正在更新、缺少可信的安裝檔、查不到程序或有其他啟動項時，先處理原因再重查。

`MQTT: not verified` 表示本機檢查沒有向 broker 訂閱資料。請在中央服務確認該主機的資料時間持續更新。VM 驗收另以測試 broker 確認首次安裝及重裝後都收到新訊息。

## 在 Linux 或 PVE 安裝 Sender

在 Debian、Ubuntu、Raspberry Pi OS 或 Proxmox VE 的 Shell 執行下列命令；需要 `curl`，非 root 使用者需要 `sudo`。安裝器需要 Python 3.11 以上與 `flock`。一般 Linux 使用 Docker Compose v2，PVE 使用原生 systemd；已辨識的既有安裝會保留 `.env` 與 Docker 覆寫檔。未知目錄或有衝突的舊 PVE Docker 容器會停止安裝。一般 Linux 支援 x64 與 64 位元 ARM64，PVE 原生安裝支援 x64。

```bash
(f=$(mktemp) && trap 'rm -f "$f"' EXIT && curl -fsSL 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.sh' -o "$f" && if [ "$(id -u)" = 0 ]; then bash "$f"; else sudo bash "$f"; fi)
```

安裝器從公開主分支解析單一 commit，下載該 commit 的來源並檢查封存檔路徑。來源及安裝器都依賴 GitHub 與 HTTPS，沒有獨立簽章。下載或檢查失敗不會更新現有程式；啟動失敗時會嘗試回復先前的程式與服務。失敗時保留的備份可能包含私有資料，請勿公開。

測試指定候選時，將下方 `COMMIT` 換成該候選完整的 40 位小寫 commit SHA；下載的 bootstrap 與它安裝的來源都會使用同一個 SHA。請在 root Shell 執行：

```bash
(COMMIT='<40 位小寫 commit SHA>'; f=$(mktemp) && trap 'rm -f "$f"' EXIT && curl -fsSL "https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/$COMMIT/bootstrap-source.sh" -o "$f" && bash "$f" --commit "$COMMIT")
```

指定的 SHA 格式錯誤時，安裝器會在下載來源前停止。若要下載後直接以 `curl | bash` 執行，同樣必須將 SHA 同時放在網址和 `--commit` 參數中；下載失敗時使用暫存檔方式可避免執行不完整的腳本。

PVE 安裝入口會先檢查舊的 `sys-agent` Docker 容器。容器存在時會停止，請先完成下方遷移，再執行安裝。它會更新下載目錄中的程式，保留既有 `.env` 與私有 PVE 設定。

PVE 原生來源安裝會準備本機節點與 cluster ID。它以 root 使用者及 root 主要群組排程執行固定的 `/usr/bin/pvesh` 讀取 VM、CT 與磁碟 SMART，將快照目錄及檔案交給專用唯讀群組，再由非 root sender 讀取並透過 MQTT 發送。本機路徑不需要 PVE API token 或 CA；既有 token、CA 與私有設定檔不會主動刪除。PVE Docker 與舊編譯版的 HTTPS API 路徑仍使用原有 token 與 CA 設定。

### 安裝檔會做什麼

下載命令需要 root 權限，以便安裝程式、建立服務與唯讀群組。一般 Linux 使用 Python Docker sender；PVE 使用原生 systemd sender。Windows 安裝器準備 Python、uv、LibreHardwareMonitor 與開機排程。

如果已辨認的 root 擁有安裝根目錄允許群組或其他人寫入，安裝器會顯示目錄與目前及建議權限，並從控制終端詢問是否移除這些寫入權限。輸入 `y`、`yes`、`是` 或 `要` 並按 Enter 同意；輸入 `n`、`no`、`否`、`不要` 或直接按 Enter 取消。沒有控制終端或輸入結束時會停止且不修改權限。同意後只收緊該目錄一層，不遞迴修改子檔、不變更擁有者，也不修改 `/opt` 等共用父目錄；父目錄不受信任時仍會停止。 沒有 sender 與 pending 標記的舊來源安裝，其 root 擁有的來源目錄與安裝檔可保留群組寫入權限；安裝器會用下載的來源取代舊來源，不會執行舊來源。

PVE 安裝會檢查舊 Docker 容器、準備本機識別、保留 MQTT 設定，並安裝 `hwmonitor-mqtt-pve-snapshot.service`、對應 timer 與 `hwmonitor-mqtt-pve.service`。快照位於 `/run/hwmonitor-mqtt-pve/snapshot.json`。來源升級會驗證程式與目錄的 root 擁有權及寫入權限，並以隔離環境執行採集程式；直接安裝器遇到既有 runtime 會拒絕覆蓋，請使用上方來源安裝命令升級。升級失敗時會嘗試回復先前的程式、服務、排程及快照；回復也可能失敗，私有備份與錯誤日誌需妥善保管。

資料保留實際採樣時間；快照過期時 guest 資料會顯示錯誤並保留上次結果，SMART 會顯示不可用。單顆磁碟採集失敗時會標示部分失敗並保留該磁碟先前警報與舊採樣時間；資料不完整時不會宣稱健康。這些行為已有模擬測試與受限本機權限驗證，完整 systemd 和 PVE 實機驗收仍待進行。

### PVE 服務啟動權限

若安裝完成後沒有監控資料，且服務日誌出現 `200/CHDIR` 或 `Permission denied`，可能是舊安裝器在 `umask 077` 下建立了服務無法讀取的程式目錄或 Python 環境。新版安裝器會修正這些執行檔案的權限，保留既有 MQTT 與 PVE token 設定；在 PVE root shell 重跑上方下載安裝步驟。

### 舊版 PVE HTTPS 連線檢查

HTTPS 連線必須通過設定 CA 的信任鏈與主機名稱驗證。[Python 3.13 起的預設嚴格憑證檢查](https://docs.python.org/3/library/ssl.html#ssl.create_default_context)可能拒絕缺少 key usage 擴充的既有 PVE CA。採集端只在 OpenSSL 明確回報此原因 (驗證碼 `92`) 時，針對該 PVE 連線取消嚴格格式檢查並重試一次；CA 信任、憑證有效期及主機名稱驗證仍保留，不會改動 PVE 的憑證或全域 TLS 設定。

此說明適用仍使用 HTTPS API 的舊版設定。本機快照路徑不需要此連線。

### 從舊 Docker sender 遷移到 PVE 原生服務

**已完成遷移的主機直接執行上方安裝指令即可。** 舊版步驟可能留下已停止、重啟策略仍為 `unless-stopped` 的 `sys-agent-before-native`。更新既有 PVE 原生服務時，安裝器會核對本機備份容器的識別碼、名稱、Compose 服務 `sys_agent`、啟動命令與退出狀態。可辨識的命令包括早期的 `python /app/agent.py`、`python -m hwmonitor_mqtt.agents.agent_sender_async` 及 `/app/sender`。確認符合舊版格式後，才將這個備份的重啟策略改成 `no`，再讀回確認。備份會保留，即使更新失敗也不會恢復自動重啟。

若出現 `conflicting sender container: sys-agent-before-native`，請先看錯誤末尾的原因。下方指令只顯示狀態與已知的參數類型。若容器仍在執行或來源不明，請勿刪除、改名或另啟一份 sender。

```bash
docker -H unix:///var/run/docker.sock inspect -f '{{.State.Status}} {{.State.Pid}} {{.HostConfig.RestartPolicy.Name}} {{index .Config.Labels "com.docker.compose.service"}} {{.Path}} {{range .Args}}{{if eq . "/app/agent.py"}}old{{else if eq . "-m"}}module{{else if eq . "hwmonitor_mqtt.agents.agent_sender_async"}}sender{{else}}other{{end}} {{end}}' sys-agent-before-native
```

僅限從 Docker 遷移到 PVE 原生服務，原生服務更新不需要這一步。先確認該容器是要淘汰的 sender，記下它的重啟原則並停用任何會重新建立它的外部排程，再以 root 執行。以下步驟尚待 PVE 實機重裝驗證。此步驟會暫停舊監控；保留舊容器作為回復備份，不影響 CT／VM：

```bash
docker update --restart=no sys-agent && docker stop sys-agent && docker rename sys-agent sys-agent-before-native
```

重新執行上方下載安裝命令。停止但仍名為 `sys-agent` 的容器也會阻擋安裝；不要執行會停止其他服務的 `docker compose down`。若備份名稱已存在，先檢查既有備份，不要覆寫。

安裝後檢查服務與日誌，並在 R36 開啟 PVE 主機確認 CT／VM 清單：

```bash
systemctl status hwmonitor-mqtt-pve --no-pager
journalctl -u hwmonitor-mqtt-pve -n 30 --no-pager
```

需要回復舊容器時，先停用新版服務，核對沒有殘留程序或其他自動啟動來源，再還原舊容器的名稱與原本的重啟原則。無法確認時，請勿啟動舊容器。

ARM64 與 PVE 來源安裝仍需各自實機驗證。Windows 請使用 [Windows sender 安裝方式](#windows-sender-安裝與注意事項)。

## Windows Sender 安裝與注意事項

Windows 11 按 `Win + X` 選「終端機 (系統管理員)」（Windows 10 選「Windows PowerShell (系統管理員)」），或在開始功能表搜尋 **Windows PowerShell**（避免選 `Windows PowerShell (x86)`）並「以系統管理員身分執行」，貼上以下命令完成安裝。若在 64 位元 Windows x64 誤開 32 位元 `Windows PowerShell (x86)`，安裝器會在檢查父目錄權限後自動切換到原生 64 位元 PowerShell 繼續執行。首次執行會隱藏 MQTT 密碼輸入，並建立僅 Administrators 與 SYSTEM 可讀的 `.env`。安裝器下載固定 commit 的 Python 來源，準備 Python、uv、LibreHardwareMonitor 與 PawnIO，註冊開機排程並啟動 sender。未知目錄會停止安裝。

重跑時，安裝器會顯示已儲存的 MQTT 主機、連接埠、帳號，以及是否已設定密碼。輸入 `y` 或 `yes` 可重新輸入這四項設定，其他 `.env` 設定會保留。按 Enter 或在非互動模式執行會沿用原設定。如果新排程啟動失敗，安裝器會嘗試還原原設定。

```powershell
& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.ps1' -ErrorAction Stop).Content))
```

測試尚未合併的版本時，將以下 `完整commitSHA` 換成已推送、包含此固定版本功能的完整 40 位小寫 commit SHA，並在系統管理員 PowerShell 執行：

```powershell
& { $c='完整commitSHA'; $p=Join-Path $env:TEMP ('hwmonitor-'+[guid]::NewGuid()+'.ps1'); try { Invoke-WebRequest -UseBasicParsing "https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/$c/bootstrap-source.ps1" -OutFile $p -ErrorAction Stop; & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $p -Commit $c; if ($LASTEXITCODE -ne 0) { throw "安裝失敗：$LASTEXITCODE" } } finally { Remove-Item -LiteralPath $p -ErrorAction SilentlyContinue } }
```

檢查排程狀態：

```powershell
Get-ScheduledTaskInfo -TaskName HWMonitorMQTTSender
```

### 重要注意事項

- 不要同時啟動多個 sender 實例，否則 viewer 可能出現 CPU/GPU 資料跳動或 `NA` 閃爍。
- 若看到 `Access is denied (0x80070005)`，請改用系統管理員 PowerShell。
- 若看到 `WinError 740`，代表目前權限不足以啟動 LibreHardwareMonitor。
- Windows sender 以 `LibreHardwareMonitorLib.dll`（`pythonnet`）在程序內讀取 CPU/GPU 溫度。LibreHardwareMonitor 0.9.5 起移除 WMI provider，並改用 [PawnIO](https://pawnio.eu/) 驅動取代 WinRing0；未安裝 PawnIO 時 GPU 溫度仍可讀取，CPU 溫度會缺少。安裝器會靜默安裝固定版本與 SHA-256 的 PawnIO 2.2.0。
- 舊版 LibreHardwareMonitor 的 WMI namespace（`root/LibreHardwareMonitor`）與 `nvidia-smi` 仍作為 fallback。
- 安裝後通常不需要重開機；若安裝器顯示 PawnIO 需要重新開機，重開後 CPU 溫度才會出現。

### 排查重複 sender

安裝器只會清理能確認屬於此次安裝的程序。虛擬環境的 Python 啟動器與它啟動的 Python 子程序可能各有一個 PID。請檢查父子關係與啟動來源，不要按名稱批次終止 Python 或 PowerShell。

```powershell
Get-ScheduledTask -TaskName HWMonitorMQTTSender | Select-Object TaskPath,TaskName,State
Get-CimInstance Win32_Process |
  Where-Object { $_.CommandLine -match 'hwmonitor_mqtt\.agents\.agent_sender_(windows|async)|start_windows_sender\.ps1' -or $_.Name -eq 'sender.exe' } |
  Select-Object ProcessId,ParentProcessId,ExecutablePath
```

### 主機磁碟容量

Full 訊息的 `filesystems` 每 30 秒背景採樣；尚未取得、無法確認或讀取失敗時為 `null`，並非零容量。Windows 僅回報固定磁碟代號（最多 26 個）；原生 Linux/PVE 僅回報可確認為本機磁碟的根目錄。網路磁碟、其他掛載點與不可識別的檔案系統不回報；不傳送磁碟裝置名稱或個人目錄。ESP 不含此欄位。

Docker 預設無法讀取主機根目錄容量，不會把容器 overlay 當成主機。管理員可在主機根檔案系統建立專用空目錄，例如 `/var/lib/hwmonitor-filesystem-probe`，先用 `df /var/lib/hwmonitor-filesystem-probe /` 確認兩者位於同一檔案系統。在 Compose override 的 `sys_agent` 加入唯讀 bind `/var/lib/hwmonitor-filesystem-probe:/host-root:ro` 與環境變數 `FILESYSTEM_HOST_ROOT: /host-root`，重新建立容器後才會嘗試採樣。維持該目錄為空，避免將其他內容暴露給容器；採樣只送出容量與 `/`。若目錄位於其他檔案系統，數值會代表該檔案系統；未知類型或無法辨識的來源仍為 `null`。
