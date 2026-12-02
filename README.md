# 知页 · 文档问答机器人

上传制度或手册，在网页、飞书、企业微信中问答并查看原文引用；默认使用本地检索，无需模型密钥。

## 适用场景

- 企业制度咨询：员工自助查询年假、报销等规则，并核对出处。
- 产品手册问答：从 TXT、Markdown、PDF、DOCX 中查找说明。
- 客户方案演示：使用虚构制度展示上传、问答、拒答与管理统计。

## 效果预览

> 上传示例手册后提问“年假有几天？”，回答包含“5 天”“10 天”及 `[1]` 引用，点击可看原文。
> 截图待补：网页问答与后台统计；以下路径是截图占位，尚无实机图片。

<!-- 截图待补：docs/screenshot-chat.png，截上传示例手册后“年假有几天”的回答与展开的引用；隐藏管理员令牌。
![网页问答与原文引用](docs/screenshot-chat.png)
-->
<!-- 截图待补：docs/screenshot-admin.png，截虚构文档列表、问答统计和未解答问题；隐藏管理员令牌。
![管理后台](docs/screenshot-admin.png)
-->

## 快速开始（3 条命令）

在 clone 后的仓库根目录执行，需 Python 3.10+；以下适用于 Linux/macOS。
首次安装需要网络，依赖安装完成后可离线演示。第三条命令生成并显示仅本次运行使用的随机管理令牌：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -c 'import os,secrets,uvicorn; os.environ["DOCQA_LLM_SPEC"]="none"; os.environ["DOCQA_ADMIN_TOKEN"]=secrets.token_urlsafe(32); print("本次管理员令牌：",os.environ["DOCQA_ADMIN_TOKEN"],flush=True); uvicorn.run("docqa.app:create_app",factory=True,host="127.0.0.1",port=8000)'
```

打开 <http://127.0.0.1:8000>，输入终端显示的令牌，上传 `sample_docs/员工手册示例.md`，
再提问“年假有几天？”。样例不会自动导入；按 Ctrl+C 停止服务。持久配置和 Windows 运行方式见下文。

## 功能列表

- 文档上传与删除、中文 BM25 检索、原文引用及无资料拒答。
- 可选兼容大模型和向量检索；默认不向外部服务发送资料。
- 飞书 / 企业微信回调、管理统计、反馈、离线评测与隐私日志开关。

本项目采用 [Apache License 2.0](LICENSE) 开源，作者：及狗狗。

## 详细说明

把企业制度、产品手册上传到知识库，员工在网页、飞书或企业微信里提问，回答附带 `[1]` 等引用编号。网页可展开编号对应的文档名称和原文。默认不连接大模型，直接返回最相关的原文段落，可以完全离线演示。

适合作为接单作品和客户项目起点：Python 3.10、FastAPI、SQLite，前端是单个 HTML 文件，没有构建步骤。演示数据是虚构制度。

**上线要求：** 问答会返回命中文档原文，必须放在员工鉴权后面，或配置随机的 `DOCQA_ASK_TOKEN`，仅分发给授权员工。配置后 `/api/ask` 和 `/api/feedback` 都必须携带 `X-Ask-Token`，缺失或错误返回 401；未配置时保留离线演示的匿名访问。聊天页提供独立的问答令牌输入框，保存在当前标签页的 sessionStorage，可清除；管理令牌不能代替问答令牌。共享令牌不提供员工身份或文档权限，按员工、部门或租户在检索前执行文档级权限过滤属于客户项目定制项。

## 能做什么

- 上传 TXT、Markdown、PDF、DOCX，支持 Word 表格；单文件最多 10MB。
- 中文 jieba 分词 + BM25 检索，按段落、句子切块并保留重叠。
- 抽取式回答、找不到资料时拒答；可接入兼容 Chat Completions 的模型服务。
- 网页显示回答、文档名及原文，手机也可使用；管理员可上传、列出和删除文档。
- 飞书事件解密、验签、后台回复；企业微信自建应用加密回调和主动消息回复。两个渠道各保留最近 1000 个事件 / MsgId 的内存 LRU，并支持回调时间窗口校验。
- `KnowledgeBase(..., embedder=...)` 支持持久化 float32 向量、余弦检索与 BM25 的 RRF 融合，默认不开启。

## 截图

> 截图位置占位：`docs/screenshot-chat.png`（网页问答与出处）、`docs/screenshot-admin.png`（管理统计）、`docs/screenshot-channels.png`（飞书 / 企业微信实机对话）。当前尚未附实机截图。
<!-- docs/screenshot-channels.png：截虚构制度问答的飞书 / 企业微信对话，隐藏账号、群名和企业标识。 -->

## 本地运行

在仓库根目录执行，Python 3.10 或以上（Linux/macOS；Windows PowerShell 使用
`py -m venv .venv`、`.venv\Scripts\Activate.ps1`，复制文件使用 `Copy-Item`）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`，至少设置 `DOCQA_ADMIN_TOKEN`。可用下面的命令生成随机令牌，再填入文件；令牌只交给管理员，不放到前端源码中。

