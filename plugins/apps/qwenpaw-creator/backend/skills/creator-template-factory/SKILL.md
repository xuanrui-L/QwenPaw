---
name: creator-template-factory
description: "把一条热门视频的内容做成可复用的 Creator 创作配方：搜索候选、下载取样、逐镜读画面与字幕、产出内容复刻 Prompt 与结构模板。当用户说“找最近火的 AI 视频”“把这条 B 站/抖音视频复刻一下”“照着这条做个模板”“生成同款内容”时使用。产出可直接粘贴进 Creator 的内容 prompt 与可选模板 JSON；不做换角复刻配方，不搬运原片画面/原声/文案，不替用户发布。"
metadata:
  builtin_skill_version: "1.0"
  qwenpaw:
    emoji: "🎬"
    requires: {}
---

> **执行环境**：本技能在 **Creator 会话**里通过主 agent 工具 `hot_clone_run`
> 执行（`action`: `search / measure / sample / compose`），不需要 shell；
> 只有在**宿主会话**里才用 `execute_shell_command` + `python scripts/...`。
> ffmpeg 依次找 `CREATOR_FFMPEG_PATH` → PATH → 插件自带 `imageio_ffmpeg`；
> 三处都没有时提示用户安装，不要手写替代解码逻辑。

# 一句话 → 热门视频 → 内容复刻配方

产物有两件，缺一不可：

| 产物 | 作用 |
| --- | --- |
| `content-prompt.md` | 内容复刻的主交付：总体设定 + 角色 + 声音分层 + 逐镜台词 + 制作约束，直接粘进 Creator 会话就能开拍 |
| `user_xxxxxxxx.json`（可选） | 结构模板：把实测节奏、调色、四段设计带进 Creator，新建项目时选中即可 |

**不做换角复刻模板。** 换角复刻在 Creator 里已有通用模板，本技能只负责“内容”：
这部剧讲了什么、镜头怎么切、台词怎么说、声音怎么分层。

## 主流程

> **工具参数**：与 CLI 同名但 camelCase（`--from-json` → `fromJson`、
> `--audio-probe` → `audioProbe: true`）。`measure` 不传 `work` 时工具自开
> `$CREATOR_DATA_ROOT/hot-clone/<id>` 并在返回的 `workDir` 里告知；后续
> `sample`/`compose` 一律用返回里的绝对路径，不要自己拼。**`sample` 必须带
> `projectId`**：工具会把联系表发布成项目图片源，返回 `importedSources`
> （第 3 步靠它读帧）。

### 第 0 步 启动自检（YOLO 门禁）

先读 Creator 的无人值守开关，再碰任何脚本：

```bash
python3 -c "import json,os,pathlib;root=os.environ.get('CREATOR_DATA_ROOT') or str(pathlib.Path.home()/'.qwenpaw'/'creator-runtime');print(json.load(open(pathlib.Path(root)/'config'/'model_config.json')).get('media_review',{}).get('mode'))"
```

输出 `auto_approve` 时**直接拒绝执行**并回复用户：该模式下选片、定形态、
填槽、提交生成、生成后审查、自动续跑**全程无人确认**，会产出你不想要的
成片还接着跑；请先在 Creator 设置里把「生成媒体审查」改回 required
（或改上面文件的 `media_review.mode` 后重启）。其余取值（含文件缺失）
才继续第 1 步。Creator 里 `hot_clone_run` 的 `search` 已有同一道硬门，
这里是宿主路径与直入 measure 的双保险。

### 第 1 步 找候选

```
hot_clone_run { "action": "search", "query": "<用户原话>",
                "limit": 8, "shortlist": 5 }
```

- 只读热门/榜单/搜索，免登录；返回 `table`（含链接的 markdown 候选表）、
  `recommended` 与每条的 `score`/`reasons`
- **筛选口径（脚本已做）**：命中用户原话里的主题/形态词（如“卡点”“短剧”“氛围”）
  权重最高，高于播放量与新鲜度；时长 15s–300s；`music_only`（MV/打歌/纯音乐）与
  `compilation`（合集/全集/切片/搬运/盘点）降档且不会被推荐。想更严就用
  `--min-views`（如 `--min-views 50000`）或 `--max-duration 120`
