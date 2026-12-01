# 统考选项作答汇总平台

同一道统考题在不同卷型中题号不同、选项顺序也可能不同。本平台按**卷型**维护
“卷面题号/选项 → 题库题号/选项”的对照表，接收各考点按卷型报送的各选项作答人数，
汇总为题库口径的统计，教研员可按题库题号查看各选项作答人数，并按版本号下载当时的汇总 CSV。

技术栈：Flask + SQLite（WAL），Docker Compose 一键启动。

## 功能清单

- **对照表管理**：按卷型上传/整表更换对照 CSV（`卷面题号,卷面选项 → 题库题号,题库选项`，
  中英文表头均可）。每次更换即生效并触发该卷型重算。
- **考点报送**：考点按卷型上传 `卷面题号,卷面选项,作答人数` CSV；
  同一考点同一卷型重复报送即**整表替换**（历史报送留档，`effective_reports` 指向最后生效的一笔）。
- **整笔退回**：报送中任一卷面题在当前对照表中找不到对应项 → 整笔退回（HTTP 400 + 中文原因），
  该次提交不改对照、不改统计、不发布版本（写操作在一个事务内，失败整体回滚）。
- **每次成功提交都发布新版本**：报送成功、换表成功各自发布一个全局递增的版本号。
- **首页按题库题号按需取数**：首页不再服务端渲染/前端过滤整版汇总表；教研员输入题库题号（或回车/点快捷题号）后，
  前端才请求 `GET /api/questions/<题号>` 加载该题的选项、人数、卷型列。
- **查一题只读窄数据**：发布时为每个版本物化两类记录——`question_records`（每题一条 JSON 汇总记录，
  含全部选项与各卷型人数）与 `version_paper_types`（本版卷型清单）；查题只做这两个窄读取，
  **不解析 `versions.csv_text` 整版 CSV**（自测中把最新版 CSV 改成损坏内容，查题仍返回正确数据）。
- **零选项/零卷型列保留**：题级记录按发布时的汇总并集生成，该版中无人作答的选项记 0 保留；
  新增卷型只覆盖少数题（如新增 C 卷只含题库第 1、2 题）时，其余题（3–5）的记录里照样有 `C_count=0` 列。
- **版本锁定的页面口径**：每次查题响应回显 `version_id` 与 `download_url`；页面表格的选项、人数、
  卷型列和下载链接始终对应同一个已发布版。查题期间若有报送/换表继续发布，响应带 `latest_version_id`，
  页面提示“已有新版”并可一键切换；当前表格与下载链接不会被后台发布改写。
- **查询记录写入失败即整版不生效**：题级记录与版本行在同一个发布事务内写入；记录写入失败（含
  `QUESTION_RECORD_WRITE_FAULT=1` 故障开关）时事务回滚，`versions` 不留新版，查题仍命中上一版记录与 CSV。
  历史版本的题级记录只插入、永不重写（发布新版只写新 `version_id` 的行）。
- **旧库直接升级**：启动时自动 `CREATE TABLE IF NOT EXISTS` 新表，并为缺少题级记录的历史版本按其
  原版 CSV 快照幂等补建；历史 CSV 仍按原版本号下载，内容不变。
- **换表重算不阻塞其他卷型**：重算只持有本卷型的锁，且在数据库写事务之外进行；
  重算期间其他卷型的补报可以先完成、先拿到版本号（见实测场景 3）。
- **换表发布口径**：换表后的重算使用各考点该卷型**最后生效的报表**逐行重新对照；
  找不到新对照的历史报送行被剔除并逐条记入该版警告（页面与版本详情可见）。
- **按版号下载**：每个版本的汇总 CSV 在发布时生成并落库（`versions.csv_text`），
  下载时直接取快照、不重算；旧版本内容永远保持当时口径。
- **网页**：首页按需查题（含版本锁定/新版提示）、各卷型状态；版本列表/详情/下载；对照表上传与考点报送表单。

