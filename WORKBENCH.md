# 招考咨询台 Python 工作台

在 `materials/inbox.json` 合成来件包之上构建的可反复办件工作台。只用标准库，
所有机器结论都带可回看的原文位置（资料编号 + 字符区间 + 原话摘录）。

## 运行方式

```bash
# 全部测试（隔离模式，避免不受信资料目录里的同名模块被导入）
python3 -I run_tests.py
# 普通发现方式同样可跑
python3 -m unittest discover -s tests

# 咨询台命令行
python3 -I desk.py materials/inbox.json desk                      # 下一步动作/队列/座位归属
python3 -I desk.py materials/inbox.json rules north 青棠岗位       # 有效规则集与溯源
python3 -I desk.py materials/inbox.json case case-r04             # 个案卷宗、判定、预约
python3 -I desk.py materials/inbox.json refresh --at 2026-08-29T12:00
python3 -I desk.py materials/inbox.json receipt r08 --refresh-at 2026-08-29T12:00
python3 -I desk.py materials/inbox.json save                      # 写入 work/state
python3 -I desk.py materials/inbox.json --resume events           # 从状态目录恢复

# 端到端示例
python3 -I examples/walkthrough.py materials/inbox.json
```

## 模块结构

| 模块 | 职责 |
| --- | --- |
| `workbench/textutil.py` | 中文日期解析、按字符区间的原文定位（保留换行） |
| `workbench/loader.py` | 原样读取来件包并建立 id/种类/范围索引 |
| `workbench/requirements.py` | 公告/附件/更正解析，条件树与有效规则集 |
| `workbench/materials.py` | 申请叙述与补件凭证抽取，陈述/预计/事实分离 |
| `workbench/evaluator.py` | 逐项资格判定、四档结论与答复分流 |
| `workbench/scheduling.py` | 座位能力、预约承诺生命周期、改约与队列优先级 |
| `workbench/workbench.py` | 门面、状态持久化与跨进程恢复 |

## 落实的业务口径

### 条款作用域

* 条件树区分 AND 与 OR；“或满足……”生成独立分支，只替代它所指的分支。
* “集中培训期间除外”“不含……”建成 `Exclusion`，作用域钉死在所在分支，
  不能越过分支否掉另一条资格路径（附件 r02 的排除项只挂基层分支）。
* 附件脚注“只折抵基层经历，志愿项目须按服务季单独证明”建成禁止折抵规则，
  基层经历材料不能满足志愿分支。
* 附件按其引用的公告归属，只对该受理范围生效；南案同名岗位不会继承北案附件。

### 更正

* 公布日期（r09：8月29日）与适用日期（8月27日起受理）分开保存。
* 更正只改点名事项（毕业界限、服务地核对）；“其他条件照旧”的原话位置随规则
  保留，未点名条件沿用原公告。被替换条件的原始出处通过 `provenance` 留存，
  当前条件出处指向更正件。
* 同范围两份有权文本口径互斥且无更正链接时，只把该主题标记为
  `disputed` 留人工，同案其他事实照常判定。

### 陈述与凭证

* 材料条目分四类：`claim`（陈述）、`expectation`（预计毕业/月底拿证）、
  `fact`（凭证事实）、`availability`（可到场时间）。预计日期不视为已具备。
* 陈述与凭证互斥时（如申请乙自称两个服务阶段、凭证确认仅一个服务季），两处
  出处都列入 `conflicts`。
* 答复四档：`pass_ok` / `missing_material` / `material_conflict` /
  `confirmed_fail`，暂缺与已证实不合格给出不同答复。

### 座位与预约

* 预约是承诺。复查时：原座位能查新疑点则保留；无疑点则释放；查不了则标记
  `needs_reschedule` 并保留原座位、缘由与回执，直到确认替换或退出才释放。
* 队列优先级：截止前可办结的同组个案先于只能逾期的个案；同等情况按首次进入
  待核验的先后（`received_order`）。
* 跨受理范围的同名申请人个案独立，北案补件不解除南案疑点；同组、同座位能力
  与容量允许时可共用一个座位（S3 容量 2、覆盖全部资质）。
* `receipt` 视图按已发回执给出当时原话、全部预约历史与改约流水；状态可保存
  并通过 `--resume` 跨进程恢复。

## 资料包内个案的机器结论摘要

* 申请甲（北案 r04）：毕业证 8月26日，在更正后 9月15日界限内，教育通过；
  基层经历因无常驻服务记载且培训两月按附件扣除而待核验，服务地需人工核对，
  S1（仅教育）改约至 S3。
* 申请乙（r05）：志愿分支被凭证证实不合格（下一服务季 10 月才开始，截止前
  无法补足），与本人陈述互斥；毕业凭证暂缺。
* 申请甲另报（南案 r13）：适用南案六月界限，与北案完全独立。
* 申请丙（r14）：仅有“月底拿证”等预计与自述，全部待补件；志愿疑点只能由
  逾期的 S3 承接，排在可截止前办结个案之后。
