# skill-loop

[English README](README.md)

面向 Agent Skills 与代理指令（`SKILL.md`、`AGENTS.md`、`SOUL.md`、自动化任务、分层记忆与代码仓库）的可移植编撰、审计、精简与演进内核。

仓库地址：[https://github.com/Loveacup/skill-loop](https://github.com/Loveacup/skill-loop)

## 从 `skill-authoring` 演进

`skill-loop`（`v2.2.0`）保留完整 Git 历史，由 `Loveacup/skill-authoring`（`v6.3.2`）演进而来，收敛为更精炼、代码优先、可自检的双翼结构。旧版 `v6.3.2` 中偏文档化的冗余说明与资源已替换为紧凑的领域模块、零依赖 Python 3.9+ 校验与评测引擎，以及机器可读的因果失效图（[graph.json](graph.json)）。

## 双翼架构

完整入口规范见 [SKILL.md](SKILL.md)。

- **Mode A — 立（Build）**：耐久性过滤（区分短期 `model-crutch` 与长期 `compounding` 资产）、抗截断发现与同位约束（硬禁令不藏入窄标签子文档），以及基于归因隔离的经验演进（[references/authoring-and-collection.md](references/authoring-and-collection.md)、[references/experience-evolution.md](references/experience-evolution.md)）。
- **Mode B — 破（Prune & Harden）**：基于真实失败轨迹的复盘聚类（`engine/retro.py`）、代码优先的净减法重构、带反论文幻觉门禁的执行型 AutoResearch（`engine/runner.py`、`engine/autoresearch.py`），以及因果失效图覆盖校验（[graph.json](graph.json)、[engine/graph_loop.py](engine/graph_loop.py)）。

### `v2.2.0` 新增契约

- **角色与多代理协作契约**（[modules/soul.md](modules/soul.md)）：宿主目录解析前导格式规范（`# 标题` + 空行 + 单句摘要 + 空行后再写注释或指令）、显式覆盖冲突的宿主默认协调者提示词、指令引用与挂载技能集合的确定性一致性校验，以及双向派发闭环（`question`/`handoff` 必须显式 `reply` 终态或阻塞并绑定原消息 ID，默认空直派白名单且直跳上限 `<=1`）。
- **自动化路径、状态与外发告警契约**（[modules/automation.md](modules/automation.md)）：机械校验自动化引用的本地脚本/预检路径存在且可执行、保持托管 `skills/` 目录纯净（禁放未注册临时脚本或可变 `state/`），并要求独立新会话（`new`-session）定时任务声明并验证显式外发告警、工单或通知出口。
- **记忆隔离与归档豁免契约**（[modules/memory.md](modules/memory.md)）：面向多租户的共享枢纽零常驻单一主体记忆服务绑定（仅按请求传递脱敏任务上下文），且 L2 孤儿检查显式豁免冷备快照目录与时间线 `journal/` 日志。
- **因果图与离线测试扩展**（[graph.json](graph.json)、[engine/test_engine.py](engine/test_engine.py)）：Schema 升级至 `2.2`，新增 `rc:cross_layer_contract_drift` 与 `rc:one_way_dispatch_and_host_parser_blindness` 两个跨领域根因及对应守卫，实现 5/5 根因防护与测试全覆盖。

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
- **显式授权门禁（`push_policy=never`）**：编撰、审计与审查均不自动授权 `git push`、部署、重指或下线退役。
- **可移植隐私边界**：对外分享前运行 `scripts/check.py --portable --standalone` 拦截宿主路径、邮箱与内网 IP；详见 [references/privacy-and-boundaries.md](references/privacy-and-boundaries.md)。
- **开源许可**：采用 MIT 许可证，详见 [LICENSE](LICENSE)。
