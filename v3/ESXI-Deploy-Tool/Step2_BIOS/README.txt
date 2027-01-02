Step2  BIOS 设定（必须在安装 ESXi 之前做）

目标：Secure Boot 关闭、TPM 关闭、Workload Profile = Virtualization - Max Performance。

在本文件夹打开 PowerShell：
  powershell -ExecutionPolicy Bypass -File .\bios_setting_vsphere.ps1 -p 5

1. 输入 XCC 账号和密码，脚本先检查并列出差异，不会改任何东西。
2. 问是否写入：只想检查就输入 n，输入 y 才写入。先写第一台，成功后再问是否继续。
3. 问是否重启：输入 y 才重启。开机中的服务器会被强制重启。
4. 脚本自动等待并复查。没有生效的会补写并再重启，最多 2 次。
5. 全部显示“三项都已生效”，或检查结果全部是“不需修改”，才进入 Step3。

结果在 vsphere_bios_<时间> 文件夹里。Recheck 行：OK = 已生效，FAIL = 未生效。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Step2  BIOS settings (must be done BEFORE installing ESXi)

Target: Secure Boot off, TPM off, Workload Profile = Virtualization - Max Performance.

Open PowerShell in this folder:
  powershell -ExecutionPolicy Bypass -File .\bios_setting_vsphere.ps1 -p 5

1. Enter the XCC user name and password. The script first checks and lists the differences; nothing is changed.
2. Write? Enter n to check only, y to write. The first host is written alone, then you are asked to go on.
3. Restart? Only y restarts. Servers that are on are restarted by force.
4. The script waits and checks again. A setting that was not kept is rewritten and the host restarted again, up to 2 times.
5. Go to Step3 only when every host shows "all three in effect", or the check shows only "OK".

Results are in the folder vsphere_bios_<time>. Recheck line: OK = in effect, FAIL = not in effect.