```bash
python -c 'import secrets; print(secrets.token_urlsafe(32))'
uvicorn docqa.app:create_app --factory --host 127.0.0.1 --port 8000 --env-file .env
```

打开 <http://127.0.0.1:8000>，在右侧输入管理员令牌，选择并上传 `sample_docs/员工手册示例.md`，再提问“年假有几天？”“出差报销期限是多少？”“病假工资怎么算？”。普通提问无需管理令牌。样例文档不会自动导入。

若设置 `DOCQA_ASK_TOKEN`（Python 配置为 `Settings(ask_token=...)`），员工需在聊天框上方输入问答令牌，提问和反馈会自动携带该令牌。通过 HTTPS 部署，避免令牌和文档内容在传输中泄露。

`DOCQA_LLM_SPEC` 留空即为抽取式演示，不需要网络或模型密钥。修改配置后重启服务。环境变量由 `Settings.from_env()` 读取；`.env` 通过 uvicorn 的 `--env-file` 或 Compose 加载，直接调用工厂不会自动读取文件。

## Docker 部署

需要 Docker 和 Compose，首次构建需要能拉取基础镜像及 Python 依赖。

```bash
cp .env.example .env
# 编辑 .env，设置管理令牌与需要启用的渠道参数
docker compose up -d --build
docker compose logs -f --tail=100
```

浏览器访问 <http://127.0.0.1:8000>。Compose 默认仅绑定宿主机回环地址，公网访问请通过反向代理配置 HTTPS 并转发到 `127.0.0.1:8000`。容器以非 root 用户运行，数据库保存到命名卷 `docqa-data`。常规 `docker compose down` 保留数据，`down -v` 会删除知识库。

更新和停止：

```bash
docker compose up -d --build
docker compose down
```

备份前停止服务，复制卷中的整个 `/app/data`；恢复时保留容器用户 UID 10001 的读写权限。不要把数据库、业务文档和 `.env` 提交到公开仓库。

## 飞书后台配置

使用企业自建应用，开启机器人能力。应用凭据、事件验证和加密参数分别填写：

| 环境变量 | 后台对应项 |
| --- | --- |
| `DOCQA_FEISHU_APP_ID` | App ID |
| `DOCQA_FEISHU_APP_SECRET` | App Secret |
| `DOCQA_FEISHU_VERIFICATION_TOKEN` | Verification Token，非空时启用路由 |
| `DOCQA_FEISHU_ENCRYPT_KEY` | Encrypt Key，启用加密时填写 |

1. 将服务部署到飞书能访问的 HTTPS 地址，先填写环境变量并重启。
2. 在事件订阅中选择请求地址方式，填写 `https://你的域名/feishu/events`。服务会校验 token 并返回 URL 验证 challenge。
3. 订阅 `im.message.receive_v1` 接收消息事件，开通读取机器人消息、以机器人身份发送消息的相关权限，发布应用并授权给测试用户。群聊优先使用“接收群聊中 @ 机器人消息”的权限；若开通读取群内全部消息，需在客户版本补充机器人身份核对。
4. 把机器人加入群，发送 `@机器人 年假几天`，或直接私聊机器人。群内无提及的消息会被忽略；非文本消息提示“目前只支持文字提问”。

配置 Encrypt Key 后，普通消息必须提供 `X-Lark-Request-Timestamp`、`X-Lark-Request-Nonce`、`X-Lark-Signature`，签名按原始请求体计算。首次 URL 验证允许缺少签名；若 challenge 本身加密，只解密以确认它是 URL 验证事件，不会将无签名业务事件交给问答模块。带有签名头的请求始终先校验签名。

