# 实验结果判读与异常复核 · 1.0

在包根运行 `python3 -B examples/run_minimal_demo.py`。离线运行可追加 `--stdlib-only`。
执行 `python3 -B scripts/self_check.py` 检查发布目录、格式探针和两种模式。Python 3.9+，标准库即可。MIT 许可。

## 操作
按 SKILL.md 的命令顺序运行。I 指只读输入，S 指安装包，W 指本次独立工作区，O 指发布目录。后三者不得嵌入输入。
1. exp_result_inventory 读取 case.json、task.md 和材料。inspect_exp_materials 分页，tool_runner 用相同参数做限时只读检查。
2. 写 analysis_plan.json 指定真实列、单位、比较对象和阈值。trend_and_anomaly_engine 核对计划、保留行账、计算转折和离群。
3. 用冻结结果和原文填写 causal_and_followup_plan.json。root_cause_and_followup_verifier 审核并画图，随后执行 --rollback-verify。
4. 将带证据的 claims 与 uncertainty 写入 reconcile_payload.json。exp_reconciler 再算，contract_compiler 以 draft.md 回填。
5. consistency_auditor 校验后再读取 result.json。返回 2 时先看工作区的 blocking_issues.json、gate_report.json，最多修复两次。
每个计划的可运行示例在 examples/minimal_case_replay.json，统计、归因和报告词表分列于 resources。config 中的 YAML 采用 JSON 子集。

## 环境和输入
默认模式用已安装的 SciPy 比对斜率，差值单列于 crosscheck.json。PDF 优先解析文本层，不完整时尝试 PyMuPDF、Poppler pdftotext、pypdf、pdfminer.six、pdfplumber。均为可选的本地工具，包内不下载安装或联网。标准库模式跳过这些工具。扫描件和复杂字体可能只留下缺页警告，禁止猜测不可辨读内容。
CSV、TSV、分隔文本、JSON 记录数组、简单 Markdown 表、XLSX 缓存值和 SQLite 表可作数值输入。日志、协议与脚本仅供引用。日期样式按工作簿纪元解释。复杂多层表头、公式无缓存、二进制旧表或缺少坐标时需人工核定。脚本不代为训练估计器或操作设备。

## 交付与隐私
result.json 遵守原契约。封闭对象未容纳的标识在 W/candidate.json；详细解释见 exp_analysis_report.md。两张审计 CSV 分别列点与原因，tool_trace.json 保留编译前命令，final_reply_brief.md 为简报。
charts 下两张 SVG 可直接打开。cleaned_tables 保留筛后行和行号。运行 `python3 -B repro_exp_analysis.py` 将在临时目录重算数值指纹。
复跑文件包含压缩的实验记录和参数，按原材料同级管理。对外分享前检查原文、文件名与样本标识。压缩不提供保密性。
本工具提供描述性筛查和复核建议。真实机理、参数变更、伦理与安全均由负责人独立确认。
