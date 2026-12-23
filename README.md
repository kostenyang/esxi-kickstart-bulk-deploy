[English](README.en.md) | **中文**

# esxi-kickstart-bulk-deploy：一顆 ISO 裝多台 ESXi（kickstart + BMC 虛擬媒體）

把客戶的主機清單（hosts.csv）做成**一顆共用的 ESXi 安裝 ISO**。每台伺服器掛同一顆 ISO 開機，
kickstart 的 `%pre` 會讀出本機序號（SMBIOS Serial Number）和網卡 MAC，比對清單後套用該台的
hostname / IP / VLAN，再無人值守裝完。`%firstboot` 會順便做好 VCF 9.1 的主機前置作業。

不需要 PXE、DHCP，也不用改交換器 VLAN；只要 BMC 連得到一個放 ISO 的位置。
同一份 `KS.CFG` 也能直接拿去給 PXE / UEFI HTTP boot 用。

> 以 Lenovo ThinkSystem（XCC）為主；呼叫的是標準 Redfish，Dell iDRAC / HPE iLO 通常也能用，但沒有實機驗過。

## 檔案

| 檔案 | 用途 |
|---|---|
| `build_ks_iso.py` | 讀 hosts.csv + site.json，產生 `KS.CFG` 和客製 ISO |
| `xcc_redfish.py` | 批次讀 BMC 資產（序號/MAC）、掛 ISO、設一次性光碟開機、重開機、退片 |
| `verify_hosts.py` | 裝完後逐台檢查 DNS 正反解、憑證 CN、hostname、build、NTP、SSH、VLAN |
| `serve_iso.py` | 放 ISO 的簡易 web server（支援 Range，只用 Python 內建模組），給裝不了 nginx 的機器用 |
| `hosts.example.csv` / `site.example.json` | 範本 |
| `deck/` | 中、英文簡報（`.pptx` + `.pdf`，19 頁）：做法比較、流程、web server、指令、上線清單、lab 實測結果 |
| `manual/` | 中、英文截圖逐步手冊（`.docx` + `.pdf`，22 張圖）：XCC 大量安裝從盤點、產生 ISO、web server、掛載、安裝畫面到驗證與清理 |
| `lab-test/test_mount_guard.py` | 離線測試 `mount` 的防呆（模擬 BMC，不會碰到真的機器） |

## 前置條件

- Python 3.8 以上：`python -m pip install pycdlib requests pyVmomi cryptography`
- **ESXi ISO 的 build 要對上 VCF 9.1.x BOM**。Lenovo 機器用 Lenovo custom image（同 build），驅動比較齊。
- **XCC 授權**：從 HTTP 掛遠端 ISO 要較高的功能等級，名稱依世代而不同：XCC 要 Enterprise、XCC2 要 Platinum、
  XCC3 要 Premier（Standard 都不行，XCC 的 Advanced 也不夠；依 Lenovo 各代 XCC 使用手冊的功能等級說明）。
  沒有的話 `xcc_redfish.py` 會回報找不到 CD 插槽（EXT*）。
- ISO 要放在 **BMC 網段**連得到的 HTTP / HTTPS / NFS / CIFS 位置，而且 web server 要支援 Range，見下方「web server」。
- DNS 正反解、NTP 先準備好（VCF bring-up / commission 一定會檢查）。
- **UEFI Secure Boot 安裝時要關閉**：開著的話 `%firstboot` 不會執行（vSphere 8.0 安裝文件），NTP、SSH、憑證、
  VM Network VLAN 都不會設定。裝完再開回，開之前在主機上跑 `/usr/lib/vmware/secureboot/bin/secureBoot.py -c` 確認可以開。
  `mount` 讀得到這個設定時，開著的主機會在 `warning` 欄提醒（只提醒、不擋）。
- 開機順序本機碟排在光碟前面（實機測試裝完**沒有自動退片**，見下方「實機測試」）。

## 步驟