**生产环境必须设置 `DOCQA_CALLBACK_MAX_SKEW=300`**（`Settings(callback_max_skew=300)`），两个渠道只接受服务器当前时间前后 300 秒内的 Unix 秒时间戳；过期、未来超限、缺失或格式无效均拒绝，飞书返回 401，企业微信返回 403。飞书读取 `X-Lark-Request-Timestamp`，企业微信读取 `timestamp` 查询参数，URL 验证也适用。服务器应校准时钟。为兼容不可改动的历史验收回调，Settings 默认值为 `0`，表示关闭窗口校验；`.env.example` 已设为 `300`。生产飞书同时配置 Encrypt Key，使时间戳受签名保护；仅用 Verification Token 时，时间戳头不能证明发送方身份。测试可通过 `create_app(..., callback_clock=时钟函数)` 固定当前时间。

## 企业微信后台配置

使用企业内部自建应用，填写：

| 环境变量 | 后台对应项 |
| --- | --- |
| `DOCQA_WECOM_CORP_ID` | 企业 ID（Corp ID） |
| `DOCQA_WECOM_AGENT_ID` | 自建应用 AgentId |
| `DOCQA_WECOM_SECRET` | 自建应用 Secret |
| `DOCQA_WECOM_TOKEN` | 接收消息配置中的 Token |
| `DOCQA_WECOM_AES_KEY` | 接收消息配置中的 43 位 EncodingAESKey |

1. 部署 HTTPS 服务，将上述参数填入 `.env` 并重启。
2. 在应用的接收消息 / API 接收设置里填写 `https://你的域名/wecom/callback`，Token、EncodingAESKey 必须与服务端一致。后台保存时会发起 GET 验证，服务验签、解密后回传明文。
3. 配置应用可见范围和可信 IP（服务器出口 IP），让测试员工能进入应用对话。
4. 员工向应用发送文字问题。POST 回调验证后立即返回空 200，再通过应用消息接口发送答案；此处不是企业微信群机器人 webhook。

服务校验 PKCS7 填充及 receiveid，外层及解密后的 XML 都拒绝 DOCTYPE / ENTITY，POST 请求体限制 64KB。未配置 Corp ID、Token、AES Key 时回调返回 404。

## 更换大模型

在 `.env` 中选择模型，并填写对应服务商密钥，其他密钥可以留空：

| `DOCQA_LLM_SPEC` | 密钥环境变量 | 默认模型 |
| --- | --- | --- |
| 空值或 `none` | 无 | 抽取式回答 |
| `fake` | 无 | 测试替身，输出 `FAKE:`，不用于实际问答 |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-chat` |
| `qwen` | `DASHSCOPE_API_KEY` | `qwen-plus` |
| `openai` | `OPENAI_API_KEY` | `gpt-4o-mini` |
| `moonshot` | `MOONSHOT_API_KEY` | `kimi-latest` |
| `zhipu` | `ZHIPUAI_API_KEY` | `glm-4-plus` |
| `siliconflow` | `SILICONFLOW_API_KEY` | `deepseek-ai/DeepSeek-V3` |

预设沿用 lumenkit 的默认值，模型可用性以服务商账号为准。指定模型用 `qwen:模型名` 等格式。兼容代理或其他模型厂商可以使用 `openai:模型名`，将 `DOCQA_BASE_URL` 设为接口根地址，密钥仍填 `OPENAI_API_KEY`。根地址需包含厂商要求的版本路径，例如 `/v1`，客户端会追加 `/chat/completions`。不在这里记录密钥示例。

模型只接收检索到的资料和当前问题，系统提示要求仅依据资料作答并附编号。空知识库或无相关命中时直接返回拒答文本，不调用模型。提示词无法保证模型永不产生幻觉，正式制度仍应由员工核对原文。调用外部模型会发送问题及命中文档片段，请按企业的数据处理要求选择服务。

如需向量检索，可在 Python 接入层构造 `OpenAICompatEmbedder(base_url, api_key, model)`，传给 `KnowledgeBase(db_path, embedder=embedder)`；密钥通过 `os.environ` 获取。已有纯 BM25 文档需重新导入才能生成向量。更换嵌入模型也应重新建库，维度相同不能保证模型空间兼容。当前 Web 工厂默认使用 BM25，不会自动启用向量服务。

## 效果量化

交付前用固定问题集评测，生成可交付的 Markdown 报告。先启动服务并上传 `sample_docs/员工手册示例.md`，随后对同一个数据库运行：

```bash
python -m docqa.evaluate sample_docs/评测用例.yaml --db data/kb.sqlite -o 评测报告.md
# 可选：通过模型生成答案，密钥仍从对应环境变量读取
python -m docqa.evaluate sample_docs/评测用例.yaml --db data/kb.sqlite -o 模型评测报告.md --llm deepseek
```

默认 `--llm none` 完全离线，使用与网页相同的抽取式问答。`--llm fake` 仅验证评测流程，替身输出不代表真实效果。工具复用现有服务商配置，支持 `provider:model`。评测不写入线上问答日志，报告包含总览、逐条回答与引用文档、失败用例的补文档 / 改写问法 / 调整切块建议；报告含原文，应按业务文档管理。仓库附有实际运行生成的 [评测报告示例](sample_docs/评测报告示例.md)。

YAML 顶层为用例列表，示例文件含 14 条（其中 3 条预期拒答）：

```yaml
- question: 年假有几天？
  expect_keywords: ["5 天", "10 天"]
  expect_doc: 员工手册示例.md