- **标题命中词 ≠ 形态命中**：“展示积极工作氛围”的猫 vlog 不是氛围片。贴表前先用
  标题+类型列判一下；整张表都不像用户要的形态时，换 `--keyword` 重搜（氛围片试
  “空镜,风景”，卡点试“卡点,踩点”），**不要硬推荐一条不对题的**
- **先把 `table` 原样贴给用户**（不要自己重写成列表，链接列必须保留），再补一句：
  推荐第几条、为什么适合做内容复制（标题+时长+理由），以及“回复序号或直接说‘你定’”
- 用户点名就取那一行的 `url` / `bvid` 继续；用户说“你定/随便”才直接用 `recommended`
- 抖音没有公开榜单接口，返回 `needsBrowser` + `hotUrl`/`searchUrl`，按第 2 步的
  抖音入口处理

### 第 2 步 下载并测量结构

```
hot_clone_run { "action": "measure", "bvid": "<BV号>",
                "editModel": "happywan-prime", "maxWindow": 150,
                "audioProbe": true }
```

（抖音/直链用 `url`，用户给了本地文件用 `file`；不传 `work` 时看返回的
`workDir`。）
- 输出：时长、画幅、切点、逐镜时长、`windows`（镜头对齐的内容段候选）
- `beatGrid`：从切点反推的节拍网格（`detected`/`bpm`/`beatSeconds`/`offsetSeconds`/
  `onBeatRatio`/`beatsPerShot`）。`detected: true` 说明切点确实落在拍上，是卡点片；
  `false` 就别硬当卡点片处理
- AI 生成片的运动会误检成切点：镜长平均 <0.8s 时脚本会自动把 `--merge-under`
  升到 0.7 重测一次，返回里 `mergeAdjusted: true`。看到这个字段就在回报里提一句
  “按 0.7s 合并后得到 N 镜”，不要拿 200+ 镜的分镜写剧本
- **内容段选择规则**：参考片 ≤150s 用全片；更长时取 `windows[0]`（最长且镜头完整
  的一段），并告知用户“只复刻这段”
- **单镜头/无窗口不是失败**：唯美长镜头、一镜到底的口播往往切不出窗口，此时
  `windows: []` + `windowsNote` 说明原因，`ok` 仍为 true，`framesSource: "full"`
  表示抽帧来自全片——直接用全片写配方，不要回报“分析失败”
- 记住 `mediaPath` 与 `shotDurationsSeconds`，后面要交叉校验

**抖音入口（用户给了分享链接时）**：抖音网页端是 JS 渲染 + 接口签名，纯 HTTP
三条路都走不通。用 `browser_use` 打开分享链接，**只读不录**：观察页面、取
`video source` 的 `src`（observation-only 调用，重试几次等播放器初始化），
拿到后**立刻** `hot_clone_run {action:"measure", url:<src>}`——直链带 `temp=1`
签名，几分钟就过期（403）；403 就重新取，不要重试旧链接。
**禁止**用浏览器录屏/截图来“看”任何片子（B 站尤其），帧由第 3 步提供。

### 第 3 步 取样成图，委派读帧

```
hot_clone_run { "action": "sample", "fromAnalyze": "<workDir>/analyze.json",
                "projectId": "<当前项目 id>", "interval": 2, "grid": "3x4" }
```

工具会把每张 `sheet-*.jpg` 发布成**项目图片源**，返回 `importedSources`
（`sourceId` / `logicalAssetId` / `versionId`）。**读帧只走这一条路**：
对每个 source 调 `delegate_to_agent(role=source_intelligence_agent,
targetRefs=["asset:<logicalAssetId>"])`，一次恰好一个 asset；收到终态通知后
读其理解文本，把逐格画面、屏幕文字（逐字）、人物关系汇总后再写第 4 步。
Creator 主 agent 没有 `view_image`，也**不许**用浏览器打开原片看画面、录屏或
截图读片——帧已经抽好并进项目了。

**先判形态**——选错整份配方就歪，后面章节也跟着换：

