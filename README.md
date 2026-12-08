# 借贷池存款份额 · 区间奖励核算台（Flask 离线网页）

借贷池的存款份额可以在地址之间转手；代币奖励按**每个奖励期内各块结束时的实际持有人份额之和**加权分配。
本项目用 Flask + SQLite 实现一个完全离线的网页控制台，并提供 Docker Compose 一键启动与合成样例。

## 1. 业务规则（已全部落地并有测试锁定）

- 份额、奖励**一律使用整数最小单位**，全链路无浮点。
- 恰好设置**两个相邻奖励期**：`P1 = [s1, e1)`、`P2 = [e1, e2)`，各有奖励总额 `R1 / R2`。
  区间**含起块、不含止块**；界面与 API 均可修改这五个参数。
- 份额从零开始；**手动向前推进块高**（可 +1 / +10 / 直接跳到目标块），再录入合成
  **存入 / 取回 / 转让**，操作记在录入时的当前块高。块高只能前进。
- **份额不足整笔退回**：先校验后变更，余额、流水都不留痕迹（HTTP 400）。
- 地址 `A` 在期 `[s, e)` 的权重：

  ```
  W_A = Σ_{b=s}^{e-1} 余额_A(第 b 块结束时)
  ```

  余额只在事件块上变化，程序对每个地址做**事件区间求交**，复杂度 O(事件数)，
  **不逐块展开**；块高到 `10^12` 的用例有专门测试（见 `tests/test_ledger.py`）。
- 分奖采用**最大余数法**：

  ```
  q_A = floor(R · W_A / W)， r_A = R·W_A − q_A·W
  ```

  先发 `q_A`；剩余 `k = R − Σ q_A` 个最小单位，按 `r_A` 从大到小逐个 +1；
  **余数平手按地址字典序升序**，靠前的地址先补。分配总额严格等于 `R`。
- **总权重 W = 0 时本期不发**（封账仍可完成，应领额全 0，无领取记录）。
- 当前块高 `head >= 止块` 后即可**封账**；封账是一次性快照：计算权重与分配、
  公布各地址应领额并开放领取。**封账 P1 之后，P2 核算期间仍可正常存取与转让**
  （新事件块高 ≥ `e1`，不会回写 P1 的半开区间）。
- **每个地址、每个奖励期只能领取一次**；重复领取返回 409。P1 与 P2 的领取互相独立。
- 数据保存在服务端 SQLite（JSON 文档 + 事务提交），容器内路径 `/data/ledger.db`，
  由命名卷 `ledger-data` 持久化。

## 2. 目录结构

```
.
├── app/
│   ├── ledger.py          # 纯领域逻辑：状态、操作、区间权重、最大余数分奖、封账、领取、合成样例
│   ├── store.py           # SQLite KV 持久化
│   ├── web.py             # Flask 应用工厂与 JSON API
│   ├── cli.py             # python -m app.cli ensure-sample|seed
│   ├── templates/index.html
│   └── static/app.js, style.css   # 原生 JS 单页，零外部 CDN，离线可用
├── tests/
│   ├── test_ledger.py     # 27 个领域规则测试
│   └── test_api.py        # 9 个 HTTP/持久化端到端测试
├── scripts/live_check.py  # 对运行中的服务做 35 项在线核验（跨期转让/重复领取等）
├── deploy/docker-entrypoint.sh
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── run.py                 # 本地/容器启动入口（默认 0.0.0.0:8000）
└── seed_sample.py         # 命令行写入合成样例
```

## 3. 用 Docker Compose 启动（推荐）

```bash
docker compose up --build -d
# 查看启动日志（首次会自动写入合成样例）
docker compose logs -f ledger-web
# 打开网页
open http://localhost:8000          # Linux 下直接浏览器访问 http://localhost:8000
# 停止 / 清理数据
docker compose down                 # 保留命名卷数据
docker compose down -v              # 连同数据卷一起删除
```

容器启动时 `deploy/docker-entrypoint.sh` 会执行
`python -m app.cli ensure-sample`：**数据库为空就自动载入合成样例，已有数据则保留**。
Compose 配置了 `/healthz` 健康检查。容器内服务监听 `8000`，宿主同时映射
`8000:8000`（主入口 http://localhost:8000）与 `5000:8000`（兼容按 Flask 默认端口
探测的环境，访问 http://localhost:5000 等价）。

> 本仓库的开发沙箱内没有 Docker 守护进程/CLI，因此 Compose 未能在本机实际 `up`；
> 已做 YAML 解析与结构校验，应用本身用本机 Flask 完整实测（见第 6 节）。
> 在装有 Docker 的环境中按上面命令即可启动。

