# GAME_PROJECT.md — 四人在线迷宫竞技与排名系统

## 选题与玩法

第十一组课程设计题目：**基于 Python 的四人在线迷宫竞技与排名系统设计与实现**。

玩家从 27×27 迷宫的四个角落出发，奔向旋转中心终点。四名玩家共享同一房间与同一张迷宫，服务端权威裁决每一步移动与撞墙碰撞，按「名次分 50 + 效率分 30 + 速度分 20 − 惩罚分」计算单局表现分，并以 Elo（K=32，初始 1000）更新天梯积分，持久化到本地 JSON。

- 输入：WASD / 方向键（终端与浏览器），触屏方向键（浏览器）；R 准备，房主按空格开始，N 新一局，Q 退出。
- 房间码联机：房主可随机生成 6 位房间码或自定义 4~12 位字母数字房间码；队友打开同一网页输入房间码进入（或直接打开 `?code=房间码` 邀请链接）；4 人全准备自动开局，房主也可在全员准备后提前开始（至少 2 人）。
- 结束条件：全员到达/达到步数上限，或超过限时（默认 120 秒）。
- 公平性：DFS 按 90° 旋转「边轨道」整体开墙并查集防环，生成四重旋转对称生成树；四个角落起点属于同一旋转轨道，到中心终点最短路径严格相等，由 BFS 校验。

## 技术栈与架构

纯 Python 标准库（`socket`、`threading`、`json`、`random`、`collections`、`hashlib`、`base64`、`struct`、`tempfile`、`uuid`），无第三方依赖；浏览器端为原生 HTML/CSS/Canvas/JavaScript，无外部 CDN。

C/S 架构，单端口同时服务三类客户端：
- 终端客户端走 TCP 换行分隔 JSON；
- 浏览器客户端经 HTTP Upgrade 到最小 RFC6455 WebSocket；
- `GET /` 直接返回 `web/index.html`；
- 机器人客户端走独立 TCP 连接，仅上报方向意图。

| 文件 | 职责 |
|---|---|
| `maze.py` | 四重旋转对称迷宫 DFS 生成、BFS 最短路、公平性校验、机器人下一步 |
| `scoring.py` | 单局评分公式、多人 Elo 结算、JSON 战绩与排行榜持久化（原子写） |
| `protocol.py` | 换行分隔 JSON 帧处理（粘包/半包）、最小 WebSocket 与 HTTP 静态页 |
| `game.py` | 房间状态机、权威移动与碰撞、心跳超时、断线重连、服务端 AI 对手 |
| `server.py` | 服务端启动入口 |
| `启动游戏.bat` / `launcher.py` | 双击一键启动（后台无窗口拉起服务端 + 自动打开网页） |
| `停止游戏.bat` / `stop_server.py` | 双击一键停止服务端（按 PID 安全校验） |
| `standalone.py` / `installer.py` / `build_installer.py` / `web_asset.py` | 独立 exe、安装包 exe 与打包脚本 |
| `client.py` | 终端 ANSI 渲染与跨平台单键输入，自动重连 |
| `bot.py` | BFS 自动寻路机器人客户端，支持 `--flaky` 断线注入 |
| `test_system.py` | 端到端集成测试（1 服务端 + 4 客户端 + 异常注入） |
| `web/index.html` | 浏览器可视化客户端（Canvas 迷宫、实时战况、结算面板、触屏方向键） |
| `data/players.json`、`data/history.json` | 玩家天梯战绩与历史对局 |

## Windows 安装包（无需目标机安装 Python）