```powershell
# 1. 從 BMC 讀序號與 MAC（填 hosts.csv 用）
python xcc_redfish.py inventory --bmc 10.1.1.11,10.1.1.12 --csv inventory.csv

# 2. 複製範本，填好 hosts.csv / site.json（同一列的 bmc_ip 和 serial 要照 inventory.csv 成對抄，mount 會核對）
#    root 密碼：site.json 填 SHA-512 雜湊（python build_ks_iso.py --hash-password 產生），
#    或留空，執行時用 ESXI_ROOT_PASSWORD 環境變數或互動輸入

# 3. 產生 ISO（同時輸出 KS.CFG 供檢查）
python build_ks_iso.py --iso <ESXi ISO> --hosts hosts.csv --site site.json --out out

# 4. 把 out\*.iso 放到 web server（見下方「web server」），先確認回 206
#    再測 BMC 抓不抓得到：每個 BMC 網段挑一台，掛「原廠 ISO」再退掉。--no-reset 不會重開主機；
#    原廠 ISO 不會自動安裝，萬一主機剛好重開也不會被重裝。web server 的紀錄要看得到這幾個 BMC 的 IP
python xcc_redfish.py mount --hosts hosts.csv --bmc <每個網段一台> --iso-url http://<web>/<原廠 ISO> --execute --no-reset
python xcc_redfish.py eject --hosts hosts.csv --bmc <每個網段一台> --execute

# 5. 掛載＋開機：先試裝一台，先看計畫（dry run），確認後加 --execute
#    !! --execute 會把主機強制重開並從 ISO 重裝；已經裝好的會跳過，見下方「mount 的防呆」
#    mount 會先從這台機器對 --iso-url 抓前 1 KiB，回報是否支援 Range；Secure Boot 開著的會在 warning 欄提醒（都只提醒、不擋）
python xcc_redfish.py mount --hosts hosts.csv --bmc <第一台的 BMC> --iso-url http://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --bmc <第一台的 BMC> --iso-url http://<web>/<iso> --execute
#    第一台通過驗證（第 7 步）後再裝其餘的：先看計畫，確認裝好的主機都列在 skipped，再加 --execute
#    （bmc_ip 空白的主機會被略過，不會報錯）
python xcc_redfish.py mount --hosts hosts.csv --iso-url http://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --iso-url http://<web>/<iso> --execute

# 6. 等安裝與 firstboot 完成（主機共重開兩次：裝完一次、firstboot 最後一次。
#    第二次開完才驗證，太早跑會看到 443 unreachable，或 ntp / ssh 是 FAIL；nested VM 從開機到完成約 3 分鐘，
#    實體機還要再加上 POST 的時間）

# 7. 驗證（build 填 VCF BOM 的 ESXi build）；會檢查檔案裡的每一台，
#    所以試裝那台要另存一份只有那一列的 CSV（例如 trial.csv）來跑
#    VLAN 只填在 site.json、hosts.csv 的 vlan 留空時，要加 --vlan <ID>（這支不讀 site.json）
python verify_hosts.py --hosts hosts.csv --expect-build <build> --expect-ssh

# 8. 退片：會退掉每台 XCC 上所有掛著的媒體（不只這顆 ISO），先看計畫列出的插槽與網址再執行
python xcc_redfish.py eject --hosts hosts.csv
python xcc_redfish.py eject --hosts hosts.csv --execute
```

BMC 帳密用 `BMC_USER` / `BMC_PASSWORD` 環境變數，或執行時輸入（所有 BMC 用同一組）。

### 台數多的時候：分批做

ISO 只要一顆（用完整的 hosts.csv 做），安裝用小一點的 CSV 分批跑，例如一個機櫃一個檔，標題列跟 hosts.csv 一樣。
每一批做完這 5 步、驗證都過，再做下一批：

| 步驟 | 指令 | 要看到 |
|---|---|---|
| 1. 確認 IP 沒人用 | ping 這一批的管理 IP | 都沒有回應 |
| 2. 看計畫 | `mount --hosts rack01.csv --iso-url <URL>` | 每台都是 `insert ...`，沒有 `skipped` / `error` / `warning` |
| 3. 安裝（會重開並重裝主機） | 同一行加 `--execute` | 每台都是 `mounted on ...`，主機重開兩次 |
| 4. 驗證 | `verify_hosts.py --hosts rack01.csv ...` | `0 FAIL` |
| 5. 退片 | `eject --hosts rack01.csv`，再加 `--execute` | 每台都是 `ejected ...` |

- 第一批先只裝 1 台。換到另一個機房或 BMC 網段時，也先裝 1 台。
- 開工前對整份 hosts.csv 跑一次不加 `--execute` 的 `mount`，可以先抓出序號不對、BMC 連不到、Secure Boot 沒關的主機。
- 後來才補進 hosts.csv 的主機，原本的 ISO 不認得，要重做一顆不同檔名的 ISO。

### mount 的防呆

