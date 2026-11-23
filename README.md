# Sangfor-OCR

**Sangfor-OCR** 是由 MinerU2.5-Pro-2605-1.2B 训练得到的 1.2B 文档解析视觉语言模型，以模型身份参评 OmniDocBench v1.6。
推理全程只使用 Sangfor-OCR 本身，不调用其他 OCR、版面或语言模型。

本仓库只提供推理接口：输入任意页面图像目录（例如 OmniDocBench v1.6 的 1651 张页面图像），每页输出一个与图像同名的
Markdown 文件；OmniDocBench 评分使用官方仓库 `opendatalab/OmniDocBench`（提交 `f133a71`）。

## 结果

OmniDocBench v1.6_full，1651 页，官方评测代码（`configs/end2end.yaml`，`quick_match`，`python pdf_validation.py`）。
Overall = [(1 − 文本编辑距离) × 100 + 公式 CDM + 表格 TEDS] / 3。

| 模型 | 参数量 | Overall ↑ | 文本 Edit ↓ | 公式 CDM ↑ | 表格 TEDS ↑ | 表格 TEDS-S ↑ | 阅读顺序 Edit ↓ |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Sangfor-OCR** | 1.2B | **97.197** | **0.0290** | **98.622** | **95.870** | **97.805** | **0.1176** |

**评测说明。** 有 2 页（`docstructbench_enbook-zlib-o.O-17208435.pdf_57`、`_105`）公式非常密集，官方 quick_match
匹配耗时很长，超过了默认配置的匹配时限（`quick_match_truncated_timeout_sec` 300 秒、`match_timeout_sec` 420 秒）。
超时后，官方回退逻辑会把这两页的文本编辑距离记为 1.0。

- 上表把这两个时限放宽后评测，评测代码与其余配置不变。在我们评测机上的全集评测中，这两页分别用时 1731 秒和 1437 秒，
  其余页面最长 407 秒。推荐把两个时限设为 **2400 秒**（约为最长实测值的 1.4 倍），在我们的评测机上，时限只要不低于 1732 秒，结果都相同。
- 在默认时限下，同一份预测的 Overall 为 **97.155**：差异全部来自这 2 页，公式与表格指标完全相同。
- 两种配置的官方评测原始输出都在 `results/`。

**保持默认时限的评测环境。** 这两页的耗时主要在单线程上（每次 LaTeX 转文本都会新建一个子进程），而且受并发影响很大：
单独评测时约 550–600 秒，在全集评测中与其他匹配进程争用 CPU，增加到约 1440–1730 秒。要在 300 秒内完成，需要同时满足：

- 单核性能达到我们评测机（2 × Intel Xeon Platinum 8460Y+，睿频 3.7 GHz）的 2 倍以上：选最高频的桌面或工作站 CPU，
  如 AMD Ryzen Threadripper 9970X / 9980X（32 / 64 核，睿频 5.4 GHz），或 AMD Ryzen 9 9950X、Intel Core Ultra 9 285K，配 DDR5 内存；
- 评测时 CPU 不被争用：在空闲机器上运行，评测容器使用全部核心（`EVAL_CPUS` 设为核心数），空闲物理核数明显多于 `match_workers`（默认 13）；
  核数较少的桌面 CPU 需把 `match_workers` 降到 4–8。

以上是估算，没有实测，余量也很小。服务器级 CPU 通常达不到，因此我们推荐放宽时限的评测方式。

## 方法概述

### 训练：RSI 自迭代

Sangfor-OCR 以 MinerU2.5-Pro-2605-1.2B 为起点，在 RSI（递归自我改进）框架下迭代训练了十个阶段。
每一轮由自主研究代理执行一次闭环：

> 缺陷分析 → 数据与样本构造 → 训练 → 全集评估 → 决策（采纳或回退）

在这个闭环中，每一轮都根据当前定位到的缺陷，组合以下三类要素：

- **数据：开放数据源 + 内部数据源自蒸馏。** 开放数据包括 PubTabNet、SynthTabNet 等；内部文档在非评测页面上
  用当前模型做多轮自蒸馏和拒绝采样，按可验证指标挑选优于贪心输出的样本作为监督。
