Step5  挂载 ISO 并安装 ESXi

警告：mount 加了 --execute 会重启服务器，并覆盖安装盘。先做一台，确认没问题再做其余的。

网址换成 Step4 显示的。

1. 读取序列号（只读），填进或核对 hosts.csv。填好后要重新做 Step3：
  C:\esxi-env\Scripts\python.exe xcc_redfish.py inventory --csv inventory.csv
2. 预览，不改任何东西：
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso
   看 skipped（跳过原因）和 warning。显示 powered off 的，要先确认是新机器，不是已装好但关着的 ESXi。
3. 先装一台：
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso --bmc 192.168.20.11 --execute
   装好后服务器会自动关机，这是正常的：先弹出 ISO，再手工开机。
4. 这一台装好、Step6 检查通过后，再装其余的（已装好的会自动跳过）：
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso --execute
5. 全部装完后弹出 ISO，并恢复证书验证：
  C:\esxi-env\Scripts\python.exe xcc_redfish.py eject
  C:\esxi-env\Scripts\python.exe xcc_redfish.py eject --execute

- 挂载时会自动关闭 XCC 的证书验证，并记在 vm_verify_state.json；弹出时按这个文件恢复。弹出之前不要删除它。
- eject 会弹出该 XCC 上所有虚拟光驱，不只是这个 ISO。
- 单独查看证书验证的状态：C:\esxi-env\Scripts\python.exe vm_verify.py --bmc 192.168.20.11

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Step5  Mount the ISO and install ESXi

WARNING: mount with --execute restarts the server and OVERWRITES the install disk. Do one server first, then the others.

Use the address shown by Step4.

1. Read the serial numbers (read only), fill in or check hosts.csv. Then do Step3 again:
  C:\esxi-env\Scripts\python.exe xcc_redfish.py inventory --csv inventory.csv
2. Preview, changes nothing:
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso
   See skipped (the reason) and warning. "powered off": make sure it is a new server, not one with ESXi that is switched off.
3. Install one server first:
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso --bmc 192.168.20.11 --execute
   A finished server powers itself off, this is normal: eject the ISO, then power it on.
4. When it is installed and passes Step6, install the others (installed ones are skipped):
  C:\esxi-env\Scripts\python.exe xcc_redfish.py mount --iso-url https://192.168.10.5/esxi-install.iso --execute
5. When all are installed, eject the ISO and turn the certificate check back on:
  C:\esxi-env\Scripts\python.exe xcc_redfish.py eject
  C:\esxi-env\Scripts\python.exe xcc_redfish.py eject --execute

- mount turns off the certificate check of the XCC and notes it in vm_verify_state.json; eject uses this file to turn it back on. Do not delete it before the eject.
- eject removes ALL virtual media of that XCC, not only this ISO.
- Show the certificate check: C:\esxi-env\Scripts\python.exe vm_verify.py --bmc 192.168.20.11
