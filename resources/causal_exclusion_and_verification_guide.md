# 反证先行
每个 causal_hypotheses 条目用 id、hypothesis 和 target_anomaly_ids 列明机制与覆盖点。dimensions 写实际维度值，整批解释指定 scope 为 batch。
supporting_evidence 与 excluding_or_counter_evidence 都用数组。证据采用 {"anchor":"A001:p1:l2","quote":"逐字引句"} 或 {"point_id":"P00001"}。反证暂缺用 {"gap":"缺独立校准记录，无法排除漂移"}。引用 ID 只从本次盘点获取。表格可用 T01:r2:signal 形式引用具体行列，quote 填原单元格值。正常对照可以反驳全批解释，需要给出实际对照点号。
得分按不同支持条目计数，每项未解缺口扣一，同批异通道正常对照反驳全批解释时再扣二。同分按 ID 排列。分数仅用于排复核顺序，证据独立性须另核。
每个原因至少关联一项 verification_steps 和一项 followup_experiments，均以 cause_id 连接。无异常时保留基础复核和确认项，省略 cause_id。
复核模板包括 target_asset_id、含真实列名或日志锚点的 target_location、execution_instruction、含数字的 expected_pass_criteria、decision_if_pass、decision_if_fail。说明阈值来源，未规定时标注为建议值。
下一轮写 evidence_gap、controls_added、time_cost_impact 的 time 和 cost、parameter_safety_bounds 的参数区间，以及 human_confirmation_items 的 safety、ethics、equipment、expert。区间必须在源 JSON 的 parameter_ranges 内。缺界限时写字符串 hold_pending_confirmation，暂停变更。
复核修订采用 changes 数组，每项含 field、从零起的 index、完整 replacement 和 anchor、quote。只允许覆盖计划中的三类条目。原项进入 resolved_conflicts。修订后重新编译和签发。
