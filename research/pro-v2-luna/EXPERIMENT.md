# 实验 001 · GPT-6 Luna High 在 SWE-bench Pro V2 非 Hard 题上的表现

2026-12-14 启动。运行目录为各节点的 `/root/workspace/pro-v2-luna50-r1`。

## 1. 为什么做

此前的 50 题来自 SWE-bench Verified。为判断低单价模型独立完成 Pro V2 任务的能力和成本，先固定 Luna High，不混入强模型、切档、交接、遮蔽或学习更新。这个结果将作为以后同题多模型比较的基线。

## 2. 实验设计与结果状态

- 使用 scaleapi/SWE-bench_Pro-os 的 66f9276 版本。642 题剔除 hard51_ids.txt 的 51 题，按 SHA256("luna-high-v2-50/" + 实例 ID) 升序取前 50 题，不因镜像、超时或成绩换题。cases.json 和 pins.json 分别记录题号和 GHCR 清单摘要。
- 使用官方 mini_toolcall.yaml、mini-SWE-agent 2.4.6 DefaultAgent 和原网关 Responses 接口。固定 gpt-6-luna、high，单次最多输出 16,384 Token，模板费用上限 3 美元，无额外步数上限，50 分钟内预留 60 秒保存。非官方榜单复现，采用宿主机运行控制器和离线 Docker 执行命令，非 Modal。
- 仅题面和仓库对模型可见。保存 git add -A 后的 staged diff，在同一镜像的全新容器重放补丁并执行原始 tests/test.sh。使用重判结果。没有有效判分的基础设施错误单列。
- 标准估算价为每百万 Token 美元，普通输入 0.10、缓存读取 0.01、短写入 0.125、长写入 0.25、输出 0.50。推理属于输出，缓存读写属于输入，均不重复加总。

## 3. 实验表格

运行中，等待请求回执和官方重判结果。

## 4. 结论

尚未完成。题目不含 Hard，不能外推完整 V2、Hard 子集或其他模型的成绩。
