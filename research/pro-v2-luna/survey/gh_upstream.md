# gh-aw 原版控制器与历史反馈的单元测试

正式实验直接调用 [gh-aw-firewall 的选择器](https://github.com/github/gh-aw-firewall/blob/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy/adaptive-select.js) 和 [gh-aw 的历史处理](https://github.com/github/gh-aw/blob/48701bc5869d8454b76eed3728aada772bb06d5f/actions/setup/js/prepare_routing_history.cjs)。以下检查验证原始模块自身的行为。对 Luna 档位身份和候选排序的影响另见[六路串联回放](gh_controller.md)。

2026-12-20 使用与正式服务相同的 Linux x86-64 Node 22.16.0。两套测试最终均连续两次通过，按测试名称所在文件统计一次，没有失败、跳过或待办用例。

| 原版测试 | 文件数 | 通过 | 核对内容 |
| --- | ---: | ---: | --- |
| [gh-aw-firewall Jest 30.2.0](https://github.com/github/gh-aw-firewall/tree/3381f70dbeb470e488e07b02e2672bafbbef0dd0/containers/api-proxy) | 33 | 1,001 | 全部 `routing-*.test.js`、`server.routing.test.js`、`adaptive-select.test.js`。含 298 个选择器用例，83 个控制器用例，另有候选、分类、降级顺序、持久化及 API 层的本地回环检查。 |
| [gh-aw Vitest 5.1.0](https://github.com/github/gh-aw/tree/48701bc5869d8454b76eed3728aada772bb06d5f/actions/setup/js) | 3 | 295 | `prepare_routing_history` 176 项、`routing_history` 101 项、`routing_save_guard` 18 项。包括事件归并、探索资格和用于下次选择的历史摘要。 |

首次运行历史测试时，临时 HOME 也在 /tmp 下。上游禁止将自适应摘要存放在该目录和工作区，备用路径同样被拒绝。因此让 HOME 使用独立的私有临时目录，保留 TMPDIR 在 /tmp 下，实际走通上游拒绝与回退路径。没有改测试、断言或路径安全检查。

## 复核步骤

在 `research/pro-v2-luna` 目录运行。参见[源代码准备](gh_native.md)。首次获取锁文件列出的 npm 归档需要网络，仅控制机执行下载。已有缓存后可全程离线复核。

~~~sh
python -B -m survey.gh_upstream --fetch
python -B -m survey.gh_upstream
python -B -m unittest survey.test_gh_upstream
~~~

- [控制机](gh_upstream.py) 校验两个源码归档、原版锁文件和正式调用模块的摘要。解析 Linux x64 所需的锁定版本。AWF 有 321 个安装位置、302 份归档，gh-aw 使用 42 份 Vitest、Vite 及必要依赖。对照上游完整性值及本次整批 SHA-256。缓存位置为 `local/survey05n/awf-packages`。可用 `--only firewall` 或 `--only history` 单独执行。
- [执行端](gh_test_host.py) 要求 0 号执行器已退出，校验正式 Node 二进制。新建独立网络命名空间，仅启用环回。以无特权用户在一次性目录直接运行原版测试。清空凭据、代理及父进程环境，禁用包管理器生命周期脚本。测试报告在控制机保存为 `local/survey05n/source-{firewall,history}.log`。
- Vitest 保留上游配置、夹具和安全输出初始化。预编译工作队列 CLI 的位置指向 `/usr/bin/false`，防止启动与历史模块无关的 Go 构建或成功调用该 CLI。本轮未测工作队列、真实 GitHub Actions、云端写入、Git 推送、真实供应商连接和执行模型准确性。
- 两套测试均不产生解题轨迹和收费请求。Go 路由表属于[另一组上游检查](go_upstream.md)。
