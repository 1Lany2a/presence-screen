# 人走屏灭（presence-screen）

摄像头盯着你：**连续 30 秒看不到你的正脸**，就按你选的方式把屏幕"藏起来"——

| 模式 | 效果 | 恢复方式 |
|---|---|---|
| `off`（默认） | 关闭显示器（不关机、不锁屏） | 动一下鼠标/键盘 |
| `blur` | 屏幕盖一层全屏模糊遮罩 | 动一下鼠标/按键 |
| `distance` | **按离屏幕的远近分档**变糊、变暗（人还在，只是退远了） | 走近就自己变清晰 |

三种模式在 `config.json` 里用 `behavior.action` 选，也可以直接在托盘菜单里切换（立即生效）。

- 判定用**人脸**（YuNet，227KB）并检查**朝向**：只有正脸算"人在"，你背后座位上背对镜头的人不会被算
- 「只认我本人」用 SFace 比对 128 维特征，**不存照片**，只存一串数
- 纯本地推理，不联网、不上传任何画面（除了首次运行时下载模型文件）

## 安装（普通用户）

到 [Releases](https://github.com/1Lany2a/presence-screen/releases) 下载，二选一：

| 下载 | 适合 | 说明 |
|---|---|---|
| `PresenceScreen-1.0.0-setup.exe` | 日常用 | 一路下一步。**不需要管理员权限**，装到 `%LOCALAPPDATA%\Programs\Presence Screen`，带开始菜单/桌面快捷方式和卸载项 |
| `PresenceScreen-1.0.0-portable-win64.zip` | 免安装 | 解压到任意目录，双击 `PresenceScreen.exe`。所有数据留在同目录的 `data\` 里，删文件夹即卸载 |

**首次启动会联网下载两个人脸模型（约 39MB）**，弹窗有进度条和取消按钮；下载完会校验 SHA-256，不对就丢弃重来。断网时窗口会告诉你下载地址，手动放到指定路径也能用。

装完之后：双击桌面「人走屏灭」→ 设置面板。想让它开机就在后台，勾「开机时自动启动」（安装包里是个任务选项，也可以在托盘里手动放启动项）。

**Windows 10/11 x64**，需要摄像头。程序不申请管理员权限，不装驱动，不碰系统设置。

## 从源码运行（开发者）

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python src\main.py --settings      # 带设置面板
.venv\Scripts\python src\main.py --dry-run --no-tray   # 只记录判断，不遮盖
```

源码模式下所有数据（`config.json`、`models/`、`logs/`、`runtime/`）都在项目根目录，`.gitignore` 已经把模型和运行时文件排除在外。

`start.vbs` 静默启动后台、`run-debug.bat` 带黑框看日志、`src\launcher.py` 是「双击已经启动就唤出面板」的入口。

便携模式：在 exe 旁边放一个空文件 `portable.txt`，数据就写到它旁边的 `data\` 里，不碰 `%APPDATA%`。也可以用环境变量 `PRESENCE_SCREEN_DATA` 指定数据目录。

## 设置面板

```
无人时，屏幕怎么处理？   ○ 关闭屏幕（省电）   ● 模糊屏幕（画面还在，但看不清）
多久算「没人」？         ○ 10 秒  ● 30 秒  ○ 1 分钟  ○ 5 分钟   [ 30 ] 秒
检测刷新频率             ○10 ○5 ●4 ○2 ○1  次/秒
操作保护时间             ○关 ○2 秒 ●5 秒 ○10 秒 ○30 秒   [ 5 ] 秒
只认镜头正前方的人脸                                    ± 25°
[——————————————●——————————————]  拖动调节
☑ 看到我的脸就自动点亮 / 恢复屏幕
☑ 有别人凑到屏幕前时，在屏幕上用文字提醒我
只让「我本人」唤醒屏幕   已录入 · 2026-12-04 12:30      [删除] [录入我的脸]
当前状态：有人在 · 无人时模糊 · 30 秒
[打开预览窗口] [打开日志] [退出程序]                    [关闭窗口]
```

- 窗口高度按内容自动算，不再截断（宽 640，行距按可读性放宽）
- 模式、挡位点一下即刻生效；**「多久算没人」和「操作保护时间」都可以直接输数字**（回车或点走生效）
- **操作保护时间**：最近这么多秒内动过键鼠就一直算「有人在」，避免"刚停下打字就被判无人"
- **自动恢复**：勾选后，检测到合格正脸就自动点亮屏幕 / 解除模糊
- **多人提醒**：画面里出现 2 张以上正脸并持续 1 秒，屏幕顶部弹出小字条 `有 N 个人正对着你的屏幕`，鼠标穿透、不抢焦点、不弹窗；人少下去后 2.5 秒自动消失
- **模糊时顺便调暗**：模糊遮罩出现时把整块屏幕渐暗到 60%，恢复时再渐亮回来。只走 `config.json`（`blur.dim_screen` / `dim_level` / `dim_fade_ms`），面板上没有勾选框
- **按距离模糊**（`action: distance`）：先坐到平时的位置点「记住当前距离」，程序记住那一刻的脸宽作为基准。之后**只看距离分档**：坐着不动 = 清晰，往后靠 = 轻微模糊+略暗，站起来/走开 = 重度模糊+更暗。一共 5 档（`distance_steps`），相邻两档之间**模糊半径和亮度一起滑动 340ms**，不会硬切
  - 只抓**一次**截图：换档时对同一张快照重新算模糊，不会让屏幕内容跟着变，也不重复截图
  - 档位边界有 5% 迟滞，站在阈值上不会来回跳
  - 画面里看不到脸时**保持当前档**（不拉满、也不解除）：扭头说话不会把屏幕压黑，开机冷启动也不会糊屏
  - 用的是脸框宽度反推距离，不需要深度相机
- **黑屏也是渐变**：关屏前先淡入一块纯黑幕布，全黑之后再发关屏指令，所以断电那一刻屏幕上没有可见跳变；亮屏时先把 gamma 压到 8%，再点亮（第一束光就是暗的，不刺眼），随后淡出幕布并渐亮到原亮度
- **只认我本人**：点「录入我的脸」采集约 10 帧正脸，只保存 128 个浮点数（`runtime/owner.json`，**不存照片**）。开关「只有我本人能让屏幕恢复」默认开着：**认不出你的脸、或者是别人，都不会自动恢复**（严格模式，不给"识别失败就放行"留口子）。关掉开关就退回"任何人的脸都能唤醒"
- **预览窗口**：进程内开摄像头画面（不起新进程、不抢摄像头），黄色椭圆 = 判定范围，绿框 = 算数的脸，橙框 `out/turned` = 检出但不算的脸，底部显示 `faces N` 和 `me yes/no`
- 同时在 `config.json` 落盘，下次启动沿用
- 关闭窗口只是收起，后台继续监控；面板打开期间置顶
- 摄像头看不见（关灯/被遮挡）时状态行变红：`⚠ 画面太暗 / 摄像头被遮挡，已暂停判定`

## 判断逻辑

```
每 1 秒抽一帧
  ├─ 平均亮度 < dark_threshold 持续 5 秒 → 判定"看不见"（关灯/遮住镜头）→ 暂停，不动屏幕
  └─ 否则 → YuNet 找脸，同时要求：
        分数 ≥ 0.6 · 脸宽 ≥ 48px · 鼻尖偏离 ≤ 0.35（正脸）
        · 脸中心偏离镜头中心线 ≤ max_angle_deg（默认 ±25°）
     ├─ 有合格正脸 → 有人在，计时清零
     │     └─ 若屏幕正被遮盖且开了 auto_restore → 自动点亮 / 解除模糊
     └─ 没有 → 连续 30 秒 → 执行遮盖动作
                ├─ off  ：SC_MONITORPOWER 关屏，并确认显示器真的变黑
                └─ blur ：截图→高斯模糊→全屏置顶遮罩（淡入 300ms，静态 0% CPU）
                    └─ 有人按键/移动鼠标 → 淡出解除 → 重新计时
```

- **角度**：把脸心换算成相对镜头光轴的偏角（用 `camera.hfov_deg` 当镜头水平视角，默认 65°），超过 `max_angle_deg` 的脸直接忽略。所以坐得很偏、只露出半张脸的人不算；镜头边缘路过的人也不算。
- **状态里会写原因**：预览窗口底部显示 `present | 键鼠活动` 表示"是因为刚动过键鼠才当作有人在"，不是真认出了脸；`present | 检测到人` 才是人脸判定通过。
- **看不见就不动作**：关灯、镜头被遮住、摄像头被禁用时画面接近全黑，此时程序**暂停判定**（面板状态会变红提示），不会因为"黑屏 = 没人"而关掉你的屏幕。**如果屏幕已经被隐藏，则保持隐藏**（不解除、也不重复操作），直到你按任意键/动鼠标。
- **黑屏后一定能恢复**：程序每 0.2 秒对比一次系统级"最后一次输入计数"，只要你有真实的键盘/鼠标动作，就主动把显示器点亮（笔记本关屏后摄像头会被系统挂起，所以这条路径不依赖画面）。唤醒后 `wake_hold_seconds`（默认 30 秒）内不会再次遮盖，不会出现"刚亮又被糊上"。
- **yaw**（朝向）= (鼻尖x − 双眼中心x) / 双眼间距，正对镜头 ≈ 0。

安全边界（宁可不遮盖，也不错遮盖）：

- **摄像头打不开 / 读不到画面超过 8 秒** → 状态"摄像头异常"，屏幕保持原样（**若已在遮盖中则保持遮盖**），只重试
- **摄像头没有画面**（送来的是恒定帧，方差 ≈ 0：摄像头被关闭、隐私开关、被禁用）→ **立刻**暂停判定、绝不触发遮盖；如果屏幕已经是模糊/关屏状态则**保持不动**，等画面回来或你按键。实测关闭时整帧每个像素都是 12、std 0.0，所以用方差判断比用亮度阈值可靠
- **画面过暗（< `dark_threshold`）超过 `dark_grace_seconds`** → 暂停判定，等画面恢复后重新计时
- **最近 5 秒有键鼠输入** → 当作有人在，不遮盖
- **启动后 15 秒宽限**
- **关屏失败**（3 秒内没确认到显示器变黑）→ 记警告 + 45 秒冷却
- 系统休眠恢复后重置计时并给宽限
- 模糊遮罩另有 `auto_hide_seconds` 保底（默认 0 = 不自动消失）

## 性能（一台普通笔记本实测，20 逻辑核 CPU）

| 场景 | CPU（占单核） | 内存 |
|---|---|---|
| 1 次/秒 | **1.7%** | ~160 MB |
| 2 次/秒 | 2.8% | |
| 4 次/秒 | 7.0% | |
| 10 次/秒（最快档） | 16% | |
| 10 次/秒 + 遮盖中做人脸识别 | 24.5% | |
| 模糊遮罩显示期间 | **0%**（静态快照） | |
| 预览窗口打开时 | 另加约 13% | |

20 逻辑核的机器上，16% 单核 = **整机 0.8%**。全程不带 GPU 负载。

27% → 16% 是两处改动带来的：OpenCV 默认会给 640×480 的推理开十几个线程，CPU 时间翻倍而延迟只降几毫秒，已锁成单线程（`app.cv_threads`）；另外检测循环的休眠写死 0.2 秒，导致 10 次/秒实际只能跑到 5 次/秒，已改成按间隔自适应。

onnxruntime 的线程池自旋也早已关掉（那个版本是 131%）；现在是单线程 + 关闭自旋。

模糊遮罩本身是**静态快照**：只在触发瞬间截图+模糊（约 0.2 秒），显示期间 0% CPU、0% GPU。代价是遮罩期间会阻止显示器休眠（`blur.keep_display_awake`），所以耗电比关屏模式高。

按距离模糊换档时也不是重新截图，而是拿同一张快照重算模糊：每帧约 25ms（2560×1600），一次换档滑 340ms，大约 8 帧、一次性约 0.2 秒 CPU，滑完回到 0%。

**刷新频率的代价**（本机实测，摄像头 + 人脸检测，无预览窗口）：

| 频率 | 占单核 | 说明 |
|---|---|---|
| 1 次/秒 | 1.7% | 最省，反应最慢（最坏 1 秒才发现人） |
| 2 次/秒 | 2.8% | 省电党够用 |
| 4 次/秒 | 7.0% | **推荐**，0.25 秒内响应，成本可忽略 |
| 10 次/秒 | 16% | 只有很在意那 0.1 秒时才值得 |

摄像头默认只出 5fps，选 5 次/秒以上时程序会自动把抓帧率提到 `1/间隔 + 2`（最多 15fps），否则再快的检测也没新画面可看。

摄像头默认只出 5fps，选 5 次/秒以上时程序会自动把抓帧率提到 `1/间隔 + 2`（最多 15fps），否则再快的检测也没新画面可看。

真正的反应延迟大头不是刷新率，而是 `behavior.input_guard_seconds`（默认 5 秒）：**只要最近 5 秒内动过键鼠，就算画面里没人也当"有人在"**。嫌迟钝就把它调小。

## 配置（`config.json`，改完重启或托盘切换）

| 键 | 默认 | 说明 |
|---|---|---|
| `behavior.action` | `off` | `off`=关屏，`blur`=模糊遮罩，`distance`=按距离分档模糊 |
| `behavior.absence_seconds` | `30` | 连续多久没正脸触发 |
| `behavior.input_guard_seconds` | `5` | 最近多久有输入就当有人在（面板可输数字，0 = 关闭保护） |
| `behavior.wake_hold_seconds` | `8` | 唤醒后多少秒内不再遮盖（防止刚亮又被糊上） |
| `behavior.startup_grace_seconds` | `15` | 启动宽限 |
| `behavior.camera_error_grace_seconds` | `8` | 摄像头异常多久后判定不可用 |
| `behavior.min_off_interval_seconds` | `45` | 遮盖失败后的重试冷却 |
| `behavior.roi` | `null` | 只看某块区域 `[x1,y1,x2,y2]`（0~1） |
| `behavior.auto_restore` | `true` | 检测到人脸就自动点亮/恢复屏幕 |
| `behavior.dark_threshold` | `12` | 平均亮度低于它 = 看不见，暂停判定（0 = 关闭该检查） |
| `behavior.dark_grace_seconds` | `5` | 过暗持续多久后暂停 |
| `behavior.prevent_system_sleep` | `false` | 阻止系统休眠 |
| `camera.hfov_deg` | `65` | 镜头水平视角，角度换算用 |
| `detector.face.max_angle_deg` | `25` | 人脸偏离光轴超过多少度不算（0 = 不限制） |
| `behavior.blur.fade_in_ms` / `fade_out_ms` | `300` / `180` | 遮罩淡入淡出时长 |
| `behavior.blur.radius` | `40` | 模糊强度（越大越糊） |
| `behavior.blur.downscale` | `8` | 先缩小再模糊的倍数，越大越快越糊 |
| `behavior.blur.dim` | `0.86` | 遮罩亮度，1.0=原亮度 |
| `behavior.blur.hint` | 见配置 | 遮罩底部提示文字 |
| `behavior.blur.keep_display_awake` | `true` | 遮罩期间不让显示器休眠 |
| `behavior.blur.auto_hide_seconds` | `0` | 超时自动解除，0=不自动 |
| `behavior.blur.dim_screen` | `false` | 模糊时顺便把屏幕调暗（只走配置，面板已去掉勾选框） |
| `behavior.blur.dim_level` | `0.55` | 调暗到原亮度的百分比（0.25–1.0，下限 0.25 防全黑） |
| `behavior.blur.dim_fade_ms` | `600` | 渐暗/渐亮时长 |
| `behavior.blur.backlight_delay_seconds` | `6` | 遮盖多久后才降背光（避开跳变） |
| `behavior.blur.distance_baseline_m` | `0.7` | 标定时假设的标准距离 |
| `behavior.blur.distance_steps` | 见配置 | 距离档位表：`ratio`（相对基准倍数）/ `radius`（模糊半径）/ `dim`（亮度） |
| `behavior.off_fade_ms` | `450` | 关屏前渐暗、亮屏时渐亮的时长（0 = 硬切） |
| `people.multi_notice` | `true` | 画面里 >1 张正脸时在屏幕顶部文字提醒 |
| `people.notice_seconds` | `1.0` | 持续这么久才提醒（防抖） |
| `people.hold_seconds` | `2.5` | 人少下去后多久收起提醒 |
| `recognition.model` | 见配置 | SFace 人脸识别模型（38 MB，只用于"是不是本人"） |
| `recognition.threshold` | `0.363` | 余弦相似度 ≥ 它算同一个人 |
| `recognition.identify_interval` | `0.25` | 遮盖期间多久比对一次身份（秒） |
| `recognition.require_owner` | `true` | 只认本人：关掉后任何人的脸都能唤醒屏幕 |
| `detector.mode` | `face` | `face`=正脸；`person`=任意人体（需自备 `models/yolo26n.onnx`，AGPL） |
| `detector.interval_sec` | `0.5` | 多久判一次（0.25 = 4 次/秒，1.0 = 1 次/秒） |
| `detector.face.score` | `0.6` | 人脸分数门槛 |
| `detector.face.max_yaw_dev` | `0.35` | 允许侧头程度 |
| `detector.face.min_width_px` | `48` | 脸宽下限（太远不算） |
| `camera.index` / `backend` | `0` / `msmf` | 摄像头编号与后端 |

调参用 `--preview` 最直观：绿框=正脸，橙框 `turned`=侧头不算。

## 已知限制

1. **关屏不等于锁屏**，动键鼠就恢复，不要求密码；模糊遮罩同理，不是安全锁。
2. **不自动点亮/还原**：靠真实键鼠输入触发（避免路过的人或背后的人把屏幕弄亮）。
3. **关灯会暂停判定**：房间太暗或镜头被遮住时，程序认为"看不见"就不动作（面板会红字提示）。代价是关灯离开后屏幕不会自动关——这是按你的要求做的取舍。
4. **侧头/低头超过 30 秒会遮盖**（看副屏、低头看手机）。调大 `max_yaw_dev` 或 `absence_seconds`。
5. **角度阈值依赖镜头视角参数** `hfov_deg`（默认 65°，常见笔记本摄像头范围）。不同机器略有差异，用 `--preview` 里的黄色参考线校准：线内的脸才算。
6. **背后的人正对你的摄像头**时他的脸也会被算；用 `roi` 框座位，或调大 `min_width_px`。
7. 模糊遮罩是**静态快照**：显示期间画面是冻住的，后台视频/网页继续在跑但看不见。按距离模糊换档时也一样（只重算模糊强度，不重新截图）。
8. 遮罩显示时会**阻止显示器休眠**，比关屏费电。
9. 所有显示器一起关/一起遮。
10. 摄像头被会议软件占用时拿不到画面，此时不遮盖。
11. **首次运行需要联网**下载两个人脸模型（39MB）。离线机器可以手动放到 `%APPDATA%\presence-screen\models\`，文件名要和 `src/presence_screen/models.py` 里的一致。

## 目录

```
presence-screen/
  config.json（首次启动自动生成）/ start.vbs / run-debug.bat
  assets/app.ico              程序与快捷方式图标
  src/main.py                 后台主程序（托盘进程）
  src/launcher.py             桌面快捷方式入口（启动或唤出面板）
  src/presence_screen/
    paths.py        代码目录 / 数据目录 / 便携模式的位置规则
    models.py       模型清单、首次运行下载与 SHA-256 校验
    first_run.py    首次运行的下载进度窗口
    camera.py       抓帧（MSMF，自动重连）
    face.py         YuNet 人脸 + 朝向（默认）
    detector.py     YOLO 人体（备选）+ ONNX 会话
    blur.py         全屏模糊遮罩（分层窗口 + 静态快照）
    screen.py       关屏、显示器状态订阅、空闲检测
    controller.py   状态机（宽限/计时/确认/冷却/解除）
    settings.py     设置面板（tkinter）
    tray.py         托盘菜单（模式、判定时间、暂停、退出）
  packaging/                  打包脚本
    presence-screen.spec      PyInstaller（onedir、无控制台、解包 Tcl/Tk）
    version_info.txt          exe 版本信息
    installer.iss             Inno Setup 安装包（per-user，无 UAC）
    languages/                安装向导的简体中文语言文件
  models/           首次运行下载到这里（不进仓库）
  runtime/          app.pid、open_settings.flag、标定与 gamma 备份
  tests/            手动/自动验证脚本
```

## 自己打包

```bash
.venv\Scripts\pip install pyinstaller
.venv\Scripts\python -m PyInstaller --noconfirm --clean packaging\presence-screen.spec
#   -> dist\PresenceScreen\PresenceScreen.exe（约 245MB，含 OpenCV/onnxruntime/Tk）

# 安装包（需要 Inno Setup 6：winget install JRSoftware.InnoSetup）
"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
#   -> dist\PresenceScreen-1.0.0-setup.exe
```

便携 zip 就是 `dist\PresenceScreen\` 加一个空的 `portable.txt` 再压缩。

两个坑都写在 `presence-screen.spec` 里了：Python 3.14 的 Tcl/Tk 9 把脚本库塞在 `libtcl*.zip` 里走 zipfs，PyInstaller 一个文件都不收，所以要自己解包成 `_tcl_data` / `_tk_data`；`pystray` 的 Windows 后端是运行期动态导入，要手动列进 hiddenimports。

## 第三方组件与许可

| 组件 | 许可 | 说明 |
|---|---|---|
| 本项目代码 | MIT（见 `LICENSE`） | 随便用，保留版权声明即可 |
| [YuNet 人脸检测](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) | MIT | 首次运行下载，不随仓库分发 |
| [SFace 人脸识别](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) | Apache-2.0 | 同上 |
| [YOLO26n 人体检测](https://github.com/ultralytics/ultralytics) | **AGPL-3.0** | **不随本项目分发**。要用 `detector.mode: person`，请自己下载权重放到 `models/yolo26n.onnx`，并自行遵守 AGPL |
| OpenCV / onnxruntime / NumPy / Pillow | Apache-2.0 / MIT / BSD-3 / HPND | 通过 pip 安装，打包时随 exe 分发 |

模型下载地址和校验值钉在 `src/presence_screen/models.py` 里，只从 opencv_zoo 的官方仓库取。

## 手动验证

```bash
.venv\Scripts\python.exe tests\models_test.py        # 模型下载：校验和、断点、取消（本地假服务器，不联网）
.venv\Scripts\python.exe tests\backlight_test.py     # 背光安全：WMI 读到 0% 时绝不把屏幕调黑
.venv\Scripts\python.exe tests\ui_test.py            # 设置面板真实点击，验证即时生效+落盘
.venv\Scripts\python.exe tests\preview_test.py        # 预览窗口（含判定椭圆）能否正常开/关
.venv\Scripts\python.exe tests\e2e_autorestore.py     # 人脸出现是否自动恢复
.venv\Scripts\python.exe tests\e2e_dark.py            # 全黑画面是否暂停判定
.venv\Scripts\python.exe tests\overlay_test.py       # 遮罩是否真的糊屏、鼠标能否解除
.venv\Scripts\python.exe tests\e2e_blur.py           # 假摄像头跑一遍 blur 状态机
.venv\Scripts\python.exe tests\e2e_distance.py       # 按距离分档：换档只重算模糊、不重截图
.venv\Scripts\python.exe tests\e2e_reblur.py         # 快照重绘 + 档位滑动（不开窗口）
.venv\Scripts\python.exe tests\display_test.py       # 关屏/唤醒（屏幕会黑几秒）
.venv\Scripts\python.exe tests\smoke.py              # 摄像头 + 模型出框
.venv\Scripts\python.exe tests\bench.py all 6        # 各环节 CPU
.venv\Scripts\python.exe tests\screen_tool.py off|nudge|state|idle
```

快速复现（不用等 30 秒）：

```bash
.venv\Scripts\python.exe src\main.py --no-tray --config tests\e2e_face.json
```

预览窗口（`--preview`）会独占摄像头，看完按 `q` 关掉再启动正式模式。它是校准「只认镜头正前方」角度范围最直观的方式：绿框=正脸，橙框 `turned`=检出但不算，黄线=角度边界。