`mount` 會重開並重裝主機，所以下列主機會列在 `skipped`，不會動到（dry run 也會顯示）：

| 狀況 | 判斷方式 |
|---|---|
| `bmc_ip` 填錯、對調或重複 | 讀 BMC 回報的序號，比不到再比網卡 MAC（順序跟安裝程式的 `%pre` 一樣），不是 hosts.csv 同一列那台就跳過 |
| 已經裝好，或 IP 被占用 | hosts.csv 的 `ip` 在 443 有回應；能讀到 `/sdk/vimServiceVersions.xml` 就標為 ESXi |
| 正在裝，或裝完還沒退片 | BMC 的遠端光碟插槽（EXT*）還掛著 ISO |
| 沒辦法檢查 | 這個 BMC 在 hosts.csv 裡沒有 `ip` |

- `mount` 一定要給 `--hosts`（需要管理 IP 才能檢查）；加 `--bmc` 只挑其中幾台。
- 沒裝成功要重來：先 `eject --bmc <BMC> --execute` 再 `mount`。確定要重裝：`--bmc <BMC> --force`，會先退掉掛著的 ISO。
  `--force` 一定要搭配 `--bmc`，不能對整份清單用。
- 序號／MAC 對不上時 `--force` 也不會放行：拿 `inventory` 的輸出比對，把 hosts.csv 改對再跑。
  有些廠牌的 BMC 回報的序號跟 SMBIOS 序號不同，或是沒有回報，這種機器請改填 `mac`。
- **限制**：主機關機，或這台機器連不到管理網路時，「已經裝好」看不出來，只剩序號核對和「還掛著 ISO」。加 `--execute` 前要看 dry run。
- 呼叫 BMC 時不讀環境變數的 proxy 與 CA bundle（`REQUESTS_CA_BUNDLE`、`CURL_CA_BUNDLE` 會讓自簽憑證的 BMC
  出現 `CERTIFICATE_VERIFY_FAILED`）；要驗 BMC 憑證就加 `--ca-bundle`。
- 測試：`python lab-test/test_mount_guard.py`（模擬 BMC，不會碰到真的機器）。

`inventory` 讀的是 Redfish 裡**伺服器本身**的序號與網卡 MAC：
- 序號：`Systems/1` 的 `SerialNumber`。
- MAC：`Systems/1/EthernetInterfaces` 加上 `Chassis/1/NetworkAdapters/*/NetworkDeviceFunctions/*`
  的 `Ethernet.PermanentMACAddress`，重複的只留一筆。
- 會排除 XCC 的 `ToManager`（伺服器和 XCC 之間的 Ethernet over USB 介面）；XCC 自己的管理網口在
  `Managers/` 底下，不會讀。
- BMC 拒絕時會印出原因，例如授權不足（`...License...`）或帳密錯誤（HTTP 401）。

`verify_hosts.py` 的輸出範例（lab 實測；DNS 是刻意沒建紀錄）：

```
esx01.example.com (192.0.2.11)
  FAIL dns-fwd  no record (getaddrinfo failed)
  FAIL dns-rev  no PTR (host not found)
  PASS cert     esx01.example.com
  PASS name     esx01.example.com
  PASS build    9.1.1 build 25714478
  PASS ntp      192.0.2.123 running=True policy=on
  WARN time     -167.7s vs this machine
  PASS ssh      running=True policy=on
  PASS vlan     mgmt=0 vmnet=0 want=0
```

DNS 檢查用的是**執行這支程式那台機器**的 resolver，`time` 也是跟這台機器的時鐘比對；
請在使用客戶 DNS、時間有同步的跳板機上執行。上例的 `time` WARN 是 lab 跳板機自己的時鐘快了。

## web server

ISO 是 **XCC 自己去抓的**，不是跳板機、也不是伺服器的 OS。連線：

| 連線 | 用途 |
|---|---|
| 跳板機 → XCC，HTTPS 443（Redfish） | 下指令：掛哪個 URL、一次性光碟開機、重開 |
| **XCC → web server**（例如 TCP 8080） | XCC 讀 ISO；防火牆要放行 **BMC 網段 → web server** |
| XCC → 伺服器（內部 USB） | 伺服器看到一台虛擬光碟 |
| 跳板機 → ESXi 管理 IP，HTTPS 443 | `mount` 檢查是不是已經裝好、`verify_hosts.py` 驗證 |

主機的管理網不用連到 web server，也不需要 DHCP / PXE。