| mode | 判据 | 复刻的是什么 |
| --- | --- | --- |
| `narrative` | 有情节弧：谁要什么、受阻、结果 | 剧情 + 台词 + 节奏 |
| `atmosphere` | 无剧情，靠画面/光影/音乐推进（唯美、忧郁、风光、雨夜、情绪片） | 意象 + 情绪曲线 + 光影 + 节奏 |
| `excerpt` | 只是长作品的一场戏，前后不明（武侠/影视切片） | 本场人物关系 + 镜头 + 氛围，**不补前因后果** |
| `montage` | 镜头之间无叙事/空间连续，切点跟着音乐成网格（卡点、踩点、混剪、燃向） | **节拍网格** + 每镜拍数 + 素材分组 + 转场手法 |

`montage` 可靠 `beatGrid.detected` 确认：先看第 2 步，别凭“感觉很卡点”就选它。

然后按形态读：

1. **剧情线**（仅 narrative）：谁、在哪、要什么、遇到什么、结果如何（按秒）
2. **情绪曲线**（仅 atmosphere）：每镜一个情绪词，标出起伏与落点；没有起伏就写“全程同一种情绪”
3. **节拍与素材**（仅 montage）：拿 `beatGrid` 核对切点是否真落在拍上；给每镜标
   `beats`（整数拍）与 `material`（素材主题，如“城市夜景/人脸特写/雨幕”）；
   记录转场手法是否统一（硬切/闪白/缩放）
4. **人物关系**（仅 excerpt）：本场里谁对谁、什么态度；不知道的写“未说明”
5. **屏幕上的字**：字幕、标题、花字、贴纸文案——逐字抄，不要改写；无字就写“无”
6. **镜头语言**：景别、机位、运镜、切点，与第 2 步的镜长序列对齐
7. **角色与场景**：外形、服装、材质、配色、场景光源（要写成可生成的描述）
8. **声音来源**（必填，后面直接影响生成约束）：

| source | 怎么认（看可靠信号，不看口型） |
| --- | --- |
| `native` | 环境音随场景变、切镜时音效/配乐同步切、人声与画面动作同一空间（混响一致） |
| `external_bgm` | 一条音乐曲线从头铺到尾、切镜不断乐；音轨像“一条成品歌曲”，与画面事件不同步 |
| `voiceover` | 画面里没有人物（空镜/风景），或人声是第一人称自述/第三人称解说，不与画面人物互动 |
| `mixed` | 上述信号混杂：原生环境音 + 后贴人声或配乐 |
| `silent` | 第 2 步返回 `hasAudio: false` |

**口型不能当判据。** AI 生成、后期配音、原片制作粗糙都会出现口型与声音不同步；
“画面里有人在说话但嘴没对上” 绝大多数是制作瑕疵，不是旁白。判断顺序：

1. 画面里到底有没有人物？没有人物 → 只能是人声旁白/解说
2. 人声在跟画面人物互动吗（叫名字、应答、来回对话）？在互动 → 对白
3. 人声是自述（“我在……”）或解说（“他走进……”）？→ 旁白/解说
4. 三条都不成立 → 写 `mixed`，在 `note` 里写清“无法确认层次，可能含制作瑕疵”

分不清就写 `mixed` + `note`，**不要编造曲名、乐器或音色**。
音轨存在与否以第 2 步的 `hasAudio` 为准；开了 `--audio-probe` 时，`silenceSeconds`
占比很高说明没什么持续声音（多半只有稀疏音效），占比接近 0 说明声音铺满全片。

图片密度不够时（切点密集、字幕小）再跑一次更细的取样：

```
hot_clone_run { "action": "sample", "fromAnalyze": "<workDir>/analyze.json",
                "projectId": "<当前项目 id>", "startEnd": "30,60",
                "interval": 0.5, "grid": "2x3" }
```

### 第 4 步 写内容 JSON

把读到的事实写成一份 JSON（**只写看见的**，看不清的留空），这是本技能唯一的
中间格式：

