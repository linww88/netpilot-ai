# 修订说明与新增功能

本文档汇总 **NetPilot eNSP AI 网络助手**（`netpilot-ai`，基于 eNSP AI Assistant 二次开发）全部修订内容与新增功能，按主题分类，包含改动文件、问题根因、解决方案与验证结果。

- 修订性质：功能新增 + 缺陷修复 + 文档更新
- 涉及代码文件：10 个
- 新增测试文件：7 个（共 140 项离线测试）
- 代码规模：`src/` 约 2,800 行，`tests/` 约 1,700 行

---

## 目录

1. [大模型默认配置迁移至 DeepSeek](#1-大模型默认配置迁移至-deepseek)
2. [修复：自然语言指令无法解析](#2-修复自然语言指令无法解析)
3. [修复：拓扑自动发现无法运行 / 拓扑数据错乱](#3-修复拓扑自动发现无法运行--拓扑数据错乱)
4. [新增：端口扫描自动发现设备（2000–2100）](#4-新增端口扫描自动发现设备20002100)
5. [新增：设备信息读取与自动命名](#5-新增设备信息读取与自动命名)
6. [修复：设备配置读取失败](#6-修复设备配置读取失败)
7. [修复：指令解析与执行链路](#7-修复指令解析与执行链路)
8. [新增：命令注释预览](#8-新增命令注释预览)
9. [修复：拓扑自动发现残留上一次实验的拓扑](#9-修复拓扑自动发现残留上一次实验的拓扑)
10. [修复：全新克隆后无法启动（data 目录缺失）](#10-修复全新克隆后无法启动data-目录缺失)
11. [新增：未配置 .env 时的优雅降级运行](#11-新增未配置-env-时的优雅降级运行)
12. [修复：set_page_config 调用顺序错误导致应用无法打开](#12-修复set_page_config-调用顺序错误导致应用无法打开)
13. [文档更新](#13-文档更新)
14. [测试与验证汇总](#14-测试与验证汇总)
15. [改动文件清单](#15-改动文件清单)
---

## 1. 大模型默认配置迁移至 DeepSeek

### 功能说明

将项目默认调用的大模型从原有配置改为 **DeepSeek 官方接口**，并建立可扩展的多 Provider 架构。

### 改动内容

| 文件 | 改动 |
| --- | --- |
| `config/config.yaml` | `llm` 段默认值改为 `provider: deepseek` / `model: deepseek-chat` / `base_url: https://api.deepseek.com` / `api_key_env: DEEPSEEK_API_KEY`；新增 `api_key` 字段（支持直接填值）；`llm_presets` 增加 DeepSeek Chat / Reasoner / 本地 Ollama / OpenAI 兼容预设 |
| `src/ai/llm_client.py` | 重写参数解析逻辑；新增 `PROVIDER_DEFAULTS` 映射按 provider 决定默认 `base_url` 与 `api_key_env`；`deepseek` 走 OpenAI 兼容分支 |
| `src/main.py` | 会话状态默认值改为 DeepSeek；侧边栏 Provider 下拉新增 DeepSeek 选项；页脚署名更新 |
| `.env` / `.env.example` | 新增环境变量模板，Key 通过 `DEEPSEEK_API_KEY` 注入 |

### 支持的 Provider

| provider | 说明 | 默认 base_url |
| --- | --- | --- |
| `deepseek`（默认） | DeepSeek 官方接口 | `https://api.deepseek.com` |
| `openai` | OpenAI 官方接口 | `https://api.openai.com/v1` |
| `openai_compatible` | 任意 OpenAI 兼容服务（需填 `base_url`） | 自定义 |
| `local` | 本地模型（Ollama） | — |

### 附带修复

修复 `src/ai/command_gen.py` 中的一个**真实缺陷**：提示词模板 `command_gen.txt` 使用 `{task}` 占位符，但旧代码用 `intent` / `target_devices` / `parameters` 等名称格式化，触发 `KeyError: 'task'` 并被 `except` 静默吞掉，导致**命令生成始终返回空列表**。

### 验证

- 真实接口测试 `tests/test_deepseek.py` 12/12 通过（HTTP 200）。
- 离线 Mock 测试 `tests/test_deepseek_mock.py` 14/14 通过。

---

## 2. 修复：自然语言指令无法解析

### 问题现象

输入「在 R1 和 R2 之间配置 OSPF」等指令后，解析结果为空数组 `[]`，"指令解析"功能实际不可用。

### 根因（两个独立原因）

**根因 A — 代码层：JSON 提取过于脆弱**

DeepSeek 返回的 JSON 常被 ` ```json ` 代码块围栏包裹，旧 `_extract_json` 直接用 `find('[')` 切割，遇到围栏或前后说明文字即解析失败。

**根因 B — 提示词层：拓扑为空导致模型拒答**

当 `topology_context` 为空时，模型认为指令中提到的 `R1` / `R2` 不存在，直接返回 `[]`。

### 解决方案

| 文件 | 改动 |
| --- | --- |
| `src/ai/intent_parser.py` | 重写 `_extract_json()`，新增 `_try_load()`，支持四种返回形态 |
| `config/prompts/intent_parser.txt` | 增加解析规则，避免模型拒答 |

**`_extract_json()` 兼容的四种形态：**

1. 纯 JSON 数组：`[{...}]`
2. Markdown 代码块包裹：` ```json\n[...]\n``` `
3. 前后夹杂说明文字：`[...]`
4. 模型返回单个对象或 `{"tasks": [...]}` 包装形式

**提示词新增规则：**

- 即使用户指令中提到的设备未出现在拓扑信息里，也必须根据指令文本中的设备名解析，**不得返回空数组**；
- 一条指令涉及多台设备时，为每台设备各生成一个任务对象；
- 只输出 JSON，禁止使用代码块包裹，禁止输出解释文字。

### 验证

- 4 类典型指令解析 4/4 成功；
- 同一指令连续调用 5 次，结果稳定 5/5。

---

## 3. 修复：拓扑自动发现无法运行 / 拓扑数据错乱

### 问题现象

点击"开始拓扑发现"后要么失败，要么生成包含伪节点、错误链路的拓扑数据。

### 根因（四个独立原因）

| # | 层次 | 问题 |
| --- | --- | --- |
| A | 设备层 | eNSP + `generic_telnet` 下 `send_config_set` 常报 `Pattern not detected`，导致 LLDP 启用失败 |
| B | 拓扑层（最严重） | LLDP 邻居上报的是**对端 sysname**（如 `OSPF-Core1`），而拓扑节点用的是**用户配置的设备键**（如 `R1`）；二者不一致导致凭空造出伪节点、链路连错 |
| C | 拓扑层 | `build()` 从不重置 `self.graph`，重复发现会累加节点与边 |
| D | UI 层 | `save_topology` 无编码参数；结果未向用户反馈节点/边数量，失败也显示"完成" |

### 解决方案

**`src/topology/builder.py`**

- `build()` 开头重置 `self.graph`（保证幂等）；
- 新增 `hostname_to_key` 反向索引与 `_resolve_device_key()`，对 LLDP 邻居名做**归一化**；
- LLDP 行解析增加表头/分隔线过滤与接口名校验，避免生成伪链路；
- 同一条边只写一次（确定性写入，避免两端互相覆盖）；
- `load_topology` 使用 dict 副本，避免 `pop` 破坏源数据；
- `save_topology` 显式指定 UTF-8。

**`src/topology/visualizer.py`**

- 配置中文字体（Microsoft YaHei / SimHei），避免中文乱码；
- 节点标签显示为「设备键 (hostname)」。

**`src/main.py`**

- 拓扑发现增加未连接设备提示、LLDP 失败清单、采集全失败报错；
- 成功时报告识别到的节点数与边数。

### 验证

- `tests/test_topology.py` 10/10 通过（覆盖 hostname 归一化、无伪节点、链路正确、幂等、表头过滤）。

---

## 4. 新增：端口扫描自动发现设备（2000–2100）

### 功能说明

自动扫描本机 eNSP 映射端口，识别其中的网络设备并批量添加，替代手工逐台配置设备名/IP/端口。

### 新增 API（`src/connection/device_manager.py`）

| 方法 | 说明 |
| --- | --- |
| `_port_is_open(ip, port, timeout)` | TCP 端口探测（`socket.connect_ex`） |
| `is_ensp_device_port(ip, port, timeout)` | 连接后发送回车，能读到提示符即判定为网络设备 |
| `_probe_identity(ip, port)` | 临时连接读取 hostname / model / version，读完断开 |
| `scan_devices(ip, start, end, max_workers, probe_device)` | **两阶段并发**扫描 |
| `scan_and_add(ip, start, end, selected_ports, name_prefix, use_hostname, scanned)` | 批量添加设备 |

### 关键设计

- **两阶段并发**：阶段一并发 TCP 探测开放端口；阶段二**并发**探测设备身份。
  优化后扫描耗时从 23 秒降至 **8.2 秒**。
- **设备识别**：通过"TCP 探测 + 提示符校验"两步，有效区分真实 eNSP 设备与普通服务端口（如 Web 服务）。
- **健壮性**：起止端口反序自动交换，越界自动收敛；结果按端口升序返回；非设备端口保留并标记 `is_device=False`。
- **去重**：已存在的设备自动跳过，不重复添加。

### 配置项（`config/config.yaml` → `connection`）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `scan_ip` | `127.0.0.1` | 扫描目标 IP |
| `scan_start_port` | `2000` | 起始端口 |
| `scan_end_port` | `2100` | 结束端口 |
| `scan_timeout` | `0.3` | 单端口探测超时（秒） |
| `scan_max_workers` | `50` | 扫描并发数 |

### UI 新增（`src/main.py` 侧边栏）

- 「🔍 扫描添加设备（自动发现）」折叠区：扫描 IP、起始/结束端口、用主机名命名开关、命名前缀、扫描按钮；
- 扫描结果展示：识别到的设备（端口 + 主机名 + 型号）多选勾选批量添加；非设备端口单独提示；无开放端口时给出排查建议；
- 新增「🔄 读取信息并重命名」与「🔌 连接全部」批量操作按钮。

### 验证（真实 eNSP 环境）

```
扫描 127.0.0.1:2000-2100 → 耗时 8.24s，发现 3 台设备：
  2000  OSPF-Core1  AR2200
  2001  R3          AR2200
  2002  R2          AR2200
```

- `tests/test_device_scan.py` 29/29 通过。

---

## 5. 新增：设备信息读取与自动命名

### 功能说明

读取 eNSP 设备的主机名、型号与版本，并**用真实主机名命名设备**，使界面中的设备名与实际设备一致。

### 新增 API

| 方法 | 说明 |
| --- | --- |
| `_extract_hostname_from_banner(text)` | 从回显/提示符提取 `<R1>` / `[R1]` / `[~R1]`，多行取最后一个 |
| `_extract_model(text)` | 从 `display version` 提取型号 |
| `_read_device_identity(name)` | 对已连接设备读取身份信息 |
| `refresh_device_name(name)` | 读取主机名并重命名设备（迁移会话、连接池与元数据） |
| `list_devices()` | 返回已注册设备信息列表（副本） |

### 命名优先级

1. **真实主机名**（`sysname`）
2. **前缀 + 序号**（如前缀 `R` → `R1`、`R2`……）
3. **前缀 + 端口**（保证唯一）

同名冲突时安全返回 `None`，不覆盖已有设备。

### 踩坑与修复

早期版本 `_MODEL_KEYWORDS` 包含 `"AR"` 且直接 `re.search`，把 `software` 中的 `are` 误匹配为型号。已改为**优先匹配括号内型号**（如 `(AR1220 V300R003C10SPC600)` → `AR1220`），回退使用带词边界的 `_MODEL_RE`。

### 数据库持久化（`src/utils/db.py`）

- `devices` 表新增 `hostname` / `model` / `version` 三列；
- `_init_db()` 使用 `PRAGMA table_info` 检测并用 `ALTER TABLE` 补列，**兼容旧数据库自动迁移**；
- `add_device()` 增加元信息参数，改为「同名则 UPDATE，否则 INSERT」；
- 新增 `get_devices_with_meta()`。

### UI 新增

- 每个设备卡片显示 hostname / model / version；
- 新增「🔄 读取此设备信息」单设备刷新按钮。

---

## 6. 修复：设备配置读取失败

### 问题现象

点击「读取当前配置」后无输出或报错，无法获取设备配置。

### 根因

**核心缺陷在 `_clean_output()`：提示符残留污染回显**

原实现使用：

```python
re.sub(r"\n[<\[]~?[\w\-]+[>\]]\s*$", "", result)
```

存在两个问题：

1. 缺少 `re.MULTILINE`，`$` 只匹配字符串末尾；
2. eNSP 回显实际形态是「提示符 + 命令同行、无换行分隔」（如 `<R1>display lldp local`），`\n` 前置条件根本不成立。

结果：提示符未被剥离，回显首行变成 `<R1>display xxx`，污染后续所有关键字判断（例如 `"unrecognized command" in text` 的判断失效）。

**次要缺陷：`read_long_output()` 空连接阻塞**

假连接（`read_channel` 恒空）下会循环 500 次 × 0.08 秒 ≈ 40 秒无输出阻塞。

### 解决方案

**重写 `_clean_output()` 的清理逻辑为 4 步：**

1. 删除行首「提示符 + 命令」整行；
2. 删除内嵌「提示符 + 命令」子串；
3. 删除裸命令回显行；
4. 删除残留孤立提示符；
5. 最后丢弃清理后变为空的行。

验证场景：`display current-configuration` / `display version` / `display clock` / 报错回显，全部正确，且报错文本完整保留。

**修复 `read_long_output()`：**

新增 `empty_total` 计数，全程未读到任何字符且空转达到 `idle_limit` 时提前退出并记录告警。

### UI 优化（`src/main.py`）

- 读取前先解析设备名；
- 未连接则自动尝试连接，失败时给出具体排查建议并终止；
- 成功时提示读取到的字符数；
- 失败时给出分页 / 配置模式 / 刷新会话等针对性建议。

### 验证（真实设备）

```
配置读取：OSPF-Core1 1305 字符 / R3 941 / R2 950，均含 sysname  ✅
```

---

## 7. 修复：指令解析与执行链路

### 问题现象

解析出的任务下发时报"设备不存在"，或部分任务被静默丢弃。

### 根因

AI 解析出的设备名（如 `R1`）与用户实际配置的设备键（如 `OSPF-Core1`）不一致，导致 `DeviceManager.connect()` 找不到设备直接失败。

### 解决方案

**新增设备名智能解析（`src/connection/device_manager.py`）**

`resolve_device_name(name)` 按优先级匹配：

1. 精确匹配设备键；
2. 忽略大小写匹配设备键；
3. 匹配设备的 `hostname` 字段；
4. **数字序号启发式**：若请求形如 `R1`，且存在唯一设备键/主机名以相同数字结尾，则匹配。

另提供 `resolve_device_names(names)` 批量解析。

**执行器修复（`src/executor/config_executor.py`）**

- `execute_tasks()` 在分组前先解析设备名，并记录 `_resolved_device`；
- 解析失败时回退 `_match_known_device()` 做宽松匹配（忽略大小写 / 包含匹配）；
- **无法匹配的任务不再静默丢弃**，统一归入 `results["__unresolved__"]` 并携带中文错误提示。

**UI 优化（`src/main.py`）**

- 「立即执行该任务」前先做名称解析预检，未匹配设备直接给出警告；
- 执行结果从裸 `st.json` 改为可读渲染：
  - 未匹配任务单独以错误区列出；
  - 每台设备一个可展开面板（成功/失败图标、任务描述、命令列表、错误原因）；
  - 原始 JSON 收进折叠区。

### 验证（真实设备）

```
名称解析：R1 → OSPF-Core1，R2 → R2，R3 → R3，OSPF-Core1 → OSPF-Core1  ✅
端到端：指令「在 R1 上创建 VLAN 10，并配置接口描述为 OFFICE」
        → 解析 1 任务 → 执行到 OSPF-Core1 → 确认 vlan 10 已生成  ✅
指令「给 R2 的 Gi0/0/0 配置 IP 10.0.0.1/24」
        → 执行成功，确认 ip address 10.0.0.1 255.255.255.0 已生效  ✅
未匹配设备 R99 → 正确进入 __unresolved__  ✅
```

---

## 8. 新增：命令注释预览

### 功能说明

自然语言指令解析后，除展示生成的 JSON 外，**同时展示对应的华为 VRP 配置命令并附带中文注释**，执行前即可核对将要下发的配置。

### 核心实现（`src/ai/command_gen.py`）

| 方法 | 说明 |
| --- | --- |
| `generate_with_comments(task)` | 返回 `[{"command": ..., "comment": ...}]`，**不额外调用大模型** |
| `_comment_for(cmd, action, params, all_cmds)` | 按命令语义与任务参数推导中文注释 |

**注释规则：**

- 按命令前缀分类：`system-view` / `interface` / `ip address` / `vlan` / `ospf` / `area` / `network` / `ip route-static` / `acl` / `rule` / `description` / `display` / `undo` 等；
- `quit` 注释按**视图嵌套深度**推导：统计该条之前已进入的视图层级，若其后无剩余 `quit` 则注释「退出至用户视图」，否则「返回上一级视图」；
- 未识别命令回退按动作类型给出语义化说明。

### 补齐内置命令模板

原先只有 `config_interface` / `config_ospf` / `config_static_route` 三个模板，
`config_vlan` / `config_acl` / `show_command` 会退化到 LLM 调用（甚至失败）。现已补齐：

| 模板 | 支持能力 |
| --- | --- |
| `_gen_vlan` | `vlan_id` 单值或列表（列表生成 `vlan batch a b c`），可选 `description` |
| `_gen_acl` | `acl 3000` + `rule ...`（自动补 `rule` 前缀） |
| `_gen_show` | 查询命令直接返回 `display xxx`，**不进入 system-view** |

### UI 新增（`src/main.py` 解析结果区）

- 新增「展示方式」切换：`📋 结构化 + 命令预览`（默认）／`🧾 仅 JSON`；
- 结构化视图：每个任务一张卡片，左右两栏——
  - 左栏：目标设备 + 匹配状态徽标（`已匹配设备：xxx` / `⚠️ 未找到该设备`）+ 结构化 JSON；
  - 右栏：**对应华为 VRP 配置命令**（按 `序号. 命令    # 注释` 逐行），并可展开「📖 命令逐条注释」；
- 新增「🧩 全部任务的命令汇总」折叠区，提供 **⬇️ 下载命令脚本（.txt）** 按钮。

### 效果示例

```
任务 1｜R1｜config_ospf
  1. system-view   # 进入系统视图（配置模式）
  2. ospf 1        # 启动 OSPF 进程 1
  3. quit          # 退出至用户视图
```

### 验证

- `tests/test_command_comments.py` 21/21 通过（六类命令、掩码转换、quit 深度注释、查询命令不含 system-view、输出结构严格为 `{command, comment}`）；
- 真实 DeepSeek API 端到端验证通过。

---

## 9. 修复：拓扑自动发现残留上一次实验的拓扑

### 问题现象

点击「开始拓扑发现」时，界面经常仍显示**上一次实验的拓扑**（旧设备、旧链路），
需要反复点击数次后才会刷新为新拓扑，界面与实时采集结果不一致。

### 根因（四个独立原因）

| # | 层次 | 问题 |
| --- | --- | --- |
| A | 缓存层 | `topo_builder` 由 `@st.cache_resource` 缓存，应用启动时 `init_components()` 会调用 `load_topology()` 载入上一次实验保存的 `data/topology.json`，于是打开页面就先展示旧拓扑 |
| B | 构建层 | 当本次采集失败（`usable` 为空）时，代码 `if not usable` 直接跳过 `build()`，旧图**从未被清空**，仍继续渲染 |
| C | 采集层 | eNSP 设备刚启动或刚启用 LLDP 时，邻居表需数秒才填充完整；首次点击立即采集往往只得空表，需反复点击才能拿到完整链路 |
| D | 展示层 | 界面无法区分「本次实时发现结果」与「历史加载的旧拓扑」，失败时也无从判断，用户只能凭感觉反复点击 |

### 解决方案

**`src/topology/builder.py` — 新增 `clear()` 并强制重置**

- 新增 `clear()` 方法，一次性重置 `graph` / `devices` / `nodes` / `edges` / `hostname_to_key`；
- `build()` 开头调用 `self.clear()`，保证**构建结果只反映本次传入的 `collected_data`**，不再残留历史节点与边（原第 3 节修复了"重复累加"，本次进一步覆盖"上一份实验残留"）。

**`src/topology/collector.py` — 新增 LLDP 收敛等待**

| 新增 | 说明 |
| --- | --- |
| `_count_lldp_rows(text)`（静态） | 统计 LLDP 邻居有效行数，排除空行、表头与分隔线 |
| `wait_lldp_convergence(device_names, max_rounds=3, interval=3.0)` | 正式采集前轮询各设备邻居表，直到**连续两轮行数一致**（视为收敛）或达到轮次上限，返回 `{设备名: 行数}` |

**`src/main.py` — tab2 拓扑页重构**

- 新增 **「🧹 清空当前拓扑」** 按钮：清空内存图并删除 `data/topology.json`（同时清除本次会话的历史结果记录）；
- 新增 **「强制重新发现（忽略历史旧拓扑）」** 复选框（默认开启）：发现前先 `topo_builder.clear()`，**即使本次采集失败也不会残留上一份实验的拓扑**；
- 新增 **「等待 LLDP 收敛后再采集（推荐）」** 复选框（默认开启）：调用 `wait_lldp_convergence()`，解决"首次点击不完整、要点击几次"的问题；
- 新增会话状态 `topo_last_result`，记录本次发现的 `{ok, nodes, edges, devices, lldp_rows}`，用于区分实时结果与历史拓扑；
- 展示区明确区分两种状态：
  - 本次会话**未成功发现**但图中仍有节点 → 显示醒目警告「⚠️ 当前展示的是**历史保存的拓扑**……请点击重新发现」；
  - 本次已成功发现 → 显示 `本次发现：N 台设备、M 条链路`；
- 补充反馈：未连接的设备、LLDP 启用失败清单、采集全失败报错、已选设备未出现在拓扑中的提示、链路为 0 时的排查建议。

### 验证

- 新增 `tests/test_topology_refresh.py` **28/28 通过**，覆盖：
  - `clear()` 彻底重置全部状态；
  - 第二次实验不残留第一次的节点、边与链路；
  - 部分采集时未采集到的旧设备被移除（而非保留）；
  - 采集失败（`build({})`）时图被清空；
  - 从历史文件加载后重新发现，历史节点全部消失；
  - `wait_lldp_convergence` 在连续两轮稳定后返回、并提前结束；
  - `_count_lldp_rows` 正确排除表头与分隔线。
- Streamlit 启动冒烟测试 HTTP 200，日志无异常。

---

## 10. 修复：全新克隆后无法启动（data 目录缺失）

### 问题现象

从 GitHub 克隆项目后直接运行，应用启动即报错崩溃：

```
FileNotFoundError: [Errno 2] No such file or directory: '.../data/app.log'
```

### 根因

`data/` 目录存放运行期数据（SQLite 数据库、日志、配置备份、拓扑文件），
已通过 `.gitignore` 排除，因此**仓库中不含 `data/` 目录**——这是正确的做法。
但代码中存在两处**未先创建目录就直接写入**的缺陷：

| 文件 | 缺陷代码 | 后果 |
| --- | --- | --- |
| `src/utils/logger.py` | `logging.FileHandler('./data/app.log')` | `main.py` 启动时立即调用 `setup_logger()`，目录不存在即抛 `FileNotFoundError`，**应用彻底无法启动** |
| `src/validator/reporter.py` | `open(f"{self.data_dir}/{filename}", "w")` | 生成报告时目录不存在会报错 |

其余模块（`db.py` / `builder.py` / `device_manager.py` / `main.py` 备份逻辑）
均已正确使用 `os.makedirs(..., exist_ok=True)`，问题仅集中于上述两处。

### 解决方案

**`src/utils/logger.py`**

- `setup_logger()` 中先 `os.makedirs("data", exist_ok=True)` 再创建 `FileHandler`；
- 日志文件路径改用 `os.path.join`，并显式指定 `encoding='utf-8'`。

**`src/validator/reporter.py`**

- `ReportGenerator.__init__()` 中 `os.makedirs(self.data_dir, exist_ok=True)`；
- 报告写入显式指定 `encoding="utf-8"` 与 `ensure_ascii=False`（避免中文乱码）。

**`.gitignore`**

- 规则由 `data/` 调整为 `data/*` + `!data/.gitkeep`，使仓库能保留一个占位文件
  `data/.gitkeep` 以维持目录结构，同时继续忽略其中所有运行期产物。

**`README.md`**

- 「启动应用」小节补充说明：首次运行会自动创建 `data/`，无需手动建目录；
- 常见问题表新增「启动报错 `File not found: data/app.log`」与「下载后 data/ 不存在」两条。

### 验证

- 在**不含 `data/` 目录**的干净目录中复现原报错 → 应用修复后 `setup_logger()` 与
  `ReportGenerator` 均正常运行，并自动创建出 `data/`。
- `git add` 验证：仅 `data/.gitkeep` 被跟踪，`app.log` / `ensp_ai.db` / `topology.json` /
  `config_backups/` 仍被忽略。
- 离线测试 114/114 通过。

---

## 11. 新增：未配置 .env 时的优雅降级运行

### 需求

即使没有配置 `.env` 文件，项目也要能正常运行；此时仅 AI 识别与分析不可用，
并给出配置 `.env` 的提示引导。

### 问题现象（改动前）

未配置 `.env`（或环境变量中没有 API Key）时，应用**启动即崩溃**：

```
OpenAIError: Missing credentials. Please pass an `api_key`, ...
```

原因：`LLMClient.__init__` 无条件构造 `ChatOpenAI(api_key="")`，缺少 Key 时直接抛异常，
而 `init_components()` 在应用最早期调用它，导致整个 Streamlit 应用无法进入界面——
连设备扫描、手动下发命令等与 AI 无关的功能也一并不可用。

### 解决方案

**`src/ai/llm_client.py` —— 引入"降级模式"**

- 新增 `LLMUnavailableError` 异常（携带面向用户的中文引导文案 `ENV_HINT`）；
- `__init__` 不再无条件构造底层客户端：先判断 provider 是否需要 Key、Key 是否为空；
  - 缺 Key / 未知 provider / 初始化异常 → 进入降级模式（`available=False`），**不抛异常**；
  - `local`（Ollama）provider 不需要 Key，始终可用；
- 新增 `is_available()`、`describe_status()`，供 UI 判断与展示状态；
- `invoke()` 在降级模式下抛出 `LLMUnavailableError`（而非返回空值，避免误判为"模型无输出"）。

**各 AI 模块 —— 区分"不可用"与"无结果"**

- `intent_parser.parse()`：移除会吞异常的外层 `try/except`，改为让 `LLMUnavailableError` 向上传播；
- `fault_diagnosis.diagnose()`：捕获到 `LLMUnavailableError` 时向上抛出，其余异常仍返回结构化错误；
- `command_gen._generate_with_llm()`：同样对 `LLMUnavailableError` 放行；
- 三个模块均新增 `is_available()` 便捷方法。

**`src/main.py` —— 界面提示与容错**

- 应用标题下方新增醒目 `st.warning`：说明 AI 不可用、列出**仍可用的非 AI 功能**、给出三步配置引导，
  并显示当前 provider / model / 环境变量名；
- 侧边栏「🤖 AI & 搜索配置」底部新增即时状态提示（✅ 已就绪 / ⚠️ 缺少环境变量）；
- 「🚀 开始解析」与「🩺 开始 AI 诊断」按钮：AI 不可用时直接给出友好提示（并建议改用手动下发），
  调用过程捕获 `LLMUnavailableError` 显示具体原因。

**`.env.example` / `README.md` / `docs/USER_GUIDE.md`**

- 明确标注 `.env` 为**可选**，说明不配置时的能力边界与启用方法；
- 常见问题表新增"未配置 `.env` 能否使用""提示 AI 功能当前不可用"两条。

### 验证

- 新增 `tests/test_no_env.py` **18/18 通过**，覆盖：
  - 无 Key 时 `LLMClient` 初始化不崩溃、`available=False`；
  - 三个 AI 组件可正常创建；
  - **不依赖 AI 的内置命令模板仍可用**（VLAN / show 命令）；
  - 调用 AI 抛出携带 `.env` 引导的 `LLMUnavailableError`；
  - `ENV_HINT` 文案包含关键引导信息；
  - 有 Key 时 `available=True`；`local` provider 无需 Key。
- **实测**：在**完全没有 `.env`、清空 API Key 环境变量**的干净目录中启动 Streamlit，
  返回 **HTTP 200**，日志无异常 —— 应用可正常运行。
- 全量离线测试 **132/132 通过**（原 114 + 新增 18）。

---

## 12. 修复：set_page_config 调用顺序错误导致应用无法打开

### 问题现象

运行应用时报错，页面无法加载：

```
StreamlitSetPageConfigMustBeFirstCommandError: set_page_config() can only be called
once per app page, and must be called as the first Streamlit command in your script.
```

### 根因

`src/main.py` 中 `st.set_page_config()` 原先位于第 175 行，
**在其之前**（第 67 行起）已经有大量 Streamlit 命令被执行：

- `with st.sidebar:` 内的 `st.subheader()` / `st.selectbox()` / `st.text_input()` / `st.checkbox()`；
- `st.session_state` 读写；
- 配置缺失分支中的 `st.error()` / `st.stop()`。

Streamlit 强制要求 `set_page_config()` 为脚本中**第一条** Streamlit 命令，
因此该顺序必然触发上述异常。（此问题在引入"AI 状态提示"相关改动后被暴露。）

### 解决方案

**`src/main.py`**

- 将 `st.set_page_config(...)` **上移至文件顶部**（紧随 `import streamlit as st` 等 import 之后、
  任何 `st.*` 调用之前），并加注释说明该约束；
- 删除原第 175 行处的重复 `set_page_config()` 调用（该处只保留 `st.title()`）。

调整后顺序为：`import` → `st.set_page_config` → 环境变量/配置加载 → 日志 → 会话状态 → 侧边栏 → …，
符合 Streamlit 要求。

### 验证

- 新增 `tests/test_app_startup.py`，覆盖：
  - **静态检查（AST）**：`set_page_config` 恰好出现一次、是最早的 `st.*` 调用、
    其之前无其他 `st.*` 命令、`with st.sidebar` 均在其之后；
  - **运行时检查（Streamlit AppTest）**：实际执行 `src/main.py`，断言无异常抛出并成功渲染标题。
- 实测在**无 `.env`** 的干净目录启动，AppTest 运行**无异常**，页面标题正常渲染。

---

## 13. 修复：自然语言指令解析后 expander 嵌套报错

### 现象

使用「自然语言指令解析」后，解析结果区渲染时报错：

```
StreamlitAPIException: Expanders may not be nested inside other expanders.
Traceback:
File "src\main.py", line 491, in <module>
with st.expander(f"📖 命令逐条注释（共 {len(_cmds)} 条）", expanded=False):
```

### 根因

`src/main.py` 第 491 行的「命令逐条注释」`st.expander`，被放置在第 471 行的
「任务 N｜设备｜动作」`st.expander` **内部**。Streamlit 明确禁止 `expander`
嵌套 `expander`（`st.popover`、`st.container` 等容器则可嵌套），因此运行到该行
必然抛 `StreamlitAPIException`。

排查后确认：`main.py` 中 **仅此一处**存在该嵌套，其余 7 处 `st.expander`
（第 201 / 375 / 499 / 745 / 757 / 814 行等）均位于顶层，不构成违规。

### 修复

将第 491 行的内层 `st.expander` 替换为 `st.popover`（Streamlit 1.32+ 支持，
本项目依赖 1.65.0，已验证可用）：

```python
st.code("\n".join(_lines), language="text")
# 注意：Streamlit 禁止 expander 嵌套 expander。
# 此处已位于「任务」expander 内部，故改用 popover
# （popover 可以嵌套，交互上也更紧凑）。
with st.popover(f"📖 命令逐条注释（共 {len(_cmds)} 条）",
                use_container_width=True):
    ...
```

交互体验保持一致：仍是「点击展开查看逐条注释」，且 `use_container_width=True`
使其宽度与上方命令代码块对齐。

### 验证

- 新增静态守卫 `test_no_nested_expander()`：基于 AST 深度优先遍历，维护
  「当前所处的 Streamlit 容器栈」，遇到 `with st.expander` 时若栈中已有
  `expander` 即判违规，并报出**具体行号**。
- **阳性验证**（关键）：临时把 `st.popover` 改回内层 `st.expander` 注入嵌套，
  守卫**正确报 FAIL 且定位到违规行 494**；还原后恢复 PASS——证明该守卫
  不是空转。
- AppTest 实际运行 `src/main.py`**无异常**，标题正常渲染。
- 全量离线测试全部通过（pytest 20 项 + 脚本 100 项 = **120 个测试单元**）。

---

## 14. 修复：自然语言指令生成的 VRP 命令错误且不完整

### 现象

输入「配置S1上的G0/0/1接口为Trunk接口，允许vlan2、3通过」，生成的命令只有：

```
system-view
interface G0/0/1
quit
```

**完全丢失了 Trunk 的核心配置**（`port link-type trunk`、`port trunk allow-pass vlan 2 3`），
下发后端口仍是默认的 Access 类型，配置不生效。其他类型的指令也存在类似问题
（Access 口、接口描述、SVI 等参数被丢弃）。

### 根因（三层叠加）

1. **模板层丢参数**：`_gen_interface()` 只读取 `ip` / `mask` 两个参数，
   其余参数（`link_type`、`allowed_vlans`、`default_vlan`、`description`…）
   被**静默丢弃**，既不报错也不提示。
2. **意图提示词太窄**：`intent_parser.txt` 只定义 6 种 action，且把 `config_interface`
   描述为"接口IP配置"，LLM 根本没有 `link_type` / `allowed_vlans` 这两个字段的概念，
   自然不会输出它们——即使模板支持也无参数可用。
3. **视图层级未闭合**：`_gen_ospf()` 进入 `area` 视图后只 `quit` 一次，
   实际停在 OSPF 视图，导致后续命令层级错乱。

### 修复

**① 重写命令模板（`src/ai/command_gen.py`）**

- `_gen_interface()` 全面覆盖：`link_type`（access/trunk/hybrid）、
  `allowed_vlans`、`default_vlan`、`pvid`、`description`、`ip`/`mask`、
  `shutdown`/`undo shutdown`；未给类型但给了 VLAN 时自动推导为 Access。
- 新增 `_gen_vlanif()`：SVI 配置（`vlan N` → `interface VlanifN` → `ip address`）。
- 新增 action 别名：`config_trunk` / `config_access` / `config_svi` 等，
  并按 action 名自动补齐隐含的 `link_type`。
- 修正 `_gen_ospf()`：`area` 与进程各闭合一个 `quit`，命令不再停在子视图。
- 静态路由支持 `192.168.2.0/24` 前缀写法，自动转掩码。
- ACL 支持命名 ACL 与 basic/advanced 类型。

**② 名称与参数归一化**

- `_normalize_interface()`：`G0/0/1`、`g0/0/1`、`GE0/0/1`、`GE 0/0/1`
  → `GigabitEthernet0/0/1`；`E0/0/1` → `Ethernet0/0/1`；
  `S0/0/0` → `Serial0/0/0`；`XGE` → `XGigabitEthernet`（幂等）。
- `_parse_vlan_ids()`：支持 `2`、`[2,3]`、`"2,3"`、`"2、3"`、`"2，3"`、
  `"2 3"`、`"vlan2、3"`、`"2-5"`、`"2 to 5"`、`"2至5"` 等 11 种写法。
- `_vlan_segments()`：连续 3 个及以上压缩为 `a to b`，符合 VRP 的 10 段上限。

**③ 重写意图解析提示词（`config/prompts/intent_parser.txt`）**

- 为每种 action 明确列出**参数名与取值规范**（尤其 `link_type`、`allowed_vlans`）。
- 新增 Trunk / Access / SVI / 批量 VLAN 等 7 个示例，
  其中示例 1 直接采用用户报错的原句。
- 规则中强调"提到 Trunk 必须输出 `link_type=trunk` 并把 VLAN 转成整数数组"。

**④ 重写命令生成提示词（`config/prompts/command_gen.txt`）**

- 补充 VRP 语法约束：接口名必须完整、Trunk 命令顺序、二层口不配 IP、
  视图层级必须闭合、不得编造 IP/VLAN。
- 统一要求输出 JSON 数组（与解析器一致）。

**⑤ 新增本地规则解析器（`src/ai/rule_parser.py`）**

即使不依赖大模型，常见指令也能被确定性解析，从而生成正确命令：

- 覆盖：Trunk / Access / Hybrid 口、接口 IP、VLAN 三层接口（SVI）、
  创建 VLAN（单个/批量/区间）、OSPF（可多设备）、静态路由、查询命令。
- 在 `src/main.py` 中作为兜底接入：
  - 未配置 `.env` → 直接用规则解析，并提示"本次由本地规则解析完成"；
  - AI 已配置但未解析出任务 → 自动改用规则解析。
- `IntentParser.parse()` 的既有契约（无 Key 时抛 `LLMUnavailableError`）**保持不变**，
  兜底逻辑放在 UI 层，不影响原有测试与错误提示。

**⑥ 不再静默丢参数**

- 新增 `_leftover_keys()`：检测模板未消费的参数。
  有 LLM 时自动回退 LLM 生成完整命令；无 LLM 时在界面给出告警，
  明确告知"哪些参数未被使用，结果可能不完整"。
- 新增 `generate_with_comments_ex()`，额外返回告警列表，UI 以 `st.warning` 展示。

### 验证

- 新增 `tests/test_vrp_commands.py`（**31 项**）：覆盖用户原例、VLAN 区间、
  Access、仅 VLAN 推导、接口 IP、`/24` 前缀、SVI、批量 VLAN、OSPF 层级、
  静态路由前缀、11 种接口名写法、11 种 VLAN 写法、未覆盖参数告警、空命令检查。
- 新增 `tests/test_rule_parser.py`（**32 项**）：文本 → 任务 → 命令 全链路，
  含用户原句、Access、IP、SVI、批量 VLAN、OSPF 多设备、静态路由、
  查询命令、无法识别文本、缺设备名不臆造。
- **真实模型验证**（DeepSeek，非 mock）：6 类指令全部输出正确且完整：

  | 输入指令 | 生成命令 |
  | --- | --- |
  | 配置S1上的G0/0/1接口为Trunk接口，允许vlan2、3通过 | `interface GigabitEthernet0/0/1` / `port link-type trunk` / `port trunk allow-pass vlan 2 3` |
  | 把S2的E0/0/2端口设为Access口，划入VLAN 20 | `interface Ethernet0/0/2` / `port link-type access` / `port default vlan 20` |
  | 在R1的G0/0/1接口配置IP地址192.168.1.1/24，描述为to-R2 | `description to-R2` / `ip address 192.168.1.1 255.255.255.0` |
  | 在S1上创建VLAN 10到20 | `vlan batch 10 to 20` |
  | 在S1上配置VLAN 30的网关地址192.168.30.1/24 | `vlan 30` / `interface Vlanif30` / `ip address ...` |
  | 在R1上配置静态路由，目的192.168.5.0/24，下一跳10.0.0.2 | `ip route-static 192.168.5.0 255.255.255.0 10.0.0.2` |

- **端到端验证**：用 Streamlit `AppTest` 在真实界面里填入用户原句并点击「开始解析」，
  界面输出：
  ```
  1. system-view                              # 进入系统视图（配置模式）
  2. interface GigabitEthernet0/0/1           # 进入接口 GigabitEthernet0/0/1 视图
  3. port link-type trunk                     # 设置端口链路类型为 Trunk（干道）
  4. port trunk allow-pass vlan 2 3           # 允许 VLAN 2 3 通过（tagged）
  5. quit                                      # 返回系统视图
  ```
  运行**无异常**；另用清空 Key 的方式验证了"无 AI 时走本地规则解析"分支，
  同样输出上述 5 条命令，并显示"本次由本地规则解析完成"的提示。
- 修正 `test_command_comments.py` 中一条**语义错误**的断言：
  `system-view → interface → quit` 实际回到**系统视图**而非用户视图，
  旧断言与旧注释逻辑同时有误，一并纠正。
- 全量离线测试通过：pytest **44 项** + 脚本 **100 项** = **144 个测试单元**。

---

## 15. 新增：「已添加设备」栏目的「移除所有设备」按钮

### 背景

设备列表原先只能逐台移除。做新实验前若残留上一轮设备（如 R1/R2/S1），
需要逐个展开 expander 点「移除」，既慢又容易漏，残留设备还会干扰后续
拓扑发现与指令执行时的设备名解析。

### 实现

| 层 | 改动 |
| --- | --- |
| `src/connection/device_manager.py` | 新增 `remove_all_devices()`：遍历设备表，**先 `disconnect()` 断开已有会话**，再清空 `devices`，最后兜底 `sessions.clear()`；返回实际移除数量，空表调用返回 0（幂等） |
| `src/utils/db.py` | 新增 `delete_all_devices()`：`DELETE FROM devices`，返回受影响行数 |
| `src/main.py` | 「📋 已添加设备」栏目在原有「读取信息并重命名 / 连接全部」下方新增通栏按钮；点击后进入二次确认态 |

### 交互设计

1. 破坏性操作用**独立一行通栏按钮**，不与「连接全部」等常规操作挤在同一行——
   侧边栏宽度有限，三个按钮并排会折行且容易误点。
2. **二次确认**：首次点击只展开确认区（`⚠️ 确认要移除全部 N 台设备吗？` +
   「✅ 确认移除」/「❌ 取消」），不会立即删除；确认状态存于
   `st.session_state['confirm_remove_all']`，取消或列表已空时自动复位。
3. **提示不被 rerun 冲掉**：操作后要 `st.rerun()` 刷新列表，`st.success`
   会随之消失，故改用 `st.session_state['dev_flash']` 暂存提示，在栏目顶部渲染后清除。

### 验证

- `tests/test_device_manager.py` 新增第 7 节 5 条断言（原 12 项 → **17 项**）：
  返回移除数量、设备表清空、会话表清空、**移除前确实调用了 `disconnect()`**、空表幂等。
- AppTest 端到端实跑：添加 R1/R2 → 点「移除所有设备」→ 确认区出现且**设备仍在** →
  点「取消」→ 设备保留、确认状态复位 → 再次点击并「确认移除」→ 设备数 0、
  出现「暂无设备」空态与「已移除全部设备（共 2 台）」提示，全程 **0 异常**。

---

## 16. 修复：单臂路由子接口的 `arp broadcast enable` 时有时无

### 现象

输入：

```
在R1的G0/0/1接口配置子接口分别是2和3，ip分别是192.168.2.254/24，
192.168.3.254/24，分别封装Dot1q vlan2、3实现VLAN间互访（单臂路由）
```

生成的两条子接口配置里，**只有 `G0/0/1.3` 带 `arp broadcast enable`，
`G0/0/1.2` 没有**。缺这条的子接口不会学习 ARP，网关 ping 不通，VLAN 间实际不通。

### 根因（两层）

1. **模板层完全没有子接口支持**。`command_gen.py` 里没有任何 `dot1q` / 子接口逻辑，
   模型解析出的参数里带有 `encapsulation: "dot1q"`，这个键不在 `_CONSUMED_KEYS`
   白名单内 → `generate()` 判定"参数未被模板消费" → **整条任务回退给大模型自由生成**。
2. **模型对每个子接口单独生成，输出不确定**。模型把这句话拆成两个独立任务
   （`G0/0/1.2` 和 `G0/0/1.3`），两次调用各自生成命令，于是出现了
   "一个记得加 `arp broadcast enable`、一个忘了"的不一致。

顺带还发现一个潜在错误：即使模板接管，`vlan_id` 会被 `_gen_interface` 当成
**access 口 VLAN**，生成 `port link-type access` / `port default vlan 2`——
这两条在子接口上是非法配置。

### 修复

| 层 | 改动 |
| --- | --- |
| `command_gen.py` | 新增 `_gen_subinterface()` 与 `config_subinterface` / `config_single_arm` / `config_dot1q` / `config_router_on_a_stick` 等 action 别名 |
| 同上 | `_gen_interface()` 检测到接口名含 `.`、或参数里有 `encapsulation=dot1q` / `vid` / `sub_interfaces` 时，**转交子接口模板**，避免误判成 access 口 |
| 同上 | `_CONSUMED_KEYS` 增加 `encapsulation` / `vid` / `sub_interfaces` / `arp_broadcast` 等键，不再触发 LLM 回退 |
| 同上 | 新增 `_ensure_dot1q_arp()` 全局兜底：扫描命令里每个 `interface …` 块，若块内出现 `dot1q termination vid` 却缺 `arp broadcast enable`，自动在 `quit` 前补上——**无论命令来自模板还是大模型**，都保证一致 |
| `command_gen.py` | 单臂路由额外告警：提示交换机侧互连口需配 Trunk 并放通对应 VLAN；子接口缺 IP 时告警 |
| `command_gen.py` | `_parse_vlan_ids` 支持中文连词 `和`/`及`/`与` 作分隔符 |
| `rule_parser.py` | 新增 `_parse_subinterface()`：识别「子接口/单臂路由/Dot1q」，把 VLAN 与 IP **按下标配对**成 `sub_interfaces`，输出**单个任务** |
| 提示词 | `intent_parser.txt` 新增 `config_subinterface` 规范（要求多子接口合并为一个任务，禁止输出二层端口命令）+ 示例 8；`command_gen.txt` 新增 dot1q 子接口命令顺序与"每条都必须有 arp broadcast enable"的硬性规则 |

### 修复后的输出

```
 1. system-view                     # 进入系统视图（配置模式）
 2. interface GigabitEthernet0/0/1.2
 3. dot1q termination vid 2         # 子接口封装 Dot1q 并终结 VLAN 2
 4. ip address 192.168.2.254 255.255.255.0
 5. arp broadcast enable            # 开启 ARP 广播（必需）
 6. quit
 7. interface GigabitEthernet0/0/1.3
 8. dot1q termination vid 3
 9. ip address 192.168.3.254 255.255.255.0
10. arp broadcast enable            # 开启 ARP 广播（必需）
11. quit
```

外加提示：*"单臂路由还需在交换机侧把与路由器互连的接口配置为 Trunk，并放通 VLAN 2 3"*。

### 验证

- 真实 DeepSeek 实测：解析结果收敛为**单个任务 + `sub_interfaces` 数组**，11 条命令全部正确、两条都带 `arp broadcast enable`。
- 清空 Key 走本地规则解析：输出与 AI 路径**完全一致**。
- AppTest 真实点击「开始解析」：0 异常，界面渲染出上述 11 条命令。
- 新增测试：`test_vrp_commands.py` 增加 5 组子接口用例（含"子接口不得出现二层端口命令"、"ARP 兜底只补缺失那条"）；`test_rule_parser.py` 增加用户原句与 2 个变体。

---

## 17. 修复：故障诊断把「VLAN 已配置」误判为「未配置」

### 问题现象

输入「不考虑S1的vlanif接口的配置情况下请分析S1的vlan配置是否成功」，输出：

> S1 的 VLAN 配置未成功。S1 上仅存在默认 Vlanif1 接口，且其 Protocol 状态为 down，未创建任何业务
> VLAN 及其对应的 Vlanif 接口。同时 S1 的物理接口（如 MEth0/0/1）处于 down 状态……

而设备上 `vlan batch 2 3`、`G0/0/1 port link-type trunk`、`port trunk allow-pass vlan 2 to 3`
均已配置成功。

### 根因（三层叠加）

1. **采集范围只有三层**：`src/main.py` 固定只跑 `display ip routing-table` 与
   `display ip interface brief`。VLAN 是二层配置，且 S1 没给这些 VLAN 配 IP，
   `display ip interface brief` 里根本不会出现它们 —— 模型把「输出里没看到」当成
   「设备上没有」，即典型的「证据缺失 = 否定证据」谬误。
2. **提示词缺少证据约束**：`config/prompts/fault_diagnosis.txt` 只说"请分析故障原因"，
   没要求区分「未采集」与「未配置」，也没要求给出置信度与证据缺口；模型必须给出解释，
   于是用"仅存在默认 Vlanif1"这类推断填空。
3. **不尊重用户前提**：用户已声明「不考虑 S1 的 vlanif 接口」，模型仍用 Vlanif1 down 反证；
   同时把管理口 `MEth0/0/1` down 当作业务故障判据。
4. **附带缺陷**：提示词要求输出 `confidence`，UI 却读 `risk_level`，风险等级永远显示 `Unknown`。

### 解决方案

- **采集层**（`build_collect_commands()`）：基础采集改为 `display vlan` / `display port vlan` /
  `display interface brief` / `display ip interface brief` / `display ip routing-table`；
  命中「配置 / VLAN / Trunk / 单臂 / OSPF / STP / MAC / ARP / VRRP / DHCP」等关键词时追加
  `display current-configuration` 等命令。`display current-configuration` 是唯一能直接证明
  「配置是否写入」的证据。
- **解析层**（新增 `parse_vlan_table` / `parse_port_vlan` / `parse_interface_brief` /
  `parse_ip_interface_brief` / `parse_config_blocks` / `summarize_evidence`）：
  由程序把回显确定性地解析成事实，例如 `VLAN 2（端口：UT:GE0/0/2(U)）`、
  `VLAN 3（已创建，无端口加入）`、`GigabitEthernet0/0/1 = trunk、PVID 1、允许 VLAN 2-3`、
  `vlan batch 2 3`。模型只基于事实归因，不再靠上下文猜。
- **证据缺口标注**：本次应采集却没执行的命令、回显为空的命令，一律写入 `evidence_gaps`，
  并明确标注「不能据此判断『未配置』」。
- **提示词重写**：证据优先级（事实 > 回显 > 推断）、禁止「没看到 = 没有」、分层取证
  （二层看 `display vlan` / `display port vlan`）、管理口与空闲口不作判据、严格遵守用户前提、
  是非题先给结论；输出新增 `conclusion` / `evidence` / `evidence_gaps` / `verify_commands`。
- **UI**：展示结论（配置成功/失败/证据不足）、置信度、逐条证据、证据缺口、修复步骤与复核命令，
  新增「🧾 查看本次采集的证据原文」供人工核对；修复 `risk_level` 恒为 `Unknown` 的字段错配。

### 验证

- 离线：新增 `tests/test_fault_diagnosis.py` 69 项（采集命令选取、五类回显解析、事实生成、
  缺口标注、提示词契约、端到端 Mock、旧结构兼容、非 JSON 降级）；`pytest tests/` 68 passed。
- 真实 DeepSeek：
  - **正例**（VLAN 2/3 已创建 + trunk 放通）→ `conclusion=配置成功`，置信度高，
    证据逐条对应命令输出，并明确「按用户要求，未对 S1 的 Vlanif 接口配置作任何分析或反证」，
    未再拿 `MEth0/0/1` down 说事。
  - **反例**（只有默认 VLAN 1、配置为空）→ `conclusion=配置失败`，置信度高，
    依据 `display vlan` 仅 VLAN 1、`display current-configuration` 无 VLAN 相关行。

---

## 18. 优化：路由协议与 WLAN 的分层证据采集

### 审计发现

- **路由协议视角单一**：原先只有 OSPF 关键词会追加 `display ospf peer brief`；
  BGP、RIP、IS-IS、OSPFv3、VRRP、IPv6 路由缺少对应运行态证据。路由表只能证明
  “有没有路由”，不能证明协议进程、邻居、接口、AS/Area、网段宣告是否正常。
- **WLAN 完全没有证据链**：SSID/VAP/安全模板、AP 在线、CAPWAP、AP 组、射频、终端关联
  都未采集，模型只能凭当前配置猜，容易把“AP 离线”误判成“WLAN 未配置”。
- **查询规则误命中**：本地规则中通用“路由”排在协议关键词前，BGP/RIP/IS-IS 查询会被
  误查成 IPv4 路由表；`CAPWAP状态` 还会被 `ap状态` 子串提前命中。
- **配置能力缺口**：意图提示词与命令模板没有 WLAN SSID/VAP/安全模板/AP 组规范，
  BGP/RIP/IS-IS 也缺少常见确定性模板。

### 修复内容

- **按故障域采集**（`build_collect_commands()`）：
  - OSPF：brief / peer / interface / error；OSPFv3 使用独立 IPv6 视角且不混入 IPv4 OSPF；
  - BGP：peer / IPv4 peer / routing-table；RIP：进程与接口；IS-IS：peer / route / brief / interface；
  - VRRP、IPv6 接口/路由、DHCP server/relay、ACL 按关键词补齐；
  - WLAN：AC 全局、AP、AP 组、SSID、VAP、安全/流量模板、终端、CAPWAP、射频十路证据。
  - 未说明协议的“邻居”保留 OSPF/BGP/IS-IS/LLDP 多视角；明确协议时不乱拉其它协议。
- **确定性事实解析**：新增 OSPF/BGP 邻居行与 FSM 状态、协议/WLAN 配置视图切分、
  静态路由与协议配置提取、WLAN 状态关键词与明确 Total 数量解析。
  命令不支持、未执行、空回显统一记为证据缺口，不参与否定判断。
- **提示词约束**：新增路由协议分层取证与 WLAN 四层取证规则；明确
  “SSID/VAP 模板存在不代表 AP 上线”“AP 离线不代表模板不存在”。
- **配置与查询**：
  - 新增 BGP/RIP/IS-IS 常见模板；
  - 新增 WLAN SSID、VAP、安全模板、AP 组、AP 绑定模板，使用 AC6000 VRP 的
    `ssid-profile`、`service-vlan vlan-id`、`ap-group` 等正确视图与语法；
  - 本地规则支持协议/WLAN 专用查询，AP 绑定任务的下发目标正确设为 AC；
  - 意图/命令提示词补齐规范与示例。
- **长回显读取**：`device_manager` 将协议与 WLAN display 命令纳入自动翻页读取，避免只拿第一页。

### 验证

- 新增 `tests/test_protocol_wlan_commands.py` 59 项；
- `tests/test_fault_diagnosis.py` 扩充至 127 项；
- `pytest tests/` 86 passed；
- 真实 DeepSeek 场景验证：BGP Established / Active、WLAN AP offline / online，
  结论按“配置存在性 / 邻居状态 / AP 在线 / 终端关联”分层给出。

---

## 19. 修复：信息查询被误判为「配置已写入但运行异常」

### 现象

在「🔍 故障分析排错」输入「ac的名字以及基本配置分析一下」，结论为
「配置已写入但运行异常」，而用户只是询问 AC 的名称与基本配置，并没有报告任何故障。

### 根因

1. **问题类型缺失**：故障诊断把所有输入都当成故障排查，强迫模型在
   「配置成功 / 配置失败 / 配置已写入但运行异常 / 证据不足」里选一个；
   信息查询没有对应的结论口径，模型只能把空闲口 down、路由表为空当成「运行异常」。
2. **AC/AP 未触发 WLAN 视角**：`ac的名字` 不含「无线/WLAN/SSID」等关键词，
   采集命令只有 6 条基础命令 + current-configuration，没有 `display wlan ac`、`display ap all`、
   模板层命令，也没有 `display version`。
3. **缺少设备名称事实**：`sysname` 未被解析成确定性事实，模型只能从原始配置里找。
4. **接口状态推断越界**：模型把「Vlanif10/100 没出现在 `display ip interface brief`」
   推断为「未 up/down」，而该命令只列出已配 IP 的三层接口，不能反推 down。
5. **UI 结论着色**：信息查询结论会落入 warning 分支。

### 修复内容

- **问题类型判定**（`classify_question()`）：区分 `fault`（故障排查）、
  `config_check`（配置是否成功）、`info_query`（信息查询/配置说明），
  由 `build_question_guidance()` 生成对应的结论口径注入提示词。
  - 信息查询：conclusion 固定「信息查询（非故障判断）」、risk_level「未评估」；
  - 配置判定：允许「配置成功 / 配置失败 / 配置已写入但运行异常 / 证据不足无法判断」；
  - 故障排查：「配置已写入但运行异常」必须有与问题相关的运行态证据。
- **程序侧强制纠正**：`_normalize_result()` 对信息查询强制结论与风险等级，
  即使模型跑偏也不会把「名称/基本配置介绍」显示成运行异常；结果新增 `question_type`。
- **AC/AP 采集视角**：`_WLAN_STRONG_RE` 增加字母边界匹配的单独 `AC`/`AP`
  （排除 mac / acl / access / capwap 等误命中），`ac的名字` 现在会采集
  `display wlan ac / ap all / ssid / vap-profile / security-profile / station …`；
  「名字 / 名称 / 基本配置 / 型号 / 版本」触发 `display version` 与 `display current-configuration`。
- **确定性事实补齐**：解析 `sysname` 为设备名称事实；解析 `display version` 的
  设备型号与 VRP 版本；解析 `display wlan ac` 的 AC name / AC ID；
  当采集了 `display ip interface brief` 时显式提示「未列出的接口不能推断 down」。
- **提示词加固**：新增问题类型指引占位符 `{question_guidance}`；明确
  `display ip interface brief` 未列出 ≠ down；明确空闲口 down、路由表为空、
  某维度未采集不能构成「运行异常」；补充信息查询示例。
- **UI**：输入框提示与页头说明支持信息查询；结论为「信息查询 / 运行正常 / 未发现异常」时用 info 样式。

### 验证

- `tests/test_fault_diagnosis.py` 扩充至 127 项（新增问题类型判定、AC 采集视角、
  信息查询防跑偏、sysname/version 解析等 21 项断言）；
- `pytest tests/` 90 passed；12 个脚本套件全部通过；
- 真实 DeepSeek：输入「ac的名字以及基本配置分析一下」→ 结论「信息查询（非故障判断）」、
  风险「未评估」，正确给出 sysname=AC1、AC6005、VRP 5.170 与 VLAN/接口/WLAN 基本配置，
  不再出现「运行异常」；VLAN 是否成功、BGP Active、WLAN AP 离线等原场景回归结论不变。

---

## 20. 调整：标签页「故障分析排错」更名为「分析与故障诊断」

模块能力已从「只做故障诊断」扩展为「信息查询 + 配置是否成功 + 故障排查」，
入口名称与全部界面文案同步调整（曾短暂改为「分析以及故障排错」，现统一为更紧凑、更符合运维术语的「分析与故障诊断」）：

- 标签页 4：「🔍 故障分析排错」→「🔍 分析与故障诊断」；
- 页面标题：「🔍 网络故障分析排错」→「🔍 网络分析与故障诊断」，页头提示说明三类问法；
- 输入框：「⚠️ 故障现象描述」→「📝 分析需求或故障现象描述」；
- 按钮：「🩺 开始 AI 诊断」→「🩺 开始 AI 分析」；
- 报告标题：「🔬 诊断分析报告」→「🔬 分析与诊断报告」；
- 提示词角色：「网络故障诊断专家」→「网络分析与故障诊断专家」；
- README / USER_GUIDE / FEATURES / STRUCTURE 同步改名与说明。

验证：`pytest tests/` 90 passed；12 个脚本测试套件全绿；AppTest 渲染 0 异常。

---

## 21. 测试：核对并修正 Mock 关键字

在统一提示词角色名称（「网络分析与故障诊断专家」）时，逐一核对 `tests/test_deepseek_mock.py`
中按 prompt 关键字匹配的假 LLM：

- `IntentParser`：关键字「网络配置专家」与 `intent_parser.txt` 首行一致（命中）；
- `CommandGenerator`：原关键字「VRP设备配置专家」**不匹配**真实模板
  「华为 VRP（eNSP）设备配置专家」（中间有 `（eNSP）`），且测试用 `config_vlan` 作为
  「未知动作」其实已内置模板、根本没走 LLM，属于假阳性；
- `FaultDiagnosis`：关键字「网络分析与故障诊断专家」与模板一致（命中）。

修复：

- `make_mock_llm()` 记录 `hits` / `misses`，三处链路均断言 mock 真正命中；
- 命令生成改用真正未内置的动作 `custom_demo` 验证 LLM 路径，并断言返回 `MOCK_CMDS`
  解析出的完整命令序列；新增「内置模板不走 LLM」断言；
- 诊断链路断言 mock 命中且 `risk_level == "Medium"`（证明读到了 MOCK_DIAG 而非空兜底）；
- 新增第 6 节「Mock 关键字与提示词模板对齐」：校验三个关键字同时存在于真实模板与
  `_default_prompt()` 兜底模板，防止提示词改名后 mock 静默失配；
- `src/utils/prompt_loader.py` 兜底模板角色与真实提示词统一。

验证：`tests/test_deepseek_mock.py` 24/24 通过；`pytest tests/` 90 passed；其余脚本套件全绿。

---

## 22. 文档更新

| 文件 | 更新内容 |
| --- | --- |
| `README.md`（根） | 重写：补充全部新增特性、DeepSeek 默认配置表、快速开始、六步使用说明、测试命令、常见问题排查表 |
| `docs/USER_GUIDE.md` | 重写为 10 节端到端使用说明（环境准备 / 扫描添加设备 / 连接 / 指令解析双视图 / 执行 / 手动与批量命令 / 配置读取备份 / 拓扑发现 / 故障诊断 / 常见问题排查） |
| `docs/FEATURES.md` | 按功能域重排（AI / 设备发现管理 / 配置下发 / 拓扑 / 基础设施），新增项标注 `★ 新增` |
| `docs/ARCHITECTURE.md` | 补充「关键流程」三小节与「设计要点」表；更新 Mermaid 架构图（新增扫描、配置读取、本地模板节点，标注 LLM 回退路径） |
| `docs/STRUCTURE.md` | 更新目录树；新增「关键 API 速查表」（`device_manager` / `command_gen` / `config_executor` / `db`） |
| `docs/README.md` / `PRODUCT_OVERVIEW.md` / `INTRODUCTION.md` | 同步索引与概览 |
| `docs/CHANGELOG.md` | **本文件** |

---

## 23. 测试与验证汇总

### 离线测试套件（不依赖真实设备与网络）

| 测试文件 | 检查项 | 覆盖范围 |
| --- | --- | --- |
| `tests/test_device_scan.py` | 29 | 端口扫描、范围纠正、非设备端口识别、主机名与型号解析、批量命名、选择性添加、去重、重命名与会话迁移、DB 元信息、旧库迁移 |
| `tests/test_command_comments.py` | 21 | 六类命令生成、掩码转换、quit 深度注释、查询命令、输出结构 |
| `tests/test_deepseek_mock.py` | 24 | LLM 调用链路 Mock：关键字命中校验、模板/LLM 路径区分、提示词角色对齐自检 |
| `tests/test_device_manager.py` | 17 | 配置下发兜底、查询兜底、LLDP 三态、退出配置模式、会话恢复、**移除所有设备** |
| `tests/test_topology.py` | 10 | hostname 归一化、无伪节点、链路正确、幂等、表头过滤 |
| `tests/test_topology_refresh.py` | 28 | 拓扑清空与重建不残留、部分采集移除旧设备、采集失败清空图、历史加载后重建无残留、LLDP 收敛等待、行数统计 |
| `tests/test_no_env.py` | 18 | 无 .env 降级运行：初始化不崩溃、组件可创建、内置模板可用、AI 调用抛友好异常、ENV_HINT 内容、有 Key 可用、local 免 Key |
| `tests/test_app_startup.py` | 9 | set_page_config 顺序、**禁止 expander 嵌套**（AST 静态检查 + Streamlit AppTest 运行时检查） |
| `tests/test_vrp_commands.py` | 51 | Trunk / Access / Hybrid / SVI / OSPF / 静态路由的命令正确性，**单臂路由 dot1q 子接口**（含 ARP 兜底），接口名与 VLAN 写法归一化 |
| `tests/test_rule_parser.py` | 44 | 本地规则解析（无 AI 兜底）：设备抽取、接口/VLAN/IP/OSPF/路由、**单臂路由子接口**识别 |
| `tests/test_fault_diagnosis.py` | 127 | **故障诊断证据链**：采集命令按问题类型选取、`display vlan`/`display port vlan`/接口/配置块解析、事实生成、证据缺口标注、提示词契约、端到端 Mock、旧结构兼容、非 JSON 降级 |
| `tests/test_protocol_wlan_commands.py` | 59 | BGP/RIP/IS-IS/WLAN 命令模板、协议/WLAN 专用查询、AP 绑定目标、提示词语法契约 |
| **合计** | **437** | **全部通过**（pytest 收集到 90 个测试函数，其余为脚本风格断言） |

### 真实环境验证

| 项目 | 结果 |
| --- | --- |
| 真实 DeepSeek 接口连通性 | 12/12 通过（HTTP 200） |
| eNSP 设备扫描（2000–2100） | 8.24 秒发现 3 台设备 |
| 设备配置读取 | 3/3 成功（1305 / 941 / 950 字符） |
| 设备名解析 | R1→OSPF-Core1、R2→R2、R3→R3 |
| 端到端配置下发 | VLAN 与接口 IP 均确认生效 |
| Streamlit 应用启动 | HTTP 200，日志 0 错误 |
| 拓扑刷新（新实验覆盖旧实验） | 28/28 离线测试通过，重建不残留历史节点与链路 |
| 无 .env 降级运行 | 18/18 离线测试通过；无 .env 启动 Streamlit HTTP 200，AI 功能提示引导配置 |
| set_page_config 顺序 | 8/8 离线测试通过；AppTest 实际运行无异常，标题正常渲染 |
| 移除所有设备 | 17/17 离线测试通过；AppTest 实跑「点击 → 取消 → 再点击 → 确认」三条路径，0 异常，设备数归零 |
| 单臂路由子接口 | 真实 DeepSeek + 本地规则双路径输出一致，两个子接口均带 `arp broadcast enable`；AppTest 端到端 0 异常 |
| 故障诊断（VLAN 是否配置成功） | 真实 DeepSeek 正例判为「配置成功」、反例判为「配置失败」，均附逐条证据；离线 127 项通过 |
| 故障诊断（AC 名称与基本配置信息查询） | 真实 DeepSeek 结论「信息查询（非故障判断）」、风险「未评估」，正确给出 sysname/型号/VRP/基本配置；AppTest 渲染 0 异常 |

---

## 24. 改动文件清单

### 代码文件（13 个）

| 文件 | 主要改动 |
| --- | --- |
| `config/config.yaml` | DeepSeek 默认配置、扫描参数、Provider 预设 |
| `src/ai/llm_client.py` | 多 Provider 架构、参数解析重写、**无 Key 降级模式与 `LLMUnavailableError`** |
| `src/ai/intent_parser.py` | JSON 提取容错（四种形态）、**AI 不可用时异常上抛** |
| `src/ai/rule_parser.py` | 新增协议/WLAN 专用查询与 BGP/RIP/IS-IS/WLAN 配置规则 |
| `src/ai/fault_diagnosis.py` | **AI 不可用时异常上抛**，其余异常结构化返回；**分层证据采集 `build_collect_commands()`、VLAN/路由协议/WLAN 回显解析器、`summarize_evidence()` 确定性事实、证据缺口标注、结果字段归一化**、**问题类型判定 `classify_question()`、信息查询结论兜底、`sysname`/版本/AC 名称解析** |
| `src/ai/command_gen.py` | 修复 `{task}` KeyError、补齐模板、命令注释预览、**AI 异常放行**、**dot1q 子接口模板与 `_ensure_dot1q_arp()` 全局兜底**、**BGP/RIP/IS-IS 与 WLAN SSID/VAP/安全模板/AP 组/AP 绑定模板** |
| `src/connection/device_manager.py` | 端口扫描、设备识别、自动命名、名称解析、会话恢复、回显清理、配置读取、**批量移除 `remove_all_devices()`**、**协议/WLAN 长回显自动翻页** |
| `src/executor/config_executor.py` | 设备名解析、未匹配任务记录 |
| `src/topology/builder.py` | 图重置（新增 `clear()`）、hostname 归一化、链路去重、UTF-8 |
| `src/topology/collector.py` | 新增 LLDP 收敛等待 `wait_lldp_convergence()` 与邻居行数统计 |
| `src/topology/visualizer.py` | 中文字体、节点标签 |
| `src/utils/db.py` | 元信息字段、旧库自动迁移、**清空设备表 `delete_all_devices()`** |
| `src/main.py` | 侧边栏扫描 UI、设备卡片、**移除所有设备（二次确认）**、解析双视图、执行结果渲染、配置读取 UI、拓扑页刷新/清空/收敛等待、**故障诊断按故障域采集路由协议/WLAN 证据 + 信息查询问题类型口径 + 结论/证据/缺口/复核命令渲染 + 证据原文展开** |

### 提示词文件（4 个）

| 文件 | 改动 |
| --- | --- |
| `config/prompts/intent_parser.txt` | 新增解析规则、`config_subinterface` 规范与示例 8、**BGP/RIP/IS-IS 与 WLAN SSID/VAP/安全模板/AP 组/AP 绑定**意图规范与示例 |
| `config/prompts/command_gen.txt` | 占位符与代码调用对齐、dot1q 子接口命令顺序与 ARP 必需规则、**BGP/RIP/IS-IS 与 WLAN AC6000 VRP 视图/命令顺序**规则 |
| `config/prompts/fault_diagnosis.txt` | **重写**：证据优先级、禁止「没看到 = 没有」、分层取证、管理口不作判据、尊重用户前提、**路由协议与 WLAN 分层规则**、结论/证据/证据缺口/复核命令输出规范、**信息查询口径 `{question_guidance}` 与示例** |

### 测试文件（14 个，其中 11 个新增）

| 文件 | 状态 |
| --- | --- |
| `tests/test_device_scan.py` | 新增 |
| `tests/test_command_comments.py` | 新增 |
| `tests/test_deepseek_mock.py` | 新增 |
| `tests/test_topology.py` | 新增 |
| `tests/test_topology_refresh.py` | 新增 |
| `tests/test_no_env.py` | 新增 |
| `tests/test_app_startup.py` | 新增 |
| `tests/test_device_manager.py` | 现有文件，断言同步当前实现 |
| `tests/test_deepseek.py` | 真实接口测试脚本 |
| `tests/test_fault_diagnosis.py` | 新增（127 项，故障诊断证据链 + 问题类型口径 + AC 信息查询） |
| `tests/test_protocol_wlan_commands.py` | 新增（59 项，路由协议/WLAN 配置与查询） |

### 环境与文档

- `.env` / `.env.example`：DeepSeek API Key 注入模板
- `README.md`、`docs/*.md`：全量更新
- `docs/CHANGELOG.md`：本文件