- question: 量子纠缠的物理原理是什么？
  expect_not_found: true
```

可回答用例须提供 `expect_keywords`，任一关键词在答案中出现即为答案命中。提供 `expect_doc` 时，返回引用中包含该文件名即为检索命中；未提供时，任一引用原文包含任一期望关键词即为检索命中。检索与答案命中率的分母都只含可回答用例，分母为零时记 0.0。`expect_not_found: true` 的用例单独计正确拒答数，答案必须等于系统的 `NOT_FOUND_TEXT`。关键词匹配不等于事实核验，交付前仍应抽样人工审阅。

上线后，每次成功问答（含拒答）在 SQLite 留一条日志，记录时间、渠道 `web` / `feishu` / `wecom`、问题、答案、是否拒答和引用文档名。网页返回日志 `id`，回答下方可点“有用 / 没用”。同一 `id` 的反馈以后一次为准，未知 `id` 返回 404，评论最多 500 字。渠道日志代表已完成作答，不能证明消息已送达；非文本、无效提问、模型请求失败不计入完成问答数。

管理员打开 `/admin`，输入管理令牌即可上传、列出、删除文档，并查看统计及最多 10 条答不上最多的问题。页面本身是静态壳；所有文档操作和统计接口都校验 `X-Admin-Token`。令牌仅存 sessionStorage，不嵌入源码。统计接口示例：

```bash
# 先在本地环境设置 DOCQA_ADMIN_TOKEN，避免把真实令牌写入文档或命令历史
curl -H "X-Admin-Token: $DOCQA_ADMIN_TOKEN" http://127.0.0.1:8000/api/stats
```

返回 `total`、`helpful`、`unhelpful`、`not_found`、`by_channel`（各渠道问答数）及 `top_unanswered`（`question` / `count`，次数降序，最多 10 条）。`not_found` 以答案是否等于系统拒答文本判断；模型自由措辞的“不知道”不在此计数中。未反馈记录不计入有用或没用。问答数为累计值，可每月留存快照，以两次快照的计数差统计新增问答和拒答；反馈数表示当前最后一次评价的分布，差值不能视作当月提交反馈次数。热门问题列表为累计排行，当前不提供按月筛选。

隐私开关 `DOCQA_LOG_QUESTIONS=false`（`Settings(log_questions=False)`）关闭问题和答案原文记录：仍生成 `id` 和日志行，原文两列写空字符串，仅保留时间、渠道、拒答标记和引用文档名等元数据；反馈仍可用，`top_unanswered` 固定返回空列表。默认值为 `true`，也支持 `1/0`、`yes/no`、`on/off`。更改配置后需重启；关闭开关不会删除此前原文，也不会屏蔽知识库、评测报告或用户主动提交的反馈评论。

## 接口与结构

| 接口 | 用途 |
| --- | --- |
| `GET /` | 网页聊天与管理入口 |
| `GET /admin` | 文档管理与使用统计页面，操作前输入管理令牌 |
| `POST /api/ask` | JSON：`{"question":"年假几天"}`，1–1000 字；配置问答令牌后需要 `X-Ask-Token` |
| `POST /api/feedback` | JSON：`{"id":"问答 id","helpful":true,"comment":"可选，最多 500 字"}`；配置问答令牌后需要 `X-Ask-Token` |
| `GET /api/stats` | 使用统计，需要 `X-Admin-Token` |
| `GET /api/docs` | 文档列表，需要 `X-Admin-Token` |
| `POST /api/docs` | multipart `file` 上传，需要 `X-Admin-Token` |
| `DELETE /api/docs/{id}` | 删除文档及切块，需要 `X-Admin-Token` |
| `POST /feishu/events` | 飞书事件订阅回调 |
| `GET/POST /wecom/callback` | 企业微信接收消息回调 |

问答返回 `id`（uuid4 hex）、`answer`、`used_llm` 和 `citations`；每个出处包含 `id`（从 1 起的编号）、`chunk_id`、`doc`、`text`。这里的出处是切块原文，不提供 PDF 页码定位。交互式接口说明位于 `/docs`。

上传入口在读取正文及 multipart 解析之前检查管理令牌。通过后按实际接收字节限量缓冲，单个请求总量最多 `10MiB + 64KiB`（包含 multipart 头、其他字段及所有文件），超出立即返回 413，不依赖 Content-Length，分块传输也适用；文件本身仍最多 10MiB。此限制在应用层生效，生产反向代理也应设置请求体上限。

```text
docqa/
  extract.py           文本、PDF、Word 解析
  chunk.py             有重叠的句子与段落切块
  store.py             SQLite、BM25、可选向量与 RRF
  llm.py               FakeLLM、兼容模型与嵌入客户端
  answer.py            检索、拒答与引用
  evaluate.py          YAML 用例评测与 Markdown 报告
  app.py               配置、上传与 Web API
  channels/            飞书、企业微信、后台回复
  static/index.html    原生 JS 页面，无 CDN 或构建依赖
  static/admin.html    文档管理、使用统计与未解答问题
