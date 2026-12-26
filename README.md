# 光年一瞬 · Lightyear Moment Studio

**光年一瞬 / Lightyear Moment** 的本地轻量 Web UI，独立于核心仓库维护。

它只做三件事：让你填写少量参数、自动调用核心项目的联网优先任务接口、把处理好的文件放进一个文件夹。核心项目 `lightyear-moment` 负责所有脉冲星数据查询、下载校验、白化和诚实边界记录，本仓库不复制任何熵处理逻辑。

## 特性

- **一个页面完成操作**：选模式、选生成来源、填位数/时间，点“开始生成”即可。
- **普通模式统一来源菜单（v0.4.0）**：普通生成先选择“生成来源”——脉冲星或 8 个其他真实物理观测来源。只有选择脉冲星时，才展开“具体脉冲星 + 观察站/在线来源”的二级菜单；其他来源直接显示对应观测窗口、状态与只读预览。
- **普通模式输出格式全局可用（v0.4.0）**：普通模式下所有来源都支持 `十进制 (0-9) / 骰子 (1-6) / 任意整数区间` 三种输出格式；核心多源接口与 Web 预览均已按所选格式计算与计量。纪念时刻仍固定十进制。
- **其他来源在线刷新最新快照（v0.5.0）**：选择 `NMDB_OULU` / `NMDB_APTY` / `NMDB_NAIN` / `GOES18_XRSB` / `GOES19_XRSB` 时默认勾选“在线获取最新数据”，自动调用公开近实时接口、展示抓取时间/最新观测年龄/上游覆盖范围，并把观测窗口校准到快照覆盖区间；可点击“刷新最新快照”重新获取，也可取消勾选回到本地快照。`PARKES_J0437_PSRFITS` / `PARKES_J1022_PSRFITS` / `ICECUBE_ODF_QT` / `ICECUBE_ODF_IC59_RUN115150` / `ICECUBE_ODF_RUN121585` 明确标为归档来源，在线控件自动禁用并显示归档说明。在线获取失败时直接显示错误并保留本地窗口，**不会**悄悄用本地数据冒充最新数据。
- **联网优先与多公开档案（v0.3.0 扩展）**：主流程按星表登记的 `online_sources` 顺序联网查找真实公开观测——CSIRO DAP 原始 PSRFITS、新疆天文台南山 25 m 公开 `.FTp`（多文件聚合）、国家天文科学数据中心 CTPA DR1 FAST 积分偏振轮廓 `.npz`、ScienceDB FAST 单脉冲 PSRFITS（`J1922+3745`，每次按需只下载 1 个 `.pazi` 文件，不下载整个数据集）；可在二级菜单选择 `自动 / CSIRO / 南山 / CTPA / FAST 单脉冲`。已验证的本地仓库文件或下载缓存只作为辅助后备（也可勾选离线模式）。
- **星表扩展到 137 颗**：2 颗随仓库附带本地真实观测文件 + 8 颗历史参考 + 127 颗经核实的公开在线来源条目（含此前未接入的 J0534+2200 / J2145-0750 / J2124-3358 与 FAST 单脉冲 J1922+3745）。CTPA DR1 是频率坍缩、时间积分的处理后偏振轮廓，**没有时间轴**，只支持普通生成；南山聚合多个历史观测文件，纪念时刻模式会明确拒绝而不是伪装成单一锚点观测；FAST 单脉冲 `J1922+3745` 自带约 1.9 s 的真实时间轴，只在锚点落入该窗口时可作纪念模式。
- **其他物理观测来源**：通过核心 `lightyear_moment.multisource` 统一接口接入 8 个真实来源——A 主力 NMDB OULU/APTY、GOES-18 XRS-B；B 历史 Parkes J0437/J1022、IceCube ODF；C 有限 NMDB NAIN、GOES-19 XRS-B。作为普通模式的来源选项，输出格式全局可选。
- **独立持久状态与去重**：每个来源独立保存计数器、待消费原始/白化字节、已处理观测身份与分段记录；重启后恢复，不重复使用旧观测，不插值、不补齐缺失，不足时拒绝且不提交状态。
- **只读预览**：生成前可检查窗口内真正新增的观测数、已跳过的重复记录、预计哈希块与按当前输出格式预计可映射的输出数量，不写入状态。
- **自动跑完并导出**：后台自动执行“查询数据源 → 下载/缓存 → 校验 → 生成 → 导出”，完成后直接给出结果文件夹。
- **诚实标注可见**：界面明确显示 `observed_window` / `phase_extrapolated`；覆盖窗外默认报错，必须显式勾选“允许相位外推”才会生成并警告。其他物理来源会明确区分新增观测数、物理输入载荷、哈希输出字节与最终输出数量，不把统计表现或哈希长度当成物理熵证明。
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

> 其他物理来源需要核心仓库包含第五阶段 `lightyear_moment.multisource` 模块；v0.4.0 起该模块支持 `decimal` / `dice` / `range` 输出格式；v0.5.0 起 NMDB 与 GOES 在线源支持 `online=True` 获取最新公开快照（需核心仓库包含 `multisource/online.py`）。请先 `pip install -e ../lightyear-moment` 更新本地安装。

