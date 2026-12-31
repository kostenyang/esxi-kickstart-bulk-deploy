[English](README.en.md) | **中文**

# esxi-bulk-install v2：ISO 走 HTTPS 443

和上一層資料夾的 v1 一樣：把主機清單（hosts.csv）做成**一顆共用的 ESXi 安裝 ISO**，每台伺服器用 XCC 掛同一顆 ISO
開機，kickstart 的 `%pre` 讀出本機序號和網卡 MAC，比對清單後套用該台的 hostname / IP / VLAN，無人值守裝完。

**v2 和 v1 只差在 XCC 讀 ISO 的方式：**

| | v1（上一層資料夾） | v2（這個資料夾） |
|---|---|---|
| ISO 網址 | `http://<web>/<iso>`（80 或 8080） | `https://<web>/<iso>`（**443**） |
| 防火牆：BMC 網段 → web server | TCP 80 / 8080 | **TCP 443** |
| 憑證 | 不用 | 自簽即可，用 `make_cert.py` 產生；**XCC3 預設會驗證**，掛載前用 `vm_verify.py --off` 關掉，裝完 `--on` |
| `serve_iso.py` | 只有 HTTP | 加 `--cert` / `--key` 就是 HTTPS，預設 443 |
| `xcc_redfish.py mount` | 網址檢查：Range | 網址檢查多一步 TLS 交握；給 `http://` 網址會提醒 |

`build_ks_iso.py`、`verify_hosts.py`、hosts.csv / site.json 格式、mount 的防呆都和 v1 相同。
簡報（`deck/`）與截圖手冊（`manual/`）是 v1 的 HTTP 流程，在上一層資料夾；v2 只有網址、憑證、防火牆這幾處不同。

> 寫給 Lenovo ThinkSystem（XCC）的案子；呼叫的是標準 Redfish，Dell iDRAC / HPE iLO 通常也能用，但沒有實機驗過。

## 檔案

| 檔案 | 用途 |
|---|---|
| `build_ks_iso.py` | 讀 hosts.csv + site.json，產生 `KS.CFG` 和客製 ISO；可用 `install_disk_size_gb` 依容量挑安裝碟（見「安裝碟」） |
| `xcc_redfish.py` | 批次讀 BMC 資產（序號/MAC）、掛 ISO、設一次性光碟開機、重開機、退片 |
| `verify_hosts.py` | 裝完後逐台檢查 DNS 正反解、憑證 CN、hostname、build、NTP、SSH、VLAN（同 v1） |
| `vm_verify.py` | **v2 新增**：讀取、關閉（`--off`）、恢復（`--on`）XCC 虛擬媒體的 `VerifyCertificate`；`--bmc` 或 `--hosts hosts.csv` |
| `make_cert.py` | **v2 新增**：產生 web server 的自簽憑證，輸出 `web.crt` / `web.key`（nginx、`serve_iso.py`）和 `web.pfx`（IIS） |
| `serve_iso.py` | 放 ISO 的簡易 web server（HTTPS、支援 Range，只用 Python 內建模組），給裝不了 nginx 的機器用 |
| `hosts.example.csv` / `site.example.json` | 範本 |
| `site.disk-size.example.json` | 用容量挑安裝碟的 site.json 範本 |
| `bios_setting_vsphere.ps1` | 選用：Lenovo V4（XCC3）安裝前用 Redfish 批次設定 Secure Boot 關、TPM 關、Workload Profile = Virtualization - Max Performance；先讀取比對、確認後才寫，先寫一台再寫其餘。`powershell -ExecutionPolicy Bypass -File .\bios_setting_vsphere.ps1 -f batch\<批次>\bios_hosts.csv -p 10` |
| `batch/example/` | 一批主機的範例清單（`bios_hosts.csv`、`hosts.csv`、`site.json`，容量選碟）；每一批複製成 `batch/<批次>/` 再填。實際的批次資料夾不進 git |
| `lab-test/test_https_serve.py` | 離線測試 HTTPS 這段：憑證、Range、平行讀取、網址檢查、InsertMedia 參數（只用 127.0.0.1） |
| `lab-test/test_mount_guard.py` | 離線測試 `mount` 的防呆（模擬 BMC，不會碰到真的機器） |
| `docs/ESXi-Kickstart-大量安裝-SOP.docx` / `.pdf` | 大量安裝 SOP v1.5（中文）：跳板機準備、HTTPS 443、容量選碟、XCC3 憑證驗證、逐步操作、故障排除 |
| `docs/ESXi-安裝-SOP-M2-RAID1-開機碟.docx` / `.pdf` | M.2 RAID1 開機碟 SOP v1.1（中文）：建 RAID1、確認開機碟、手動或 kickstart 安裝、驗證 |