- 交付物：**`release/MazeArena_Setup.exe`**（安装包，约 15 MB）与 `release/MazeArena.exe`（独立绿色版，约 7.3 MB）。
- 安装包提供欢迎页、原生文件夹选择、桌面/开始菜单快捷方式、开始菜单卸载入口、HKCU 卸载注册表项；双击 `MazeArena_Setup.exe` 按提示完成即可。
- 独立版双击即后台启动服务端并打开浏览器；内置 Python 运行时、游戏模块与网页资源；数据写入 `%LOCALAPPDATA%\MazeArenaData`（与安装目录分离，卸载不删战绩）。
- 重新打包：`python build_installer.py`（先由 `web/index.html` 生成 `web_asset.py`，再依次用 PyInstaller 构建两个 exe；需要 PyInstaller 6+）。
- 卸载：开始菜单「卸载四人在线迷宫竞技」或运行安装目录下的 `MazeArena.exe --uninstall`；仅删快捷方式、程序文件与注册表项，保留玩家战绩。

## 运行命令

### 一键启动（推荐，无需命令行）
- 双击 **`启动游戏.bat`**：后台无窗口自动拉起服务端（`pythonw.exe server.py --host 0.0.0.0 --port 8765 --pid-file data/server.pid`），等待就绪后自动用默认浏览器打开当前局域网地址；若服务端已在运行则直接打开网页，不会重复启动。
- 双击 **`停止游戏.bat`**：按 `data/server.pid` 校验命令行确属本项目 `server.py` 后安全结束进程，3 秒提示后自动关闭。
- 想放桌面：右键 `启动游戏.bat` → 发送到 → 桌面快捷方式。当前访问地址也记录在 `data/launcher_info.txt`。

### 命令行启动（可选）
```sh
# 启动权威服务端（局域网网页访问需 --host 0.0.0.0，并放行防火墙 TCP 8765）
python server.py --host 0.0.0.0 --port 8765 --time-limit 120

# 网页房间码联机：
# 房主打开 http://<服务端IP>:8765/ → 「随机房间码开房」或「自定义开房」→ 复制房间码/邀请链接发给队友
# 队友打开同一网页 → 输入房间码加入，或打开 http://<服务端IP>:8765/?code=房间码
# 4 人全准备自动开局（房主也可在全员准备后按空格提前开始，至少 2 人）

# 终端客户端同样支持房间码
python client.py --name 玩家A --create-code          # 房主随机房间码开房
python client.py --name 玩家B --code YDZ3QS --host <服务端IP>  # 凭码加入

# 4 个自动寻路机器人跑完整局 / 断线重连异常测试 / 指定房间码
python bot.py --count 4
python bot.py --count 4 --flaky
python bot.py --count 4 --code ROOM88

# 一键端到端验证
python test_system.py
```

常用参数：`--rooms 13`（房间网格边长，奇数）、`--min-players 4`、`--time-limit 120`、`--data-dir data`、`--web-dir web`。

## 协议摘要（换行分隔 JSON / WebSocket 文本帧）

客户端 → 服务端：`login{name}`、`reconnect{token}`、`create_room{code?,vs_bots?}`、`join{room_id?,code?,vs_bots?}`、`ready{ready}`、`start`、`move{dir}`、`heartbeat`、`leave`、`shutdown`（仅房主）、`get_leaderboard`。
服务端 → 客户端：`welcome{player_id,token,rating,stats,leaderboard,lan_ip,config}`、`reconnected`、`room_state{room_id,code,host_id,is_private,phase,maze,players,time_limit,step_limit,min_players,start_at}`、`state{phase,elapsed,remaining,players}`、`result{code,reason,seed,l_min,scores,leaderboard}`、`left`、`server_shutdown`、`leaderboard`、`error`。

## 评分与天梯规则

单局表现分（0–100）= 名次分 50 + 效率分 30 + 速度分 20 − 惩罚分。
- 名次分：第 1/2/3/4 名 50/40/30/20；未完赛按进度给 0–15。
- 效率分：`30 × (L_min / 实际步数)`，上限 30。
- 速度分：`20 × (第一名用时 / 本人用时)`，未完赛为 0。
- 惩罚分：撞墙或无效方向每次 −1，单局最多 −10。
- 同分排序：用时短 → 步数少 → 到达先后。
- Elo：`E = 1/(1 + 10^((R对手 − R自己)/400))`，K=32，四人局按名次两两结算并取平均，零和；排行榜过滤机器人战绩。

