# hwmonitor-mqtt

在 Windows／Linux／PVE 電腦採集 CPU、GPU、記憶體、磁碟、網路與溫度，透過 MQTT 傳送監控資料。

**電腦採集端（本專案）** 負責採集及傳送；**[掌機顯示端 MQTT Handheld Hardware Monitor](https://github.com/KarlSideProjects/JWJhome-handheld)** 安裝在 R36 MAX 2／TrimUI Smart Pro S，負責顯示。兩邊需連到同一個 MQTT broker，並使用相符的主題設定。

電腦採集端 → MQTT broker → 掌機顯示端

## 建置與發布政策

保留現有原始碼開發及安裝。只有使用者明確要求才發起編譯或封裝，正式公開發布需另行明確批准。不得自行設定 Windows、Linux／PVE 或 ARM 設備每次推送自動部署。

編譯與發布工作流程只能手動觸發，並需分別確認；推送或合併到 `master` 不會自動編譯、發布或更新已安裝的電腦。

## 安裝入口

| 要安裝在哪裡 | 安裝 script | 安裝步驟 |
| --- | --- | --- |
| Windows 電腦 | [bootstrap-source.ps1](bootstrap-source.ps1) | [系統管理員 PowerShell 命令](docs/deployment/installation.md#windows-sender-安裝與注意事項) |
| Linux／PVE 電腦 | [bootstrap-source.sh](bootstrap-source.sh) | [Shell 命令](docs/deployment/installation.md#在-linux-或-pve-安裝-sender) |
| R36／TrimUI 掌機 | [掌機安裝入口](https://github.com/KarlSideProjects/JWJhome-handheld#安裝入口) | [掌機安裝步驟](https://github.com/KarlSideProjects/JWJhome-handheld/blob/main/docs/installation.md#快速安裝) |

Windows 的 full 模式會透過 Docker CLI 監控目前 Docker context 的容器；context 可能連到遠端，並不保證是本機。排程執行帳號必須能找到 Docker CLI 並存取該 context。ESP 模式不採集 Docker。欄位與限制見 [Docker 資料契約](docs/flows/windows-docker-contract.md)。

首次安裝會詢問 MQTT 設定，既有設定會保留。PVE 使用原生 systemd 服務；Windows 使用開機排程。完整限制見 [安裝與維護](docs/deployment/installation.md)。

### Windows 安裝與更新

首次安裝和更新都用同一行指令：

1. 開啟「系統管理員」PowerShell：Windows 11 按 `Win + X` 選「終端機 (系統管理員)」，Windows 10 選「Windows PowerShell (系統管理員)」。
2. 貼上這一行：

   ```powershell
   & ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing -Uri 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.ps1' -ErrorAction Stop).Content))
   ```

3. 首次安裝時輸入 MQTT 設定。更新時若詢問 `Overwrite MQTT settings? [y/N]`，直接按 Enter 沿用原設定。
4. 最後出現 `Sender source <commit> installed and started from C:\ProgramData\hwmonitor-mqtt.` 就完成了。

更新會短暫停止採集，完成後自動恢復；安裝失敗時會嘗試還原舊版。若誤開 32 位元 PowerShell，安裝器會自動切換到 64 位元。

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

### Linux／PVE 安裝與更新

首次安裝和更新都在 Shell 貼上同一行；非 root 使用者會透過 `sudo` 執行：

```bash
(f=$(mktemp) && trap 'rm -f "$f"' EXIT && curl -fsSL 'https://raw.githubusercontent.com/KarlSideProjects/JWJhome-agent/master/bootstrap-source.sh' -o "$f" && if [ "$(id -u)" = 0 ]; then bash "$f"; else sudo bash "$f"; fi)
```

## 詳細文件

- [文件中心](docs/README.md)：所有說明入口。
- [安裝與維護](docs/deployment/installation.md)：平台安裝命令、PVE 遷移、Windows 溫度與排錯。
- [Docker 快速開始](docs/getting-started/quickstart.md)／[部署設定](docs/deployment/docker-profiles.md)：自行部署 broker、Web 與 sender。
- [環境變數](docs/configuration/env-vars.md)：MQTT 與 PVE 設定。
- [系統架構](docs/architecture/system-overview.md)／[硬體設定](docs/hardware/README.md)。
- [疑難排解](docs/troubleshooting/common-issues.md)／[Python 開發與驗證](docs/getting-started/development.md)。

程式碼採 [GPL v3](LICENSE)。
