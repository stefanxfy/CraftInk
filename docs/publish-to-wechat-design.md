# 文章发布到平台（首发：微信公众号）— 设计文档

> 状态：方案设计（待 review）。决策已全部定稿（方案 A）；已对照 craftInk 实际代码补全接入点。

## 1. 背景与目标

### 1.1 问题

craftInk 目前生成的文章止步于「审核通过」（`ArticleTask.approve()` → `COMPLETED`），没有把成稿发布到外部平台的能力。本期实现一键发布到微信公众号，后续扩展知乎、小红书。

两个公认难点：① 公众号 `content` 只接受「全内联样式、无 `class`/`<style>`/`<div>`、图片必须是微信 CDN」的 HTML；② 平台 API 链路（token→素材→draft）+ appSecret 敏感凭据。

### 1.2 目标

- 任务详情页审核框下方新增「发布框」，可选平台（**本期只实现微信公众号**，知乎/小红书占位）。
- 发布走**异步任务**，进度纳入「实时进度」展示，在「已审核」后追加**发布相关阶段**。
- **只有人工审核通过**的文章才能发布。
- 发布流程含**样式预览 + 主题切换 + 人工确认闸**：渲染完 → 用户预览/切主题/可选 LLM 美化 → 人工确认 → 才真正发布。
- 后端 Python，**低耦合、可扩展**到其他平台。

### 1.3 非目标

- 群发（`freepublish`）：止于草稿箱 `draft/add`。
- 知乎 / 小红书实际实现：只留接口与 UI 占位。
- 多用户：当前单用户本地应用（架构预留）。
- 发布历史/分析：本期只记「发布成功」。
- 普通配图迁移：本期文章暂无普通图；架构上与 mermaid PNG 同路径预留。

---

## 2. 架构总览

### 2.1 关键架构事实

- **craftInk 是本地运行的 AI 应用**：Python 后端进程在用户本机，`~/.craftInk/` 是本地工作目录，web 是操作前端。形态接近 wenyan，**不是云服务**。
  - 「多 worker token 竞态」基本不存在（单机）；access_token 本地缓存即可。
  - 「IP 白名单」是用户自己的公网 IP，由用户去公众号后台配（UI 引导）。
  - appSecret 加密入库（craftInk **已有** `ApiKeyCipher`，直接复用，见 §6.1）。
- 文章**正文在数据库**（`ParagraphORM.content_md`）；`~/.craftInk/` 只放文件类产物（mermaid PNG）。
- 渲染层在**后端 Python**，前端只做预览展示/选主题/确认。

### 2.2 发布完整闭环

```
[审核通过] ArticleTask=COMPLETED, ArticleVersion=COMPLETED  ← 门控
     │
[发布框]（TaskDetailView · ReviewPanel 下方）
   平台：✅微信公众号 / (知乎·小红书 占位)；选主题；可选 LLM 美化
     │ 用户点「开始排版」→ 创建 PublishJob(RENDERING)，celery 驱动
     ▼
【PublishJob · 渲染阶段】
   ├ mermaid 块 → 本地 PNG（mmdc → ~/.craftInk/articles/<id>/images/）
   ├ 主题渲染（确定性）：MD(+美化标注) + 主题 → 微信内联 HTML
   └ 可选 LLM 美化：MD → 主题无关内容标注（异步，跑一次）
   → PublishJob = AWAITING_CONFIRM（人工闸，暂停）
     │
[预览 + 主题切换 + 可选美化] 前端展示；切主题只重跑主题渲染
     │ 用户点「确认发布」
     ▼
【PublishJob · 发布阶段】 PublishJob = PUBLISHING
   ├ 换 access_token（本地缓存）
   ├ 图片（含 mermaid PNG）上传微信素材库 → 替换为 mmbiz.qpic.cn
   ├ 封面图（本期可空 / 用首图）
   └ draft/add → 草稿箱 media_id
   → PublishJob = PUBLISHED；记录 media_id
```

### 2.3 参考项目与复用策略

| 参考项目 | 取什么 | 怎么用 |
|---|---|---|
| **wenyan** | 微信发布链路（token / material/add_material / draft/add）、本地应用形态 | 后端 Python 1:1 重写三端点 + 本地 token 缓存 |
| **wenyan-core** | 微信兼容 hack 的**知识**（剥 `<style>` 内联、伪元素实体化、代码块 `&nbsp;`、嵌套列表拍平） | 渲染器正确性参照（Python 重写，不搬 JS） |
| **gzh-design-skill** | 预制组件库映射范式 + `validate_gzh_html.py`/`component_lint.py` | 渲染器用其范式；**两校验脚本搬后端**做发布前守门 |
| **md-mermaid2img-skill** | mmdc 调用 + 公众号参数（2x/白底/中文字体）+ 失败兜底 | mermaid→PNG 服务复用其参数，改造成内存级 |