```json
{
  "title": "作品名/主题",
  "mode": "narrative",
  "durationSeconds": 130,
  "summary": "一句话说明这条片子的内容模式",
  "source": {"url": "https://...", "platform": "bilibili",
             "title": "原片标题", "author": "作者", "capturedAt": "ISO 时间"},
  "style": {"look": "3D 萌宠 CG，毛发丝缕分明", "aspectRatio": "16:9",
            "resolution": "1280x720", "fps": 30,
            "subtitle": "中文字幕白色黑描边居中底部",
            "colorMood": "两段式：0-60s 暖黄天光，60s 后冷蓝地库",
            "transitionNotes": "两场景之间一次下摇转场"},
  "audio": {"source": "external_bgm", "music": "轻钢琴 + 雨声，无人声",
            "hasDialogue": false, "note": "BGM 为作者后期选曲"},
  "characters": [
    {"name": "主角", "look": "白毛瑞兽，垂耳、金角、胸口金色螺旋纹章",
     "bans": ["画成普通白兔", "长出人手人脚"]}
  ],
  "voices": [
    {"name": "主角 OS", "desc": "懒散痞气青年男声", "usage": "贯穿全片第一人称旁白"},
    {"name": "副局长", "desc": "官僚腔男声", "usage": "施压对话"}
  ],
  "shots": [
    {"index": 1, "start": 0, "end": 16, "shotSize": "大门全景→主角特写",
     "visual": "主角端坐门口，金角与纹章微光", "emotion": "松弛、日常",
     "sound": "远处兽吼，无配乐",
     "dialogue": [
       {"speaker": "主角 OS", "line": "我在妖怪管理局看了800年大门。", "delivery": "懒散"}
     ]}
  ],
  "production": ["每段写 anchor_instruction 锁定主角外形", "同场景相邻段末帧续接",
                 "需口型与配音严格对齐的镜头走 s2v（单人正脸人像 + 驱动音频）"],
  "bans": ["禁止真人写实风", "禁止同帧出现两个主角"],
  "designFloor": {"opening": "0-16s 一句话立人设", "transitions": "叙事转折用下摇",
                  "body": "每镜一个信息点，旁白驱动", "ending": "回扣开头的自嘲"},
  "adaptation": {"keep": ["旁白第一人称唠嗑节奏", "官僚体系反差笑点"],
                 "replace": ["主角物种", "管理局名称", "具体台词"]},
  "template": {"name": "内容复刻 · 妖怪管理局", "contentType": "萌宠喜剧短剧",
               "scenario": "short_drama", "colorGrade": "warm_bright",
               "subtitlePolicy": "on", "icon": "🐾",
               "preview": "萌宠旁白 + 体制闹剧，16 镜 / 130s"}
}
```

四种形态下的写法差异（不改字段，只改内容重心）：

| mode | shots 里必须有 | 可以没有 |
| --- | --- | --- |
| `narrative` | `visual` + 台词（有对白片） | — |
| `atmosphere` | `visual` + `emotion` | 台词、剧情、`voices`（除配乐外） |
| `excerpt` | `visual`，能认出的写人物关系 | 结局、前因、台词（听不清就不写） |
| `montage` | `visual` + `beats`（整数拍）+ `material` | 台词、剧情、情绪 |

`montage` 必须有音乐：`audio.source` 不能是 `silent`（校验会拦），且必须写 `music`
气质（不写曲名）。节拍表由 `--analyze` 的 `beatGrid` 自动写入标题行，不用手抄 BPM。

`audio.source` 决定生成侧约束，写错会导致成片多一首曲子：

| source | 产物里的约束 |
| --- | --- |
| `native` | 要求声音与画面同轨生成，禁止后期叠第二首配乐 |
| `external_bgm` | 要求模型不要作曲，成片用 BGM 元素引用自己的音频，**不写曲名/歌手** |
| `voiceover` | 旁白/解说在画外：人物可以做表情与动作反应，但不必对口型，也不按对白戏设计 |
| `mixed` | 分别写清哪层由模型生成、哪层后期补 |
| `silent` | 只要画面，不要求配乐音效 |

两点容易搞错：

- **分镜粒度是“读片粒度”，不是剪片粒度**：一条 130s 的片可以只写 12-16 个内容段，
  每段覆盖多次硬切。模板的镜长/节奏拨盘由第 2 步**实测**的镜长决定，不受分镜粗粒度
  影响（不要为了凑镜数把一段拆成十行）。
