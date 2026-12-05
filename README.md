# dsh-pet 桌宠 · SynapseAgent 插件

把 dsh-pet 的**动画逻辑与素材**搬到 SynapseAgent：一个逐像素透明的桌面窗口，用 ffmpeg 实时解码 VP9-alpha 的 webm，跑完整的随机动画链、拖拽抛掷物理、睡觉与碎碎念。

![运行效果](assets/preview.png)

---

## 一、它做了什么

| 能力 | 状态 |
|---|---|
| 112 段 webm 动画（待机 / 转向 / 拖拽 / 点击回应 / 移动 / 70+ 随机动作 / 事件 / 睡觉） | ✅ 全部可播 |
| 逐像素透明（不是抠色，边缘无锯齿） | ✅ Win32 分层窗口 + UpdateLayeredWindow |
| 按 alpha 命中测试（点得到人、点不到空气） | ✅ 系统级行为 |
| 随机动画链（权重掷骰 / 分类池 / noMirror 过滤） | ✅ 与上游同构 |
| 拖拽弹簧跟手 + 松手甩出 + 重力 / 反弹 / 摩擦 | ✅ 参数与上游逐条一致 |
| 落地 Q 弹、飞行倾斜 | ✅ 曲线同源 |
| 睡觉三段（整套随机 → 段内随机）+ 拒绝台词 | ✅ |
| 右键菜单：13 个分类 / 111 个动画逐个点播 | ✅ |
| 27 张表情包配图 | ✅ |
| 点击音效 | ✅ |
| **碎碎念 / 说梦话** | ✅ **触发词驱动**（见第二节） |
| **小功能：查天气 / 看黄历** | ✅ **模型按提示词里的技能用法自己处理** |
| 对话窗（含动作 / 配图联动） | ✅ |
| 工作状态联动 | ⚠️ 降级：只能从后端工况推断「思考 / 工作 / 完成」三档 |

**因后端没有对应能力而明确不做处理的交互项，逐条列在 [docs/交互对照表.md](docs/交互对照表.md)。**

---

## 二、提示词架构（重点）

### 为什么不能像原版那样「每次现灌提示词」

dsh-pet 是 DSH 的插件，**每次调用都能单独指定人设**，所以碎碎念、对话各有一套提示词，互不干扰。

SynapseAgent 的后端只有**一条对话流**，改人设只能全局覆写：

```
#bot prompt PROMPTOVERWRITE <提示词全文>
```

而这条指令会把 `messages` 重置成只剩新的系统提示 —— **等于截断用户正在进行的对话**。

### 所以本插件改成「一次性嵌入 + 触发词」

| 做法 | 说明 |
|---|---|
| **单一来源** | 整份提示词就是 `prompt.md`（+ 五个配置占位符），一次组装、**固定不变**；不读 `prompt_loader/` 的任何预设，也不与它拼接 |
| **不含后端工具规范** | 按需求选定「B 方案」：`prompt.md` 即全部提示词。触发词与标记联动照常可用；小功能能否真的调到工具，取决于 `prompt.md` 里写了什么 |
| **触发词驱动** | 之后这些功能只发**一句标记**：`（碎碎念）`、`（说梦话）`、`（天气 北京）`、`（黄历）` |
| **覆写默认关闭** | `prompt.overwriteEnabled = false`。因为覆写会截断会话：碎碎念走本地台词兜底，小功能提示「需要先装入提示词」，**不把标记当怪话发给后端** |
| **手动可装** | 右键菜单「装入提示词（会重置会话）」，或把开关改成 `true`（启动时后台装一次） |
| **对话窗省 token** | 提示词已装时，对话窗**不再随每条消息附动作/配图清单**——`prompt.md` 里已经写好了 |

### 技能用法是「预先加载」的

`prompt.skills` 列出技能名，组装时从 `skills/<名字>.md` 抽取正文（去 YAML 头、按 `skillCharLimit` 截断）嵌进提示词。目前预置：

