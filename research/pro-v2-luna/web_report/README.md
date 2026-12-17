# Pro V2 中文实验报告

浏览器直接打开 [experiments.html](../experiments.html)。图表、逐题数据和早期专题已内嵌，无需服务器。原始记录和完整 CSV 的链接指向仓库相对路径。

在 research/pro-v2-luna 目录使用 Python 3.10 或更高版本、lxml 重新生成。

```bash
python -B web_report/build.py
```

- cases.json 固定 50 道题的顺序。dynamic/pairs.csv 包含四个历史固定档和两个动态组。vsr/replay.csv 用于核对离线路径与历史用量，不能重复计费。
- dynamic/steps.csv 的每行对应一次有用量回执的动态请求。脚本按题和策略核对各项 Token、费用和请求数，并核验 999 个请求 ID 互异。
- 早期 37 项实验与复核取自 research/routefm-150/experiments.html。只提取文本和数据单元格，保留各自口径和原记录入口。
- 这个页面对应实验 001 至 004 的固定快照。讲解、举例、异常记录和校验值对应这一批数据，切换实验批次时需一并复核。打印时会展开筛选范围内的专题和所有命中题目。

重建不需要密钥、服务器或重新请求模型。
