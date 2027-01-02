Step6  装后检查

  C:\esxi-env\Scripts\python.exe verify_hosts.py --expect-ssh

输入 ESXi root 密码后，逐台检查 DNS 正反解、证书、主机名、版本、NTP、时间、SSH、VLAN。
VLAN 按 Config 里填的值核对。最后一行显示 0 FAIL 才算完成。
加 --expect-build <版本号> 可以核对 ESXi 版本。

----------------------------------------------------------------------
English
----------------------------------------------------------------------

Step6  Post-install check

  C:\esxi-env\Scripts\python.exe verify_hosts.py --expect-ssh

Enter the ESXi root password. Each host is checked: DNS forward and reverse, certificate, hostname, version, NTP, time, SSH, VLAN.
The VLAN is compared with the value in Config. It is complete when the last line shows 0 FAIL.
Add --expect-build <build number> to check the ESXi version.