## 运行

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:5000/
```

数据保存在命名卷 `appdata`（容器内 `/data/app.db`）。

### 本地开发

```bash
pip install -r requirements.txt
python3 -m gunicorn --workers 1 --threads 8 --bind 0.0.0.0:5000 wsgi:app
# 或：flask --app wsgi run
```

### 载入样例（两种卷型 A/B）

```bash
./samples/load_samples.sh            # 默认 http://localhost:5000
```

### 演示按题按需筛选（含“新增部分覆盖卷型 C 的 0 列”）

```bash
docker compose up --build            # 或本地 gunicorn / flask run
./samples/load_demo_ondemand.sh      # 载入 A/B 样例 + 只覆盖题库 1、2 题的 C 卷
```

该脚本会依次发布 v1–v7，并调用按需查题 API 演示：查题库第 3 题返回 `A/B/C` 三列且
`C_count` 全为 0；查第 1 题返回 C 卷 `101/102/103/104`；`?version=6` 锁定 C 卷刚发布、
尚无 C 报送时的 v6 口径，下载链接为 `/versions/6/download`。
浏览器打开 `http://localhost:5000/`，在「按题库题号按需查询」输入 `3` 回车即可看到同样效果。

### 写入失败演练（可选）

```bash
QUESTION_RECORD_WRITE_FAULT=1 docker compose up --build   # 故障开关：发布事务在写题级记录时回滚
# 对已有库再 POST 报送/换表 -> HTTP 500，versions 最大号不变，/api/questions/<q> 仍返回上一版
```

注意该开关开启后**所有**发布都会回滚，仅用于故障演练；正常使用保持默认 `0`。

样例说明（`samples/`）：

| 文件 | 内容 |
| --- | --- |
| `mapping_A.csv` | 卷型 A 对照：卷面题号 1–5 与题库一致，选项顺序一致 |
| `mapping_B.csv` | 卷型 B 对照：卷面题号重排（1→3, 2→1, 3→5, 4→2, 5→4），选项重排（A→C, B→A, C→D, D→B） |
| `report_site01_A.csv` / `report_site01_B.csv` / `report_site02_B.csv` | 三个考点的报送样例 |
| `report_site01_A_resubmit.csv` | site01 的 A 卷重报样例（演示整表替换） |
| `mapping_A_v2.csv` | A 卷新对照（演示换表）：卷面 1–4 保留但选项 A↔B、C↔D 对调，卷面第 5 题取消 |
| `report_site01_A_v2.csv` | 适配新对照的报送样例 |
| `mapping_C_partial.csv` | 新增卷型 C 对照（演示“新卷型只覆盖少数题”）：只映射题库第 1、2 题（各 4 选项） |
| `report_site03_C.csv` | site03 按 C 卷第 1、2 题报送（q1 为 101–104，q2 为 201–204） |
| `load_demo_ondemand.sh` | 一键载入 A/B + C 并调用按需查题 API 的演示脚本 |

## CSV 格式

- 对照表：`paper_qno,paper_option,bank_qno,bank_option`（或中文表头 `卷面题号,卷面选项,题库题号,题库选项`），UTF-8（可带 BOM）。
- 报送表：`paper_qno,paper_option,count`（或 `卷面题号,卷面选项,作答人数`），`count` 为非负整数。
- 汇总快照（按版本下载）：`bank_qno,bank_option,total_count,<卷型>_count...`，
  覆盖当前各卷型对照表出现的全部题库题号/选项（无作答记 0）。

## HTTP API