| 小功能 | 触发词 | 提示词里教的用法 |
|---|---|---|
| 查天气 | `（天气 北京）` | `curl -s "wttr.in/北京?format=%l:+%c+%t+%w"` |
| 看黄历 | `（黄历）` | 访问 `https://www.huangli.com/` 取当日宜忌 |

模型看到**真实用法**后自己决定用哪个工具、怎么读结果——插件只负责「发触发词、收结果、弹气泡」。

### 想启用触发词功能

```jsonc
// config.json
"prompt": { "overwriteEnabled": true }
```

或右键宠物 →「装入提示词（会重置会话）」。

> ⚠️ 两者都会**清空当前对话**。所以默认关闭：只想要动画和点击回应的话，不用管它。

---

## 三、安装与运行

### 依赖

```
pywin32        # 分层窗口 / 消息泵
pillow         # 图像合成
numpy          # 预乘 alpha 加速
requests       # 与后端通讯
ffmpeg         # 解码 webm（含 alpha）
```

`ffmpeg` 不在 PATH 时，可设环境变量指向它：

```bat
set DSH_PET_FFMPEG=D:\ffmpeg\bin\ffmpeg.exe
```

或把 `ffmpeg.exe` 放到插件的 `bin/` 目录下。

### 自检

```bat
cd addon\dsh-pet
python main.py --check
```

逐项检查依赖、ffmpeg、素材完整性、**提示词组装**、**技能可读性**、**触发词**、后端连通性。

### 启动

**方式一：由主程序拉起（推荐）**

把 `dsh-pet` 加进 `addon/config.json` 的 `enabled` 列表：

```json
{
    "enabled": ["dsh-pet"],
    "disabled": ["taoism", "qq", "live2d"]
}
```

启动 SynapseAgent 后，主程序会在网络服务就绪后以独立控制台窗口拉起本插件。

**方式二：手动单跑**

```bat
cd addon\dsh-pet
python main.py
```

关闭那个控制台窗口即退出（等价于点右键菜单「退出桌宠」）。

---

## 四、操作方式

| 操作 | 效果 |
|---|---|
| **左键点一下** | 播点击回应动画（5 选 1）+ 音效；睡着时说拒绝台词 |
| **左键按住拖** | 弹簧跟手 + 拖拽姿势 |
| **松手** | 按指针轨迹甩出：重力下落、撞墙反弹、落地 Q 弹 |
| **右键** | 菜单：动作 / 配图 / **小功能** / 碎碎念 / 对话 / 睡觉 / **装入提示词** / 回位 / 重载 / 退出 |
| **右键 → 动作** | 13 个分类，111 个动画逐个点播 |
| **右键 → 小功能** | 查天气（会先问城市）、看黄历 |

---

## 五、配置

### `config.json`

```jsonc
{
  "backend": {
    "url": "http://127.0.0.1:56700/cnmd",
    "timeout": 15,
    "statePollSec": 2.0                     // 工作状态探测周期（秒）
  },
  "pet": {
    "name": "蓝毛小女仆",
    "size": 462,                            // 宽度 px，高度自动按 9:16
    "corner": "top-right",                  // top-left / top-right / bottom-left / bottom-right
    "marginX": 24,
    "marginY": 100,
    "topmost": true,
    "clickSoundEnabled": true,
    "workStatusEnabled": true,
    "fixedEnabled": false,                  // true = 不自己转向 / 走开
    "dragEnabled": true,
    "bubbleSec": 10
  },
  "physics": {
    "gravity": 1400,                        // px/s²，0 = 无重力
    "restitution": 0.78,
    "groundFriction": 2.5,
    "ceilingBounce": true,
    "throwPower": 1.0,
    "impactAnimEnabled": true,
    "flightTilt": true,
    "dragSpring": true                      // false = 刚性跟随
  },
  "eventsRefreshSec": {
    "sleepTalk": 60                         // 说梦话周期
  },

  // ===== 提示词与触发词（新架构）=====
  "prompt": {
    "overwriteEnabled": false,              // ⚠️ 开启会清空当前会话，默认关
    "appendFile": "prompt.md",              // 唯一提示词模板（相对插件目录）
    "skills": ["天气查询", "黄历"],          // 要嵌入的技能（从 ../../skills 读）
    "skillDir": "../../skills",
    "skillCharLimit": 1200,                 // 每个技能正文最多嵌多少字
    "features": ["weather", "almanac"]      // 启用的功能 id（对应下面 features）
  },
  "whisper": {
    "enabled": true,                        // 定时碎碎念开关（碎碎念唯一入口）
    "intervalSec": 300,                     // 碎碎念周期（秒，必须 > 0）
    "trigger": "（碎碎念）"                  // 只发这一句，怎么做由提示词规定
  },
  "sleepTalk":  { "trigger": "（说梦话）" },
  "features": {
    "weather": { "label": "查天气", "trigger": "（天气 {arg}）", "argHint": "城市名，如 北京" },
    "almanac": { "label": "看黄历", "trigger": "（黄历）",       "argHint": "" }
  },

  "chat": {
    "animationEnabled": true,
    "animationLimit": 40,                   // 交给模型的动作用几个（0 = 不限）
    "imageEnabled": true,
    "imageLimit": 20                        // 交给模型的表情包上限
  }
}
```