## 前置條件

- Python 3.8 以上：`python -m pip install pycdlib requests pyVmomi cryptography`
- **ESXi ISO 的 build 要對上 VCF 9.1.x BOM**。Lenovo 機器用 Lenovo custom image（同 build），驅動比較齊。
- **XCC 授權**：掛遠端 ISO 要較高的功能等級：XCC 要 Enterprise、XCC2 要 Platinum、XCC3 要 Premier。
  沒有的話 `xcc_redfish.py` 會回報找不到 CD 插槽（EXT*）。
- ISO 放在 **BMC 網段**連得到的 HTTPS 443 位置，web server 要支援 Range，見下方「web server」。
- DNS 正反解、NTP 先準備好（VCF bring-up / commission 一定會檢查）。
- **UEFI Secure Boot 安裝時要關閉**：開著的話 `%firstboot` 不會執行，NTP、SSH、憑證、VM Network VLAN 都不會設定。
  裝完再開回，開之前在主機上跑 `/usr/lib/vmware/secureboot/bin/secureBoot.py -c` 確認可以開。
- 開機順序本機碟排在光碟前面（實機測試裝完**沒有自動退片**）。

## 步驟

```powershell
# 1. 從 BMC 讀序號與 MAC（填 hosts.csv 用）
python xcc_redfish.py inventory --bmc 10.1.1.11,10.1.1.12 --csv inventory.csv

# 2. 複製範本，填好 hosts.csv / site.json（同一列的 bmc_ip 和 serial 要照 inventory.csv 成對抄，mount 會核對）
#    root 密碼：site.json 填 SHA-512 雜湊（python build_ks_iso.py --hash-password 產生），
#    或留空，執行時用 ESXI_ROOT_PASSWORD 環境變數或互動輸入

# 3. 產生 ISO（同時輸出 KS.CFG 供檢查）
python build_ks_iso.py --iso <ESXi ISO> --hosts hosts.csv --site site.json --out out

# 4. web server 開 HTTPS 443（見下方「web server」），把 out\*.iso 放上去，先確認回 206
python make_cert.py --name <web server 的 IP> --out cert
curl -k -s -o /dev/null -w '%{http_code}\n' -r 0-1023 https://<web>/<iso>
#    再測 BMC 抓不抓得到：每個 BMC 網段挑一台，掛「原廠 ISO」再退掉。--no-reset 不會重開主機；
#    原廠 ISO 不會自動安裝，萬一主機剛好重開也不會被重裝。web server 的紀錄要看得到這幾個 BMC 的 IP
#    XCC3 會驗證 web server 憑證，自簽的會被拒（mount 回 insert media HTTP 500）：先把驗證關掉
python vm_verify.py --hosts hosts.csv --off
python xcc_redfish.py mount --hosts hosts.csv --bmc <每個網段一台> --iso-url https://<web>/<原廠 ISO> --execute --no-reset
python xcc_redfish.py eject --hosts hosts.csv --bmc <每個網段一台> --execute

# 5. 掛載＋開機：先試裝一台，先看計畫（dry run），確認後加 --execute
#    !! --execute 會把主機強制重開並從 ISO 重裝；已經裝好的會跳過，見下方「mount 的防呆」
#    mount 會先從這台機器對 --iso-url 做 TLS 交握、抓前 1 KiB，回報是否支援 Range（只提醒、不擋）
python xcc_redfish.py mount --hosts hosts.csv --bmc <第一台的 BMC> --iso-url https://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --bmc <第一台的 BMC> --iso-url https://<web>/<iso> --execute
#    第一台通過驗證（第 7 步）後再裝其餘的：先看計畫，確認裝好的主機都列在 skipped，再加 --execute
python xcc_redfish.py mount --hosts hosts.csv --iso-url https://<web>/<iso>
python xcc_redfish.py mount --hosts hosts.csv --iso-url https://<web>/<iso> --execute

# 6. 等安裝與 firstboot 完成（主機共重開兩次：裝完一次、firstboot 最後一次；第二次開完才驗證）

# 7. 驗證（build 填 VCF BOM 的 ESXi build）；試裝那台要另存一份只有那一列的 CSV 來跑
#    VLAN 只填在 site.json、hosts.csv 的 vlan 留空時，要加 --vlan <ID>
python verify_hosts.py --hosts hosts.csv --expect-build <build> --expect-ssh

# 8. 退片：會退掉每台 XCC 上所有掛著的媒體，先看計畫列出的插槽與網址再執行
python xcc_redfish.py eject --hosts hosts.csv
python xcc_redfish.py eject --hosts hosts.csv --execute

# 9. 把虛擬媒體的憑證驗證開回來
python vm_verify.py --hosts hosts.csv --on
```