## 4. 本地直接运行（不用 Docker）

```bash
python3 -m pip install -r requirements.txt        # 已在用户环境装好 Flask 3.1.3 亦可
python3 seed_sample.py --reset                    # 可选：写入合成样例到 data/ledger.db
python3 run.py                                    # http://127.0.0.1:8000
```

也可以不执行种子脚本：`run.py` 首次启动且库为空时会自动载入合成样例
（设置 `AUTO_SEED=0` 则改为空白账本）。

页面上的主要操作：

1. 顶部「当前块高」：`前进 1 块` / `前进 10 块` / 输入目标块高「推进到该块」。
2. 「两个相邻奖励期与奖励总额」卡片可改参数并「应用设置并清空账目」；
   另有「载入合成样例」「重置空白账本」。
3. 两张奖励期卡片实时显示各地址**权重、占比、试算应领**；到止块后出现
   「封账 Px 并公布应领额」；封账后表格变为正式应领额与「领取」按钮。
4. 「录入合成操作」页签切换存入/取回/转让；右侧是当前份额；下方是事件流水与领取凭证。

## 5. 合成样例（启动即备好）

两期配置：`P1=[100,200)`，`R1=1,000,000`；`P2=[200,300)`，`R2=2,000,000`。
份额从零，按真实「推进块高 + 录入」路径构造 13 笔事件：

| 块高 | 操作 | 说明 |
|---:|---|---|
| 50 | alice +1000 存入 | 期前持仓，跨期结转 |
| 80 | bob +3000 存入 | 期前持仓 |
| 100 | carol +2000 存入 | P1 起块当天，计入 P1 |
| 120 | alice → bob 300 转让 | 期内转手 |
| 150 | dave +500 存入；carol −500 取回 | 同一块两笔，按块末余额计 |
| 199 | bob −400 取回 | P1 最后一个块 |
| **200** | **alice → carol 200 转让** | **边界块 = P1 止块 = P2 起块：P1 排除、P2 计入（跨期转让）** |
| 210 | dave +1500 存入 | P2 期内 |
| 240 | bob → dave 600 转让 | P2 期内转手 |
| 260 | carol −800 取回 | P2 期内 |
| 299 | alice +100 存入 | P2 倒数第二块 |
| 300 | erin +777 存入 | 止块当天，P2 权重为 0（演示边界排除） |

块高最终推进到 300，两期都满足封账条件。程序算出的权重（与独立手算一致）：

| 地址 | P1 权重 [100,200) | P1 实际分配（R=1,000,000） | P2 权重 [200,300) | P2 实际分配（R=2,000,000） |
|---|---:|---:|---:|---:|
| alice | 76,000 | **126,751** | 50,100 | **151,108** |
| bob | 323,600 | **539,693** | 254,000 | **766,099** |
| carol | 175,000 | **291,861** | 138,000 | **416,227** |
| dave | 25,000 | **41,695**（余数最大 +1） | 221,000 | **666,566** |
| erin | 0 | 0 | 0 | 0 |
| 合计 | **599,600** | **1,000,000** | **663,100** | **2,000,000** |

余数补齐实况：P1 舍尾合计 999,999，仅剩 1 个单位，dave 余数 277,600 最大获得补齐；
P2 舍尾合计 1,999,998，剩 2 个单位，余数前二 carol(539,400)、bob(416,200) 各补 1。
平手按地址排序的分支由单元测试 `test_largest_remainder_and_address_tiebreak` 锁定
（三人余数相同，`a` 先补）。

## 6. 实测结果（本环境真实执行）

### 6.1 自动化测试

```bash
python3 -m pytest tests/ -q
# 36 passed in 0.66s
```

覆盖：相邻期间校验、整数严格解析、存取转余额、不足额整笔退回（状态 deepcopy 比对）、
块高只进不退、半开区间边界、同块多笔、跨期转让、`10^12` 大块高区间计算、
最大余数/平手排序/零权重/零奖励/200 组随机分配守恒、封账门槛与一次性、
领取一次与 409、封 P1 后 P2 可操作、SQLite 跨实例持久化、HTTP 状态码与错误体。

### 6.2 运行中的网页端到端核验

启动 `python3 run.py`（127.0.0.1:8000）后执行：

```bash
python3 scripts/live_check.py http://127.0.0.1:8000
# == 核验汇总：35 通过 / 0 失败 ==   （退出码 0）
```

其中专门试办了题目要求的两个场景：