### 2.4 craftInk 现成可复用的积木（已核实）

| 积木 | 位置 | 复用点 |
|---|---|---|
| **AES-GCM 加密** | `infrastructure/security/api_key_cipher.py` `ApiKeyCipher` | appSecret 加密（`encrypt/decrypt/maskED`），KEK=`settings.api_key_encryption_kek` |
| **凭据型 adapter 模板** | `adapters/websearch/`（factory+presets+adapter）、`application/ports/web_search.py`、`domain/websearch/search_provider_config.py`、`routes/web_search_providers.py`、`application/commands/web_search_provider.py` | **Publisher 完全仿此结构**（factory 解密→按平台选 adapter） |
| **httpx 外部调用** | `adapters/knowledge/web_fetcher.py`（`client_factory` 注入 + `httpx.AsyncClient(timeout=...)`） | 微信 client 复用 |
| **异步任务 + 事件** | `infrastructure/celery/app.py` `celery_app.send_task(...)`、`adapters/events/envelope.py` `build_envelope`、`infrastructure/events/publish.py` `publish_task_event` | 发布 celery 任务 + 进度事件广播 |
| **LLM 调用** | `adapters/llm/`（factory + provider，reasoning 经 `additional_kwargs` 归一化） | LLM 美化复用 |
| **实时进度（WS 为主 + 轮询兜底）** | 前端 `lib/websocket/client.ts` 连 `/ws/tasks/{taskId}`；后端 `ws.py`+`ws_hub.py`+`redis_bus.py`+`publish_task_event`。`useRunStages`（hooks.ts:149）以 **WS `STAGE_*` 事件 invalidate 为主**，`refetchInterval` 仅兜底防丢帧 | 发布复用同一条 task WS 流推 `PUBLISH_*` 事件，轮询兜底 |
| **前端设置页** | `features/settings/SettingsView.tsx` + `app/(workspace)/settings` | 凭据配置入口 |

---

## 3. 发布与现有运行体系的关系（核心 · 已定方案 A）

### 3.1 关键事实：审核通过后 task 是终态

现有状态机（`domain/task/article_task.py`、`task_run.py`）：

- `ArticleTask`: `DRAFT→QUEUED→RUNNING⇄REFLECTING→WAITING_REVIEW⇄REWORKING→COMPLETED`。`approve()` → `COMPLETED`。
- 代码注释明确：**`COMPLETED → QUEUED` 不允许**（COMPLETED 是终态）。
- `TaskRun` 终态 `{COMPLETED, FAILED, CANCELLED}`；审核通过即 run COMPLETED。

⇒ **发布不能直接接在生成 run 之后**（run 已终态、task 已终态）。发布是「文章完成后」的**独立操作**。

### 3.2 架构选择：方案 A（独立 PublishJob）

| 方案 | 做法 | 评价 |
|---|---|---|
| **A. 独立 PublishJob（推荐）** | 新增 `domain/publishing/publish_job.py` 实体 + 自有状态机（`RENDERING→AWAITING_CONFIRM→PUBLISHING→PUBLISHED/FAILED`），挂在 `article_version_id` 上。**不侵入** ArticleTask/TaskRun 状态机。进度复用 `useRunStages` 轮询模式（前端新增 `usePublishJob`） | 低耦合、不破坏现有不变量；满足 F2「进度展示」+ F4「人工闸」 |
| B. 扩展 ArticleTask 状态机 | 加 `COMPLETED→PUBLISHING→PUBLISHED` 转换 | 改动核心状态机、破坏「COMPLETED 终态」不变量，风险高，不推荐 |

**已定：方案 A。** 发布以独立 `PublishJob` 承载，不侵入 `ArticleTask`/`TaskRun` 状态机；进度复用 task 的 WS 流（`/ws/tasks/{taskId}`）推 `PUBLISH_*` 事件。

### 3.3 门控（F3）

创建 PublishJob 前校验：`ArticleVersion.status == COMPLETED`（即审核通过）。未通过则 422 拒绝。

### 3.4 人工闸（仿现有 review 模式）