## 变更记录

- 2026-12-22：初版实现全部模块，完成对称迷宫、权威服务端、终端/浏览器/机器人三类客户端、评分与 Elo、集成测试。
- 2026-12-22：网页新增「退出游戏」按钮（页眉常驻，页内二次确认）：房主退出时向服务端发送 `shutdown` 并广播 `server_shutdown`，同时优雅关闭服务端、清理 PID 文件；队员退出仅离开房间不影响他人；补实现 `leave` 消息处理；修复主循环未检查 `server.running` 导致僵尸进程的问题。
- 2026-12-22：网页顶部新增「复制游戏网址」按钮，按当前设备实际访问地址生成可分享网址（本机 `127.0.0.1` 打开时自动替换为服务端探测到的局域网 IP，并用于「复制邀请链接」）；`welcome` 消息下发 `lan_ip`。
- 2026-12-22：新增双击一键启动/停止（`启动游戏.bat`、`停止游戏.bat`、`launcher.py`、`stop_server.py`），服务端 `--pid-file` 支持，自动探测当前局域网 IP 并打开网页。
- 2026-12-22：新增房间码联机（随机 6 位 / 自定义 4~12 位、凭码加入、房主开始权限、复制房间码与邀请链接、`?code=` 预填）；HTTP 支持查询字符串以打开邀请链接；终端与机器人客户端支持 `--code` / `--create-code`。
- 修复：重连到已结算房间时补发 `result`；重连消息不再重复 `login`；HTTP `HEAD`/非 GET 请求按 HTTP 处理避免挂起；纯机器人测试房间不因单个机器人断线提前结束；网页结算后 `room_state` 不隐藏结算弹窗。

## 验证证据

- `python test_system.py`：全部通过。覆盖 5 个随机种子的旋转对称/公平性/连通性、HTTP 页面、WebSocket 握手与掩码帧心跳、1 服务端 + 4 客户端完整对局、评分公式与 Elo 零和、JSON 持久化、断线重连异常注入、自定义/随机房间码与重复码拒绝、凭码加入完整对局。
- 浏览器实际通过局域网地址实测：房主随机房间码开房、队友用另一标签页输入房间码加入同一房间（同种子同迷宫）、全员准备后房主开局、Canvas 四人迷宫渲染、键盘输入、结算明细表与 Elo 变化，均正常。
- 一键启动实测：`启动游戏.bat` 自动拉起服务端并写入 `data/server.pid`、重复双击不会重复起服务；`停止游戏.bat` 成功关闭服务并清理 PID 文件；后台仅保留一个 `pythonw.exe` 服务端进程，无命令行黑窗口。
- 安装包实测：`MazeArena.exe` 双击后自动在后台启动服务并返回 HTTP 200（网页资源由内嵌 `web_asset.py` 写入 `%LOCALAPPDATA%\MazeArenaData\web`）；`MazeArena_Setup.exe` 真实 GUI 流程（欢迎页 → 文件夹选择 → 安装完成）验证通过，安装文件、桌面/开始菜单快捷方式与 HKCU 卸载项均正确生成；`--uninstall` 逻辑验证可移除快捷方式与注册表项。

## 已知限制与后续

- 断线重连令牌仅保存在服务端内存，服务端重启后需重新登录；如需跨重启恢复可把 token 写入 JSON。
- 当前为房间内自由移动，玩家之间不互相阻挡（仅墙壁碰撞）；如需推挤/道具可继续扩展。
- 默认监听 `127.0.0.1`；一键启动器以 `--host 0.0.0.0 --port 8765` 运行并自动探测当前局域网 IP（DHCP 变化不影响，地址见 `data/launcher_info.txt`）。
- 尚未部署公网；跨网络联机需部署到有公网 IP 的服务器或做内网穿透。
