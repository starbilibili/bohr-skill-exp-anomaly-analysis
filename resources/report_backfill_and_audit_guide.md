# 报告与回填
reconcile_payload 中每项 claims 写 id、text 和 evidence 数组，证据用 anchor、quote。保留完整 ambiguities_retained 和非空 uncertainty。冻结数值由编译器读取，不必重写趋势与原因数组。附加字段放入 contract_values，或用 --projection 传入额外字段 JSON。
可用 {{summary.kept}}、{{summary.anomalies}}、{{result_trends.0.slope}}、{{anomalies.0.deviation}}，下标从零开始。先检查对应对象是否存在。每条判断同行写 [C01] 等定位，重复引用合并，最多显示十二处。--append-missing-claims 可补齐漏引。
八章顺序为盘点与歧义、清洗与分布、趋势、异常、原因反证、复核改方、图与复算、证据版本。
简报以保留行数和异常数起首，接首条结论、风险、报告位置。首条结论要短，避免逐点枚举。
门禁依次核对哈希和回滚、计划与证据、契约、数值重算与图、CSV 和复跑、报告引文、命令前缀、简报与不确定性。
门禁失败保留数据并降级，先修生成源再运行相关阶段。只损坏简报时还原编译版本后直接重审。最终以 gate_report.json 为准。