现有 review 的人工决策模式（已核实）：`SubmitReviewHandler`/`RequestReworkHandler` → 外部 command 触发 → `celery_app.send_task(...)` 驱动 → `publish_task_event(build_envelope(...))` 广播。发布确认闸**复用同一套**：
- 渲染完成 → PublishJob `AWAITING_CONFIRM`（暂停，等用户确认）。
- 用户「确认发布」→ `ConfirmPublishHandler` → PublishJob `PUBLISHING` → celery 驱动发布阶段。

---

## 4. 模块设计

### 4.1 Publisher 平台抽象（仿 `adapters/websearch/`）

```
application/ports/publisher.py                    # Publisher Port（仿 web_search.py）
domain/publishing/platform_credential.py          # 凭据 config 实体（仿 search_provider_config.py，含 app_secret_ciphertext）
adapters/publishing/
  factory.py              # PublisherFactory(cipher).build(credential) → Publisher（仿 WebSearchAdapterFactory）
  presets.py              # 平台预设（WECHAT 实现 / ZHIHU·XHS 占位）
  wechat/
    wechat_client.py      # 微信 API 封装（token/material/draft），httpx
    wechat_publisher.py   # WechatPublisher(Publisher) 实现
application/commands/platform_credential.py       # 凭据 command（encrypt 入库，仿 web_search_provider.py）
adapters/http/routes/platform_credentials.py      # 凭据 API（encrypt/decrypt/maskED，仿 web_search_providers.py）
```

Port（示意）：
```python
class Publisher(Protocol):
    platform: str  # "wechat" | "zhihu" | "xiaohongshu"
    async def publish(self, req: PublishRequest) -> PublishResult: ...
```
- `PublisherFactory.build()`：`cipher.decrypt(app_secret_ciphertext)` → 按 platform 选 adapter。
- 新增平台 = 加 preset + adapter + factory 分支，**不改发布流程**。

### 4.2 MD→HTML 渲染器（两层解耦）

```
adapters/publishing/render/
  theme_renderer.py      # ① 主题渲染（确定性）：MD + 标注(可选) + 主题 → 微信内联 HTML
  beautify_annotator.py  # ② LLM 美化（可选，异步）：MD → 主题无关内容标注（复用 adapters/llm/）
  renderer_service.py    # 编排：先主题渲染；开启美化时叠加标注重渲染
  themes/                # 主题组件库（从 gzh 移植成 craftInk asset）
  validators.py          # 搬 gzh 的 validate_gzh_html.py + component_lint.py（leaf 检查降级 WARNING）
```

**两层执行模型（Q3 决议）：**
- **① 主题渲染**（确定性，秒出）：`MD + 美化标注(可选) + 主题 → HTML`。**切主题只重跑这层**。
- **② LLM 美化**（可选，用户预览后开启）：`MD → 主题无关内容标注`（JSON：下划线短语/引言卡/目录/英文标签）。**只跑一次，不随主题重跑**。

首次：主题渲染（纯主题）→ 用户点美化 → 产出标注 → 主题渲染重跑（消费标注）→ 预览。切主题只重跑①。

**重跑规则（关键，避免混淆）：** 主题渲染①是**唯一产出 HTML 的环节**，输入（MD / 标注 / 主题）任一变化都要重跑它——但它是确定性秒出、零 LLM 成本。真正贵的是②LLM 美化（MD→标注），只在用户「开启美化」时跑一次。
- 切主题 → 重跑①主题渲染（秒出，复用已有标注，不碰②）。
- 开启/重跑 LLM 美化 → 先跑②LLM（异步，产出新标注）→ 再重跑①主题渲染（秒出，把新标注套进当前主题的 HTML）。
- 已美化后切主题 → 只重跑①，②不重跑（Q3）。

**正确性**：参考 wenyan-core 的微信兼容处理（剥 `<style>` 并内联、伪元素实体化为 `<section>`、代码块 `&nbsp;`、嵌套列表拍平）。走 API 路径，**不需** `<span leaf="">`（那是粘贴路径）。

**主题组件库**：从 gzh 6 套移植成 craftInk asset；本期先 1~2 套验证管线。

### 4.3 mermaid → PNG（本地 mmdc）

`adapters/publishing/mermaid.py`，参考 md-mermaid2img-skill `convert.py`：
- `check_mmdc()`：检测可用性（**不自动 npm 装**，本地应用用户自装，不可用时降级提示）。
- `render_mermaid_to_png(code, out_path)`：subprocess mmdc，公众号参数（`--width 1200 --scale 2 --bg white`，中文字体）。
- 失败兜底：保留原代码块。
- 产物：`~/.craftInk/articles/<article_id>/images/mermaid_NN.png`；发布时与未来普通图走同一条「上传微信素材库」路径。