- **跨期转让**：新建 `P1=[10,20)`/`P2=[20,30)`，块 5 alice 存 100、块 15 bob 存 300，
  推进到边界块 20 由 alice 转 carol 60。封 P1 得权重
  `{alice:1000, bob:1500, carol:0}`、分配 `{alice:40, bob:60, carol:0}`
  （块 20 被 P1 排除）；块 25 carol 取回 10（P1 已封、P2 仍在核算）；
  封 P2 得权重 `{alice:400, bob:3000, carol:550}`、分配
  `{alice:20, bob:152, carol:28}`，总额 200。
- **重复领取**：alice 领 P1 40 成功后再次领取 → `HTTP 409`
  「…已经于块高 20 领取过，每地址每期只付一次」；P2 领取与 P1 独立，
  alice 在 P2 领 20 后重复领取同样 409；重复封账 P1 也是 409。
- **不足额退回**：alice 余额 40 时申请转让 999 → `HTTP 400`
  「份额不足，整笔转让已退回…」，随后 `/api/state` 与请求前完全一致。
- 样例两期封账、8 笔正额领取、样例重复领取 409 全部通过；
  首页、`app.js`、`style.css` 均 `HTTP 200`。

服务日志中的状态码序列与上述一致（400/409 均为预期的业务拒绝）。

## 7. HTTP API 速览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 单页控制台 |
| GET | `/healthz` | 健康检查 |
| GET | `/api/state` | 全量状态 + 视图模型（实时权重/试算/领取状态） |
| POST | `/api/setup` | `{p1_start,p1_end,p1_reward,p2_end,p2_reward}` 重建账本 |
| POST | `/api/sample` | 载入合成样例（重置） |
| POST | `/api/reset` | 重置空白账本 |
| POST | `/api/advance` | `{to}` 跳到块高 或 `{step:1}` 前进 |
| POST | `/api/ops/deposit` | `{address, amount}` |
| POST | `/api/ops/withdraw` | `{address, amount}`（不足 400 整笔退回） |
| POST | `/api/ops/transfer` | `{from, to, amount}` |
| POST | `/api/periods/<p1\|p2>/seal` | 封账（未到止块/重复封账 409） |
| POST | `/api/periods/<id>/claim` | `{address}` 领取（重复 409、零额 400、未封 409） |

金额与块高接受 JSON 整数或十进制数字字符串；错误响应统一为
`{"ok": false, "error": {"type": "...", "message": "..."}}`。

curl 示例：

```bash
curl -s -X POST localhost:8000/api/advance -H 'Content-Type: application/json' -d '{"to":200}'
curl -s -X POST localhost:8000/api/ops/transfer -H 'Content-Type: application/json' \
  -d '{"from":"alice","to":"carol","amount":"200"}'
curl -s -X POST localhost:8000/api/periods/p1/seal -H 'Content-Type: application/json' -d '{}'
curl -s -X POST localhost:8000/api/periods/p1/claim -H 'Content-Type: application/json' \
  -d '{"address":"alice"}'
```

## 8. 设计取舍与余项

- **为什么不逐块展开**：权重是「余额折点区间 × 区间长度」的求和，事件数很少而块高可达
  `10^12`，逐块循环既慢又会在超大块高下不可行；区间法只做整数乘加。
- **封账不冻结流水表**：封账只快照该期分配；由于块高单调前进、新事件块高 ≥ 当前 head ≥
  已封期止块，已封期的半开区间权重不会再被新事件改变，因此「封账 P1 后 P2 仍可操作」
  与「P1 结果稳定」同时成立。
- **持久化**：单文档 JSON + SQLite 事务，配合进程内锁，满足单机演示；没有引入 Redis/
  外部数据库，保持离线与 Compose 单服务简单。
- **余项 / 可继续增强**：
  1. 本沙箱无 Docker 守护进程，`docker compose up --build` 未在本机实际执行；
     镜像与 Compose 已按标准编写并通过 YAML/语法校验，应用已用本机 Flask + 36 个测试 +
     35 项在线核验验证。在有 Docker 的环境首次构建需要拉取 `python:3.12-slim` 并
     `pip install Flask`（需网络或构建缓存）。
  2. 当前用 Flask 内置服务器（`app.run`），适合离线演示/评测；生产可把 CMD 换成
     `gunicorn -w 2 -b 0.0.0.0:8000 run:app`（需把 gunicorn 加入 requirements）。
  3. 没有接入真实链上代币与签名钱包；「领取」是服务端记账的领取凭证，满足题目
     「核算并开放领取、每期每地址一次」的离线要求。
  4. 未做登录鉴权与多用户并发；所有地址在同一演示账本内操作。
  5. 前端为原生 JS 渲染，已通过 `node --check` 语法检查与真实 HTTP 走查；
     未在无头浏览器中做像素级回归。