**條件**
- 只放靜態檔案；**要支援 HTTP Range**（XCC 用 HTTP FUSE 檔案系統分段讀 ISO，要回 `206 Partial Content`）。
  nginx / IIS / Apache 預設都支援；**IIS 要另外加 `.iso` 的 MIME 類型**，不然回 404。
- **不要用 `python -m http.server`**：它不理 Range、每次都回整個檔案（Python 3.14 也一樣）。
- 用 HTTP 最省事；Lenovo 文件提醒 HTTPS 搭 IIS 產的憑證掛載可能出錯。
- XCC 帳號要有 Remote Console 與 Remote Disk Access 權限。
- 檔名用英數、不要空白；Linux 分大小寫，URL 要跟檔名一致。
- ISO 內含 root 密碼雜湊與 IP 規劃：只開給 BMC 網段，裝完就停服務、刪檔。

**做法（擇一）**

```bash
# A. Linux 裝 nginx（RHEL / Rocky）
sudo dnf install -y nginx
sudo cp esxi-ks.iso /usr/share/nginx/html/
sudo restorecon -Rv /usr/share/nginx/html        # SELinux：用 mv 搬進來的檔案會 403
sudo systemctl enable --now nginx
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<BMC 網段/遮罩> service name=http accept'
sudo firewall-cmd --reload
#    Ubuntu：sudo apt install -y nginx；檔案放 /var/www/html/

# B. 有 Docker
docker run -d --name ksiso -p 8080:80 -v /srv/iso:/usr/share/nginx/html:ro nginx

# C. 裝不了套件（隔離網路）：serve_iso.py，只要 python3（3.6 以上）
python3 serve_iso.py --dir /srv/iso --port 8080 --allow <BMC 網段/遮罩>,<跳板機 IP>
#    Linux 要另外開防火牆 8080/tcp；Windows 跳板機也能跑（New-NetFirewallRule 開 8080 給 BMC 網段）
```

```powershell
# D. Windows Server 的 IIS（Lenovo 實機測過，跳板機兼 web server）
Install-WindowsFeature -Name Web-Server -IncludeManagementTools
New-Item -ItemType Directory C:\inetpub\wwwroot\iso
C:\Windows\System32\inetsrv\appcmd.exe set config /section:staticContent "/+[fileExtension='.iso',mimeType='application/octet-stream']"
copy out\<iso> C:\inetpub\wwwroot\iso\
#    網址是 http://<跳板機 IP>/iso/<iso>（port 80）
```

`serve_iso.py`：只送 `--dir` 底下的檔案（子目錄也可，PXE / UEFI HTTP boot 的樹可以直接放），
不列目錄、不送隱藏檔，只接受 GET / HEAD；`--allow` 以外的來源回 403（跳板機也要列進去，
不然 `xcc_redfish.py mount` 的網址檢查會得到 403）。
啟動時會印出每個檔案的 URL 和下面這行檢查指令；用 Range 讀的時候每 64 MiB 記一行進度（`-v` 記每個請求）。
1024 以下的 port 在 Linux 要 root。