改完点右键菜单「重载配置」即可生效（改尺寸会重建窗口）。

### `prompt.md`（统一提示词模板）

整份系统提示词就是它展开后的文本——不再有「后端基线」那一段。可用的占位符：

| 占位符 | 会被替换成 |
|---|---|
| `{{NAME}}` | `pet.name` |
| `{{PERSONA}}` | 人设正文（取自 `animations.json` 的 `whisperPrompt`） |
| `{{SKILLS}}` | 技能正文（`prompt.skills` 列出的 `.md`） |
| `{{ACTIONS}}` | 动作清单（`categories` 下全部动作） |
| `{{MEMES}}` | 表情包清单 |

**想让桌宠换个性格，改 `animations.json` 的 `whisperPrompt` 即可**（它就是 `{{PERSONA}}`），
或在 `prompt.md` 里直接写死。

预览组装结果：

```bat
python tools\prompt_preview.py --head 45
```

### `animations.json`（动画池，与上游同构）

由 `tools/extract_anim_config.py` 从 dsh-pet 的 `config.jsonc` 提取，包含：
动画池、随机动作分类、事件档位、睡觉套、移动参数、权重、工作状态文案、碎碎念人设、表情包描述。

改动画顺序 / 加自己的动作：直接编辑它，或改 `assets/config.jsonc` 后重跑：

```bat
python tools\extract_anim_config.py
```

### 换素材

把 webm 放进 `assets/webm/`，文件名 = 动画名（不含扩展名，中文与空格都行），
再在 `animations.json` 的对应池里写上这个名字即可。

素材格式要求：**VP9 + alpha 的 webm**，8 秒左右，640×360 或更高。

---

## 六、目录结构

