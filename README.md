# 西电校园网自动登录与 IPv6 保持

学校每月 1 号凌晨会踢下线，浏览器弹出的深澜（srun）认证页需要手动连接。本工具调用同一套认证 API，配合 Windows 计划任务自动完成登录、在线检测和 IPv6 恢复。

## 快速开始

以下命令均在“管理员 PowerShell”中运行。项目目录安装后会限制为仅 `Administrators` 和 `SYSTEM` 可访问。

### 1. 写入账号

```powershell
cd C:\xidian-auto-login
powershell -ExecutionPolicy Bypass -File .\set_account.ps1
```

脚本会隐藏输入密码，更新 `config.json`，并收紧目录权限。任一本地管理员均可执行该脚本更换账号，不需要重建计划任务。

`user_type` 说明（账号中 `@` 后面的运营商）：

| 场景 | user_type |
|------|-----------|
| 只上校园网 / 不选运营商 | `""` |
| 移动 | `cmcc` |
| 联通 | `unicom` |
| 电信 | `ctcc` 或 `telecom`（以门户下拉框为准） |

若门户登录框显示 `2023xxxx@cmcc`，则 `username` 填 `2023xxxx`，`user_type` 填 `cmcc`。

### 2. 安装计划任务

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithFixTask
```

默认创建：

- `XidianNetworkAutoLogin`：每月 1 号 01:00 登录；
- `XidianNetworkMonitor`：每 4 分钟检查在线状态和 IPv6；
- `XidianFixIPv6`：开机 30 秒后自动运行，也可按需触发；优先重新固定当前 IPv6 网关邻居。

卸载：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
```

### 3. 手动验证

安装后普通用户无权读取配置，手动命令同样需要在管理员 PowerShell 中运行：

```powershell
python .\auto_login.py --once -v
python .\auto_login.py --probe
```

## 运行模式

| 命令 | 作用 |
|------|------|
| `python auto_login.py --once` | 登录一次并检查 IPv6，适合计划任务 |
| `python auto_login.py --watch` | 常驻检查，掉线后重连 |
| `python auto_login.py --status` | 查询在线状态 |
| `python auto_login.py --probe` | 输出活动网卡、源地址和 IPv6 探测结果 |
| `python auto_login.py --logout` | 注销当前会话 |
| `python auto_login.py --fix-ipv6` | 仅执行 IPv6 修复 |

## 配置项

参考 `config.example.json`。西电默认参数已填好：

- 门户：`https://w.xidian.edu.cn`
- `ac_id`：`8`
- `enc`：`srun_bx1`
- `double_stack`：`true`，默认按双栈登录

通常只需修改 `username`、`password` 和 `user_type`。

IPv6 相关项：

| 配置 | 默认 | 作用 |
|------|------|------|
| `ipv6_check` | `true` | 将 IPv6 可用性计入整体成功；失败时任务返回非零 |
| `ipv6_keepalive` | `0` | `renew6` 保活间隔（秒）；`0` 表示关闭 |
| `ipv6_wait` | `8` | 网卡重启后的等待秒数 |

`ipv6_keepalive` 仅作为临时诊断手段。正常情况下应保持 `0`，优先修复网关邻居状态。

## IPv6 间歇失效与修复

### 典型现象

- IPv6 地址仍然有效，默认路由也存在；
- 网关链路本地地址可以 ping 通；
- 公网 IPv6 TCP/UDP 全部超时；
- 执行 `ipconfig /renew6` 后短暂恢复，数分钟后再次失效。

该现象通常不是地址过期或认证失效，而是 Windows 对 IPv6 网关的邻居缓存老化。`renew6` 会暂时重新触发邻居/路由状态，因此看起来像“续租修复”，但无法长期维持。

### 固定网关邻居

重启、驱动重装或网卡重新枚举后，Windows 的接口索引会变化（例如从 `8` 变成 `7`），此前手工固定的邻居可能不再生效；此时 `renew6` 只能短暂恢复。

安装脚本会创建 `XidianFixIPv6` 任务，在开机 30 秒后重新读取**当前默认路由和网关 MAC** 并绑定静态邻居。监控修复也会先执行这一步，只有固定邻居后仍不可达，才继续执行 `renew6`、双栈重登或重启网卡。因此不需要手工维护接口索引。

在管理员 PowerShell 中查询当前 IPv6 默认网关：

```powershell
$route = Get-NetRoute -AddressFamily IPv6 -DestinationPrefix '::/0' |
  Where-Object { $_.NextHop -ne '::' } |
  Sort-Object { $_.RouteMetric + $_.InterfaceMetric } |
  Select-Object -First 1
$adapter = Get-NetAdapter -InterfaceIndex $route.InterfaceIndex
$neighbor = Get-NetNeighbor -InterfaceIndex $route.InterfaceIndex -IPAddress $route.NextHop
$route.NextHop
$neighbor.LinkLayerAddress
```

确认网关 MAC 后写入持久邻居：

```powershell
netsh interface ipv6 add neighbors "$($adapter.Name)" `
  "$($route.NextHop)" "$($neighbor.LinkLayerAddress)" store=persistent