`mount` 檢查網址時會印出（正常的樣子）：

```
ISO URL check: TLS handshake OK (TLSv1.3, port 443)
ISO URL check: 206 Partial Content, 702 MiB - Range supported
```

BMC 帳密用 `BMC_USER` / `BMC_PASSWORD` 環境變數，或執行時輸入（所有 BMC 用同一組）。
分批安裝、mount 的防呆、hosts.csv 欄位、不在清單裡的伺服器，做法都和 v1 一樣，見上一層的 README；
指令裡的 `http://` 換成 `https://` 即可。

## web server

ISO 是 **XCC 自己去抓的**，不是跳板機、也不是伺服器的 OS。連線：

| 連線 | 用途 |
|---|---|
| 跳板機 → XCC，HTTPS 443（Redfish） | 下指令：掛哪個 URL、一次性光碟開機、重開 |
| **XCC → web server，HTTPS 443** | XCC 讀 ISO；防火牆要放行 **BMC 網段 → web server TCP 443** |
| 跳板機 → web server，HTTPS 443 | `mount` 的網址檢查、`curl` 確認 206 |
| XCC → 伺服器（內部 USB） | 伺服器看到一台虛擬光碟 |
| 跳板機 → ESXi 管理 IP，HTTPS 443 | `mount` 檢查是不是已經裝好、`verify_hosts.py` 驗證 |

主機的管理網不用連到 web server，也不需要 DHCP / PXE。

**條件**
- 只放靜態檔案；**要支援 HTTP Range**（XCC 分段讀 ISO，要回 `206 Partial Content`）。
  nginx / IIS / Apache 預設都支援；**IIS 要另外加 `.iso` 的 MIME 類型**，不然回 404。
- **憑證可以自簽，但 XCC3 預設會驗證**：SR650 V4（XCC3 韌體 2.03）的虛擬媒體 `VerifyCertificate` 預設是 `true`，
  而且沒有地方匯入信任的憑證；自簽憑證會在 TLS 交握時被 XCC 拒絕，`mount` 回 `insert media EXT1: HTTP 500 InternalError`，
  web server 的紀錄看不到 XCC 的 IP。掛載前用 `vm_verify.py --off` 把它改成 `false`，裝完用 `--on` 改回。
  `make_cert.py` 的 `--name` 填 `--iso-url` 裡寫的 IP 或 FQDN。
- **IIS 不要用 IIS 自己產生的憑證**：Lenovo 文件提醒那種憑證掛載可能出錯，建議改用 openssl 產生的憑證，
  做成 `.pfx` 匯入 IIS。`make_cert.py` 產生的就是這種（RSA 2048、SHA-256），不需要另外裝 openssl。
- `curl` 檢查要加 `-k`（自簽憑證不加會失敗，exit 60）。
- XCC 帳號要有 Remote Console 與 Remote Disk Access 權限。
- 檔名用英數、不要空白；Linux 分大小寫，URL 要跟檔名一致。
- ISO 內含 root 密碼雜湊與 IP 規劃，`web.key` / `web.pfx` 是私鑰：只開給 BMC 網段，裝完就停服務、刪檔。

**做法（擇一）**