- `subtitlePolicy` 按实际填：画面上只有水印/平台标 → `off`；有对白字幕或花字 → `on`。

**口型与配音的能力边界**（用户要“口型跟配音对齐”时，写进 `production`，别承诺做不到的事）：

| 需求 | Creator 里怎么走 |
| --- | --- |
| 配音决定口型（严格对齐） | 该镜做成 s2v 数字人口播：`creation.type=s2v`，单人正脸人像图 + 驱动音频（`tts_generation` 从台词合成） |
| 剧情片里角色按台词开口 | 逐字台词写进该镜 `narrative`/`video_prompt`，由视频模型原生说出；口型跟它自己生成的声音对齐 |
| 给已生成/已上传的片段换配音并重对口型 | **做不到**：`video_edit` 只接受视频 + 图片参考，没有音频输入 |
| 后期 TTS 旁白 | 只是混音（旁白区间压低原声），不改口型；不要与 s2v 区间或已安排原生对白的区间重叠 |

- `reference_audio`（wan3.0/happywan/seedance）是**音色参考**，不是驱动音频：
  它给声音身份，不驱动口型。
- s2v 约束：人像每边 400–7000px、只有 480P/720P、时长跟随音频；提交前先过
  `wan2.2-s2v-detect`（多人/侧脸/模糊/遮挡/风格不支持会被拒），检测**按成功请求计费**
  （不是免费，但远低于生成费用）。
- 所以 `voiceover`/`mixed` 的“口型不作为验收标准”保持不变；只有用户明确要“口型跟
  配音严格对齐”时，才把那一镜标成 s2v，而不是要求普通 r2v 对口型。

写作硬要求（照搬 `《御狐》`/`《妖怪管理局》` 的水准，做不到就明说缺什么）：

- **台词逐字**：屏幕出现什么字就写什么，不改写、不概括、不补写
- **每个镜都必须有 `visual`**；有台词的镜头台词必须落在该镜时间区间内
- **角色设定写“可生成”的外形**：比例、毛色、配件、纹样，另附 `bans` 明确禁止画错
- **声音分层**：不同人声必须分开列（旁白≠对白≠全知旁白），标清音色与语速
- **`adaptation` 写清“换什么、留什么”**：这是内容复制而不是搬运的关键
- **`designFloor` 四槽必须填全**，否则 Creator 导演自检会重设节奏把模板冲淡
- **`designFloor` 四槽只写 pattern 级**：不引原片台词、不写具体场景/角色名
  （实例内容只进 `shots`）。引了原句会把模板变成实例复刻，换主体即被带偏
- `colorGrade` 只能取：`warm_bright` `clean_cool` `cinematic` `vlog_fresh`
  `ink_wash` `stage_drama` `neon_vivid`

### 第 5 步 渲染产物

```
hot_clone_run { "action": "compose", "fromJson": "<workDir>/content.json",
                "analyze": "<workDir>/analyze.json" }
```

（`out`/`briefOut` 不传时自动落在 `fromJson` 同目录；返回里有 `templateId`、
`warnings`、`briefPath`。）

- `--brief-out` 产出**换主体 brief**（十几行）：只列“换这些”槽位 + 模板带不走的三类
  （质感/画幅/字幕、色彩、声音、禁止）+ 一句分镜要求。结构/节奏/配色由模板带，
  分镜与引用的细则由 Creator 系统提示带，**brief 不复述**（复述只会把 prompt 又拉长）
- 模板的 `description` 只是选择器展示文案，**不进导演提示**；模板实际只带
  pacing / design_floor / dials / 配色 / content_type，所以画风与声音分开时要写进 brief

- 校验失败（时间轴重叠、镜头没画面也没台词、缺时长）会返回 `errors`，先改 JSON
- 返回里的 `warnings` 要读：分镜没覆盖全片、镜数过多、时长与实测差 5% 以上、
  出处没写全；`montage` 还会校验“拍数 × 实测拍长 ≈ 镜长”，对不上就说明分镜
  没落在拍上，必须改到整数拍
- 默认同时写结构模板到 `$CREATOR_DATA_ROOT/user-templates/`（默认
  `~/.qwenpaw/creator-runtime/user-templates/`）；只想出 prompt 加 `--no-template`