| 方法/路径 | 说明 |
| --- | --- |
| `GET /api/questions/<bank_qno>[?version=<vid>]` | **按需查一题**：只读该题 `question_records` 行 + 本版 `version_paper_types` 清单；返回 `version_id`/`latest_version_id`/`paper_types`/`columns`/`options`/`rows`/`download_url`。不带 `version` 取最新已发布版；兼容别名 `/api/question/<q>`、`/api/query?bank_qno=<q>`、`/api/questions?bank_qno=<q>` |
| `GET /api/versions/latest` | 最新版本轻量元信息（不含 CSV），供首页轮询/版本提示 |
| `POST /api/mappings` | 表单 `paper_type` + `file`：上传/更换对照表，返回 `mapping_version_id`、新 `version_id`、剔除警告 |
| `POST /api/reports` | 表单 `site` + `paper_type` + `file`：考点报送，整表替换，返回 `report_id`、新 `version_id`；找不到对照则 400 整笔退回；题级记录写入失败则 500 且不发布新版 |
| `GET /api/versions/<id>` | 版本元信息 + 快照 CSV + 警告（JSON） |
| `GET /versions/<id>/download` | 下载该版汇总 CSV（直接取快照，不重算） |
| `GET /` `/versions` `/versions/<id>` `/upload/mapping` `/upload/report` | 网页（首页为按需查题 UI，脚本 `app/static/query.js`） |

按需查题响应示例（`GET /api/questions/3`，C 卷只覆盖 1、2 题）：

```json
{
  "ok": true, "bank_qno": "3", "version_id": 7, "latest_version_id": 7,
  "paper_types": ["A", "B", "C"],
  "columns": ["bank_qno", "bank_option", "total_count", "A_count", "B_count", "C_count"],
  "rows": [["3", "A", 255, 31, 224, 0], ["3", "B", 260, 32, 228, 0],
           ["3", "C", 255, 33, 222, 0], ["3", "D", 260, 34, 226, 0]],
  "download_url": "/versions/7/download", "detail_url": "/versions/7"
}
```

## 设计要点

- **按需查题的数据落点**：发布事务在写 `versions.csv_text` 快照的同时，把同一口径的矩阵拆成
  `version_paper_types`（本版卷型列清单，顺序与 CSV 表头一致）和 `question_records`
  （`(version_id, bank_qno)` 唯一，`payload_json` 存该题全部选项的总人数与各卷型人数）。
  查题端点只执行这两个窄查询（外加 versions 的 id/时间元信息，不 SELECT `csv_text`），
  因此查一题的开销与整版大小无关。题级记录按发布时的“映射并集 ∪ 贡献键”生成，
  天然保留无人作答选项与新卷型的 0 列；与该版 CSV 由同一内存矩阵写出，数值逐格一致（有自动化比对）。
- **版本锁定**：查询可带 `?version=<id>`，响应回显实际版本与 `download_url`；首页 JS 以页面加载时的
  最新版为初始锁定版，每次查询结果自带版本号，表格与下载链接只用该响应的字段。后台新发布只改变
  `latest_version_id` 提示，不修改已渲染表格；用户点“切换到新版”才重新取数。
- **记录写入的原子性**：`question_records` / `version_paper_types` 与 `versions` 行在同一个
  `BEGIN IMMEDIATE` 事务内写入；任何失败（含 `QUESTION_RECORD_WRITE_FAULT` 注入）都回滚，
  不会出现“有新版本号但查不到记录”或“新版半生效”。历史版本记录只 INSERT 新 `version_id` 的行，
  发布流程从不 UPDATE/DELETE 它们。另有仅追加的 `query_log` 记录每次按需查题留痕，发布流程不触碰。
- **旧库升级**：新表全部 `CREATE TABLE IF NOT EXISTS`；启动时 `backfill_version_records`
  扫描缺少卷型清单的历史版本，解析其原版 CSV 补建记录（每版一个事务、幂等），
  所以旧命名卷里的库可直接用新镜像启动，旧版下载仍是原 `csv_text`。
- **一致性**：所有写流程为「短写事务（`BEGIN IMMEDIATE`）→ 事务外重算 → 短写事务发布」。
  报送校验失败即回滚，满足“退回整笔、不改对照或统计”。