```bash
# A. Linux 裝 nginx（RHEL / Rocky）
python3 make_cert.py --name <web server 的 IP> --out cert      # 在跳板機做好再複製過來也可以
#    伺服器內建的 cryptography 太舊（< 3.0，例如 Ubuntu 20.04 / RHEL 8）時只產生 web.crt / web.key，nginx 夠用；
#    也可以直接用 openssl（OpenSSL 1.1.1 以上）：
#    openssl req -x509 -newkey rsa:2048 -sha256 -days 365 -nodes -keyout cert/web.key -out cert/web.crt \
#      -subj "/CN=<web server 的 IP>" -addext "subjectAltName=IP:<web server 的 IP>"
sudo dnf install -y nginx
sudo mkdir -p /etc/nginx/ksiso && sudo cp cert/web.crt cert/web.key /etc/nginx/ksiso/
sudo chmod 600 /etc/nginx/ksiso/web.key
sudo tee /etc/nginx/conf.d/ksiso.conf >/dev/null <<'EOF'
server {
    listen 443 ssl;
    ssl_certificate     /etc/nginx/ksiso/web.crt;
    ssl_certificate_key /etc/nginx/ksiso/web.key;
    ssl_protocols       TLSv1.2 TLSv1.3;
    root /usr/share/nginx/html;
}
EOF
sudo cp esxi-ks.iso /usr/share/nginx/html/
sudo restorecon -Rv /etc/nginx/ksiso /usr/share/nginx/html   # SELinux
sudo nginx -t && sudo systemctl enable nginx && sudo systemctl restart nginx   # Ubuntu 裝完就在跑，要 restart 才會載入 443
sudo firewall-cmd --permanent --add-rich-rule='rule family=ipv4 source address=<BMC 網段/遮罩> service name=https accept'
sudo firewall-cmd --reload
#    Ubuntu：sudo apt install -y nginx；設定檔放 /etc/nginx/conf.d/，檔案放 /var/www/html/，root 那行跟著改；
#    沒有 SELinux / firewalld，ufw 預設沒開，有開的話：sudo ufw allow from <BMC 網段/遮罩> to any port 443 proto tcp

# B. 有 Docker（ksiso.conf 同上，路徑改成 /etc/nginx/ksiso/...）
docker run -d --name ksiso -p 443:443 -v /srv/iso:/usr/share/nginx/html:ro \
  -v /srv/cert:/etc/nginx/ksiso:ro -v /srv/ksiso.conf:/etc/nginx/conf.d/ksiso.conf:ro nginx

# C. 裝不了套件（隔離網路）：serve_iso.py，只要 python3（3.6 以上）
python3 serve_iso.py --dir /srv/iso --cert cert/web.crt --key cert/web.key --allow <BMC 網段/遮罩>,<跳板機 IP>
#    預設 443；Linux 要 root，並開防火牆 443/tcp。Windows 跳板機也能跑（New-NetFirewallRule 開 443 給 BMC 網段）
```

```powershell
# D. Windows Server 的 IIS（跳板機兼 web server）
Install-WindowsFeature -Name Web-Server -IncludeManagementTools
New-Item -ItemType Directory C:\inetpub\wwwroot\iso
C:\Windows\System32\inetsrv\appcmd.exe set config /section:staticContent "/+[fileExtension='.iso',mimeType='application/octet-stream']"
copy out\<iso> C:\inetpub\wwwroot\iso\
#    憑證：用 make_cert.py 的 web.pfx，不要用 IIS 管理員產生的自我簽署憑證
python make_cert.py --name <跳板機 IP> --out cert
$c = Import-PfxCertificate -FilePath cert\web.pfx -CertStoreLocation Cert:\LocalMachine\My
New-WebBinding -Name "Default Web Site" -Protocol https -Port 443
(Get-WebBinding -Name "Default Web Site" -Protocol https).AddSslCertificate($c.Thumbprint, "my")
New-NetFirewallRule -DisplayName "ksiso https" -Direction Inbound -Protocol TCP -LocalPort 443 -RemoteAddress <BMC 網段/遮罩> -Action Allow
#    網址是 https://<跳板機 IP>/iso/<iso>
#    IIS 裝好預設也會開 80（防火牆規則「World Wide Web Services (HTTP Traffic-In)」）；只要 443 的話可以拿掉 http 繫結：
#    Remove-WebBinding -Name "Default Web Site" -Protocol http -Port 80
#    裝完：Remove-WebBinding -Name "Default Web Site" -Protocol https -Port 443，再刪憑證（Cert:\LocalMachine\My）與 cert 資料夾
```

`make_cert.py` 有設 `PFX_PASSWORD` 環境變數時，`web.pfx` 用這組密碼保護（`Import-PfxCertificate` 要加
`-Password (Read-Host -AsSecureString)`）；沒設就沒有密碼。已經有 `web.*` 的話不會覆蓋。

`serve_iso.py`：給了 `--cert` / `--key` 就是 HTTPS，預設 port 443（沒給就是 v1 的 HTTP 8080）；TLS 1.2 以上。
只送 `--dir` 底下的檔案，不列目錄、不送隱藏檔，只接受 GET / HEAD；`--allow` 以外的來源回 403（跳板機也要列進去，
不然 `mount` 的網址檢查會得到 403）。啟動時會印出每個檔案的 https 網址和檢查指令；有人用 `http://` 連 443
會記一行 `TLS handshake failed`，不影響其他連線。

