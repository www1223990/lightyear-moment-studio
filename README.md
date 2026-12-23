# 光年一瞬 · Lightyear Moment Studio

**光年一瞬 / Lightyear Moment** 的本地轻量 Web UI，独立于核心仓库维护。

它只做三件事：让你填写少量参数、自动调用核心项目的联网优先任务接口、把处理好的文件放进一个文件夹。核心项目 `lightyear-moment` 负责所有脉冲星数据查询、下载校验、白化和诚实边界记录，本仓库不复制任何熵处理逻辑。

## 特性

- **一个页面完成操作**：选模式、选脉冲星、填位数/时间，点“开始生成”即可。
- **联网优先**：主流程通过 CSIRO Data Access Portal 查询真实原始观测；已验证的本地仓库文件或下载缓存只作为辅助后备（也可勾选离线模式）。
- **自动跑完并导出**：后台自动执行“查询数据源 → 下载/缓存 → 校验 → 生成 → 导出”，完成后直接给出结果文件夹。
- **诚实标注可见**：界面明确显示 `observed_window` / `phase_extrapolated`；覆盖窗外默认报错，必须显式勾选“允许相位外推”才会生成并警告。
- **纯标准库本地服务**：仅依赖核心包 `lightyear-moment`，默认监听 `127.0.0.1`，无外部 CDN、无遥测、无上传。

## 快速开始

先在本地安装核心包（当前尚未发布到 PyPI 时使用本地路径）：

```bash
# 在核心仓库目录
python -m pip install -e ../lightyear-moment

# 在本仓库目录
python -m pip install -e .
lightyear-moment-studio
```

也可以直接运行：

```bash
python -m lightyear_moment_studio --port 8765
```

服务启动后会自动打开浏览器（加 `--no-browser` 可禁用）。常用参数：

```bash
lightyear-moment-studio --port 8765 --output-dir "D:/光年一瞬结果"
lightyear-moment-studio --version
```

## 使用流程

1. 选择生成模式：
   - **普通生成**：直接使用真实原始观测生成十进制 / 骰子 / 区间随机数；
   - **纪念时刻**：填写时间、观测点纬度/经度，按时间锚点生成十进制片段。
2. 选择脉冲星：默认“自动选择”；也可以从星表选择任意真实脉冲星，核心会联网查询 CSIRO DAP。
   - 纪念模式的“自动选择”会在已登记的已登记真实源中，用你填写的经纬度和锚点时刻计算地平高度角，选择高度角最高的一颗（等价于最接近天顶，**不是按物理距离**）。不填写经纬度时无法做天空排序，请手动选择脉冲星。
   - 经纬度约定：北纬为正、南纬为负；东经为正、西经为负。经纬度仅用于本地选星，并会写入该任务的 `provenance.json`。
3. 设置位数/数量、格式（及区间上下限）。
4. 点“开始生成”。页面会显示进度：联网查找数据 → 校验 → 生成 → 导出。
5. 完成后打开输出文件夹，里面固定包含：

```text
<输出目录>/<UTC时间戳>_<模式>_<格式>_<数量>/
├─ result.txt        # 处理好的结果文件
├─ report.json       # 完整流程报告与诚实标注
└─ provenance.json   # 参数、数据来源、查询/下载记录与 SHA-256
```

页面提供“复制路径”“打开文件夹”和直接下载三个文件。

## 高级选项

默认收起，不需要普通用户操作：

- 起始位（1-based）；
- 输出文件夹、下载缓存文件夹、最大自动下载大小；
- 允许相位外推（仅纪念时刻，覆盖窗外默认拒绝）；
- 离线模式（不联网，仅用已验证的本地/缓存副本，作为辅助后备）。

## 离线/联网说明

- **主路径（联网）**：`run_job` 调用核心 `sources/online.py` 查询 CSIRO DAP。对已登记的两份真实源使用注册的文件名/大小/SHA-256；对其他星表条目按 `pulsarName` 查询并选择可下载的原始 PSRFITS 文件，下载后本地计算 SHA-256 并写入 provenance，绝不声称该哈希来自 CSIRO。
- **辅助后备**：网络失败或用户勾选离线模式时，才回退到已验证本地仓库副本或下载缓存；报告和 provenance 会明确写出 `source_status`（例如 `local_repository_fallback`）。
- 预签名下载链接是短时效凭证类 URL，不会写入 provenance、报告、任务记录或日志。

## HTTP API（供测试/二次集成）

- `GET /api/health`：版本与状态；
- `GET /api/catalog`：星表条目及在线获取说明；
- `GET /api/defaults`：默认输出和缓存目录；
- `POST /api/jobs`：提交任务，返回 `job_id`；
- `GET /api/jobs/<id>`：任务状态、进度与结果；
- `GET /api/jobs/<id>/file?name=result.txt|report.json|provenance.json`：读取结果文件；
- `POST /api/jobs/<id>/open-folder`：在服务所在机器上打开该任务的输出文件夹。

## 测试

```bash
# 需要核心包在 PYTHONPATH 或已安装
python -m unittest discover -s tests -t . -v
```

## 诚实边界

本 UI 只负责简化操作，不改变核心项目的诚实边界：输出数字来自真实原始脉冲星观测的净化/白化/拒绝采样流，`phase_extrapolated` 绝不冒充 `observed_window`；本项目是实验型物理熵随机数生成器，不是经过形式化证明的生产级密码学原语。

## 许可证

MIT License，版权归 **光年一瞬 / Lightyear Moment Contributors**（2026）。核心项目与原始观测数据的归属/许可见主仓库的 `DATA_LICENSE.md` 与 `NOTICE`。