## 使用流程

1. 选择生成模式：
   - **普通生成**：先在“生成来源”选择脉冲星或任一其他物理观测来源；再选择全局输出格式（十进制 / 骰子 / 区间），填写位数/数量后生成；
   - **纪念时刻**：填写时间、观测点纬度/经度，按时间锚点生成十进制片段。
2. 普通模式下选择“脉冲星”时，才展开二级菜单：
   - **具体脉冲星**：默认“自动选择”；也可以从 137 颗星表中选择任意真实脉冲星；
   - **观察站 / 在线来源**：自动 / CSIRO DAP / 南山 25 m / CTPA DR1 / FAST 单脉冲。
   - 新接入公开来源：`J0534+2200` 自动路由到南山 `.FTp` 多文件聚合；`J2145-0750` 优先 CSIRO、后备 CTPA；`J2124-3358` 走 CSIRO DAP；`J1922+3745` 自动路由到 ScienceDB FAST 单脉冲，每次只获取 1 个 `.pazi` 文件；`J1946+3417`、`J0332+5434` 等扩展条目分别可通过 CTPA / 南山获取。CTPA DR1 无时间轴、仅支持普通生成；南山聚合多文件仅用于普通生成。
   - 纪念模式的“自动选择”会在已登记的已登记真实源中，用你填写的经纬度和锚点时刻计算地平高度角，选择高度角最高的一颗（等价于最接近天顶，**不是按物理距离**）。不填写经纬度时无法做天空排序，请手动选择脉冲星。
   - 经纬度约定：北纬为正、南纬为负；东经为正、西经为负。经纬度仅用于本地选星，并会写入该任务的 `provenance.json`。
3. 普通模式下选择其他物理来源时，填写观测窗口（页面会显示来源分级、真实覆盖范围、质量计数与当前持久状态），并可点“检查窗口内新增观测（只读）”先预览；输出格式仍由全局“输出格式”选择。选择 NMDB / GOES 时，页面默认启用“在线获取最新数据”：自动抓取最新公开快照（写入不可变缓存并校验 SHA-256）、校准观测窗口、展示在线快照摘要；需要旧数据时取消勾选即可使用本地快照。Parkes / IceCube 为归档来源，不提供在线刷新。
4. 普通模式设置位数/数量、格式后点“开始生成”。页面会显示进度：联网查找数据/读取真实观测 → 校验去重 → 生成 → 导出。
5. 完成后打开输出文件夹，里面固定包含：

```text
<输出目录>/<UTC时间戳>_<模式>_<格式或来源>_<数量>/
├─ result.txt        # 处理好的结果文件（按所选输出格式）
├─ report.json       # 完整流程报告、计数与诚实标注
└─ provenance.json   # 参数、数据来源、状态计数与 SHA-256
```

页面提供“复制路径”“打开文件夹”和直接下载三个文件。

## 其他物理观测来源说明

这些来源已并入普通生成模式，不再作为独立模式；输出格式同样全局可选（`decimal` / `dice` / `range`），默认仍为 `dice` 以兼容旧请求。

- **来源分级与数据定位**（只代表工程接入定位，不代表物理熵已证明）：
  - A 主力：`NMDB_OULU`、`NMDB_APTY`、`GOES18_XRSB`（`near_real_time`，支持在线最新快照）；
  - B 历史真实观测：`PARKES_J0437_PSRFITS`、`PARKES_J1022_PSRFITS`、`ICECUBE_ODF_QT`、`ICECUBE_ODF_IC59_RUN115150`、`ICECUBE_ODF_RUN121585`（`archive`，仅本地/归档）；
  - C 有限可用：`NMDB_NAIN`、`GOES19_XRSB`（`near_real_time`，支持在线最新快照）。
- **在线最新快照与本地快照**：在线模式下 NMDB 抓取 `https://www.nmdb.eu/rt/realtime.txt`，GOES 抓取 NOAA SWPC 的 `xrays-1-day.json`（GOES-18 primary / GOES-19 secondary）；核心把原始字节与标准化数据写入不可变缓存（默认 `~/LightyearMoment/multisource_online_cache/`，可用 `online_cache_dir` 或环境变量 `LIGHTYEAR_MULTISOURCE_ONLINE_CACHE_DIR` 覆盖），并附 `online-snapshot/v1` manifest、SHA-256、质量统计与观测年龄。相同内容复用已有快照。网络/解析失败时任务直接报错，不回退本地快照；本地快照模式仍读取核心仓库/`--data-root` 下的真实文件（NMDB CSV、SWPC GOES JSON、Parkes PSRFITS、IceCube ODF），不使用模拟数据。GOES 自动排除电子污染标记、非有限值与非正零值；IceCube 默认扫描前 64 个事件并明确报告扫描上限。
- **持久状态**：默认 `~/LightyearMoment/multisource_state/<SOURCE>.json`（可用 `--state-dir` 或页面高级选项覆盖）。状态目录**禁止**指向 `phase4` 历史快照目录或其子目录。状态保存 64 位连续计数器、未消费字节、已处理身份集合与分段记录；程序重启后从状态恢复。
- **去重与不足保护**：时间序列按真实 UTC 分钟时间戳去重；PSRFITS 按文件 SHA-256 + SUBINT 行号；IceCube 按文件 SHA-256 + 事件索引 + 真实起始 tick。只有未处理观测进入输入；60 秒缺口切段且不补齐；请求输出数量超过当前格式真实可映射数量时返回错误并**不提交状态**，不会使用重复输入凑数。
- **计量分开**：报告分别记录本批新增观测数、物理输入载荷字节、哈希输出字节、最终输出数量与格式，以及计数器区间与待消费白化字节。固定公开复现盐仅用于延续 phase4 计数器与输出可复现性，不是私密盐，也不增加物理熵。

