# 光年一瞬 · Lightyear Moment Studio

**光年一瞬 / Lightyear Moment** 的本地轻量 Web UI，独立于核心仓库维护。

它只做三件事：让你填写少量参数、自动调用核心项目的联网优先任务接口、把处理好的文件放进一个文件夹。核心项目 `lightyear-moment` 负责所有脉冲星数据查询、下载校验、白化和诚实边界记录，本仓库不复制任何熵处理逻辑。

## 特性

- **一个页面完成操作**：选模式、选脉冲星/多源物理观测、填位数/时间，点“开始生成”即可。
- **联网优先与多公开档案（v0.3.0 扩展）**：主流程按星表登记的 `online_sources` 顺序联网查找真实公开观测——CSIRO DAP 原始 PSRFITS、新疆天文台南山 25 m 公开 `.FTp`（多文件聚合）、国家天文科学数据中心 CTPA DR1 FAST 积分偏振轮廓 `.npz`；可在表单选择 `自动 / CSIRO / 南山 / CTPA`。已验证的本地仓库文件或下载缓存只作为辅助后备（也可勾选离线模式）。
- **星表扩展到 136 颗（v0.3.0）**：2 颗随仓库附带本地真实观测文件 + 8 颗历史参考 + 126 颗经核实的公开在线来源条目（含此前未接入的 J0534+2200 / J2145-0750 / J2124-3358）。CTPA DR1 是频率坍缩、时间积分的处理后偏振轮廓，**没有时间轴**，只支持普通生成；南山聚合多个历史观测文件，纪念时刻模式会明确拒绝而不是伪装成单一锚点观测。
- **多源物理观测模式（v0.2.0 新增）**：通过核心 `lightyear_moment.multisource` 统一接口接入 8 个真实来源——A 主力 NMDB OULU/APTY、GOES-18 XRS-B；B 历史 Parkes J0437/J1022、IceCube ODF；C 有限 NMDB NAIN、GOES-19 XRS-B。输出固定为骰子序列（1-6）。
- **独立持久状态与去重**：每个来源独立保存计数器、待消费原始/白化字节、已处理观测身份与分段记录；重启后恢复，不重复使用旧观测，不插值、不补齐缺失，不足时拒绝且不提交状态。
- **只读预览**：生成前可检查窗口内真正新增的观测数、已跳过的重复记录、预计哈希块与预计可映射骰子数，不写入状态。
- **自动跑完并导出**：后台自动执行“查询数据源 → 下载/缓存 → 校验 → 生成 → 导出”，完成后直接给出结果文件夹。
- **诚实标注可见**：界面明确显示 `observed_window` / `phase_extrapolated`；覆盖窗外默认报错，必须显式勾选“允许相位外推”才会生成并警告。多源模式明确区分新增观测数、物理输入载荷、哈希输出字节与最终骰子数，不把统计表现或哈希长度当成物理熵证明。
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
lightyear-moment-studio --port 8765 --state-dir "D:/光年一瞬状态" --data-root "D:/光年一瞬/lightyear-moment"
lightyear-moment-studio --version
```

> 多源模式需要核心仓库包含第五阶段 `lightyear_moment.multisource` 模块（当前主仓库 `lightyear-moment` 的 1.0.0 工作树已包含；请先 `pip install -e ../lightyear-moment` 更新本地安装）。

## 使用流程

1. 选择生成模式：
   - **普通生成**：直接使用真实原始观测生成十进制 / 骰子 / 区间随机数；
   - **纪念时刻**：填写时间、观测点纬度/经度，按时间锚点生成十进制片段；
   - **多源物理观测**：选择 NMDB / GOES / Parkes / IceCube 真实来源与观测窗口，固定输出骰子序列；页面会显示来源分级、真实覆盖范围、质量计数与当前持久状态。
2. 普通/纪念模式选择脉冲星：默认“自动选择”；也可以从 136 颗星表中选择任意真实脉冲星，并选择在线来源（自动 / CSIRO DAP / 南山 25 m / CTPA DR1）。
   - 新接入公开来源：`J0534+2200` 自动路由到南山 `.FTp` 多文件聚合；`J2145-0750` 优先 CSIRO、后备 CTPA；`J2124-3358` 走 CSIRO DAP；`J1946+3417`、`J0332+5434` 等扩展条目分别可通过 CTPA / 南山获取。CTPA DR1 无时间轴、仅支持普通生成；南山聚合多文件仅用于普通生成。
   - 纪念模式的“自动选择”会在已登记的已登记真实源中，用你填写的经纬度和锚点时刻计算地平高度角，选择高度角最高的一颗（等价于最接近天顶，**不是按物理距离**）。不填写经纬度时无法做天空排序，请手动选择脉冲星。
   - 经纬度约定：北纬为正、南纬为负；东经为正、西经为负。经纬度仅用于本地选星，并会写入该任务的 `provenance.json`。
3. 设置位数/数量、格式（多源模式固定 `dice`，即 1-6）；多源模式可点“检查窗口内新增观测（只读）”先预览。
4. 点“开始生成”。页面会显示进度：联网查找数据/读取真实观测 → 校验去重 → 生成 → 导出。
5. 完成后打开输出文件夹，里面固定包含：

```text
<输出目录>/<UTC时间戳>_<模式>_<格式或来源>_<数量>/
├─ result.txt        # 处理好的结果文件（多源模式为骰子序列）
├─ report.json       # 完整流程报告、计数与诚实标注
└─ provenance.json   # 参数、数据来源、状态计数与 SHA-256
```

页面提供“复制路径”“打开文件夹”和直接下载三个文件。

## 多源模式说明

- **来源分级**（只代表工程接入定位，不代表物理熵已证明）：
  - A 主力：`NMDB_OULU`、`NMDB_APTY`、`GOES18_XRSB`；
  - B 历史真实观测：`PARKES_J0437_PSRFITS`、`PARKES_J1022_PSRFITS`、`ICECUBE_ODF_QT`；
  - C 有限可用：`NMDB_NAIN`、`GOES19_XRSB`。
- **真实观测**：从核心仓库/`--data-root` 下的真实文件读取（NMDB CSV、SWPC GOES JSON、Parkes PSRFITS、IceCube ODF），不使用模拟数据。GOES 自动排除电子污染标记、非有限值与非正零值；IceCube 默认扫描前 64 个事件并明确报告扫描上限。
- **持久状态**：默认 `~/LightyearMoment/multisource_state/<SOURCE>.json`（可用 `--state-dir` 或页面高级选项覆盖）。状态目录**禁止**指向 `phase4` 历史快照目录或其子目录。状态保存 64 位连续计数器、未消费字节、已处理身份集合与分段记录；程序重启后从状态恢复。
- **去重与不足保护**：时间序列按真实 UTC 分钟时间戳去重；PSRFITS 按文件 SHA-256 + SUBINT 行号；IceCube 按文件 SHA-256 + 事件索引 + 真实起始 tick。只有未处理观测进入输入；60 秒缺口切段且不补齐；请求位数超过真实可映射骰子数时返回错误并**不提交状态**，不会使用重复输入凑数。
- **计量分开**：报告分别记录本批新增观测数、物理输入载荷字节、哈希输出字节、最终骰子数，以及计数器区间与待消费白化字节。固定公开复现盐仅用于延续 phase4 计数器与输出可复现性，不是私密盐，也不增加物理熵。

## 高级选项

默认收起，不需要普通用户操作：

- 起始位（1-based，普通/纪念模式）；
- 输出文件夹、下载缓存文件夹、最大自动下载大小（普通/纪念模式）；
- 多源状态文件夹、真实观测数据根目录、IceCube 最大扫描事件数（多源模式）；
- 允许相位外推（仅纪念时刻，覆盖窗外默认拒绝）；
- 离线模式（仅普通/纪念模式，不联网，仅用已验证的本地/缓存副本，作为辅助后备）。

## 离线/联网说明

- **主路径（联网）**：`run_job` 调用核心 `sources/online.py` 查询 CSIRO DAP。对已登记的两份真实源使用注册的文件名/大小/SHA-256；对其他星表条目按 `pulsarName` 查询并选择可下载的原始 PSRFITS 文件，下载后本地计算 SHA-256 并写入 provenance，绝不声称该哈希来自 CSIRO。
- **辅助后备**：网络失败或用户勾选离线模式时，才回退到已验证本地仓库副本或下载缓存；报告和 provenance 会明确写出 `source_status`（例如 `local_repository_fallback`）。
- 预签名下载链接是短时效凭证类 URL，不会写入 provenance、报告、任务记录或日志。

## HTTP API（供测试/二次集成）

- `GET /api/health`：版本与状态；
- `GET /api/catalog`：星表条目及在线获取说明；
- `GET /api/defaults`：默认输出、缓存、多源状态目录与多源最大位数；
- `GET /api/multisource/sources`：8 个多源真实来源的可用性、覆盖、质量计数与持久状态摘要（可带 `state_dir`/`data_root`）；
- `GET /api/multisource/state?source=...`：单个多源来源的持久状态摘要；
- `GET /api/multisource/preview?source=...&start_time=...&end_time=...`：只读预览窗口内真正新增观测、重复跳过数、预计哈希块与可映射骰子数（不写入状态）；
- `POST /api/jobs`：提交任务，返回 `job_id`；多源模式参数为 `mode=multisource`、`source`、`start_time`、`end_time`、`count`、可选 `state_dir`/`data_root`/`icecube_max_events`/`output_dir`；格式固定 `dice`；
- `GET /api/jobs/<id>`：任务状态、进度与结果；多源不足时返回 `status=error` 与 `error_details`（`state_committed=false`、`no_repeat_input=true`、`no_gap_fill=true` 等）；
- `GET /api/jobs/<id>/file?name=result.txt|report.json|provenance.json`：读取结果文件；
- `POST /api/jobs/<id>/open-folder`：在服务所在机器上打开该任务的输出文件夹。

## 测试

```bash
# 需要核心包在 PYTHONPATH 或已安装
python -m unittest discover -s tests -t . -v
```

## 诚实边界

本 UI 只负责简化操作，不复制核心算法，也不改变核心项目的诚实边界：
- 普通/纪念模式：输出数字来自真实原始脉冲星观测的净化/白化/拒绝采样流，`phase_extrapolated` 绝不冒充 `observed_window`；
- 多源模式：只使用真实本地观测与核心 `lightyear_moment.multisource` 持久状态接口；仅未处理观测进入输入，不插值、不补齐缺失、不重复旧输入；观测不足时拒绝且不提交状态。输入观测数、物理输入字节、哈希输出字节与骰子数量分别计量，统计表现、物理熵估计与不可预测性证明是三件不同的事；
- 整体仍是实验型物理熵随机数生成器，不是经过形式化证明的生产级密码学原语。

## 许可证

MIT License，版权归 **光年一瞬 / Lightyear Moment Contributors**（2026）。核心项目与原始观测数据的归属/许可见主仓库的 `DATA_LICENSE.md` 与 `NOTICE`。