sample_docs/           虚构的演示文档
tests/                 验收与边界测试
```

测试和静态检查（先激活虚拟环境）：

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m ruff check .
python -c "from docqa.app import create_app, Settings"
```

测试启动时若已安装 uvloop，会选择它作为事件循环，解决受限环境中标准 asyncio 的跨线程唤醒挂起；没有 uvloop 时使用标准事件循环。运行时 Uvicorn 也会自动优先使用 uvloop。

开发依赖在非 Windows 平台安装 uvloop；运行依赖不强制安装它。
CI 在 push / pull_request 时使用 Ubuntu、Python 3.10 和 3.12 安装开发依赖并运行以上检查。
`ruff.toml` 只对两处不可改动的验收文件保留已有未使用导入及 subprocess 调用的规则例外，测试仍全部执行。

## 常见问题与使用边界

**上传返回 403 / 401？** 管理令牌为空时一律 403；未携带或错误令牌返回 401。聊天页的管理令牌仅保存在当前页面内存；问答令牌及 `/admin` 的管理令牌使用当前标签页的 sessionStorage，可清除，不写入 localStorage。

**问什么都找不到？** 先确认已上传文档，并尝试使用原文中的关键词。BM25 依靠词面匹配，不保证理解同义改写。文档中没有的内容应拒答，不会因为配置了模型就改为自由聊天。

**扫描 PDF、加密文件或旧版 Word？** 扫描 PDF 没有文字层，需要先 OCR；加密或损坏的文档会被拒绝；旧 `.doc` 请先另存为 `.docx`。TXT / Markdown 优先 UTF-8，失败后尝试 GBK。DOCX 会提取正文和表格。

**机器人收到回调但没有回复？** 检查应用权限、发布状态、可见范围、服务器出口 IP、凭据和外部网络。渠道 HTTP 回调确认接收后才在进程内后台处理；运行日志只记录失败类型，不记录凭据或原文，数据库问答日志则遵循上述隐私开关。测试中可以注入 `feishu_sender(message_id, text)` / `wecom_sender(user_id, text)`，无需实际发消息。

**是否可以直接多进程或接大量客户文档？** 当前面向小型知识库，检索时从 SQLite 读取并建立 BM25。后台任务、两个渠道的去重和访问令牌缓存均在单进程内，重启会丢失；不保证消息恰好回复一次。企业微信按解密后的 MsgId 去重，缺少 MsgId 的兼容载荷无法按 ID 去重。LRU 淘汰、重启或多 worker 后，在时间窗口内的重试仍可能重复处理。建议单 worker 演示，客户规模场景再接持久任务队列、共享去重和专用检索服务。

**公开网页能否读取全部制度？** 未配置 `DOCQA_ASK_TOKEN` 且没有员工鉴权时，匿名问答仍会返回检索原文。上线必须配置问答令牌或放在员工鉴权后面；授权访问者可检索整个知识库，文档级权限过滤属于客户项目定制项。当前项目没有多租户隔离、用户登录或文档版本替换逻辑，重新上传同名文件会新增一份记录。

**离线能用 Docker 吗？** 首次安装依赖和构建需准备镜像及 wheels。依赖已就绪后，网页、SQLite、BM25 和抽取式问答均可离线工作；飞书、企业微信和外部模型仍需要访问各自平台。
