# 舞台提词接词 API（Stage Prompter）

联排听漏了几句，提词员需要先弄清演员说到了哪儿。本服务录入有序台本，
按听记序列计算演员**所有可能停在的台本编号**，并给出每个落点紧接的一句提词。

## 规则

- 台本每句有 `line_no`（编号）、`role`（角色）、`text`（原文）。
- 听记按顺序提交，须与某句台本的**角色 + 原文完全一致**才算命中。
- 首条听记可落在任一句；后续听记按台本顺序向下走，编号严格递增。
- 两次听记之间最多漏 `max_gap` 句，即编号差满足
  `1 <= line_no[i] - line_no[i-1] <= max_gap + 1`。
- 台词有重句时，返回整串听记**所有仍可能**停在的编号（可达集合），
  分别给出紧接的一句；若已到末句，提词为“已到末句”。
- 听记保存在 SQLite，可改正（PUT）、可回听确认台本编号（pin）。
- 新记 / 改正 / 确认 / 调整 max_gap 若使整串无解或确认与原文不符，
  **整笔退回**（事务回滚），原记录与原提词保持不变，响应里带回回滚前快照。
- 查询可用 `extra` 带临时听记试接，**只参与本次计算、不落库**，
  因此每次查询都基于同一份已提交听记和确认。

## 单句试接与正式记入（结果复用）

提词员有时先“试接一句”，听清后再正式记入：

- `POST /scripts/{id}/trial` 按**当前已提交状态**临时追加一句整串推算，
  试接那句**不落库**；每个台本只在**内存**留存最近一次**有解**试接的结果
  （再次有解试接会覆盖；无解试接不覆盖旧结果）。
- 随后 `POST /scripts/{id}/heard` 正式记入时，若**角色和原文与留存试接一致**，
  且其间的听记、回听确认（pin）、`max_gap`、台本内容都**没有生效改动**
  （以状态摘要比对），则**跳过求解直接沿用试接结果**，响应中
  `reused_trial=true`；依据已变或没有可用结果时，按正式写入**当时的已提交
  状态重算**，`reused_trial=false`。
- **被退回的改动**随事务回滚、不改已提交状态，因此不影响复用。
- 正式记入无解仍**整笔退回**；记入成功照原接口返回包含新听记的查询结果。
- 试接缓存仅存于进程内存，**重启后清空**；重启后可重新试接、重新求解。

## 启动（Docker Compose）

```bash
docker compose up --build
# API:   http://localhost:8000
# 文档:  http://localhost:8000/docs   （可直接在页面上 Try it out）
```

SQLite 数据存放在命名卷 `prompter-data`（容器内 `/data/prompter.db`），
容器重建后听记保留。

本地不用 Docker 时：

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## /docs 重句定位演示（demo 台本，max_gap=2）

台本含两处重句：「到！」在第 2、6 句（角色不同），
「四凤，过来。」在第 3、4 句（同角色同原文，相邻）。

1. `POST /scripts/demo/heard` `{"role":"周朴园","text":"来人。"}` → 落点 [1]
2. 再 `POST` `{"role":"周蘩漪","text":"到！"}` → 落点 [2]
3. 再 `POST` `{"role":"周朴园","text":"四凤，过来。"}`
   → **两个落点 [3, 4]**，各自给出下一句提词
4. `PUT /scripts/demo/heard/3/pin` `{"line_no":4}` → 候选收敛为 [4]
5. 再记一句怎么都接不上的 → **409 整笔退回**，`GET /scripts/demo/query` 不变
6. `POST /scripts/demo/reset` 恢复演示初始状态

### 试接后正式记入演示（/docs 可直接 Try it out）

1. `POST /scripts/demo/trial` `{"role":"周朴园","text":"来人。"}`
   → 试接不落库（`heard_count=0`、`transient_extra_count=1`），有解结果已留存。
2. `POST /scripts/demo/heard` 同一句 → 状态未变，**跳过求解沿用试接**，
   响应 `reused_trial=true`，且返回包含新听记的完整查询结果。
3. 若在两步之间做过听记改正、pin/unpin 或调整 `max_gap`，再记入同句时
   `reused_trial=false`，按当时状态重新求解；被 409 退回的改动不影响复用。

## 主要接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/scripts` | 录入有序台本 |
| GET | `/scripts` / `/scripts/{id}` | 台本列表 / 台本全文与听记 |
| PATCH | `/scripts/{id}/max-gap` | 调整最大漏句数（导致无解则退回） |
| GET | `/scripts/{id}/query` | 查询当前可能落点与提词 |
| POST | `/scripts/{id}/query` | 带 `extra` 临时听记查询（不落库） |
| POST | `/scripts/{id}/trial` | 单句试接（不落库；留存最近一次有解试接，供记入复用） |
| POST | `/scripts/{id}/heard` | 新记一条听记（命中留存试接且状态未变则沿用；无解则 409 退回） |
| PUT | `/scripts/{id}/heard/{seq}` | 改正听记（无解则退回） |
| PUT | `/scripts/{id}/heard/{seq}/pin` | 回听确认台本编号（不符 422 / 无解 409 退回） |
| DELETE | `/scripts/{id}/heard/{seq}/pin` | 撤销确认 |
| DELETE | `/scripts/{id}/heard/{seq}` | 删除一条听记（其余序号不变） |
| POST | `/scripts/demo/reset` | 重置演示台本 |

## 测试

```bash
pip install -r requirements.txt pytest httpx
python -m pytest tests/ -q
```

- `tests/test_solver.py`：求解器纯函数单测（重句、窗口边界、pin、无解）。
- `tests/test_api.py`：API 全流程（临时 SQLite），含回滚与临时听记不落库。
- `tests/test_trial.py`：单句试接与正式记入复用（未变跳过求解、
  pin/max_gap 变更后重算、退回不影响复用、重启缓存清空）。

## 目录结构

```
app/
  solver.py     核心求解器（纯函数，可达集合 DP）
  trial_cache.py 单句试接的进程内留存（每台本仅最近一次有解试接）
  db.py         SQLAlchemy 模型与会话
  schemas.py    Pydantic 请求/响应模型
  seed.py       演示台本（含重句）
  main.py       FastAPI 路由、试接复用与“操作→重算→无解回滚”事务
tests/          pytest 测试
Dockerfile, docker-compose.yml, requirements.txt
```