- **并发**：每个卷型一把进程内锁；换表重算（可能较慢）只阻塞本卷型。
  版本号全局单调递增，发布事务很短，由 SQLite 串行化。
  因此换表重算期间，其他卷型的补报会先发布（版本号更小），其快照中本卷型仍是重算前的贡献；
  换表发布时再更新本卷型贡献——每个版本都是“当时各卷型最新已算状态”的一致快照。
  查题走版本化记录，与发布事务互不阻塞（SQLite WAL + 主键窄读）。
- **部署形态**：单 worker 多线程（gunicorn `--workers 1 --threads 8`），锁为进程内锁；
  多副本部署需把锁改为数据库锁或引入任务队列（见“未完成项”）。
- **演示开关**：环境变量 `MAPPING_RECOMPUTE_DELAY_SECONDS` 可人为拉长换表重算耗时，
  用于演示/复现“换表重算期间其他卷型补报先发布”，生产置 0；
  `QUESTION_RECORD_WRITE_FAULT=1` 可注入题级记录写入失败，用于演练“新版不生效、仍可查上一版”。

## 实测结果（本次改造交付前已执行）

1. `python3 tests/test_flow.py` —— 原有 **57 项断言全部通过**，未破坏基线行为：
   场景 1 基本流程/整表替换/整笔退回/按版下载；场景 2 换表重算与旧卷面退回；
   场景 3 `MAPPING_RECOMPUTE_DELAY_SECONDS=1.5` 交错补报（B 补报 v5 先于 A 换表 v6）；
   场景 4 页面与下载冒烟。
2. `python3 tests/test_ondemand.py` —— 新增 **106 项断言全部通过**（8 组场景）：
   - 场景 A：v5 上 q1–q5 的 API 行与下载 CSV 逐格一致；四种路由形态等价；
     **把 `versions.csv_text` 篡改为垃圾内容后查题仍正确**（证明查题路径不读整版 CSV）；
     非法/不存在版本、未知题号、无版本库的 400/404 行为。
   - 场景 B：仅对照无报送、以及报送只覆盖第 1 题时，查第 5 题仍返回 A/B/C/D 四个 0 人选项。
   - 场景 C：新增只覆盖题库 1、2 题的卷型 C 后，v3/v4 查 q3–q5 均带 `C_count=0` 列；
     C 报送后 q1 的 C 列为 101–104、q2 为 201–204，q1 总计 = A+C 独立核算一致；
     v4 发布后 `?version=3` 仍返回 v3，且 v3 的 `question_records` payload 逐字节不变（不重写历史记录）。
   - 场景 D：1.5s 换表重算期间，4 次 `?version=4` 查询的选项/人数/列/下载链接始终等于 v4 快照；
     v5 发布后旧版 v4 仍可查、最新查询与 v5 CSV 一致。
   - 场景 E/E2：`QUESTION_RECORD_WRITE_FAULT` 开启后，报送与换表两条路径都返回 500 中文错误，
     `versions` 最大号不变、无新版记录；查题与下载仍命中上一版且数据不变；
     关闭故障后同笔报送成功发布 v4（恢复路径）。
   - 场景 F：用基线表结构手工构造旧库（含历史 CSV 快照），新代码启动自动补建；
     旧版 q1/q3 查询数值与历史 CSV 一致、`/versions/1/download` 逐字节等于原 CSV；
     补建幂等（第二次补建 0 个版本）；升级后新发布正常且旧版仍可按号查询。
   - 场景 G：首页 HTML 不含旧整版表格（无 `id="t"`/`data-bq`），引入 `static/query.js`；
     `node --check` 通过；静态资源 200。