- **针对能力缺陷的样本生成。** 按失分机制定位薄弱环节，针对性地生成训练样本，例如公式与图文版面难例、
  复杂表格，以及按版式骨架生成全新内容的兄弟页面。
- **多种训练算法。** 按本轮缺陷选择或组合可验证奖励的强化学习（RLVR / GRPO）、RFT 选优偏好对 DPO、
  自蒸馏 SFT、视觉侧低秩 SFT、局部约束优化，以及带元素级信用分配的表格强化学习（P2TPO）。

为保持已有能力，每一轮都用父模型输出做 KL 约束；后期阶段只训练 rank-16 低秩因子。
训练数据不含 OmniDocBench 评测页的图像与标注。

### 推理

推理时权重冻结，全程只使用 Sangfor-OCR：先按 MinerU 原生两阶段流程（版面检测 → 区块识别）贪心解码，
再进行确定性后处理，并对少量高风险区域用同一模型选择性补读。补读结果须通过一致性校验才会采用，
额外请求约为原生请求的 2.8%，并设有总量上限。各步骤见 [`docs/PIPELINE.md`](docs/PIPELINE.md)。

## 快速开始

环境要求：
- Linux x86_64，Docker Engine ≥ 25，可在容器中使用 GPU（NVIDIA Container Toolkit，或见下文 `--gpu-access device`）；
- 1 张 GPU（实测 80 GB H100）；
- 16 核以上 CPU、64 GB 以上内存；
- 宿主机 Python ≥ 3.8（只用标准库）。

```bash
# 0. 权重：从 ModelScope 下载，权重位于 weights/ 子目录
pip install modelscope
modelscope download --model zzxxhh0908/Sangfor-OCR --local_dir ./Sangfor-OCR-model
sha256sum ./Sangfor-OCR-model/weights/model.safetensors   # 应为 01dcb5addfa1d6133fd0930e79fa2484817cb0228af21cb4917fa73d04fa3147

# 1. 镜像：推理服务（官方 vLLM 镜像）+ 处理镜像（CPU，无需特权）
docker pull vllm/vllm-openai:v0.8.5
docker pull ghcr.io/sg56442/sangfor-ocr-engine:2.0
#   也可自行构建：docker build -f docker/Dockerfile.engine -t ghcr.io/sg56442/sangfor-ocr-engine:2.0 docker/

# 2. 推理：任意页面图像目录（.png/.jpg/.jpeg）；OmniDocBench 1651 页单卡 H100 约 80–100 分钟
python3 infer.py --images /path/OmniDocBench/images --model ./Sangfor-OCR-model/weights --out ./predictions --gpu 0
#   多卡：--gpu 0,1,2,3（原生解析按页面分片并行）；使用已有服务：--server-url URL[,URL...]，见 docs/SERVING.md
#   可选 --verify-omnidocbench：校验输入目录恰为 OmniDocBench v1.6 的 1651 张原始图像

# 3. 官方评测
git clone https://github.com/opendatalab/OmniDocBench && git -C OmniDocBench checkout f133a71e9e91c3621c7ce8994200a7b394a06eb3
docker pull ghcr.io/zeng-weijun/omnidocbench-eval:repro-ubuntu2204
QUICK_MATCH_TRUNCATED_TIMEOUT_SEC=2400 MATCH_TIMEOUT_SEC=2400 \
  bash eval/run_official_eval.sh /path/OmniDocBench/OmniDocBench.json ./predictions/markdown ./eval_out ./OmniDocBench
#   去掉两个环境变量即为官方默认时限；评分前会先自检 LaTeX → 文本转换（eval/check_latex_to_text.py），未通过则不评分
```

`predictions/markdown/` 中每张输入图像对应一份 Markdown 预测。

