# 西电校园网每月断网自动重连

学校每月 1 号凌晨会踢下线，浏览器弹出的深澜（srun）认证页需要手动点连接。本工具用 HTTP 调用同一套认证 API，配合 Windows 计划任务自动完成。

## 快速开始

1. 复制配置并填写学号、校园网密码：

```powershell
cd xidian-auto-login
copy config.example.json config.json
notepad config.json
```

`user_type` 说明（账号里 `@` 后面的运营商）：

| 场景 | user_type |
|------|-----------|
| 只上校园网 / 不选运营商 | `""` |
| 移动 | `cmcc` |
| 联通 | `unicom` |
| 电信 | `ctcc` 或 `telecom`（以门户下拉框为准） |

若门户登录框里账号显示为 `2023xxxx@cmcc`，则 `username` 填 `2023xxxx`，`user_type` 填 `cmcc`。

2. 手动试一次（必须先通一次再挂计划任务）：

```powershell
python auto_login.py --once -v
```

看到 `登录成功` 或 `已在线` 即可。也可用 `python auto_login.py --status` 只查状态。

3. 用**管理员 PowerShell**注册计划任务（会同时收紧目录权限）：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -WithFixTask
```

卸载计划任务：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall
```

## 运行模式

| 命令 | 作用 |
|------|------|
| `python auto_login.py --once` | 登录一次（默认重试 30 次、间隔 30 秒），给计划任务用 |
| `python auto_login.py --watch` | 常驻检查，掉线就重连 |
| `python auto_login.py --status` | 只查是否在线 |
| `python auto_login.py --logout` | 注销 |
| `python auto_login.py --once -v` | 调试日志（写入 `login.log`） |

`--once` 默认会在约 15 分钟内反复尝试，用来覆盖“1 点左右才断”的抖动。

## 配置项

见 `config.example.json`。西电默认已经填好：

- 门户：`https://w.xidian.edu.cn`
- `ac_id`: `8`（与你给的成功页 URL 一致）
- `enc`: `srun_bx1`

一般只需改 `username` / `password` / `user_type`。

IPv6 相关项：

| 配置 | 默认 | 作用 |
|------|------|------|
| `ipv6_check` | `true` | 是否把 IPv6 可用性计入整体成功；失败会让任务返回非零 |
| `ipv6_keepalive` | `60` | Windows 非破坏性 `renew6` 保活间隔（秒），`0` 关闭 |
| `ipv6_wait` | `8` | 网卡重启后等待秒数 |

本机实测 IPv6 会在 `renew6` 后约 3～6 分钟再次失效，因此默认每 60 秒做一次续租保活，监控任务默认每 1 分钟运行一次。这个操作只续租，不释放地址、不注销账号、不重启网卡。

## 其他管理员更换账号

不要直接复制 `config.json` 到别的机器，也不要把密码放到命令行参数里。任一本地管理员在**管理员 PowerShell**中运行：

```powershell
cd C:\xidian-auto-login
powershell -ExecutionPolicy Bypass -File .\set_account.ps1
```

脚本会：

1. 交互式询问账号、运营商后缀和密码，密码输入时隐藏；
2. 原子更新 `config.json`，保留其余配置；
3. 把目录权限收紧为 `Administrators` 和 `SYSTEM`，普通用户不可读密码、不可修改任务代码；
4. 不需要重建计划任务，下一轮监控自动使用新账号。

也可以只更新账号，运营商后缀会提示保留或清空。只修权限、不换账号时运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -PermissionsOnly
```

## 工作原理

与浏览器登录相同，只是不点页面：

1. `GET /cgi-bin/rad_user_info` 判断是否在线、拿客户端 IP  
2. `GET /cgi-bin/get_challenge` 取 token  
3. 按门户 JS 规则做 `XEncode` + 自定义 Base64、HMAC-MD5、SHA1  
4. `GET /cgi-bin/srun_portal?action=login` 提交认证  

不需要 Selenium / 浏览器，标准库即可运行。

## 常见问题

**提示登录失败 / ecode**  
先 `python auto_login.py --once -v` 看 `login.log`。常见原因是密码错误、`user_type` 不对，或 `ac_id` 不是 `8`。可在浏览器打开认证页，F12 → Network，点一次“连接”，查看 `srun_portal` 请求参数对照。

**计划任务没跑**  
任务计划程序里查看 `XidianNetworkAutoLogin` 上次运行结果；确认 `config.json` 与脚本在同一目录。手动测试：`schtasks /Run /TN "XidianNetworkAutoLogin"`。

**证书报错**  
优先安装学校门户证书链，或确认系统时间正确。不要长期设置 `"verify_ssl": false`，否则可能遭到中间人攻击并泄露认证信息。

**IPv6 修复后很快又断**  
先看 `login.log` 中是否出现 `IPv6 保活续租`。可用 `python auto_login.py --probe` 查看活动网卡、源地址、HTTPS/DNS 各探测结果。若只有 `renew6` 后短暂恢复，通常是校园侧 DHCPv6/RA 会话寿命或上游问题；`ipv6_keepalive` 是维持可用的工作绕过，不能修复上游设备。脚本不会再执行 `release6`，也不会因为一次探测失败就重登或重启网卡。

**想在断网前后更稳**  
可把触发时间改成 `00:58`：  
`powershell -ExecutionPolicy Bypass -File .\install.ps1 -At 00:58 -WithFixTask`  
或改用 `--watch` 开机自启常驻。

## 安全

`config.json` 含密码，勿提交到 git / 网盘。安装或换账号脚本会把项目目录 ACL 限制为：

- `Administrators`：完全控制，可维护脚本和换账号；
- `SYSTEM`：完全控制，供计划任务运行和写日志；
- 其他本地用户：无访问权限。

日志 `login.log` 可能包含账号、IP 和诊断信息，同样只应允许管理员读取。调试日志会对 token、用户名和密码字段做脱敏。
