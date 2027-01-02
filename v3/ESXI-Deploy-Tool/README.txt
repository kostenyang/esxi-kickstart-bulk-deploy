ESXI部署工具（批量设定 BIOS 和安装 ESXi，Lenovo SR650 V4）

第一次使用
  1. 解压到 C:\ESXI-Deploy-Tool（路径里不要有中文）。
  2. 把 ESXi 原版 ISO 放进 iso 文件夹。
  3. 右键 ESXI部署工具.bat，选“以管理员身份运行”。第一次会自动安装 Python 环境（电脑上要有 Python 3.13 64 位）。
  4. 选 C，填写网络参数和服务器清单。
  5. 选 A，从头到尾做一批。

以后每做新的一批
  选 C，网络参数直接按回车沿用，只换服务器清单，再选 A。

需要你手工做的
  - 填主机名、ESXi IP、XCC IP（序列号自动读取）
  - 输入一次 XCC 账号密码、两次 ESXi root 密码
  - 手工选择 ISO
  - 写入 BIOS、重启、覆盖安装盘之前确认

说明
  - 安装会覆盖系统盘。只选设定大小范围内的一块本地盘，找到 0 块或多块会停止，不动磁盘。
  - 下载服务会开在另一个窗口，全部装完之前不要关。它只允许清单里的 XCC 下载。
  - 装好后服务器会自动关机。程序从 XCC 看到关机，就弹出 ISO 并重新开机，不需要连到 ESXi 网段，也不用去控制台看。安装期间不要手工关机或开机。
  - 菜单窗口中途关掉了也没关系，重新打开后选第 8 项继续等。
  - 已经用本工具装过的服务器会记在 Step5_Install_ESXi\install_state.json，下次自动跳过。要重装用第 7 项。
  - 密码只放在内存里，关掉窗口就没有了。
  - 全部做完后，关掉下载服务窗口，删除 Step3_Build_ISO\out 和 Step4_Serve_ISO\cert。
  - 各 Step 文件夹里的脚本也可以单独运行，做法看里面的 README.txt。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

ESXI部署工具 - ESXi Deployment Tool (BIOS settings and ESXi install for many Lenovo SR650 V4 servers)

First use
  1. Unzip to C:\ESXI-Deploy-Tool (no Chinese characters in the path).
  2. Put the original ESXi ISO into the iso folder.
  3. Right-click ESXI部署工具.bat and choose "Run as administrator". The first run installs the Python environment (Python 3.13 64-bit must be on the computer).
  4. Choose C and fill in the network settings and the server list.
  5. Choose A to do a whole batch.

Each new batch
  Choose C, press Enter to keep the network settings, enter the new server list, then choose A.

What you do by hand
  - Enter hostname, ESXi IP and XCC IP (serial numbers are read automatically)
  - Enter the XCC user name and password once, and the ESXi root password twice
  - Choose the ISO
  - Confirm before the BIOS is written, before restarts, and before the install disk is overwritten

Notes
  - The install overwrites the system disk. It only uses one local disk in the size range you set; with 0 or more than 1 such disk it stops and touches nothing.
  - The download service runs in another window. Keep it open until all installs are done. Only the XCCs in the list may download.
  - A finished server powers itself off. The tool sees this through the XCC, ejects the ISO and powers the server on again. No path to the ESXi network is needed and no console watching. Do not switch the servers on or off by hand during the install.
  - If the menu window was closed, open it again and choose item 8 to go on waiting.
  - Servers installed with this tool are recorded in Step5_Install_ESXi\install_state.json and skipped next time. Use item 7 to reinstall one.
  - Passwords are kept in memory only and are gone when the window is closed.
  - When everything is done, close the download window and delete Step3_Build_ISO\out and Step4_Serve_ISO\cert.
  - The scripts in the Step folders can also be run one by one, see the README.txt in each folder.