```

写入后网关邻居状态应显示为 `Permanent`。删除静态邻居：

```powershell
netsh interface ipv6 delete neighbors "$($adapter.Name)" "$($route.NextHop)"
```

注意：静态邻居绑定当前网关 MAC。校园网关更换设备或主备切换后，需要重新运行 `fix_ipv6_admin.ps1` 绑定新网关。单靠持久存储也可能在重启后被清空，开机任务会自动重绑。

### 临时 IPv6 源地址

若网卡同时存在稳定全局地址和 `SuffixOrigin` 为 `Random` 的临时地址，校园网可能丢弃临时源地址发出的流量：显式绑定稳定地址可以连通，而 `curl` 和浏览器按系统默认选源会超时。修复脚本会：

- 持久关闭 Windows 临时 IPv6 地址（`netsh interface ipv6 set privacy state=disabled store=persistent`）；
- 对现有 `Random` 地址设置 `SkipAsSource` 并移除；
- 连通性探测使用系统默认选源路径，只有默认路径通过才算健康。

可用以下命令检查是否还残留临时源地址：

```powershell
Get-NetIPAddress -InterfaceAlias "以太网" -AddressFamily IPv6 |
  Select-Object IPAddress, SuffixOrigin, SkipAsSource
```

## 工作原理

与浏览器登录流程一致：

1. `GET /cgi-bin/rad_user_info` 判断在线状态并获取客户端 IP；
2. `GET /cgi-bin/get_challenge` 获取 token；
3. 按门户 JavaScript 规则执行 `XEncode`、自定义 Base64、HMAC-MD5 和 SHA1；
4. `GET /cgi-bin/srun_portal?action=login` 提交认证。

仅依赖 Python 标准库，不需要 Selenium 或浏览器。

## 安全设计

- `config.json` 保存账号密码，不进入 Git；
- 安装和换账号脚本将目录 ACL 限制为 `Administrators` 与 `SYSTEM`；
- 计划任务直接调用绝对路径的 `pythonw.exe`，不执行普通用户可修改的异步 VBS；
- 使用进程互斥避免多个任务并发登录或修复；
- 认证请求默认直连，不继承系统代理；
- 调试日志对 token、用户名和密码字段脱敏；
- 日志按 5 MB 轮转，保留 3 个历史文件；
- IPv6 修复不再执行 `release6`，单次探测失败不会触发注销或网卡重启；
- IPv6 修复先重绑当前默认网关的静态邻居，避免 `renew6` 的短暂恢复掩盖根因；
- IPv6 修复关闭并清理可能被校园网丢弃的 Windows 临时源地址；
- IPv6 健康探测必须通过系统默认选源路径，绑定单一地址成功不能单独判为健康；
- 网关绑定任务开机后自动运行，不依赖重启后可能变化的接口索引；
- IPv6 修复失败时任务返回非零，不再假报成功。

### 公共计算机与多人共用

在机房、实验室或多人共用的服务器上部署时，`config.json` 中的校园网账号是整机共享的，必须确保普通用户不能读取或修改它。

1. 不要把项目放在 `C:\Users\Public`、共享盘、FAT/exFAT 移动盘或其他所有用户可写的目录。建议固定放在 `C:\xidian-auto-login`。
2. 安装和换账号都必须由管理员执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithFixTask
powershell -ExecutionPolicy Bypass -File .\set_account.ps1
```

3. 安装脚本会关闭权限继承，只授予 `Administrators` 和 `SYSTEM` 完全控制。可用下面的命令复核：

```powershell
icacls C:\xidian-auto-login
```

输出中不应出现 `Users`、`Authenticated Users` 或 `Everyone` 对配置和脚本的可读写权限。

4. 从其他目录复制项目后，NTFS 权限不会随文件复制保留，必须重新执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -PermissionsOnly
```

5. 不要允许普通用户直接编辑 `config.json`。换账号应使用 `set_account.ps1`，密码不会出现在命令行参数或历史记录中。

6. 同一台机器上的所有 Windows 用户共用同一份配置和同一个校园网账号；任一用户执行注销，会影响所有使用者。需要多人使用不同账号时，应分别部署到不同机器，当前实现不支持按 Windows 用户隔离配置。

7. 公共计算机上的其他本地管理员仍可修改配置并读取密码。因此只应在受信任的管理员环境中使用；若无法信任所有管理员，建议使用专用校园网账号、定期更换密码，并启用 BitLocker 保护离线磁盘。

## 常见问题

**提示登录失败或返回 ecode**

使用管理员 PowerShell 运行 `python auto_login.py --once -v`，查看 `login.log`。常见原因是密码错误、`user_type` 不正确或 `ac_id` 不是 `8`。可在浏览器认证页按 F12，查看 `srun_portal` 请求参数并对照。

**计划任务未运行**

在任务计划程序中查看 `XidianNetworkAutoLogin` 的上次运行结果，并确认 `config.json` 与脚本位于同一目录。手动触发：

```powershell
schtasks /Run /TN "XidianNetworkAutoLogin"
```

**证书报错**

优先安装学校门户证书链并确认系统时间正确。不建议长期设置 `"verify_ssl": false`，该设置会增加认证信息泄露风险。

**IPv6 再次失效**

先运行 `python auto_login.py --probe`，确认活动网卡、源地址和 HTTPS 探测结果。若地址和路由存在但公网探测失败，重新检查网关邻居是否为 `Permanent`，以及网关 MAC 是否发生变化。

**调整登录时间**

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -At 00:58 -WithFixTask
```