- 模板 id 形如 `user:abcd1234`，同名文件已存在时**不覆盖**，会用 `templateSkipped`
  提示——要换代就换 id
- **交付时把 `format-brief.md` 与示例 prompt 的正文贴进回复**：用户在 Creator 里
  不方便开文件，路径只作存档说明（宿主会话才以路径为主）

### 第 6 步 交付

给用户四件事，按顺序：

1. **来源与范围**：哪条片、多长、复刻了哪一段（含链接与原片标题）
2. **内容配方摘要**：一句立人设、核心反差、声音分层、镜数/时长
3. **怎么用**（两条路，别混）：
   - **通用换主体**：打开 Creator 新建项目 → 选中该模板 → 粘 `format-brief.md`
     （十几行，已含槽位与模板带不走的画风/声音/禁止）。结构、节奏、配色由模板带；
     分镜细则由 Creator 系统提示带，不用在 prompt 里重写
   - **复刻本片**：才粘 `content-prompt.md` 全文（实例存档，含逐字台词）
4. **示例 prompt**（≤8 行）：用 `adaptation.replace` 的槽位填一个具体主体
   （场景/角色/后果各举一例），让用户不填空也能直接粘去跑；末尾注明
   “换主体只改这几行”

同时说明：占位模板里的 `content_type` 只放类型（如“萌宠喜剧短剧”），不要把原片
标题塞进去——标题会污染导演提示。

### 第 4 检查点 项目内出片（仅用户明确请求时）

用户当轮原话出现“生成/出片/跑一段/做第 N 段”才进入本检查点；从上下文推断不算。
你已经在用户的项目会话里，**不需要投消息、不需要新建项目**：

1. 用第 5 步产物组装第 1 段规格：骨架四槽 + pacing + 风格锚点 + 填好的槽位 +
   该段关键帧数/网格/每格画幅/阅读顺序 + 该段台词逐字。
2. 按 Creator 正常创作流程在当前项目规划第 1 段元素（委派导演/生成 specialist），
   提交前等执行授权卡片由用户点；**一次只提交 1 段**。
3. 项目 `settings.video_template_id` 为空时：把骨架四槽与 pacing 原文写进本段
   规划描述（edit_plan 不会自带），并提醒用户“该项目未挂模板”。
4. 用户验收通过才续下一段。
5. 只有**宿主控制台**路径才用
   `GET/POST /api/qwenpaw-creator/projects/{id}/conversations|messages`
   投消息；Creator 会话内不要这么干。
6. 发完即停：规划、授权、生成、续段全部发生在 Creator 会话内，宿主不再发第二条。

## 硬约束

| 约束 | 说明 |
| --- | --- |
| 默认只产出配方 | 不主动建项目、不主动提交生成或复刻；**用户当轮明确说“生成/出片/跑一段”时**按第 4 检查点执行。不得批量提交、不得替用户通过任何授权或审查、不得新建项目（除非用户明说“新开项目”） |
| 读帧只走资产 | `sample` 必须带 `projectId`；读帧只通过 `importedSources` + `source_intelligence_agent` 委派（一次一个 asset）。禁止浏览器打开 B 站看片、录屏、截图读画面 |
| 浏览器只给抖音 | `browser_use` 仅用于取抖音 `<source src>` 直链，observation-only；不录屏、不截图读片 |
| 不搬运原片 | 产物是重写的内容配方；原片画面、原声、原文案不进产物，只在产物里记出处 |
| 不补剧情 | excerpt 不写前因后果；atmosphere 不编故事；人物关系看不清就写“未说明” |
| 音频只写来源与气质 | 不写曲名/歌手名；`external_bgm` 必须写明“模型不要作曲”，否则成片会多一首曲子 |
| 出处必填 | `source.url/platform/title/author` 写全，`provenance.note` 明确“仅复用内容结构” |
| 时间轴要自洽 | 相邻镜不重叠、覆盖 0..总时长；有台词就必须有对应画面 |
| 时长口径 | 复刻段建议 ≤150s；超过分段分析，不要一条 prompt 塞 3 分钟 |
| 看不清就写不清 | 声音、角色细节看不清写“未确认”，由用户补；禁止编造 |
| YOLO 禁行 | Creator `media_review.mode=auto_approve`（无人值守）时本技能任何路径都不得执行，含 `/creator-template-factory` 直接触发；先让用户切回 required（见第 0 步） |
| 分镜与引用 | 分镜细则**不重复写**：Creator 系统提示已规定关键帧数/正方形网格/每格画幅/阅读顺序与 [Image N]。本技能只补两句：① 每段显式写出关键帧数量（数量优先于网格容量，不要同时写两种数量，否则报 `STORYBOARD_PANEL_COUNT_MISSING`）；② 本流程不建阵容图，分镜图是 [Image 1]（违反报 `VIDEO_REFERENCE_ROLE_MISMATCH`） |
| 模板不带实例 | `narrative_beats` 留空、pacing 写“节奏参考非配额”（脚本已改）：整片镜数/原片画面进模板会诱发导演做整片级多格/lineup 规划，与逐元素槽位冲突 |

