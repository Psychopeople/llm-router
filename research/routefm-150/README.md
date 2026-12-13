# RouteFM 单模型三档扩样记录

2026-12-14 已使用原网关完成 [100 题画像和 50 题对比](original/README.md)。下文保留新网关暂停时的试跑记录。所有新请求只指定 gpt-6-luna。新网关的 Chat Completions 接受 reasoning_effort。没有返回上游档位字段，因此只能通过配对行为验证，不能证明每次上游都执行了指定档位。

## 档位探测

下表数值为各档有明确 reasoning_tokens 的响应数 / 成功回执数，括号中为明确回报的推理 Token 合计。缺失不补零。

| 请求类型 | Low | Medium | High |
|---|---|---|---|
| 公开题面分析 | 0/5 | 2/5 (474) | 5/5 (2444) |
| 首次工具调用 | 0/5 | 0/5 | 0/5 |
| 模拟工具返回后的分析 | 0/5 | 0/5 | 5/5 (2041) |
| 短答案计算对照 | 2/4 (1360) | 5/5 (3654) | 5/5 (13577) |

工具首次调用 15/15 均返回 tool_calls。计算对照有一次 Low 连接失败，部分回复选择调用工具，只有 2 组完整且三档都显式报告推理 Token，分别为 471/516/2927 和 889/1192/1963。档位对推理量有可观察影响，不能保证每次单调。一次 High 回报总输出 4998，超过请求参数 4096。大实验监测 16384 上限。9 次复用连接短调用全部成功，但无法替代长轨迹验证。见 probe、tools、followup、control、keepalive 各 JSONL。

## 实际进度

四个节点初始验证 mini-SWE-agent 2.4.6、SWE-bench 5.0.2、P2 和 base_commit 成功。8 道画像题产生 190 个请求 ID，含重试共 344 次传输，174 份响应、43 次 HTTP 429、6 次 HTTP 502、120 次 URLError、1 次连接断开。详见 transport.json。参考估价仅覆盖收到 usage 的正式与中断尝试共 0.0961935 美元，不含独立探测，不代表账单。因新网关缺少完整缓存写明细，统一使用每百万输入 0.10、输出 0.50 美元，缓存不打折，推理不重复计费。

本地已核验 scikit-learn__scikit-learn-13135 三档均通过。其他题未获得完整三档判分，不能视为解题失败。低并发退避后仍出现 TLS 中断和 SSH 断线。更新节点与回收结果重试后，单独检查四个 llm-router 节点及 deepswe，均被关闭 SSH 连接。临时网关与镜像服务已停止。远端最新状态待复核。缓存的镜像范围不足，需继续按冻结题号补齐官方镜像。

## 恢复

1. 从本目录执行 python test_offline.py。优先用 python manage.py status 和 python manage.py export 收回远端已有结果。保留 local/usage.jsonl 和 local/records，按请求 ID 复核。旧队列未退出前不要重复提交。已存在的节点目录用 python manage.py update 更新，deploy.py 仅用于初次创建。
2. 检查各节点磁盘和镜像层。stage.py 可带题号预取校验层，无参数时只监听本机回环地址。已缓存的完整层可复用。启动前归档 local/stop-persistent 等停止标记。另一个终端运行 python relay.py，通过隐藏输入提供新密钥。等待各节点建立连接。使用独立会话验证工具多轮、限流和连接中断，确认稳定后再扩量。
3. python manage.py profile 1 可先恢复单节点。队列按已完成任务断点续跑，未完成轨迹从干净环境重启。其余节点同理。只在独立目录中运行。监测磁盘、日志和官方判分，不自动清理共享镜像。传输失败不纳入解题失败。
4. python manage.py export 后运行 python audit.py。只有 100 题三档通过计量与判分核对后，用上一轮同版本 RouteFM-BGE 运行 python evaluate.py freeze --issues 题面映射.json。将预测文件和摘要冻结。画像规模为 8、16、30、64、100。前四档分别使用 20 个对应的嵌套随机子集，100 题仅一组。测试集排除之前 9 题和 30 题，未用作支持样本。
5. python manage.py test 启动独立 50 题三档对照。再次 export 和 python audit.py --test，通过后运行 python evaluate.py results，按冻结选择回放同题同档轨迹，与固定档、历史均值和 KNN5 比较。不同抽样共享测试题，不能作为独立测试集计数。结束后创建 local/stop-persistent 和 local/end-images 标记停止两个本地服务。

本轮没有修改共享执行器、官方模板或评测代码。
