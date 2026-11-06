# 模型服务与多卡推理

`infer.py` 需要一个 Sangfor-OCR 模型服务（vLLM 0.8.5，OpenAI 兼容接口）。有三种用法：

| 用法 | 命令 | 说明 |
|---|---|---|
| 单卡（默认） | `--gpu 0` | `infer.py` 在 GPU 0 上启动服务，完成后自动关闭 |
| 多卡 | `--gpu 0,1,2,3` | 每张卡启动一个服务，原生解析按页面分片并行，合并后在第一张卡上完成其余流程 |
| 使用已有服务 | `--server-url URL[,URL...]` | 不启动服务，连接已经运行的服务；给出多个 URL 时同样按页面分片 |

多卡与多服务只拆分原生解析（版面检测 → 区块识别）。各分片的原生输出合并成与单卡运行相同格式的一份结果后，后处理与补读在单个处理容器中对全部页面运行，规则、预算与单卡完全相同。

## 启动服务

```bash
# 在 GPU 0 上启动服务，宿主机端口 8000（第 4 个参数为 gpu_memory_utilization，默认 0.7）
bash scripts/serve_vllm.sh ./Sangfor-OCR-model/weights 0 8000
bash scripts/serve_vllm.sh ./Sangfor-OCR-model/weights 1 8001

python3 infer.py --images /path/OmniDocBench/images --model ./Sangfor-OCR-model/weights --out ./predictions \
    --server-url http://host.docker.internal:8000,http://host.docker.internal:8001
```

- 处理容器通过 `host.docker.internal` 访问宿主机上的服务；服务在其他机器上时，使用该机器的地址。
- `--model` 仍需指向权重目录：处理容器用它核对权重哈希与处理器配置。
- 无法使用 NVIDIA Container Toolkit 的主机，可用环境变量 `GPU_ARGS` 改写 GPU 参数，并用 `DOCKER_EXTRA` 挂入与宿主机内核驱动同版本的驱动用户态库
  （`libcuda.so.1`、`libnvidia-ml.so.1`、`libnvidia-ptxjitcompiler.so.1`，版本见 `/proc/driver/nvidia/version`），例如：
  `GPU_ARGS="--runtime=runc -e NVIDIA_VISIBLE_DEVICES=void --device /dev/nvidia0 --device /dev/nvidiactl --device /dev/nvidia-uvm --device /dev/nvidia-uvm-tools"`
  `DOCKER_EXTRA="-v /path/driver-libs:/driver:ro -e LD_LIBRARY_PATH=/driver:/usr/local/cuda/lib64"`。
  缺少驱动库时 vLLM 会报 `Failed to infer device type`。`infer.py` 自行启动服务时同理，见 README 中 `--gpu-access device` 的说明。

## 自行启动服务时的必需设置

如果不使用 `scripts/serve_vllm.sh`，服务必须与下列设置一致（来自 `tools/serve_vllm_entry.sh`）：

| 项目 | 取值 | 原因 |
|---|---|---|
| 镜像 / 版本 | `vllm/vllm-openai:v0.8.5` | 解码实现与数值 |
| 模型目录 | 权重目录的"视图"：其余文件不变，`config.json` 去掉 `text_config` 并按权重中是否含 `lm_head.weight` 设置 `tie_word_embeddings` | 与提交结果的服务配置一致 |
| `--served-model-name` | `/opt/p2t10/model` | 处理流程按此名称发送请求并核对 |
| `--dtype` | `bfloat16` | 权重以 fp32 保存，必须显式指定 |
| `--max-model-len` | `8192` | |
| `--max-num-seqs` | `45` | 批处理组成影响数值 |
| `--max-num-batched-tokens` | `16384` | 同上 |

## 共享 GPU

同一张卡上有其他进程时，vLLM 0.8.5 会把它们已占用的显存计入 `gpu_memory_utilization`。可以使用
`--gpu-memory-utilization auto:<MiB>`（例如 `auto:20000`），`infer.py` 会按"已用显存 + 目标显存"换算比例。