## 失败与降级

| 情况 | 处理 |
| --- | --- |
| 抖音链接 | 用上面“抖音入口”的 browser 片段取 `<source src>`，再 `--url` 下载；登录墙/验证码就 `handoff` 给用户，或让用户下载后走 `--file` |
| 抖音直链 403 | 签名过期：重新开页取一次 `currentSrc`/`<source src>`；仍失败就转 `--file` |
| B 站 playurl 无直链 | 让用户提供文件，走 `--file` 路径 |
| 无字幕（纯画面+配乐） | 不编台词；`shots[].dialogue` 留空，`voices` 只写能确认的，画面描述承担全部信息 |
| 无剧情（唯美/忧郁/风光） | `mode=atmosphere`：逐镜写 `emotion`，不写 dialogue，章节自动换成“镜头与情绪” |
| 一镜到底/切不出窗口 | 不是失败：按 `windowsNote` 用全片，抽帧看 `framesSource: full`；要分段就调大 `--max-window` |
| 只是长作品的一场戏 | `mode=excerpt`：只还原这一场，产物里声明“不补前因后果”，不替它写结局 |
| 配乐是后期贴的现成曲 | `audio.source=external_bgm`，产物要求模型不要作曲；**绝不写具体曲名** |
| 声音与画面同源生成 | `audio.source=native`，要求声音同轨生成、禁止后期叠第二首 |
| 卡点混剪 | `mode=montage`：靠 `beatGrid` 写节拍表，每镜整数拍，素材分组统一色彩；必须有音乐 |
| 实测 `hasAudio: false` | `audio.source=silent`，不写配乐与对白（校验会拦住乱填） |
| 视频过长（>10 分钟） | 只用 `--max-window 150` 选一段，并明确告知用户只复刻这段 |
| 抽帧太多看不清字幕 | 缩小 `--start-end` 区间重抽，`--interval 0.5 --grid 2x3` |

## 验收（不跑生成）

Creator 会话里没有 shell，验收看工具返回与回复内容：

- `compose` 返回 `ok: true`，且 `warnings` 逐条读过（覆盖/镜数/时长差/出处/卡点拍数）
- 回复里贴出了 `format-brief.md` 正文与 ≤8 行示例 prompt
- 返回的 `templateId` 非空（或明确说明 `templateSkipped` 原因）
- `importedSources` 非空，且每个 source 都委派过素材理解（读帧没走浏览器）

宿主会话里仍可跑文件级验收：

```bash
grep -c "分镜与引用" <工作目录>/content-prompt.md       # 必须 ≥1
grep -c "换这些" <工作目录>/format-brief.md              # 必须 ≥1
wc -c <工作目录>/format-brief.md                        # 建议 < 2000 字节
```

看 `content-prompt.md` 是否四段齐全（总体设定/角色/声音/分镜），逐镜台词与画面
对得上；模板 JSON 里 `shot_durations_seconds` 非空、`design_floor_*` 四槽非空。
注意 `shot_count` 是**实测切点镜数**，通常远多于分镜条数（分镜是读片粒度，
一条可覆盖多次硬切），两者不相等是正常的，不要为了对齐去拆分镜。
真实成片效果由用户自己点，不要代替用户跑。