**確認支援 Range**（回 `206` 才對；`200` 代表不支援）：

```bash
curl -k -s -o /dev/null -w '%{http_code}\n' -r 0-1023 https://<web server>/esxi-ks.iso
```

## 安裝碟：用容量挑

有 M.2 開機碟、又有 NVMe / SAS 資料碟的伺服器，`--firstdisk=local`、`nvme_pcie`、`lsi_mr3` 都可能挑到資料碟；
用型號要整串一字不差才找得到。改用容量：site.json 加 `install_disk_size_gb`，`install` 只留其他選項
（範本 `site.disk-size.example.json`）：

```json
"install": "--overwritevmfs",
"install_disk_size_gb": [400, 500]
```

- `%pre` 讀 `storage core device list`，只有**剛好一顆**容量在 min～max GB（10^9）的本機碟時，才寫 `install --disk=<那顆碟>`；
  0 顆或 2 顆以上就不寫，安裝程式停住，不碰任何碟。
- 設了 `install_disk_size_gb` 時，`install` 不可以有 `--firstdisk` / `--disk`，`build_ks_iso.py` 會擋。
- SR650 V4（M.2 480 GB × 2 RAID 1，VD 約 446 GiB）用 `[400, 500]`：只選中 M.2，3.84 TB NVMe、3.2 TB SAS 都不會被選中。

## 測試狀態

- 2026-12-30 lab（離線，只用 127.0.0.1）：`python lab-test/test_https_serve.py` 0 FAIL；`serve_iso.py` 用
  Python 3.14 與 3.8 各跑一次，3.8 那次開在 443。內容：Range 206 / 416、整檔下載雜湊、8 個連線平行讀、
  `http://` 打 443 後伺服器照常服務、`--allow` 403、`mount` 的網址檢查、InsertMedia 送出 `TransferProtocolType: HTTPS`。
- 同日用 curl 測：`-k` 回 206、限定 TLS 1.2 也回 206；真的 Lenovo ESX 9.1.1 ISO（702 MiB）走 HTTPS 整檔下載雜湊相符。
- `make_cert.py` 的 `.pfx`（有、沒有密碼）Windows `certutil -dump` 讀得出來。
- 2026-12-30 lab 實機（從 Windows 跳板機驗證，BMC 網段用跳板機代替）：
  - **IIS**（Windows Server 2022）照做法 D：裝 IIS 46 秒、不用重開；`web.pfx` 有、沒有密碼都匯入成功；`curl -k` 206、
    TLS 1.2 也 206、`application/octet-stream`、整檔 702 MiB 雜湊相符；`mount` 網址檢查 `TLS handshake OK`。
  - **nginx 1.18**（Ubuntu 20.04）照做法 A：206、TLS 1.2 / 1.3、整檔雜湊相符。抓到兩件事已改進這份 README：
    裝完 nginx 就在跑，要 `restart` 才會開 443；系統的 cryptography 2.8 太舊，`make_cert.py` 已改成只產生 crt / key。
  - **serve_iso.py**（Ubuntu 20.04，Python 3.8，root 開 443）照做法 C：206、整檔雜湊相符、`--allow` 以外 403。
- 2026-12-30 Lenovo 實機：SR650 V4、XCC3 Premier 韌體 2.03、Lenovo ESXi 9.1.2（25946735）、跳板機 IIS 443、`web.pfx`：
  `vm_verify.py --off` 後掛載成功；`install_disk_size_gb: [400, 500]` 只選中 M.2 RAID 1，安裝成功，NVMe 與 SAS 沒有被動到。
- **還沒測**：RHEL 的 dnf / SELinux / firewalld 那幾行、
  Docker、Python 3.6。
  第一台試裝時看 web server 紀錄有沒有 BMC 的 IP 在讀檔（IIS：`C:\inetpub\logs\LogFiles\W3SVC1\`；nginx：
  `/var/log/nginx/access.log`；`serve_iso.py` 會記 `started reading ... by Range`）。

## 安全注意

- ISO / KS.CFG 內含 root 密碼雜湊和整份 IP 規劃；`cert/` 裡的 `web.key`、`web.pfx` 是私鑰。裝完就從 web server 移除。
- `xcc_redfish.py` 預設不驗 BMC 憑證（XCC 多為自簽），要驗就加 `--ca-bundle`。
- `mount` / `eject` 不加 `--execute` 只會印出計畫；`mount` 會跳過序號對不上或已經裝好的主機。