```
addon/dsh-pet/
├── main.py                  # 固定入口（插件规范要求）
├── config.json              # 本插件配置
├── animations.json          # 动画池（从上游提取）
├── prompt.md                # 统一提示词模板（人设 + 触发词规程 + 清单）
├── assets/
│   ├── webm/                # 112 段动画
│   ├── memes/               # 27 张表情包
│   ├── pic/                 # 光标 / 通知图标 / 玩法图
│   ├── sound/               # 点击音效
│   ├── fonts/               # 气泡字体
│   ├── preview.png          # README 截图
│   └── config.jsonc         # 上游原始配置（提取源）
├── core/
│   ├── jsonc.py             # JSONC 解析
│   ├── config.py            # 配置装载与规范化
│   ├── pickers.py           # 随机选择（与上游 pickers.ts 同构）
│   ├── decoder.py           # ffmpeg RGBA 帧解码（显式 libvpx-vp9 保 alpha）
│   ├── sprite.py            # 镜像 / 倾斜 / 挤压合成
│   ├── playback.py          # 换源与取帧
│   ├── physics.py           # 弹簧 / 接触 / 抛掷 / 挤压
│   ├── animator.py          # 动画状态机
│   ├── win_layer.py         # Win32 分层窗口（DIB Section + 预乘 alpha）
│   ├── bubble.py            # 气泡浮层
│   ├── menu.py              # 菜单树
│   ├── client.py            # 后端客户端（兼容 {ok,result} 包装）
│   ├── workstatus.py        # 工作状态推断
│   ├── promptkit.py         # 统一提示词组装 + 覆写投递
│   ├── quickask.py          # 「发一句、等结果」的单飞封装
│   ├── whisper.py           # 碎碎念 / 说梦话（只发触发词）
│   ├── pet_window.py        # 主窗口（把以上装到一起）
│   └── chat.py              # 对话窗
├── tools/
│   ├── extract_anim_config.py  # 从上游 config.jsonc 提取动画池
│   ├── prompt_preview.py       # 预览组装后的提示词
│   ├── smoke_test.py           # 离线自检（解码 / 合成 / 状态机）
│   └── e2e_backend.py          # 后端端到端（加 --live 才发消息）
├── tests/
│   └── interaction_check.py    # 交互项回归（点/拖/甩/睡/菜单/兜底）
└── docs/
    └── 交互对照表.md            # 逐条说明实现了什么、哪些不做处理
```

---

## 七、常见问题

**Q：宠物不显示，或者是一片黑框？**

1. 跑 `python main.py --check`，确认 ffmpeg 与素材都在。
2. ffmpeg 必须支持 `libvpx-vp9`（`ffmpeg -decoders | findstr vp9`）。
   本插件**显式指定** `-c:v libvpx-vp9`，因为默认解码器会丢弃 alpha 通道
   （实测：不指定时 alpha 恒为 255，贴上去是黑框）。
3. 抓屏软件看到的透明区域是正常的——分层窗口的 alpha 只有合成到桌面后才正确。

**Q：点不到宠物 / 点哪都没反应？**

分层窗口按 alpha 命中：**只有人物身上**才收得到鼠标。背景透明处会自动穿透到下面的窗口，这是设计行为。

**Q：点了「碎碎念」，气泡里是固定那几句？**

因为 `prompt.overwriteEnabled` 默认关闭。没装提示词时插件**故意**只发本地兜底台词，
不把 `（碎碎念）` 这种标记发给后端——否则模型看不懂，还会污染你的对话。

想让它真的「说话」：

1. `config.json` 里把 `prompt.overwriteEnabled` 改成 `true`，重启；
2. 或右键宠物 →「装入提示词（会重置会话）」。

**Q：装入提示词后我的对话没了？**

这是后端 `#bot prompt` 的行为：它把 `messages` 重置成只剩新的系统提示。
插件在气泡和自检里都标了「会重置会话」，就是为了让你知道这一点。

**Q：小功能点了提示「需要先装入提示词」？**

同一个原因。小功能靠提示词里的规程驱动（模型得知道「看到 `（天气 北京）` 就去 curl wttr.in」），
没装提示词时发过去只会得到一句莫名其妙的回复，所以插件直接拦住并提示。

**Q：工作状态动画为什么只有三档？**

后端没有结构化事件流（`tool/call`、`approval/asked` 这类都没有），只能从 `backend` 工况推断
「排队 / 正在跑 / 刚完成」。详见 [docs/交互对照表.md](docs/交互对照表.md)。

**Q：能养多只吗？**

本插件是单实例。要多只就复制整个插件目录，改 `config.json` 的 `pet.name` / `pet.corner`
并在 `addon/config.json` 里加第二个条目（注意各自用不同目录）。

---

## 八、致谢

动画素材、动画逻辑、物理参数全部来自 **dsh-pet**。本插件只做「换运行环境」：
把 Electron + `<video>` 换成 Win32 分层窗口 + ffmpeg，把 React 状态机换成 Python 单线程心跳，
并把「每次现灌提示词」换成「一次性嵌入 + 触发词」。