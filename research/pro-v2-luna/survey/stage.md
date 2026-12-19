# Switchyard Stage 三档候选池

本组检验工具执行阶段能否帮助 GPT-6 Luna 决定何时提高或降低推理档位。实验基础设置沿用 [本轮计划](PLAN.md)，入口为 [stage.decide(messages)](stage.py)。只读取本次请求之前的消息，不请求裁判模型，不修改执行提示词。

## 本组配置

| 参数 | 取值与依据 |
|---|---|
| 版本 | [NVIDIA-NeMo/Switchyard 91549522](https://github.com/NVIDIA-NeMo/Switchyard/tree/91549522e52d991d1a3cf3bc89d41a10f8a89ff1) |
| 候选池 | Low、Medium、High 依次表示节约档、中间档和能力档。未设置 positions，使用上游三等分规则。 |
| 选择器 | [官方建议](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/docs/routing_algorithms/stage_router_routing.md) 的 efficient_first 和 0.5 置信阈值。两项在上游均须显式配置。 |
| 历史与保持 | 使用默认的最近 3 个工具结果。换档后保持 2 个请求，关闭永久保持。新一轮获得直接 High 信号也会重置保持时长。 |
| 可选组件 | 不开启二次分类、额外缓存门控、交接语和附加系统提示。mini 执行器此处无原生上下文压缩事件。 |

## 从工具到档位

1. 按 [OpenAI 消息解码](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/switchyard-translation/src/codecs/openai_chat/buffered.rs#L165-L173) 排除开头的 system、developer 说明。根据 [工具语义](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/tool_signals.rs#L535-L590) 识别读取、编写、编辑、计划和其余操作。成功的纯读取只占窗口位置，读出的报错代码不增加故障严重度。缺失路径的读取也按上游豁免。执行命令的普通非零退出映射为软错误 0.3，具体异常为 0.7，内存耗尽为 1。窗口内取最大值。
2. 按 [Stage 信号](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/stage.rs#L262-L285) 计算写入比例 W。分母仅包括窗口内识别到的读、写、编辑和计划操作。消息数达到 8 且没有写或编辑时，停滞项 S 为 1，区分继续探索和原地打转，两种计分相同。窗口内有写或编辑且无错误时，C 为 1。
3. [评分](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/stage.rs#L396-L416) 使用 $(1+\tanh(0.5\times(\mathrm{severity}/0.7+S-1.5W-1.2C)))/2$。它表示能力需求位置，不能解读成解题通过概率。
4. [三档分区](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/util/target_pool.rs#L36-L137) 以 1/3 和 2/3 为界，锚点为 0、0.5 和 1。阈值 0.5 对应两个闭区间 [1/6, 5/12] 和 [7/12, 5/6]。区间内调用 [相邻低档回退](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/stage.rs#L136-L162)，前者选 Low，后者选 Medium。首轮的中性分 0.5 正好落在中间锚点，直接选择 Medium。
5. 窗口内若出现严重故障或相同的实质错误特征重复，直接选择 High。上游先检查保持计数，Low 或 High 的保持期间跳过信号，中档保持遇到这两类强制条件仍升至 High。[上游集成测试](https://github.com/NVIDIA-NeMo/Switchyard/blob/91549522e52d991d1a3cf3bc89d41a10f8a89ff1/crates/libsy/src/algorithms/stage.rs#L1437-L1526) 与实现均支持中间档保持，本组以此为准。

## 与上游的差异

- 本组用 Python 标准库移植上游 Rust 的 Stage 评分、候选池和有限保持规则，针对 mini 的 bash 字符串命令及可见 JSON 结果适配。没有运行完整的 Switchyard 服务。Shell 命令识别只覆盖受支持的写法，无法保证所有嵌套脚本和别名与 Rust 一致。
- 按工具 ID 关联命令和结果，只对实际返回结果的调用计数。同批工具返回全部计入窗口，每批仅推进一次保持计数。只看可见输出及其头尾和退出状态，忽略原始未截断内容。非零退出按软错误处理，具体错误证据可将其提高。普通非零退出不会单独触发重复失败强制升档。
- 使用当前完整消息前缀重建本题的决策状态，避免不同题或策略共享保持计数。执行器的格式修复保持原档位，不重复消费工具反馈或保持次数。
- 决策只返回数值、标志、档位和原因。可以直接跨两级换档。confidence 衡量分区确定程度，回退决策中保留回退前的分区置信值。

## 本地验证

在此目录执行以下命令。

~~~powershell
python -B -m unittest -v test_stage
~~~

14 项独立测试覆盖分区边界、得分、上游保持序列、中档强制升级、多工具、格式重试、故障窗口、读写分类和会话隔离。第 15 项从 ../local/survey05/Switchyard.tar.gz 读取经 SHA-256 核验的源码样例，检查 66 条字符串命令的分类，缺少该可选归档时只跳过此项。测试不启动模型和 Docker。

<details>
<summary>Switchyard NOTICE and Apache-2.0 license</summary>

~~~text
Switchyard
Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.

This product is licensed under the Apache License, Version 2.0 (the "License").
You may obtain a copy of the License in the LICENSE file at the root of this
repository, or at:

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed
under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.

================================================================================
Third-party software
================================================================================

This repository contains no vendored third-party source code. All third-party
software is consumed as Python package dependencies declared in pyproject.toml
and resolved at install time. Each such package retains its own license, which
applies to the package contents and is distributed separately by the package
itself (typically as a LICENSE file inside the installed wheel).

A non-exhaustive list of the principal runtime dependencies and their licenses:

  - openai (Apache-2.0)
  - anthropic (MIT)
  - fastapi (MIT)
  - uvicorn (BSD-3-Clause)
  - sse-starlette (BSD-3-Clause)
  - httpx (BSD-3-Clause)
  - pydantic (MIT)

For the complete and authoritative dependency list, see pyproject.toml. The
license of each installed package can be inspected after install via:

    pip show <package-name>

or by reading the LICENSE file inside the corresponding installed distribution.

Copyright (c) 2024-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.


                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/

   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION

   1. Definitions.

      "License" shall mean the terms and conditions for use, reproduction,
      and distribution as defined by Sections 1 through 9 of this document.

      "Licensor" shall mean the copyright owner or entity authorized by
      the copyright owner that is granting the License.

      "Legal Entity" shall mean the union of the acting entity and all
      other entities that control, are controlled by, or are under common
      control with that entity. For the purposes of this definition,
      "control" means (i) the power, direct or indirect, to cause the
      direction or management of such entity, whether by contract or
      otherwise, or (ii) ownership of fifty percent (50%) or more of the
      outstanding shares, or (iii) beneficial ownership of such entity.

      "You" (or "Your") shall mean an individual or Legal Entity
      exercising permissions granted by this License.

      "Source" form shall mean the preferred form for making modifications,
      including but not limited to software source code, documentation
      source, and configuration files.

      "Object" form shall mean any form resulting from mechanical
      transformation or translation of a Source form, including but
      not limited to compiled object code, generated documentation,
      and conversions to other media types.

      "Work" shall mean the work of authorship, whether in Source or
      Object form, made available under the License, as indicated by a
      copyright notice that is included in or attached to the work
      (an example is provided in the Appendix below).

      "Derivative Works" shall mean any work, whether in Source or Object
      form, that is based on (or derived from) the Work and for which the
      editorial revisions, annotations, elaborations, or other modifications
      represent, as a whole, an original work of authorship. For the purposes
      of this License, Derivative Works shall not include works that remain
      separable from, or merely link (or bind by name) to the interfaces of,
      the Work and Derivative Works thereof.

      "Contribution" shall mean any work of authorship, including
      the original version of the Work and any modifications or additions
      to that Work or Derivative Works thereof, that is intentionally
      submitted to Licensor for inclusion in the Work by the copyright owner
      or by an individual or Legal Entity authorized to submit on behalf of
      the copyright owner. For the purposes of this definition, "submitted"
      means any form of electronic, verbal, or written communication sent
      to the Licensor or its representatives, including but not limited to
      communication on electronic mailing lists, source code control systems,
      and issue tracking systems that are managed by, or on behalf of, the
      Licensor for the purpose of discussing and improving the Work, but
      excluding communication that is conspicuously marked or otherwise
      designated in writing by the copyright owner as "Not a Contribution."

      "Contributor" shall mean Licensor and any individual or Legal Entity
      on behalf of whom a Contribution has been received by Licensor and
      subsequently incorporated within the Work.

   2. Grant of Copyright License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      copyright license to reproduce, prepare Derivative Works of,
      publicly display, publicly perform, sublicense, and distribute the
      Work and such Derivative Works in Source or Object form.

   3. Grant of Patent License. Subject to the terms and conditions of
      this License, each Contributor hereby grants to You a perpetual,
      worldwide, non-exclusive, no-charge, royalty-free, irrevocable
      (except as stated in this section) patent license to make, have made,
      use, offer to sell, sell, import, and otherwise transfer the Work,
      where such license applies only to those patent claims licensable
      by such Contributor that are necessarily infringed by their
      Contribution(s) alone or by combination of their Contribution(s)
      with the Work to which such Contribution(s) was submitted. If You
      institute patent litigation against any entity (including a
      cross-claim or counterclaim in a lawsuit) alleging that the Work
      or a Contribution incorporated within the Work constitutes direct
      or contributory patent infringement, then any patent licenses
      granted to You under this License for that Work shall terminate
      as of the date such litigation is filed.

   4. Redistribution. You may reproduce and distribute copies of the
      Work or Derivative Works thereof in any medium, with or without
      modifications, and in Source or Object form, provided that You
      meet the following conditions:

      (a) You must give any other recipients of the Work or
          Derivative Works a copy of this License; and

      (b) You must cause any modified files to carry prominent notices
          stating that You changed the files; and

      (c) You must retain, in the Source form of any Derivative Works
          that You distribute, all copyright, patent, trademark, and
          attribution notices from the Source form of the Work,
          excluding those notices that do not pertain to any part of
          the Derivative Works; and

      (d) If the Work includes a "NOTICE" text file as part of its
          distribution, then any Derivative Works that You distribute must
          include a readable copy of the attribution notices contained
          within such NOTICE file, excluding those notices that do not
          pertain to any part of the Derivative Works, in at least one
          of the following places: within a NOTICE text file distributed
          as part of the Derivative Works; within the Source form or
          documentation, if provided along with the Derivative Works; or,
          within a display generated by the Derivative Works, if and
          wherever such third-party notices normally appear. The contents
          of the NOTICE file are for informational purposes only and
          do not modify the License. You may add Your own attribution
          notices within Derivative Works that You distribute, alongside
          or as an addendum to the NOTICE text from the Work, provided
          that such additional attribution notices cannot be construed
          as modifying the License.

      You may add Your own copyright statement to Your modifications and
      may provide additional or different license terms and conditions
      for use, reproduction, or distribution of Your modifications, or
      for any such Derivative Works as a whole, provided Your use,
      reproduction, and distribution of the Work otherwise complies with
      the conditions stated in this License.

   5. Submission of Contributions. Unless You explicitly state otherwise,
      any Contribution intentionally submitted for inclusion in the Work
      by You to the Licensor shall be under the terms and conditions of
      this License, without any additional terms or conditions.
      Notwithstanding the above, nothing herein shall supersede or modify
      the terms of any separate license agreement you may have executed
      with Licensor regarding such Contributions.

   6. Trademarks. This License does not grant permission to use the trade
      names, trademarks, service marks, or product names of the Licensor,
      except as required for reasonable and customary use in describing the
      origin of the Work and reproducing the content of the NOTICE file.

   7. Disclaimer of Warranty. Unless required by applicable law or
      agreed to in writing, Licensor provides the Work (and each
      Contributor provides its Contributions) on an "AS IS" BASIS,
      WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
      implied, including, without limitation, any warranties or conditions
      of TITLE, NON-INFRINGEMENT, MERCHANTABILITY, or FITNESS FOR A
      PARTICULAR PURPOSE. You are solely responsible for determining the
      appropriateness of using or redistributing the Work and assume any
      risks associated with Your exercise of permissions under this License.

   8. Limitation of Liability. In no event and under no legal theory,
      whether in tort (including negligence), contract, or otherwise,
      unless required by applicable law (such as deliberate and grossly
      negligent acts) or agreed to in writing, shall any Contributor be
      liable to You for damages, including any direct, indirect, special,
      incidental, or consequential damages of any character arising as a
      result of this License or out of the use or inability to use the
      Work (including but not limited to damages for loss of goodwill,
      work stoppage, computer failure or malfunction, or any and all
      other commercial damages or losses), even if such Contributor
      has been advised of the possibility of such damages.

   9. Accepting Warranty or Additional Liability. While redistributing
      the Work or Derivative Works thereof, You may choose to offer,
      and charge a fee for, acceptance of support, warranty, indemnity,
      or other liability obligations and/or rights consistent with this
      License. However, in accepting such obligations, You may act only
      on Your own behalf and on Your sole responsibility, not on behalf
      of any other Contributor, and only if You agree to indemnify,
      defend, and hold each Contributor harmless for any liability
      incurred by, or claims asserted against, such Contributor by reason
      of your accepting any such warranty or additional liability.

   END OF TERMS AND CONDITIONS

   APPENDIX: How to apply the Apache License to your work.

      To apply the Apache License to your work, attach the following
      boilerplate notice, with the fields enclosed by brackets "[]"
      replaced with your own identifying information. (Don't include
      the brackets!)  The text should be enclosed in the appropriate
      comment syntax for the file format. We also recommend that a
      file or class name and description of purpose be included on the
      same "printed page" as the copyright notice for easier
      identification within third-party archives.

   Copyright (c) 2024-2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.

   Licensed under the Apache License, Version 2.0 (the "License");
   you may not use this file except in compliance with the License.
   You may obtain a copy of the License at

       http://www.apache.org/licenses/LICENSE-2.0

   Unless required by applicable law or agreed to in writing, software
   distributed under the License is distributed on an "AS IS" BASIS,
   WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
   See the License for the specific language governing permissions and
   limitations under the License.
~~~

</details>