**確認支援 Range**（回 `206` 才對；`200` 代表不支援）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' -r 0-1023 http://<web server>:8080/esxi-ks.iso
```

實測（2026-12-14）：`serve_iso.py` 在 Windows（Python 3.14）與 Ubuntu 20.04（Python 3.8）上，
8 條 keep-alive 連線同時隨機 Range 讀 800–1200 次，內容逐位元組比對 0 錯誤；Python 3.6 只做過語法檢查。
XCC 實機只測過 IIS（2026-12-16，見下方「實機測試」）；`serve_iso.py` 還沒搭 XCC 測過，
第一次用時看它的紀錄有沒有 `started reading ... by Range`。

## hosts.csv

| 欄位 | 說明 |
|---|---|
| `hostname` | FQDN（必填） |
| `ip` | 管理 IP（必填） |
| `serial` / `mac` | 至少填一個。序號不分大小寫、忽略空白。MAC 是**伺服器本身**任一張網卡的 MAC，不是 XCC 的 MAC |
| `netmask` / `gateway` / `vlan` / `mgmt_nic` | 留空就用 site.json 的預設；`mgmt_nic` 可填 `vmnicN` 或 MAC |
| `bmc_ip` | `xcc_redfish.py` 用，不可重複（重複的話 `build_ks_iso.py` 會報錯）；要是這一列那台伺服器的 BMC，`mount` 會核對序號／MAC |

## 會自動做的事

- `%pre`：讀序號 → 比對；比不到再用每張網卡的 MAC 比對 → 寫出該台的 `network` 與 `install` 指令
- 安裝：`rootpw --iscrypted`、`install`（site.json 的 `install`）、`network`（static、VLAN、DNS、FQDN）
- `%firstboot`：NTP、DNS search domain、開 SSH、關 shell 警告、`VM Network` 改成管理 VLAN、
  `/sbin/generate-certificates`（憑證 CN = FQDN）、`auto-backup.sh`，最後重開機。
  紀錄在主機的 `/var/log/ksiso-firstboot.log`。

## 不在清單裡的伺服器

`%pre` 比不到時**不會寫出 `install` 指令**，安裝程式會在動到任何磁碟之前停下來，並在畫面列出它讀到的
`KSISO_SERIAL=…` 和 `KSISO_MAC=…`，照著補進 hosts.csv、重做 ISO。

新 ISO 的檔名帶產生時間，網址會變，所以對這台要**先退片、再用新網址掛載**：

```powershell
python xcc_redfish.py eject --bmc <這台的 BMC> --execute
python xcc_redfish.py mount --hosts hosts.csv --bmc <這台的 BMC> --iso-url http://<web>/<新 ISO> --execute
```

不先退片的話，`mount` 會因為舊 ISO 還掛著而跳過這台。
舊 ISO 先別從 web server 刪掉，其他還在安裝的主機用的是舊網址。

（ESXi 9.1 安裝程式對「不認得的指令」只給警告、會改用 DHCP 繼續裝，所以不能靠寫一行無效指令來擋，
一定要用「缺 install 指令」這種會中止的錯誤。）

## ⚠ 安裝碟

預設 `--firstdisk=local --overwritevmfs` 會挑**第一顆本機碟**。ThinkSystem 常見 M.2 開機碟 + NVMe/SAS 資料碟，
第一顆不一定是 M.2，**可能把要給 vSAN 的資料碟清掉**。上線前請先用一台確認磁碟順序，
把 `install` 改成指定開機碟：

| 情況 | `install` |
|---|---|
| 只有 M.2 是 NVMe，其他碟都在 RAID 卡後面 | `--firstdisk=nvme_pcie --overwritevmfs`（實機測過：M.2 NVMe 2-Bay RAID Kit） |
| 資料碟也是 NVMe（例如 vSAN） | 不能用 `nvme_pcie`；改用 `--firstdisk=<M.2 的型號字串> --overwritevmfs` 或 `--disk=<裝置名>`（型號含空白要先測） |

- 型號要**整串一樣**（不分大小寫），只寫一部分會找不到碟，安裝會停住、不會動到硬碟。
- 型號有空白要加雙引號，在 `site.json` 寫成 `"install": "--firstdisk=\"MODEL NAME\" --overwritevmfs"`。
  沒加的話 `build_ks_iso.py` 會擋下來。（比對規則來自 9.1.1 安裝程式的原始碼；用型號選碟還沒在實機試過）
- 查型號：主機從原廠 ISO 開機，按 Alt+F1 用 root 登入（密碼空白），執行 `localcli storage core device list` 看 Model。不要往下選碟安裝。
- 有兩顆 M.2 要做 RAID1 的話，先做好再查型號；沒做的話只會裝在其中一顆，沒有備援。

不要在條件後面加 `,local`：找不到指定的碟時，會改裝到其他本機碟。

## 改走 PXE

`build_ks_iso.py --ks-only` 只輸出 `KS.CFG`。放到 HTTP 伺服器，PXE 的 `boot.cfg` 改成
`kernelopt=runweasel ks=http://<server>/KS.CFG`，所有主機共用同一份，身分一樣由 `%pre` 判斷。

## ESXi 9.x kickstart 實測重點（2026-12-10，9.1.1 build 25714478）

- 安裝環境的 `%pre` **沒有 `tr`**（`tr: not found`），`sed` 也不支援 `\U`；大小寫與去空白改用 `awk`
  （`toupper` / `gsub`）。`localcli`、`grep -o -E`、`awk` 都能用。
- `%pre` 讀序號用 `localcli hardware platform get`、讀 MAC 用 `localcli network nic list`，兩者在 `%pre` 都正常。
- **不認得的指令只是警告**：畫面顯示警告約 30 秒後，會用 DHCP 繼續安裝。
- 沒有 `install` 指令就會出現 Error「Install method not set」並停止；按 Enter 只會顯示
  「The system was not installed correctly」，不會開始安裝。