**预览访问（需新增文件端点）**：PNG 存本地，前端浏览器**无法直接访问本地路径**，craftInk 也**无现成静态文件服务**（已核实）。故渲染产出的 preview_html 中，mermaid `<img src>` 必须用**后端文件端点 URL**（§6.1 `GET .../publish/images/{name}`）；发布阶段后端从同一本地文件读 bytes 上传微信。

### 4.4 微信发布链路（仿 wenyan）

`adapters/publishing/wechat/wechat_client.py`（httpx，复用 `client_factory` 模式）：

| 步骤 | 端点 | 说明 |
|---|---|---|
| 换 token | `GET /cgi-bin/token?grant_type=client_credential&appid=&secret=` | **Redis 缓存**（见下） |
| 传图 | `POST /cgi-bin/material/add_material?access_token=&type=image`（multipart） | media_id + 微信 url；md5 去重 |
| 草稿 | `POST /cgi-bin/draft/add?access_token=` body=`{articles:[{title,content(HTML),thumb_media_id,...}]}` | 返回 media_id |

**access_token 走 Redis（非 DB）**：短期令牌(2h)用 `SET wechat:access_token:{app_id} <token> EX <expires_in-300>` 自动 TTL 过期；`GET` 命中即用，miss 则用 appSecret（DB 解密）重换并 SET。celery worker 与 web 进程共享同一 Redis（`settings.redis_url`）；重启丢失无影响（下次重换）。

### 4.5 凭据加密存储（复用 ApiKeyCipher）

新增 `PlatformCredentialORM`（§5.2）：`app_id`（明文）+ `app_secret_ciphertext`（`ApiKeyCipher.encrypt`）。**零新建加密**，完全沿用 LLM/websearch 凭据模式。

### 4.6 微信 draft/add HTML 过滤规则（渲染器硬约束）

`theme_renderer` 产出的 HTML 必须符合微信 `draft/add` 的白名单，否则标签/属性被剥、样式失效、布局塌缩。规则分四类（实测 + 官方插件规范）：

**① 被过滤 / 失效的写法**

| 类别 | 规则 |
|---|---|
| 标签 | `<script>` `<style>` `<link>` `<meta>` 直接剥；`<form>` `<input>` `<iframe>` `<video>` `<object>` `<embed>` 等不在白名单的全过滤 |
| 属性 | `class`、`id` **全剥**（`_strip_unsafe` 发布前主动剥，保证预览≈发布）；事件属性（`onclick` 等）、`data-*` 大多被清 |
| CSS | `<style>` 块、外部 CSS、`@import` 全失效；**伪元素 `::before`/`::after` 不渲染** |
| 图片 | 外链图不显示，必须 `mmbiz.qpic.cn`（上传素材后替换，见 §4.4 图片迁移） |

**② 唯一可靠样式：内联 `style`**

所有样式必须 `style="..."` 内联。但 `style` 里**也有白名单**——某些 CSS 属性在特定标签上会被丢（见下方实测坑）。可靠的有 `color` / `font-size` / `margin` / `padding` / `background` / `border` / `text-align` / `line-height` 等。

**③ craftInk 实测踩过的坑（theme_renderer 已规避）**

通用文档通常不写，这些是发布到草稿箱实测发现的：

1. **`<span>` + `width/height/display:inline-block/background` → 圆点塌缩消失**。旧 macOS 三圆点用空 `<span>` 靠盒模型渲染色块，微信过滤了 `width/height/display`，span 变无尺寸 → 发布后不可见。**改用 Unicode `●` 字符 + `color`**（`color` 内联稳定，代码高亮就靠它）。见 [theme_renderer.py `_MAC_DOT`](../apps/api/app/adapters/publishing/render/theme_renderer.py)。
2. **`<pre>` 内连续空白 / 裸 `\n` 被折叠**。微信端 `<pre>` 不保留软换行，**只识别 `<br/>`** → 代码全挤一行。`_code_newlines_to_br` 把 `\n` 转 `<br/>`。
3. **伪元素 `::before`/`::after` 不渲染** → 三圆点、装饰线必须**实体化**成 `<span>`/`<section>`（不能用 CSS 伪元素画）。
4. **语法高亮不能用 Pygments 默认输出**（`<span class="k">` + 外部 CSS）→ 必须 `lex` 拿 token 流后**全内联** `<span style="color:...">`。
5. **嵌套列表拍平**（参考 wenyan-core）：公众号对深层嵌套 `<ul>`/`<ol>` 渲染不稳，必要时拍平。