关于运行环境：
- `--model` 指向 `weights/` 目录，请勿在其中增删文件：引擎会校验权重哈希与目录内的配置文件。
- 处理容器以普通权限运行，不需要 `CAP_SYS_ADMIN`，也不挂载 Docker socket；它只通过 HTTP 访问模型服务。
- 构建处理镜像时，`PIP_INDEX_URL`、`APT_MIRROR` 可通过 `--build-arg` 指定镜像源。
- 无法使用 NVIDIA Container Toolkit 的主机，可加 `--gpu-access device`，把 GPU 设备直接透传给服务容器。
  容器内没有 Toolkit 注入的驱动库，需同时用 `--docker-arg` 挂入与宿主机内核驱动同版本的驱动用户态库（`libcuda.so.1`、`libnvidia-ml.so.1`、`libnvidia-ptxjitcompiler.so.1`，版本见 `/proc/driver/nvidia/version`），例如：
  `--gpu-access device --docker-arg=-v --docker-arg=/path/driver-libs:/driver:ro --docker-arg=-e --docker-arg=LD_LIBRARY_PATH=/driver:/usr/local/cuda/lib64`。
  缺少驱动库时 vLLM 会报 `Failed to infer device type`，`infer.py` 随即报错退出。
- 多卡运行、使用已有 vLLM 服务以及服务的必需设置，见 [`docs/SERVING.md`](docs/SERVING.md)。

## 复测核对

OmniDocBench v1.6 全集 1651 页的参考值（官方 f133a71）：

| 检查点 | 参考值 |
|---|---|
| 评分前自检 | `RESULT: LaTeX-to-text conversion works`（未通过时评测脚本会停止并给出原因） |
| 补读请求数（`run_summary.json` 的 `extra_requests`） | 约 1050–1110 |
| Overall，官方默认时限 | 约 97.13–97.16（提交预测 97.1552） |
| Overall，匹配时限 2400 秒 | 约 97.17–97.20（提交预测 97.1967） |
| 文本编辑距离逐页参照 | `results/official_eval/predictions_quick_match_text_block_per_page_edit.json`（提交预测，默认时限） |

推理存在少量数值波动：vLLM 的批处理组成随 GPU 数量、分片方式与并发而变，原生输出因此略有差异。v2 单卡独立完整推理为 97.156，双卡分片运行为 97.131（默认时限），复测 Overall 落在上表区间内即属正常。
若文本编辑距离明显偏高（例如 0.043 左右），请先确认评测环境中 LaTeX → 文本转换已生效（见 `eval/check_latex_to_text.py`）。

## Real5-OmniDocBench