3. 真实 HTTP（与 Dockerfile 相同的 gunicorn 参数 `--workers 1 --threads 8 --bind 0.0.0.0:5000 wsgi:app`）：
   - 全新库运行 `samples/load_demo_ondemand.sh` 成功发布 v1–v7；`/tmp/verify_http.py` 逐题比对
     `/api/questions/1..5` 与 `/versions/7/download` CSV —— **ALL MATCH**；
     q3/q4/q5 的 C 列均为 `[0,0,0,0]`，q1 C 列 `[101,102,103,104]`，q2 `[201,202,203,204]`；
     `?version=6` 锁定 v6 且下载链接为 `/versions/6/download`。
   - 用 jsdom 加载真实首页 HTML 与真实 `query.js` 对接该服务器做 DOM 交互自检（17 项全过）：
     首屏无表格；输入 3 点击后渲染中文表头与正确数值；夹具把初始锁定版改成 v6 时，
     表格标题/下载链接均为 v6 并出现“已有 v7”提示，点切换后变为 v7；q=99 显示中文错误；
     回车查 q1、快捷按钮查 q2 均正确。
   - 写入失败真实 HTTP 演练：复制 v7 库并用 `QUESTION_RECORD_WRITE_FAULT=1` 在 5001 端口启动 gunicorn，
     报送与换表均返回 `HTTP 500` + “查询记录写入失败：本次新版不生效，仍可查询上一版”；
     库中 `MAX(versions.id)=7`、无 v8 记录；`/api/questions/3` 仍返回 v7 数据、
     `/versions/7/download` 200。
4. 基线既有实测（README 初版记录）：gunicorn 真实 HTTP 冒烟中样例 5 笔成功、换表与 B 补报并发交错、
   旧卷面报送 400 逐题原因、下载 CSV 与独立核算一致；本次改造后 `tests/test_flow.py` 仍 57/57 通过。
5. **Docker 说明**：本次交付环境内没有 `docker`/`docker compose` 命令也没有容器守护进程
   （无 root/sudo 安装），因此未能在本机实际执行 `docker compose up --build`；
   已用 PyYAML 校验 `docker-compose.yml` 语法，并用与 Dockerfile 完全一致的 gunicorn 启动参数、
   相同的 `APP_DB=/data/app.db` 约定（本地用 `/tmp/demo/app.db`）完成上述等价真实 HTTP 验证。
   Dockerfile 仅 `COPY app ./app`（新增 `app/static/query.js` 随目录进入镜像）与 `wsgi.py`，
   依赖未变；在装有 Docker 的机器上按“运行”节命令即可启动并演示。

## 未完成项 / 已知限制

- **本沙箱无 Docker 运行时**（无 `docker`/守护进程且无 root），`docker compose up --build`
  未在交付环境实际执行；已做 compose YAML 校验并用同款 gunicorn 参数完成真实 HTTP + DOM 自检。
  在有 Docker 的环境按本文命令启动即可；若镜像构建/启动有问题需在目标环境复现。
- 前端交互用 jsdom + 真实 `query.js` 做了 DOM 级自检（未跑真实 Chromium 截图/录屏）；
  页面为原生 JS，无构建步骤。
- 无登录与权限控制（假定内网可信环境）；如需分角色（教研员/考点）需另加认证。
- 单进程部署：卷型锁在内存中，多副本/多 worker 需改为数据库锁或任务队列
  （gunicorn 固定 `--workers 1`）。
- 换表后找不到新对照的历史报送行**被剔除并记录警告**，不会阻止换表；
  若业务要求“换表也必须零剔除”，需再加严格模式开关。
- 无报送撤回/删除接口；错报只能由同考点同卷型重报覆盖。
- 汇总 CSV 为宽表（每卷型一列）；如需长表或分考点明细导出可再加。
- 页面为简易服务端渲染，版本列表未做分页（版本很多时列表会很长）；
  首页查题结果按题返回，不受版本总数影响。
- `QUESTION_RECORD_WRITE_FAULT` 是故障演练开关，开启后所有发布都会在写题级记录时回滚，
  生产环境不要设置。