**④ 支持的核心标签白名单**

`section` `div` `p` `span` `strong` `em` `br` `img` `a` `h1-h6` `blockquote` `ul`/`ol`/`li` `pre`/`code` `table`/`thead`/`tbody`/`tr`/`th`/`td` `hr`。摸鱼绿主题只用这批。

**判断准则**：微信只认「白名单标签 + 内联 `style` 里的白名单 CSS 属性」。能用文字字符（`●`）就不用盒模型，能用内联 `color/font-size/margin/padding` 就不碰 `width/height/display`。

**来源**：[微信官方 draft/add](https://developers.weixin.qq.com/doc/subscription/api/draftbox/draftmanage/api_draft_add.html)、[官方编辑器插件规范（CSS/HTML 白名单）](https://developers.weixin.qq.com/doc/subscription/guide/product/plugin_spec.html)、[图文 HTML/CSS 支持概览](https://www.axtonliu.ai/newsletters/ai-2/posts/wechat-article-html-css-support)。

---

## 5. 数据模型

### 5.1 PublishJob（新增，方案 A）

```python
@dataclass
class PublishJob(AggregateRoot):
    article_version_id: uuid.UUID
    platform: str                 # "wechat"
    theme_id: str
    status: str = "RENDERING"     # RENDERING→AWAITING_CONFIRM→PUBLISHING→PUBLISHED|FAILED
    preview_html: str | None      # 渲染产出，供前端预览
    beautify_annotations: dict | None  # LLM 美化标注（主题无关）
    media_id: str | None          # 发布成功的草稿 media_id
    error_code/message: str | None
    celery_task_id: str | None
    started_at/finished_at
```
状态机：`RENDERING → AWAITING_CONFIRM → PUBLISHING → PUBLISHED`（或任一步 → `FAILED`）。可重复 = 一个 version 可有多条 PublishJob（重新发布）。

### 5.2 PlatformCredential（新增 ORM + migration）

仿 [models.py:332 `WebSearchProviderConfigORM`](../apps/api/app/infrastructure/db/models.py#L332) 建。**只存长期凭据**（access_token 是短期令牌，走 Redis，见 §4.4）：

```python
class PlatformCredentialORM(SQLModel, table=True):
    __tablename__ = "platform_credentials"
    __table_args__ = (UniqueConstraint("platform", "app_id"),)
    id: uuid.UUID                    # 主键
    platform: str                    # "wechat"；String 非 ENUM（加平台只改代码，仿 preset_key）
    app_id: str                      # 明文（非敏感）
    app_secret_ciphertext: str       # ApiKeyCipher.encrypt(appSecret)
    is_active: bool = True
    created_at / updated_at
```
- appSecret 加密入库；**access_token 不入表**（Redis TTL 缓存，见 §4.4）。
- 配套新增 alembic migration 建表。

### 5.3 发布产物记录

PublishJob.PUBLISHED 时存 `media_id`（满足 F6）。不做独立历史表。

---

## 6. 后端 API 与复用

### 6.1 新增 API（挂 routes，仿 web_search_providers.py）

| 方法 路径 | 作用 |
|---|---|
| `POST /v1/articles/{version_id}/publish/render` | 创建 PublishJob(RENDERING)，渲染→AWAITING_CONFIRM，返回 preview_html |
| `POST /v1/publish/{job_id}/re-render` | 切主题重渲染（只跑主题渲染，复用标注） |
| `POST /v1/publish/{job_id}/beautify` | 开启/重跑 LLM 美化（可选模型+思考，异步） |
| `POST /v1/publish/{job_id}/confirm` | 人工确认 → PUBLISHING → 发布 |
| `GET /v1/publish/{job_id}` | 查 PublishJob 状态/预览（前端轮询） |
| `GET /v1/articles/{article_id}/publish/images/{name}` | serve 本地 mermaid PNG（FileResponse），供前端预览（craftInk 无现成静态服务，新增） |
| `GET/PUT /v1/settings/platform-credentials` | 凭据读写（加密） |

### 6.2 复用现有（已核实）

- **加密**：`ApiKeyCipher`（`infrastructure/security/api_key_cipher.py`）；现有用法参照 `routes/web_search_providers.py:92,173`、`application/commands/web_search_provider.py:67`。
- **异步/事件**：`celery_app.send_task(name, args=[...])`（参照 `request_rework.py:225`）；`build_envelope` + `publish_task_event`（参照 `request_rework.py:198`）。
- **httpx**：`web_fetcher.py` 的 `client_factory` 注入 + `httpx.AsyncClient(timeout=...)`。
- **LLM 美化**：`adapters/llm/factory.py` 的 provider 构建（含 thinking）。
- **文章聚合**：`paragraph_repository.py` 目前只有单段 CRUD，**需新建**整篇 MD 聚合（按段落序拼 `content_md`）。

---

## 7. 前端设计

### 7.1 发布框（F1）

在 `features/tasks/TaskDetailView.tsx` 的 `ReviewPanel`（`components/review/ReviewPanel.tsx`）**下方**新增 `components/publish/PublishPanel.tsx`：平台选择（微信启用/其他 disabled）、主题选择、LLM 美化开关（模型+思考）、「开始排版」「确认发布」按钮。

### 7.2 预览 + 主题切换 + 确认闸（F4）

- PublishJob `AWAITING_CONFIRM` 时展示 `preview_html`（载体：iframe 或 `dangerouslySetInnerHTML` + 项目已有 `dompurify` 消毒，注意别误伤内联 style）。
- 切主题 → `re-render` → 更新预览。
- 确认 → `confirm` → 进 PUBLISHING。
- 参考 `components/article/CherryMarkdownViewer.tsx` 的 client 组件 + 动态加载模式。

### 7.3 实时进度（F2）

craftInk 实时是 **WebSocket 为主 + 轮询兜底**（非纯轮询——核实纠正）：
- **WS 主通道**：前端 `lib/websocket/client.ts` 连 `/ws/tasks/{taskId}`；后端 `publish_task_event` → `redis_bus` → `WSHub` → `ws.send_text`；前端收到事件 → invalidate react-query（见 `useRunStages` 注释：WS `STAGE_*` 是主触发）。
- **轮询兜底**：`useRunStages` 的 `refetchInterval` 仅 in-flight 时生效，防 WS 丢帧/重连间隙。
- **断线恢复**：`?since=N` backfill + REST `/events` replay + `ConnectionBanner`。

**发布复用这套，不新造轮询**：PublishJob 状态变化发 `PUBLISH_*` 事件（`publish_task_event`），挂在**现有 task 的 WS 流 `/ws/tasks/{taskId}`**——已核实 [TaskDetailView.tsx:71](../apps/web/features/tasks/TaskDetailView.tsx#L71) `useTaskEvents(taskId)` 无 enabled 条件，**task COMPLETED 后详情页 WS 仍保持连接**，故 PUBLISH_* 可送达。前端 `lib/websocket/event_bridge.ts` 加 `PUBLISH_*` case → invalidate `usePublishJob`/`useRunStages`；轮询仅兜底。

**呈现（已定）**：方案 A 下发布**不产生 TaskRun/stage，不进现有 `StageTimeline` 的 run 序列**（task 已 COMPLETED 终态）。前端以**独立 PublishJob 进度区**（与 StageTimeline 并排）呈现「渲染/待确认/发布」，数据源是 PublishJob 状态（非 run stages）。

### 7.4 API hooks

仿 `lib/api/hooks.ts` 新增 `usePublishRender / usePublishRerender / usePublishBeautify / usePublishConfirm / usePublishJob / usePlatformCredentials`（`apiPost` 等，apiGet 会解包 envelope）。

### 7.5 凭据设置

`features/settings/SettingsView.tsx` 加「平台账号」区块：appId/appSecret 表单 → PUT 加密入库；回显用 `ApiKeyCipher.masked`。

---

## 8. 关键约束与坑

1. appSecret/access_token 只在后端，加密入库（`ApiKeyCipher`），不进前端。
2. 正文图必须迁移到微信 CDN（`mmbiz.qpic.cn`）→ 上传在后端（要 token）。
3. **IP 白名单**：用户本机公网 IP 需加到公众号后台，否则换 token 报 40164（UI 引导）。
4. 草稿边界：止于 `draft/add`，不群发。
5. mmdc 依赖：用户本机装 mmdc+Chromium+中文字体；不可用时降级（保留源码+提示）。
6. 渲染正确性：API 路径需剥 `<style>`/内联化/伪元素实体化（参考 wenyan-core）；不需 `<span leaf>`。**完整微信 draft/add 过滤规则见 §4.6**。
7. **审核终态**：发布是独立 PublishJob，不接生成 run（task 已 COMPLETED）。

---

## 9. 验收标准（对照需求逐条）

**功能：**
- [ ] **F1** ReviewPanel 下方有发布框；平台含微信公众号（可用）+ 知乎/小红书（占位禁用）。
- [ ] **F2** 发布异步；前端 **WS 为主 + 轮询兜底**展示「渲染/待确认/发布」进度（复用 task WS 流推 `PUBLISH_*` 事件）。
- [ ] **F3** 未审核通过（version 非 COMPLETED）被门控拒绝并提示。
- [ ] **F4** 渲染完出预览；可切主题重渲染；可开关 LLM 美化；「确认发布」前不真正发布。

**技术：**
- [ ] **T1** 后端 Python；`Publisher` Port + 微信实现（仿 websearch）；新增平台仅 preset+adapter+factory 分支。
- [ ] **T2** Python 确定性主题渲染 + 可选 LLM 美化（可选模型+思考、异步、跑一次、切主题不重跑）；两层解耦（标注主题无关）。
- [ ] **T3** mermaid 本地 mmdc 转 PNG 存 `~/.craftInk/articles/<id>/images/`；发布上传替换；不可用降级。
- [ ] 凭据 `ApiKeyCipher` 加密入库 + 设置页可配置（回显 masked）。
- [ ] 发布成功记 media_id；可重复（多次 PublishJob）。

---

## 10. 分阶段实现 Plan（effort + 完成定义）

> effort：S≈半天 / M≈1~2 天 / L≈2~3 天。每阶段完成报告「完成什么/测试结果/偏差」三件套。

### Phase 0 — 凭据加密 + 本地目录 · S（加密已有，降级）
- `PlatformCredentialORM` + migration + repository；复用 `ApiKeyCipher`；`application/commands/platform_credential.py` + `routes/platform_credentials.py`（仿 websearch）。
- `~/.craftInk/articles/<id>/images/` 目录工具。
- **完成定义**：凭据可加密存读（`encrypt`/`decrypt`/`masked`）；目录可建写；单测覆盖加密往返。
- **验收**：T1（凭据）、T3（目录）。

### Phase 1 — Publisher 抽象 + 微信发布链路 · L
- `Publisher` Port + `PublisherFactory` + `wechat_client`（**Redis token 缓存** + material/draft，复用 `client_factory`）+ `WechatPublisher`；图片迁移；presets（微信实现/其他占位）。
- **完成定义**：给定合规 HTML+凭据，`WechatPublisher.publish()` 端到端进草稿箱返回 media_id；httpx mock 单测 + 一次真实冒烟。
- **验收**：T1。

### Phase 2 — MD→HTML 渲染器（主题层）+ mermaid · L
- `theme_renderer`（参考 wenyan-core 兼容处理 + gzh 预制组件映射）；移植 1~2 套主题。
- `mermaid.py`（mmdc subprocess + 公众号参数 + 失败兜底）。
- `validators.py`（搬 gzh 两脚本，leaf 降级 WARNING）。
- **完成定义**：含 mermaid 的 MD → 合规微信 HTML（mermaid 为 `<img>`）；校验 ERROR=0；单测覆盖。
- **验收**：T2（主题层）、T3。

### Phase 3 — PublishJob + 人工闸 + 进度 · L
- `domain/publishing/publish_job.py`（状态机）+ ORM + repository；门控（version COMPLETED）；渲染/发布两 celery 任务；`AWAITING_CONFIRM` 闸（仿 review command+send_task+event）；进度轮询 API。
- **完成定义**：审核通过的 version 可触发渲染→暂停→确认→发布全流程；进度可轮询；未审核被拒；可重复。
- **验收**：F2、F3、F4（闸控）。

### Phase 4 — 可选 LLM 美化层 · M
- `beautify_annotator`（LLM 产出主题无关标注；可选模型+思考；异步，复用 `adapters/llm/`）；`renderer_service` 编排两层；切主题只重跑主题层。
- **完成定义**：开启美化后预览含划线；切主题标注保留、美化不重跑；标注主题无关。
- **验收**：T2（美化层、两层解耦）。

### Phase 5 — 前端 · L
- `PublishPanel`（平台/主题/美化/按钮）；预览（iframe 或消毒 HTML）；主题切换；确认闸；`usePublishJob` 轮询进度；`StageTimeline` 融合；`SettingsView` 凭据页。
- **完成定义**：UI 走通「选平台→选主题→预览→切主题/美化→确认→看进度→成功」；tsc 通过。
- **验收**：F1、F4（交互）、凭据设置。

### Phase 6 — 端到端联调 + 测试 + 文档 · M
- 真实公众号走通全链路（含 IP 白名单引导）；补单测/集成；用户操作文档（装 mmdc、配 IP、填凭据）。
- **完成定义**：真实文章进草稿箱；mermaid 成图；测试全绿。
- **验收**：全部。

---

## 附：⚠️ 待你拍板 / 已核实项

**已全部定稿：**
- §3.2 → 方案 A（独立 PublishJob，不侵入 ArticleTask 状态机）。

**已核实（原 `[待确认]` 已全部消除）：**
1. ✅ Stage/Run/Task 状态机（`stage.py`/`task_run.py`/`article_task.py`）→ 发布用独立 PublishJob，不侵入。
2. ✅ 进度机制 = **WebSocket 为主 + 轮询兜底**（前端 `websocket/client.ts`+`event_bridge.ts`；后端 `ws.py`+`ws_hub.py`+`redis_bus.py`+`publish_task_event`；`useRunStages` 以 WS `STAGE_*` invalidate 为主、`refetchInterval` 兜底）。发布复用 `/ws/tasks/{taskId}` 流推 `PUBLISH_*` 事件。
3. ✅ 审核/人工闸模式 = `submit_review`/`request_rework`（command + celery send_task + publish_task_event）。
4. ✅ 加密 = `ApiKeyCipher`（直接复用）。
5. ✅ Port/adapter 模板 = `adapters/websearch/` 全套。
6. ✅ 文章聚合 = `paragraph_repository` 仅有单段 CRUD，需新建整篇聚合。
7. ✅ httpx/LLM 接入点 = `web_fetcher` client_factory / `adapters/llm/factory.py`。
8. ✅ 前端落点 = `TaskDetailView` + `ReviewPanel` 下方 + `SettingsView`。

---

## 11. 实现状态 + 用户操作

### 11.1 实现状态（2026-08-01）

Phase 0–5 已完成（后端 Python + 前端 Next.js），全部单测通过：**44 发布相关单测 + 732 全量**（唯一失败 `test_prompts_route` 是 base 分支预先存在、与发布无关）。

| Phase | 产出 |
|---|---|
| 0 | 凭据加密（`PlatformCredentialORM` + `ApiKeyCipher`）+ `~/.craftInk/` 目录工具 |
| 1 | `Publisher` Port + 微信发布链路（token Redis + material + draft + 图片迁移） |
| 2 | MD→HTML 主题渲染器（摸鱼绿）+ mermaid→PNG（mmdc）+ gzh 校验脚本 |
| 3 | `PublishJob` 状态机 + 人工闸 + 进度（WS `PUBLISH_*` + 轮询）+ 文件端点 |
| 4 | 可选 LLM 美化（主题无关关键词标注 + apply 文本包裹） |
| 5 | 前端（`PublishPanel` + 预览 + 主题切换 + 美化 + 确认 + 进度 + 凭据设置页） |

**真实端到端联调（真公众号发布）需用户手动**：配 AppSecret + IP 白名单 +（含 mermaid 时）装 mmdc。后端单测用 mock httpx/fake redis 离线覆盖了发布链路逻辑；真实 API 调用 + IP 白名单 + 草稿箱验收留给手动。

### 11.2 用户操作（首次发布）

1. **装 mmdc（可选，仅文章含 mermaid 时需）**：`npm install -g @mermaid-js/mermaid-cli`（依赖 headless Chromium + 中文字体，装在用户本机）。不可用时降级（mermaid 保留源码 + 提示）。
2. **配 IP 白名单**：微信公众号后台 → 开发 → 基本配置 → IP 白名单 → 加入**本机公网出口 IP**（否则换 token 报 40164）。
3. **填凭据**：craftInk 设置 → 平台账号 → 填 AppID + AppSecret（AES-GCM 加密存储）。
4. **发布**：文章审核通过后 → 任务详情页 → 审核框下方「发布」框 → 选主题 →「开始排版」→ 预览 / 切主题 /（可选）LLM 美化 →「确认发布到微信公众号」→ 进草稿箱 → 到公众号后台查看 / 群发。

### 11.3 已知限制（后续迭代）

- 主题：当前仅「摸鱼绿」一套简洁主题；gzh 精美多主题（封面卡/票据/时间线等组件）作为后续增量移植（加主题 = 加 `themes/` 模块 + 注册一行）。
- 平台：仅微信实现；知乎 / 小红书为 UI 占位（`Publisher` Port 已预留，加平台 = preset + adapter + factory 分支）。
- 群发：止于草稿箱 `draft/add`，不 `freepublish`（设计决策，群发留给公众号后台人工）。
- 普通配图迁移：本期文章暂无普通图；架构上与 mermaid PNG 同路径（`~/.craftInk/articles/<id>/images/`）预留。