- `reboot`（沒加 `--noeject`）會在安裝完成後送出退片指令；nested VM 重開機後直接從硬碟啟動。
  **XCC 實機上沒有退掉**（見下方「實機測試」）：開機順序光碟在本機碟前面的話，裝完可能又從 ISO 開機、一直重裝。
  先把本機碟排在光碟前面（`mount` 設的是一次性光碟開機，不受影響），試裝第一台時盯著裝完那次重開機。
- 安裝時的 `%pre` 診斷紀錄在 `/tmp/ksiso-pre.err`（按 Alt+F1 用 root 登入，密碼空白）。
- 裝好的系統上 `/var/log` 是 ramdisk，重開就會清掉；firstboot 紀錄會另外複製到 `/scratch/log/ksiso-firstboot.log`（在 OSDATA 上）。
- 已在 nested VM 上驗證過的流程：不在清單 → 停止安裝；序號比對成功 → 安裝 → firstboot → 重開 → `verify_hosts.py`。
  Lenovo 實機與 XCC 的結果見下一節。

## Lenovo 實機測試（2026-12-16，單機）

ThinkSystem SR665 V3、XCC2 6.20（Platinum）、ESX 9.1.2 Lenovo custom image（build 25946735）、
M.2 NVMe 2-Bay RAID Kit 當開機碟（另有 7 顆 SAS / SATA 在 RAID 卡後面）；跳板機兼 web server 用 Windows Server + IIS。
主機網卡沒有接線。

- `inventory`、`mount`、`eject` 對實機 XCC 都正常，ISO 掛在 EXT1；XCC 用 HTTP 從 IIS 讀 ISO 可用。
- 從 `mount --execute` 到 `%firstboot` 完成約 **12 分鐘**，過程沒有人工操作。
- 裝完 FQDN、憑證 CN、NTP 設定正確，bootbank 在 M.2（`--firstdisk=nvme_pcie`）。
- **沒有自動退片**：firstboot 完成約 20 分鐘後 eject 退掉 2 個媒體（各是什麼沒確認）。主機沒有又從 ISO 開機。
- 還沒測：`verify_hosts.py`（沒接線）、多台同時安裝、Secure Boot 開啟、XCC 第一代與 XCC3、`serve_iso.py` 搭 XCC。
  `warning` 欄、eject 列出插槽、不讀環境變數這三項是測試之後依回饋加的，只用模擬 BMC 測過。

## 簡報（deck/）

- `ESXi-Bulk-Install-XCC_zh.pptx` / `_en.pptx`：同一份內容的中、英文版，各附一份 `.pdf`。
- 重新產生：`python deck/build_deck.py zh|en|all`（需要 `python-pptx`），輸出到 `deck/`。
- 底版用 Tech Tuesday（vSAN in VCF 9.1）範本，**不在 repo 裡**；路徑寫在 `build_deck.py` 檔頭的 `BASE`，換機器要改。
- 改了工具的行為（參數、流程、限制）要記得一起改簡報，兩邊說法要一致。

## 逐步手冊（manual/）

- `ESXi-Bulk-Install-XCC-Step-by-Step_zh.docx` / `_en.docx`：截圖版逐步手冊，各附一份 `.pdf`（中文 18 頁、英文 16 頁）。
- 安裝畫面與指令輸出來自 2026-12-14 在 nested ESXi 上重跑的實測：一台在清單內（用序號比對到，3 分 36 秒裝好），一台不在清單內（停在 `Install method not set`）。
- XCC 那一步只有指令與說明、沒有截圖（lab 沒有 XCC，實測用 vCenter 掛 ISO 代替）；ISO 用的是 Dell 9.1.1 custom image，客戶請換同 build 的 Lenovo custom image。
- 手冊的產生程式與截圖原檔不在 repo 裡。改了工具行為一樣要回頭改手冊。

## 安全注意

- ISO / KS.CFG 內含 root 密碼雜湊和整份 IP 規劃，裝完就從 web server 移除，不要放到客戶以外的地方。
- `xcc_redfish.py` 預設不驗 BMC 憑證（XCC 多為自簽），要驗就加 `--ca-bundle`。
- `mount` / `eject` 不加 `--execute` 只會印出計畫；`mount` 會跳過序號對不上或已經裝好的主機（見「mount 的防呆」）。