## 高级选项

默认收起，不需要普通用户操作：

- 起始位（1-based，普通/纪念模式）；
- 输出文件夹、下载缓存文件夹、最大自动下载大小（普通/纪念模式）；
- 其他物理来源状态文件夹、真实观测数据根目录、IceCube 最大扫描事件数（选择其他物理来源时）；
- 允许相位外推（仅纪念时刻，覆盖窗外默认拒绝）；
- 离线模式（仅普通/纪念模式，不联网，仅用已验证的本地/缓存副本，作为辅助后备）。

## 离线/联网说明

- **主路径（联网）**：`run_job` 调用核心 `sources/online.py` 查询 CSIRO DAP。对已登记的两份真实源使用注册的文件名/大小/SHA-256；对其他星表条目按 `pulsarName` 查询并选择可下载的原始 PSRFITS 文件，下载后本地计算 SHA-256 并写入 provenance，绝不声称该哈希来自 CSIRO。
- **辅助后备**：网络失败或用户勾选离线模式时，才回退到已验证本地仓库副本或下载缓存；报告和 provenance 会明确写出 `source_status`（例如 `local_repository_fallback`）。
- 预签名下载链接是短时效凭证类 URL，不会写入 provenance、报告、任务记录或日志。

## HTTP API（供测试/二次集成）

- `GET /api/health`：版本与状态；
- `GET /api/catalog`：星表条目及在线获取说明；
- `GET /api/defaults`：默认输出、缓存、多源状态目录、在线快照缓存目录与多源最大位数；
- `GET /api/multisource/sources`：8 个多源真实来源的可用性、覆盖、质量计数、数据定位（`data_role` / `online_supported` / `online_url` / `online_mode_note`）与持久状态摘要（可带 `state_dir`/`data_root`）；
- `GET /api/multisource/online/latest?source=...&online_cache_dir=...`：抓取并缓存指定在线源（NMDB / GOES）的最新公开快照，返回 manifest、质量统计、覆盖范围与观测年龄；归档来源返回 400，上游失败返回 502；
- `GET /api/multisource/state?source=...`：单个多源来源的持久状态摘要；
- `GET /api/multisource/preview?source=...&start_time=...&end_time=...&format=...&range_min=...&range_max=...&online=1&online_cache_dir=...`：只读预览窗口内真正新增观测、重复跳过数、预计哈希块与按所选格式可映射的输出数量（不写入状态）；在线模式返回 `data_mode`、覆盖范围与 `online_fetch` 摘要；
- `POST /api/jobs`：提交任务，返回 `job_id`；其他物理来源参数为 `mode=multisource`、`source`、`start_time`、`end_time`、`count`、`format`（`decimal` / `dice` / `range`，默认 `dice`）、区间模式下的 `range_min/range_max`、可选 `online`（布尔，默认 false；归档来源传 true 会被 400 拒绝）、`online_cache_dir`，以及可选 `state_dir`/`data_root`/`icecube_max_events`/`output_dir`；在线任务结果与 provenance 会记录 `data_mode`、`data_role` 与完整 `online_fetch`（URL、SHA-256、缓存路径、抓取时间、观测年龄）；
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
- 其他物理来源：只使用真实观测与核心 `lightyear_moment.multisource` 持久状态接口；NMDB / GOES 在线模式使用真实公开近实时/业务数据快照并保留原始字节与 SHA-256，Parkes / IceCube 明确仅归档；仅未处理观测进入输入，不插值、不补齐缺失、不重复旧输入；观测不足时拒绝且不提交状态。输入观测数、物理输入字节、哈希输出字节与最终输出数量分别计量，统计表现、物理熵估计与不可预测性证明是三件不同的事；
- 整体仍是实验型物理熵随机数生成器，不是经过形式化证明的生产级密码学原语。

## 许可证

MIT License，版权归 **光年一瞬 / Lightyear Moment Contributors**（2026）。核心项目与原始观测数据的归属/许可见主仓库的 `DATA_LICENSE.md` 与 `NOTICE`。