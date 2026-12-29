# skill-loop

[English README](README.md)

面向 Agent Skills 与代理指令（`SKILL.md`、`AGENTS.md`、`SOUL.md`、自动化任务、分层记忆与代码仓库）的可移植编撰、审计、精简与演进内核。

仓库地址：[https://github.com/Loveacup/skill-loop](https://github.com/Loveacup/skill-loop) · [变更日志](CHANGELOG.md)

## 从 `skill-authoring` 演进

`skill-loop`（`v2.6.1`）保留完整 Git 历史，由 `Loveacup/skill-authoring`（`v6.3.2`）演进而来，收敛为更精炼、代码优先、可自检的双翼结构。旧版 `v6.3.2` 中偏文档化的冗余说明与资源已替换为紧凑的领域模块、零依赖 Python 3.9+ 校验与评测引擎，以及机器可读的因果失效图（[graph.json](graph.json)）。

## 双翼架构

完整入口规范见 [SKILL.md](SKILL.md)。

- **Mode A — 立（Build）**：耐久性过滤（区分短期 `model-crutch` 与长期 `compounding` 资产）、抗截断发现与同位约束（硬禁令不藏入窄标签子文档），以及基于归因隔离的经验演进（[references/authoring-and-collection.md](references/authoring-and-collection.md)、[references/experience-evolution.md](references/experience-evolution.md)）。
- **Mode B — 破（Prune & Harden）**：基于真实失败轨迹的复盘聚类（`engine/retro.py`）、代码优先的净减法重构、带强化反论文幻觉门禁的执行型 AutoResearch（`engine/runner.py`、`engine/autoresearch.py`），以及因果失效图覆盖校验（[graph.json](graph.json)、[engine/graph_loop.py](engine/graph_loop.py)）。

### `v2.6.1` 新增内容

- **R2 信任隔离与冻结协议**：候选输入与轨迹一律不可信；协议以 SHA-256 清单冻结，缺证拒绝，阻断误晋升、盲化泄露与隐私外带，回滚通过弃用候选（`KEEP_BASE`）完成；明确不宣称防御宿主失陷或采集者整体造假。
- **故障闭锁门禁**（[engine/autoresearch.py](engine/autoresearch.py)、[engine/runner.py](engine/runner.py)、[engine/harness.py](engine/harness.py)）：任臂脱落、超时或不依从时，ITT 与 per-protocol 必须双 `KEEP`（双拒不可退回中位数）；`negative_control_failed` 布尔自探针/试验贯通，失败或基线声明/协议要求却缺有效负对照分即 `DISCARD`；保留并拒绝 `spread=None`；`out_of_sandbox_reads` 透传判别力检查；区分回答篇幅与系统字节增长，`_bloat_gate` 仅在探针增益 + 成对 `promote=True` + `verbosity_bias=False` 且 `allow_bloat_with_probe_gain=True`（默认）时豁免，仍保留硬顶 `max_bytes`；成对裁判用 `pairwise_judge_fn(prompt,left,right)` 真 AB/BA，单答 `judge_fn` 标注 `order_repeat_consistency`。
- **评测盲化与轨迹加固**（[engine/transcript_audit.py](engine/transcript_audit.py)）：扫描全部可见文件与目录（含空的 `benchmark`、`evals`、`rubrics`），覆盖扩展英文及中文评测/评分/消融词；常规 `tests/`、`test_*.py` 及自身技能文档不误杀；shell `cat/head/tail/sed/less/nl` 读取计入 `opened_files`。
- **规则执行器审计加固**（[engine/retro.py](engine/retro.py)）：`False`/false/no/none/not_eliminated/architecture_not_eliminated/uneliminated/pending/partial 优先否决 `RETIRE_CANDIDATE`；仅明确架构根除才退役；CLI `--input` 与 `--rules` 按稳定 rule ID 去重并累加 `failure_history`。

### `v2.6.1` 新增内容

- **评测盲化词边界审计**（[engine/transcript_audit.py](engine/transcript_audit.py)、[engine/runner.py](engine/runner.py)）：`check_eval_blinding()` 以词边界扫描候选工作区路径、文件名与候选 prompt 中的 `eval/test/judge/experiment/rubric/score/compare/benchmark/candidate/arena`；`allowed_domain_terms` 仅精准豁免显式词或路径（含“修 test runner”类正例），并配正负反例测试。
- **负对照、成对顺序与冗长偏置门禁**（[engine/autoresearch.py](engine/autoresearch.py)、[engine/runner.py](engine/runner.py)）：`decide_ratchet()` 与消融套件遇到 `negative_control` 回归或显著膨胀（bytes/tokens 达基线 `>=1.25x`）即 `KEEP_BASE`/退化；成对强制 A/B 与 B/A 顺序并归一化均值优势，翻盘判 tie，缺序返回 `NO_ENTRY` 不可晋升；胜方在 `>=2` 个有效成对胜负中系统性显著更长（bytes/tokens 达 `>=1.25x` 的比例严格过半且中位数达标，缺失指标不计入分母）且无客观探针增益时显式标记 `verbosity_bias`；单次异常不触发。
- **原始轨迹打开归因与掉线闭锁**（[engine/transcript_audit.py](engine/transcript_audit.py)、[engine/autoresearch.py](engine/autoresearch.py)、[engine/harness.py](engine/harness.py)）：按原始轨迹区分真实工具打开的 `opened` 与仅在 prompt 中出现的 `in_prompt_only`；出现 dropout/non-adherence 时先按全量分配重复数计算 `itt_summary`（缺失结果保守记 `0`），再算 per-protocol，掉线可翻转晋升即 `NO_ENTRY` fail closed。
- **规则执行器审计与 v2.6 因果图**（[engine/retro.py](engine/retro.py)、[graph.json](graph.json)）：`audit_rule_enforcers()` 按故障历史核查 `architecture/type/lint_ci/test/prose_only`；`prose_only` 且 `count>=2` 判 `UPGRADE_REQUIRED`，根因已由架构消除判 `RETIRE_CANDIDATE`。Schema `2.6` 新增 4 个 `INV` 根因、4 个守卫与回归测试，达到 `18/18` 结构覆盖；`SKILL.md` 版本 `2.6.0` 且 `<7000 B`。

### `v2.5.0` 新增内容

- **入口、偏好与通道模块**（[modules/soul.md](modules/soul.md)、[modules/memory.md](modules/memory.md)、[modules/automation.md](modules/automation.md)、[modules/skill.md](modules/skill.md)）：原子 `0444` 编译入口锁覆写宿主自改提示；受众分型的成人决策与青少年陪伴隔离；三层上下文与通道薄壳，含历史可读性、附件上限、自动投递资格与多应用澄清；每周 `(trigger_context, calibrated_proportion, stop_boundary)` 偏好蒸馏，配零模型绝对化词 lint、安全反例与 `>=10%` L1 余量；分层跨席路由、闭箱消费自愈、故障闭锁 IPC 与 `Decimal` 增量状态锚；`--mounted` 与 `--all-catalog` 范围界定及同篇清退（Same-Doc Supersession Sweep）。
- **因果图 `2.5`**（[graph.json](graph.json)）：新增 4 个 `INV` 根因与 4 个守卫，达到 `14/14` 结构根因覆盖（仅守卫/测试边映射；不代表宿主锁、审批、TTL 或孤儿锁行为的运行时证明），并配 [engine/test_engine.py](engine/test_engine.py) 中的 v2.5 离线契约测试。
- **根 README 双语、其余英文**（[README.md](README.md)、[README.zh-CN.md](README.zh-CN.md)、[SKILL.md](SKILL.md)、[CHANGELOG.md](CHANGELOG.md)）：根目录 README 双语（英文正本与中文镜像）；其余公开文档均为便携英文，不含宿主路径或租户标识；`SKILL.md` 在 v2.5 发布时为 `2.5.0` 且 `<=6000 B`。

### `v2.4.0` 基础契约

- **引擎二轮加固**（[engine/transcript_audit.py](engine/transcript_audit.py)、[engine/autoresearch.py](engine/autoresearch.py)、[engine/harness.py](engine/harness.py)、[engine/retro.py](engine/retro.py)）：引号感知 shell token 状态机检出裸 `..`、`$HOME` 与嵌套 `bash -c`/`sh -c`，并豁免 `awk`/`sed`/`grep` 非路径正则参数；严格 `has_execution_probe is True` 与缺失 `spread` 的 `NO_ENTRY`；`DOC_SUFFIXES` 可由参数/配置扩展（如 `.id`）计入 `opened_counts`；新增 `--check-source-completeness` 与按 `(layer, root_cause/plugin)` 分桶去重。
- **可观测性、有界状态与反自证模块**（[modules/repo.md](modules/repo.md)、[modules/automation.md](modules/automation.md)、[modules/skill.md](modules/skill.md)）：禁终态覆写、单跳差值统一单位、TTL/孤儿锁回收、`--ensure` 窄重建与 IPC 闭锁、年度 cron 对固定窗口、人工审批活规则、正负夹具与三档拐杖剪枝。
- **因果图 `2.4`**（[graph.json](graph.json)）：新增 3 个 `INV` 根因与 3 个守卫，达到 `10/10` 图结构根因覆盖（仅守卫/测试边映射，不代表已执行或签批人工审批、TTL、孤锁等运行时行为检查）与全边类型。
- **变更日志**（[CHANGELOG.md](CHANGELOG.md)）：按版本记录变更。

### `v2.3.0` 基础契约

- **动态跟随、过期巡检与 L1→L2 双级周收件箱**（[modules/automation.md](modules/automation.md)）：保持启动覆盖项为空并与所属代理运行时静默对账；自动检出过期 `once` / `UNTIL=` / 固定日期窗口 cron 规则；非紧急升级改用 `handoff` 汇总入单一周度 L2 待批箱（消除孤儿 `--chat new --type question` 旁聊，支持幂等 `--ensure`）。
- **双态租户隔离包装、生命周期体检与单源寻址**（[modules/soul.md](modules/soul.md)）：共享多租户席位 `.tenant-bin/` 同时尊重 `--tenant` 与环境变量租户 ID（冲突即拒绝）；固化 N 点生命周期审计与 `plan-add`/`plan-pause` 干跑清单；跨聊寻址、禁同席套娃与 `<=1` 跳直呼白名单收敛于单一根正本。
- **记忆结构守卫、弹性棘轮与等待队列卫生**（[modules/memory.md](modules/memory.md)）：强制标准头、事实 `YYYY-MM-DD` 日期前缀、退役架构禁用扫描、扩展临时战报正则（豁免 `<=180` 字短指针）、收紧舰队字节棘轮上限，并检出超 48h 无活跃触发器的陈旧 `waiting` 与指向已关闭事项的失效 `waitsOn`。
- **全非二进制隐私扫描与等号参数匹配**（[modules/skill.md](modules/skill.md)、[scripts/check.py](scripts/check.py)）：便携隐私扫描改为检查全部非二进制文件（前 8 KB 不含 `b"\x00"`），不再局限于窄后缀白名单；路由静态检查同时覆盖 `--to bot:` 与 `--to=bot:`。
- **引擎五项压测加固**（[modules/repo.md](modules/repo.md)、[engine/transcript_audit.py](engine/transcript_audit.py)）：展开 `~`（未展开 `~user` 判越界）并审计 `bash`/`sh` 命令与重定向路径；`decide_ratchet()` 拒绝 `NaN`/`Inf` 并改为严格执行模式白名单；`validate_graph()` 改用迭代三色显式栈 DFS（实测 5,000 节点链与环无栈溢出）并为 `update_node_metrics()` 加 `<graph>.lock` 排他文件锁；`retro.load_traces()` 默认带行号告警跳过畸形 JSONL（`strict=True` 抛错）。
- **因果图与离线测试扩展**（[graph.json](graph.json)、[engine/test_engine.py](engine/test_engine.py)）：Schema 升至 `2.3`，7/7 根因在图结构上映射到守卫/测试节点。

## 快速验证（零依赖 Python 3.9+）

```sh
python3 scripts/check.py --portable --standalone
python3 -m unittest discover -s engine -p 'test_*.py'
python3 engine/graph_loop.py validate graph.json
python3 engine/graph_loop.py coverage graph.json
```

## 模块与参考文档

- **领域模块**：[soul](modules/soul.md) · [automation](modules/automation.md) · [memory](modules/memory.md) · [skill](modules/skill.md) · [repo](modules/repo.md)
- **方法论与规范**：[authoring-and-collection](references/authoring-and-collection.md) · [experience-evolution](references/experience-evolution.md) · [methodology-loop](references/methodology-loop.md) · [privacy-and-boundaries](references/privacy-and-boundaries.md) · [lifecycle-import-release](references/lifecycle-import-release.md) · [local-skillhub](references/local-skillhub.md)
- **校验与引擎**：[scripts/check.py](scripts/check.py) · [engine/graph_loop.py](engine/graph_loop.py) · [engine/test_engine.py](engine/test_engine.py)

## 安全与信任边界

- **默认零网络调用**：全部校验、因果图检查与离线单元测试均仅依赖 Python 3.9+ 标准库并在本地运行。
- **无安装器、无常驻守护进程**：本仓库仅为静态技能包与命令行工具集，不会安装钩子、改动宿主配置或启动后台服务。
- **显式授权门禁（`push_policy=never`）**：编撰、审计或审查均不自动授权 `git push`、部署、重指或下线退役。
- **可移植隐私边界**：对外分享前运行 `scripts/check.py --portable --standalone` 扫描全部非二进制文件中的宿主路径、邮箱与内网 IP；详见 [references/privacy-and-boundaries.md](references/privacy-and-boundaries.md)。
- **开源许可**：采用 MIT 许可证，详见 [LICENSE](LICENSE)。