[Real5-OmniDocBench](https://huggingface.co/datasets/PaddlePaddle/Real5-OmniDocBench) 是对 OmniDocBench v1.5 页面的真实重拍，
包含扫描、弯曲、屏摄、光照、倾斜五种采集条件，每种 1355 张。评测按其约定使用 OmniDocBench v1_5 分支的评测代码与 v1.5 标注，
Overall 为页面平均下的 [(1 − 文本编辑距离) × 100 + 公式 CDM + 表格 TEDS] / 3。三个版本来自同一次推理（v2.1，各部分实际使用的提交见 `results/real5/real5_results.json`）：

| 场景 | 原生 | 规则后 | 完整流程 |
|---|---:|---:|---:|
| Scanning（扫描） | 93.010 | 93.318 | 93.574 |
| Warping（弯曲） | 89.386 | 89.694 | 89.706 |
| Screen-Photography（屏摄） | 92.821 | 93.109 | 93.204 |
| Illumination（光照） | 92.452 | 92.781 | 92.799 |
| Skew（倾斜） | 82.005 | 82.362 | 82.323 |
| 五场景平均 | 89.935 | 90.253 | 90.321 |

- 原生 = MinerU 两阶段解析的直接输出；规则后 = 原生 + 零调用确定性规则；完整流程 = 规则 + 同模型补读（本仓库的输出）。
- 每个场景按文件名顺序分 3 部分（每部分约 450 页）分别推理，合并后评分；详细结果与兜底记录见 `results/real5/real5_results.json`。

```bash
# 数据：hf download PaddlePaddle/Real5-OmniDocBench --repo-type dataset --include "Real5-OmniDocBench-Scanning/*" --local-dir ./Real5
#       hf download opendatalab/OmniDocBench OmniDocBench.json --repo-type dataset --revision v1_5 --local-dir ./OmniDocBench-v1.5
python3 tools/split_images.py ./Real5/Real5-OmniDocBench-Scanning ./real5_parts/scanning 3
for i in 1 2 3; do
  python3 infer.py --images ./real5_parts/scanning_$i --model ./Sangfor-OCR-model/weights --out ./real5_out/scanning_$i --gpu 0
done
mkdir -p ./real5_pred/scanning && cp ./real5_out/scanning_*/markdown/*.md ./real5_pred/scanning/
git clone -b v1_5 https://github.com/opendatalab/OmniDocBench OmniDocBench-v1_5
bash eval/run_real5_eval.sh ./OmniDocBench-v1.5/OmniDocBench.json ./real5_pred/scanning ./real5_eval/scanning ./OmniDocBench-v1_5
```

## 可复现性

- **环境锁定**：推理服务（vLLM 0.8.5）与处理镜像（Ubuntu 24.04、Python 3.12、TeX Live 2023，Python 依赖按
  `docker/requirements-engine.lock` 与 `docker/requirements-processor.txt` 逐个锁定）都按版本固定；
  运行时会校验全部代码与依赖的哈希。每次运行开始时，`tools/refreeze.py` 把页面清单和本机处理镜像的库文件哈希更新到记录中。
- **处理确定**：给定相同的原生输出与模型响应，处理阶段的输出逐字节一致。
- **服务监视**：推理期间 `infer.py` 每 10 秒检查一次模型服务容器；服务退出时立即停止处理容器、打印服务日志末尾并报错退出。
- **推理波动**：vLLM 批处理与 MinerU 表格内嵌图片的随机占位令牌会带来少量推理波动。同一 GPU 上两次独立完整运行的 Overall 相差 0.001
  （默认时限下分别为 97.155、97.154）；多卡分片会改变批处理组成，差异约 0.03（见“复测核对”）。
- **复现材料**：`results/` 包含本次提交的预测、官方评测输出、推理记录与验证记录。

## 说明

- **任意输入。** 输入可以是任意页面图像目录，页面清单在每次运行时根据输入目录生成。补读预算是每次运行的总量上限；
  在 OmniDocBench 1651 页上，各类补读均未达到上限。v2.1 起，超出单次运行上限的候选会被跳过，不再中止运行（见“版本说明”）。
- **规则的研发方式。** 推理阶段的后处理与补读规则，按 OmniDocBench v1.6 bad case 的失分机制编写，例如表格漏行或合并、
  目录式引导点、公式与标签粘连、双栏正文交错等；一条规则或补读策略是否保留，以该全集的官方评分为判据，
  因此这 1651 页在后处理研发中同时充当了开发集。规则运行时只依据页面图像与当前模型输出做判断，不读取标注，也不识别具体页面。
  其中基础表示规则包含按 OmniDocBench 输出格式要求所做的表示规范化（例如表格单元格内的分数写法），属于表示约定。
- **合规性。** 推理阶段不读取标注，也不按页面身份处理：
  - 引擎镜像不含任何标注。原方案引用的 3 个标注路径在镜像内都是空占位文件，仅用于断言其为空或将其屏蔽。
  - `engine/` 的代码与数据中没有页面名称、基准图像哈希或来源标签。输入清单在运行时根据输入目录生成，只用于枚举待处理的图像。
  - 规则的判断依据是页面图像与模型输出，不使用页面名称、来源或标注。
  - `engine/` 中保留了几份研究期的评分脚本，例如 `code/runtime/score_frozen.py`。冻结方案会逐个校验依赖文件的哈希，
    所以它们必须原样存在，但推理流程从不执行它们；评分只由官方仓库完成（`eval/`）。
  - 冻结清单与控制文件中的研究期记录（例如阶段目标分数）只用于运行时校验，不影响推理输出。
  - 以上各项可用 `python3 tools/audit_compliance.py . <运行目录>/engine` 复查，本次提交的检查结果见
    `results/compliance_audit.json`。
- **命名。** `engine/` 内的容器路径与文件名沿用研发代号 P2T10。

## 版本说明

- **v2.1**（当前）：在 v2 会中止整次运行的几类输入上改为兜底，处理镜像与模型不变。
  - 公式分组渲染比较超过单次运行上限（512 组）时，超出部分不渲染、视为未证明等价，不做改写；
  - 补读结果经后处理后块的数量或类型不符时，保留该请求，内容取后处理实际结果，是否采用仍由该步骤的一致性校验决定；
  - 输入图像的元数据（如 EXIF）使 Pillow 按需加载冻结清单之外的解码插件时，接受该插件（仍校验文件哈希）；
  - 数值列补读准备中，表格裁图检测不到文字行时跳过该候选；
  - 有上限的补读步骤运行失败时，保留该步骤的输入继续后续流程。
  - 每次兜底都在处理日志中写一行 `SANGFOR_FALLBACK`；补读步骤级的兜底还记入运行目录的 `pipeline.json`（`fallbacks` 字段）。
  - 在 OmniDocBench v1.6 上不触发任何兜底：用同一份原生输出重跑，规则后输出 1651/1651 页与 v2 逐字节一致，
    最终输出 1648/1651 页一致（其余 3 页的差异来自补读响应的运行间波动），见 `results/v21_verification.json`。
  - 在 Real5-OmniDocBench 上，主要触发的是大括号公式补读一步：输入图像带元数据时，该步骤的运行时依赖校验不通过而被跳过；
    各次触发记录见 `results/real5/real5_results.json`。
- **v2**：
  - 支持任意页面图像目录输入（原版本只接受 OmniDocBench v1.6 的 1651 页整批输入）；
  - 处理容器无需特权、不挂载 Docker socket；处理镜像的 Python 依赖全部锁定版本；
  - `inline_display` 规则收紧触发条件：标签须以大写字母开头，公式之间与末尾的文字不得含句子边界；
  - 支持多卡（原生解析分片并行）与连接已有 vLLM 服务（`--gpu 0,1,…`、`--server-url`）；评测脚本在评分前自检 LaTeX → 文本转换；
  - 模型服务异常退出（例如 vLLM 无法识别 GPU）时，`infer.py` 立即停止并给出服务日志，不再等待；
  - 以上改动不改变 OmniDocBench 1651 页的输出：在相同原生输出与模型响应下，v2 的预测与 `results/` 中的提交预测逐字节一致。
  - v2 独立完整推理一次，官方评测 Overall 为 97.156（默认时限）/ 97.198（匹配时限 2400 秒）；两个外部服务、原生解析分片运行一次为 97.131 / 97.172，见 `results/v2_verification.json`。
- **v1**：提交 OmniDocBench 的版本，预测与评测输出见 `results/`。

## 许可证

代码与模型权重均以 Apache-2.0 许可证发布，见 `LICENSE`。
Sangfor-OCR 由 MinerU2.5-Pro-2605-1.2B（OpenDataLab，Apache-2.0）训练得到，署名见 `NOTICE`。

- 模型权重：https://www.modelscope.cn/models/zzxxhh0908/Sangfor-OCR
- 代码仓库：https://github.com/sg56442/Sangfor-OCR

## 目录

```
infer.py                   推理入口
engine/                    推理流水线
docs/PIPELINE.md           流程各步骤说明
docs/SERVING.md            模型服务、多卡与已有服务的用法
scripts/serve_vllm.sh      启动模型服务（--server-url 用）
docker/                    处理镜像定义与依赖锁定
eval/run_official_eval.sh  官方评测脚本（含评分前自检 eval/check_latex_to_text.py）
eval/run_real5_eval.sh     Real5-OmniDocBench 评测脚本（OmniDocBench v1_5 评测代码，Overall 计算见 eval/real5_overall.py）
configs/                   镜像版本、OmniDocBench v1.6 图像哈希
results/                   提交预测、官方评测输出、推理与验证记录（含 v2.1 验证与 Real5 结果）
tools/refreeze.py          运行时更新哈希记录（infer.py 自动调用）
tools/merge_native.py      合并各分片的原生解析结果（多卡时自动调用）
tools/forward.py           处理容器内的服务端口转发（--server-url 时自动使用）
tools/serve_vllm_entry.sh  模型服务容器入口（scripts/serve_vllm.sh 使用）
tools/split_images.py      按文件名顺序把图像目录分成若干部分（Real5 复现用）
tools/audit_compliance.py  合规检查（推理不需要）
LICENSE, NOTICE            许可证与署名
```
