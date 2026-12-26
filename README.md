# JWJhome 電腦採集端（hwmonitor-mqtt）

把採集端裝在要監控的 Windows、Linux 或 PVE 主機上，就能在 JWJhome 網頁或掌機查看 CPU、GPU、記憶體、磁碟、網路與溫度。可用的讀值取決於硬體與系統。

## 安裝入口

[Windows 安裝與更新](#windows-安裝與更新) · [Linux／PVE 安裝與更新](#linuxpve-安裝與更新) · [確認安裝結果](#確認安裝結果)

先準備 MQTT 伺服器的位址、連接埠和帳密。採集端和顯示端要連到同一台伺服器，並使用相符的主題。想用掌機看資料，請接著看[掌機安裝說明](https://github.com/KarlSideProjects/JWJhome-handheld#安裝入口)。

**一台主機只跑一個採集程式（sender）。** 初裝和更新都用下方同一行指令。更新時，安裝器會先停止能辨識的舊版，確認沒有殘留的 sender 才會啟動新版。這段時間資料會暫停更新。若出現衝突，請保留錯誤訊息，別在另一個目錄重裝。

### Windows 安裝與更新

1. 開啟「系統管理員」PowerShell：Windows 11 按 `Win + X` 選「終端機 (系統管理員)」，Windows 10 選「Windows PowerShell (系統管理員)」。
2. 貼上這一行。

   ```powershell
   & ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.ps1' -ErrorAction Stop).Content))
   ```

3. 首次安裝時輸入 MQTT 設定。更新時若詢問 `Overwrite MQTT settings? [y/N]`，直接按 Enter 沿用原設定。
4. 最後出現 `Sender source <commit> installed and started from C:\ProgramData\hwmonitor-mqtt.` 就完成了。

安裝失敗時會嘗試還原舊版。若誤開 32 位元 PowerShell，安裝器會自動切換到 64 位元。

### Linux／PVE 安裝與更新

一般 Linux 使用 Docker Compose v2，PVE 使用原生 systemd 服務。在要監控的主機上開啟 Shell，貼上這一行。非 root 使用者會透過 `sudo` 執行。

```bash
(f=$(mktemp) && trap 'rm -f "$f"' EXIT && curl -fsSL 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.sh' -o "$f" && if [ "$(id -u)" = 0 ]; then bash "$f"; else sudo bash "$f"; fi)
```

## 確認安裝結果

1. **看安裝結果。** 確認指令成功結束，並看到 `Sender instances: 1` 和 `Legacy startup: no conflicts found`。要再次檢查，可用[唯讀診斷](docs/deployment/installation.md#唯讀診斷與安裝結果)。
2. **看資料有沒有更新。** 在 JWJhome 或掌機找到這台電腦，確認讀值持續變化。`MQTT: not verified` 表示本機檢查沒有向伺服器訂閱資料，收訊要從顯示端確認。

找不到主機時，先核對 MQTT 位址、主題及發布和訂閱權限。各平台的服務名稱、舊版遷移與還原方式見[安裝與維護](docs/deployment/installation.md)。

<details>
<summary>Windows 排程、感測器和 Docker 排查</summary>

確認已安裝的版本與排程狀態：

```powershell
Get-Content "$env:ProgramData\hwmonitor-mqtt\.hwmonitor-mqtt-bootstrap"
Get-ScheduledTask -TaskName HWMonitorMQTTSender
```

溫度或 GPU 數字不正常時，在系統管理員 PowerShell 匯出感測器資料：

```powershell
Push-Location "$env:ProgramData\hwmonitor-mqtt"
.\.venv\Scripts\python.exe -m hwmonitor_mqtt.agents.agent_sender_windows --dump-sensors > "$env:USERPROFILE\sensors.json"
Pop-Location
```

檔案會存在使用者資料夾的 `sensors.json`，內含電腦名稱與硬體感測器名稱，公開分享前請先檢查。

Windows 的 full 模式會透過 Docker CLI 監控目前 Docker context 的容器；context 可能連到遠端，並不保證是本機。排程執行帳號必須能找到 Docker CLI 並存取該 context。ESP 模式不採集 Docker。欄位與限制見 [Docker 資料契約](docs/flows/windows-docker-contract.md)。

</details>

## 建置與發布政策

保留現有原始碼開發及安裝。只有使用者明確要求才發起編譯或封裝，正式公開發布需另行明確批准。不得自行設定 Windows、Linux／PVE 或 ARM 設備每次推送自動部署。

編譯與發布工作流程只能手動觸發，並需分別確認；推送或合併到 `master` 不會自動編譯、發布或更新已安裝的電腦。

## 詳細文件

- [文件中心](docs/README.md)：所有說明入口。
- [安裝與維護](docs/deployment/installation.md)：平台安裝命令、PVE 遷移、Windows 溫度與排錯。
- [Docker 快速開始](docs/getting-started/quickstart.md)／[部署設定](docs/deployment/docker-profiles.md)：自行部署 broker、Web 與 sender。
- [環境變數](docs/configuration/env-vars.md)：MQTT 與 PVE 設定。
- [系統架構](docs/architecture/system-overview.md)／[硬體設定](docs/hardware/README.md)。
- [疑難排解](docs/troubleshooting/common-issues.md)／[Python 開發與驗證](docs/getting-started/development.md)。

程式碼採 [GPL v3](LICENSE)。
