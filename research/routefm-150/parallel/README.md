# 并行实验的报告数据

[整合报告](../experiments.html) 由 [build_report.py](../build_report.py) 生成。原 Step06 和 RouteFM 的 15 项内容保留 `#e1` 到 `#e15` 的地址。页面顺序和显示编号由 [review.py](review.py) 统一安排。新增实验使用稳定的文字锚点。首页按研究问题导航，原始时间线保留在复核说明中。

- A 组分别衡量整题固定档差异和单步选择空间。
- B 组分别呈现规则路由、Open-Jev、System1Router 和 RouteFM，每条路线独立对照。
- C 组分别讨论缓存、工具往返、提示词与执行器、接口与网关。

直接打开 #jev-feedback 等旧链接会显示所属专题。#all 展开完整报告，打印始终包含所有专题。专题按稳定锚点聚合，新增实验证据时同步更新分组和测试。

## 日常重建

在 `agent-router/research/routefm-150` 目录运行。并行部分的数据随仓库保存在 [evidence.json](evidence.json)。生成的单文件可离线阅读，无须启动模型服务或访问其他工作区。

```shell
python -B build_report.py
python -B -m unittest parallel.test_review
```

## 核对来源

有完整本地归档和 NumPy 时，可以从同一目录执行 `python -B parallel/export.py`，只读比对快照。需要更新快照时再加 `--write`。导出器从与 agent-router 同级的四个目录读取数据。

| 原实验 | 报告使用的数据 | 口径 |
|---|---|---|
| jev-effort | run_1/final_info.json、states.json | 早期 4 道留出题及跨仓库补充样例 |
| router-five | summary.csv | 27 题单步干预按题等权，取 5 种主配置、2 种补充与固定中档 |
| jev-stage | replay/validation.json、live/tasks.csv、follow/trials、live/ledger | 旧执行器的单步回放、36 题冻结实跑、12 题逐题反馈各自比较 |
| system1-effort | reports 下的 decisions、inputs、bridge_wire_4474124、pilot9 与 expand18 | 官方 P2 回放与两轮独立实跑分开统计 |

Jev 逐题反馈的旧 summary.json 截止于 9 题。导出时先用原始 `online_trial.replay()` 在本机依次恢复 12 题的决策、费用、判分和更新顺序，再按完整路径计费，对照旧汇总的前 9 题。原计划其余 12 题不推算。多条策略共享的调用只在网关支付一次，不能把各组路径总费直接相加。

System1Router 首轮与复测共 26 道完整三组题，复测缺失的 Sphinx 10673 仅计入总账。原 V4 和 V4+ 只在各自一轮报告。与 RouteFM 的交集按题号计算，不拼接两个项目的轨迹。每个筛选面板使用自己的固定中档金额作为分母，表格展示时才取整。
